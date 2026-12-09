# Design — Config Contract & Parity (`0.3.0`)

> **Corrected 2026-10-27 after adversarial review.** D1.b originally sent
> portless gRPC URLs to the scheme default "80"; both SDKs actually dial
> **443** (grpc-go dns resolver `defaultPort = "443"`), so the decision was
> reversed: the helper keeps 4317 for gRPC. D5's Python mechanism
> (`excluded_urls`) would have dropped health requests from metrics too; it is
> replaced by a sampler. D2's snapshot asserted resolved URLs the helper no
> longer holds (contradicting ADR-008); URLs and TLS are now asserted only on
> the wire. D4's reliance on the Python SDK fork detector was wrong (it
> overwrites env-provided ids and doesn't exist at the 1.42 floor).
>
> **Second correction, same day — best-practice validation** (observability
> research against spec/docs/distros + dev prototypes on sdk 1.42/1.45 and
> otel-go v1.47): schemeless gRPC endpoints are legal per spec and are no
> longer deprecated; TLS conflicts are now normalized by the helper (scheme
> wins, per spec) instead of only warned, because both SDKs violate the spec
> rule; the Python SDK ≥ 1.45 generates `service.instance.id` itself, so the
> helper only fills the gap on 1.42–1.44; the `-<pid>` suffix was an
> invention and is dropped.

Guiding rule ([ADR-001](../decisions/ADR-001-defer-otlp-env-to-sdk.md)):
**if the SDK already implements a spec behavior correctly and identically in
our languages, the helper must not re-implement or override it.** Where an
SDK breaks a supported input or the SDKs disagree, the helper owns that case
through a small, fixture-covered shim.

References: [SDK env vars](https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/),
[OTLP exporter](https://opentelemetry.io/docs/specs/otel/protocol/exporter/),
resource semconv (`service.*`, `deployment.*`, `db.*`), W3C Trace Context.

---

## D1 — Resolution contract (the table every language implements)

Precedence: **explicit code > standard `OTEL_*` env > legacy / `OTEL_HELPER_*` env > helper default**.

| Setting | Precedence (high → low) | Owner |
|---|---|---|
| `service.name` | code > `OTEL_SERVICE_NAME` > `OTEL_RESOURCE_ATTRIBUTES` > `SERVICE_NAME` (deprecated) > SDK default `unknown_service:*` + warning | helper sets only what it resolved ([ADR-003](../decisions/ADR-003-environment-unset-not-local.md)) |
| `deployment.environment.name` | code > `OTEL_RESOURCE_ATTRIBUTES` > `ENVIRONMENT` (deprecated alias) > unset + warning | helper (ADR-003) |
| Env-driven behavior (log level) | only `LOCAL/DEV/HML/PRD` switch behavior; unset/unknown → INFO; unknown values emitted verbatim | helper |
| `service.instance.id` | code > `OTEL_RESOURCE_ATTRIBUTES` > SDK detector (Python ≥ 1.45) > helper UUID per process (Go; Python 1.42–1.44) (D4) | SDK / helper |
| Other resource attrs | code per key > `OTEL_RESOURCE_ATTRIBUTES`; never overwritten by a helper default | SDK + helper merge |
| "OTLP configured" | **per signal**: code endpoint ∨ generic env ∨ that signal's env endpoint | helper |
| Endpoint (absolute `http(s)://` URL in env) | `_<SIGNAL>_ENDPOINT` verbatim > generic (`/v1/<signal>` appended for HTTP) | **SDK** — helper passes nothing (except D1.b) |
| Endpoint in code | generic: helper appends `/v1/<signal>` for HTTP, then passes the URL (Go `WithEndpointURL`); per-signal: verbatim | helper |
| Schemeless `host:port` (env or code) | rewritten to `https://` (`http://` only if `INSECURE=true`), port defaulted 4317/4318, passed explicitly. gRPC: supported (legal per spec). HTTP: deprecation warning | helper shim |
| Port, URL with scheme and none | `http/protobuf`: scheme default 443/80 (SDK). `grpc`: **4317** + warning (D1.b) | SDK / helper |
| Protocol | code > `_<SIGNAL>_PROTOCOL` > `OTEL_EXPORTER_OTLP_PROTOCOL` > port-4318 inference (INFO once; uses the endpoint that signal actually resolves to — per-signal if set, else generic) > `grpc` | helper picks exporter package |
| TLS | scheme decides; `INSECURE` only for schemeless (spec). On conflict the helper normalizes — scheme wins — and warns (D1.c) | SDK / helper on conflict |
| Certificates, headers | `OTEL_EXPORTER_OTLP_*` incl. per-signal | **SDK** — passed only when set in code |
| Timeout | code > `OTEL_EXPORTER_OTLP_<SIGNAL>_TIMEOUT` > `OTEL_EXPORTER_OTLP_TIMEOUT` (**milliseconds**, spec) > SDK default 10 s | Helper-parsed in both (Go passes the resolved value to the exporter and batch processors; Python shim D1.e). *Corrected 2026-10-28 (A13): earlier text said "Go: SDK", superseded by the edge-case rulings below* |
| Compression | code > env > helper default `gzip` (D1.d) | helper default |
| Sampler | code > `OTEL_TRACES_SAMPLER`/`_ARG` > `OTEL_HELPER_SAMPLE_RATIO` → `parentbased_traceidratio` (deprecated) > SDK default `parentbased_always_on`; health drop wrapper (D5) on top | SDK + helper ([ADR-002](../decisions/ADR-002-parentbased-sampler.md)) |
| Signal on/off | `OTEL_SDK_DISABLED`, `OTEL_{TRACES,METRICS,LOGS}_EXPORTER=none` > `OTEL_HELPER_DISABLED_SIGNALS` (deprecated) | helper *Corrected 2026-10-29 (A19): any set `OTEL_<SIGNAL>_EXPORTER` (a valid entry, not only `none`) and, for metrics, the code metric-exporter option win over the deprecated variable — see the row "Deprecated `OTEL_HELPER_DISABLED_SIGNALS`"* |
| Metrics exporters / interval / exemplars | `OTEL_METRICS_EXPORTER` (existing contract + `console`; env `otlp` without endpoint warns — R2), `OTEL_METRIC_EXPORT_INTERVAL` (default 30000), `OTEL_METRICS_EXEMPLAR_FILTER` (never set in code) | helper / SDK *Note 2026-11-10 (.NET C9 fix round 1): the exemplar filter is honored by Go (the SDK reads the variable) and .NET (the helper parses it and always sets the filter, because the .NET SDK default is `AlwaysOff`), but not by Python, which passes `TraceBasedExemplarFilter()` (`python/staffops_otel_helper/metrics.py:498`) — task A33, before the next Python release candidate; Node.js sdk-metrics has no exemplar filter (recorded gap, `skip:no-upstream-node-exemplar-filter`). Cases `metrics.exemplar_filter_default_trace_based`, `metrics.exemplar_filter_env_always_off` read the filter of the installed provider (snapshot field `exemplar_filter`)* *Amended 2026-11-18 (A33): Python's helper parses the variable in option resolution, at every setup, metrics on or off — contract trim, ASCII case-insensitive; any other value warns once per setup, naming the variable and the value cut to 64 characters, and uses `trace_based`. The helper always passes the filter, so the SDK's `ValueError` on an unknown value (SDK 1.42–1.45) is never reached. Go: an unknown value is not warned (its SDK keeps `trace_based` silently, task A48; case `metrics.exemplar_filter_env_invalid_warns`)* *Amended 2026-11-19 (A48): Go follows Python — the helper parses the variable in option resolution at every `Setup` (metrics on or off), contract trim (ASCII whitespace) and ASCII case folding; an unknown value warns once per `Setup` (variable, value cut to 64 characters, `using=trace_based`) and the helper always passes `sdkmetric.WithExemplarFilter`, which the SDK applies after its own env parse (`sdk/metric@v1.47.0/config.go:84-92`). Passing it is needed, not only a warning: the SDK parses with `strings.ToLower(strings.TrimSpace(...))` (`config.go:197`), so a value padded with Unicode whitespace (NBSP, `\u00a0always_on`) would still select `always_on` while the helper warned `using=trace_based`. G7 (no `os.Setenv`) is untouched; this is the same "helper-parsed, passed explicitly" pattern as G10, not a re-implementation of a value the SDK resolves the same way (ADR-001)* |
| Propagators | `OTEL_PROPAGATORS` > `tracecontext,baggage`. Supported values in every language: `tracecontext`, `baggage`, `none`; any other value (`b3`, `jaeger`, `xray`, `ottrace`, …) warns and is skipped — no extra propagator dependencies (decided 2026-10-28, A3) | helper |

> **Node.js owners** (note added 2026-11-04, B14 obs L9): the Owner column
> describes Go and Python. Node.js: helper-owned, see
> [nodejs design D-JS3](../nodejs-otel-helper/design.md#d-js3--resolution-and-ownership-go-model)
> — the helper composes the SDK itself and hides the OTLP variables it owns
> while the exporters are built; where a Node owner differs (an SDK-owned
> row, a gap), D-JS3 and D-JS14 record it.

**Parsing rule:** unknown/unparseable **env** values warn and fall back to the
default; invalid **code** values fail fast. Warnings name the variable and
never print `*_HEADERS`, `*_CLIENT_KEY` or URL userinfo/query values.

**When wrong** (added 2026-10-28, spec lint): an OTel SDK starts honoring a
row itself (ADR-001's trigger) or a consumer needs env to override code.
**Reversal action**: move that row's owner to the SDK (ADR-001) and drop the
helper parsing in Go and Python together, with a parity case flip; for an
env-over-code need, add an explicit opt-in option rather than inverting the
order.

### D1 edge-case rulings (A3 validation, 2026-10-28)

The A3 review (observability + dev + two code-reviews) found inputs the table
didn't pin down, where Go and Python diverged. One rule each, both languages:

| Input | Rule | Why |
|---|---|---|
| Boolean env value that isn't `true`/`false` (`INSECURE=yes`, `OTEL_SDK_DISABLED=maybe`) | Case-insensitive `true` → true; **anything else → false**, with a warning. Never "ignored / fall through" | Spec boolean parsing; Python's "ignore" made `http://` + `INSECURE=yes` dial TLS (observability H3) |
| `OTEL_PROPAGATORS` casing / empty tokens (`TraceContext`, `tracecontext,,baggage`, trailing comma, `""`) | Tokens are trimmed and lowercased; empty tokens dropped; Python hides the raw value from the API whenever it differs from the canonical form (not only when something was skipped) | Spec enum values are case-insensitive; Python crashed at import (observability H1, code-review H2) |
| gRPC + `http://` + `OTEL_EXPORTER_OTLP[_<SIGNAL>]_CERTIFICATE`/`CLIENT_*` | Plaintext (scheme wins). Go passes `WithTLSCredentials(insecure.NewCredentials())` for that signal; warn | Go SDK prioritizes env credentials over `Insecure` (observability H2, Go code-review H1) |
| Env compression | Helper resolves it in both languages: case-insensitive `gzip` / `none`; any other value warns and the default (`gzip`) is used. `deflate` is not supported | Spec defines `gzip`/`none`; Go deferred to the SDK (case-sensitive), Python accepted `deflate` (observability M1) |
| `OTEL_SDK_DISABLED=true` | Short-circuit setup in both: no-op providers, no exporters, no Prometheus listener, no log handlers; propagators still installed | Python kept side effects (observability M2) *Amended 2026-10-29 (A19 fix round): case `propagation.sdk_disabled_propagators_kept` pins the propagators (baggage injected, no `traceparent` from the no-op span); Node passes since B5 (2026-10-30). The INFO line: row "`OTEL_SDK_DISABLED` INFO"* |
| Invalid per-signal env value (endpoint, timeout) with a valid generic one | Warn and fall back to the **generic** value, then the default | "Warn and fall back" means the next level, as the SDK does for timeouts (observability L4, Go code-review M3) |
| Env endpoint with an unsupported scheme (`unix://`, `ftp://`) | Warn; the signal is **not configured** (no exporter) — also when it is a per-signal var and a valid generic endpoint exists (an explicit per-signal choice is not overridden; unparseable per-signal URLs, by contrast, fall back) | Python behavior; consistent with code values being rejected (Go code-review M2) |
| URL userinfo or query in any endpoint (env or code, both protocols) | Not supported: the helper strips them before the SDK sees the URL and warns (redacted). Auth belongs in `OTEL_EXPORTER_OTLP_HEADERS` | Go SDK drops them anyway; same input must not behave differently depending on whether a shim fires (Python code-review M2, observability L1) |
| Code `insecure` contradicting a code URL's scheme | Fail fast in both languages, error names the option | Parsing rule (code-invalid fails fast); Go already did (Python code-review M1) |
| Code values out of range (`sample_ratio` ∉ [0,1] or NaN, metrics port ∉ [0,65535], unknown disabled-signal names, wrong types) | Fail fast with an error naming the option | Parsing rule (both code-reviews M3/M4) |
| Code timeout + garbage per-signal env timeout (Python) | Mask the garbage per-signal var during exporter construction regardless of where the timeout came from | Python SDK `float()`s it unconditionally (Python code-review H1) |
| Env timeout garbage / `0` / negative (generic or per-signal) | Helper parses it in both languages (milliseconds): warn and fall back (per-signal → generic → 10 000 ms) | Go passed it to the SDK: garbage → only an SDK error; `0`/negative → ~30 s BatchSpanProcessor deadline, no warning (dev M4) |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_HEADERS` with a malformed item (`a=1,broken`, empty item) | Helper parses headers in both languages (W3C-baggage-style, percent-decoded): malformed items are skipped with a warning naming the **key position only, never values**; valid pairs are passed explicitly to every signal | Go log SDK drops *all* headers on one bad item (auth header lost for logs only) while traces/metrics keep them (dev L7) |
| Header parsing details (round 2, amended after dev round 2) | Keys must match `^[A-Za-z0-9._-]+$` — the intersection of HTTP tokens and gRPC metadata keys (others: warn by position, skip); keys compared case-insensitively, **last one wins** (one value per key on both protocols); keys are NOT percent-decoded, values are; an invalid `%` escape anywhere in a value — or a decode that isn't valid UTF-8 — keeps the **whole value literal** (no partial decoding) **and warns** (position only); a decoded value containing a control character (byte < 0x20 or 0x7F, e.g. `%0D%0A`) is **skipped** with a warning (it would fail every export); trim after decoding; when no valid item remains, Python still masks the env var during exporter construction so the SDK never re-parses and logs it | Go/Python diverged on all five points; Go dropped an auth value containing `%` (A3 round-2 observability M2) |
| Fallback order for every per-signal value (endpoint, timeout, compression, headers) | Invalid per-signal → warn → **generic** → default; when a per-signal env endpoint is skipped, the helper passes the generic URL explicitly (the SDK would otherwise still read the bad per-signal var) | Go returned the default on the first invalid compression and let the SDK read a rejected `http://:4317` (round-2 H2, M1) |
| Opaque-scheme values without `//` (`unix:/tmp/x`, `ftp:/x`, `collector:/v1/traces`) | A raw value with no `://` matching `^[A-Za-z][A-Za-z0-9+.-]*:/` is an **unsupported scheme** (warn, signal not configured) in both languages — schemeless endpoints must be `host[:port]` with a numeric port, no path | Python parsed `unix:/tmp/x` as host `unix` and dialed `https://unix:4317`; Go rejected it (A3 final code-review P2-a) |
| Trimmed character set | Exactly ` \t\n\r\v\f` in both languages (not Unicode whitespace / `\x1c`–`\x1f`) | Python `str.strip()` and Go `TrimSpace` differ (P3-a) |
| Effective export deadline | The resolved timeout must actually bound the export: Go also passes it to the batch span processor / log batch processor / periodic metric reader (their own export timeouts otherwise cap it at 30 s); Python honours it already (A3 round-3 dev D4) *Superseded 2026-10-29 (A18) by the row "Export deadline": the timeout is always passed, also by Python, and the processor/reader timeout variables are not honored* | — |
| IPv6 zone IDs over `http/protobuf` in Python | Documented limitation: urllib3 cannot resolve `::1%25lo`; the helper warns when an http/protobuf endpoint carries a zone id (A3 round-3 dev D3) | — |
| Timeout range / syntax | Plain decimal milliseconds only, matching `^[0-9]+(\.[0-9]+)?$` after trimming (no sign, exponent, hex, underscores or bare dot); anything else warns and falls back; valid values clamp to [1 ms, 24 h] with a warning. Fixture cases assert the **resolved value**, not only the warning | `1e30` overflowed Go's Duration (negative on amd64); `0x1p10` accepted by Go only (round-2 L1/L2) |
| Unparseable endpoint in diagnostics | Print a constant (`<unparseable URL>`), never the raw value or the parser's exception text | Python printed the password when it contained `/`, `?` or `#` (round-2 H1) |
| Endpoint env value with surrounding whitespace / control characters | Surrounding whitespace is trimmed and the trimmed URL is passed explicitly (never left for the SDK to re-read raw). A control character **inside** the value (byte < 0x20 or 0x7F after trimming) makes it unparseable: warn `<unparseable URL>`, fall back per the order rule (Python's `urlsplit` silently strips `\t\r\n` — the helper must check first; A3 round-3 dev D2) | Go lost all logs on a trailing `\n` (dev round-2 H) |
| Go endpoint ownership (round 2) | For every configured signal the Go helper passes the fully resolved URL explicitly (`WithEndpointURL`) — never leaves an env endpoint for the SDK to re-read | Every round-2 Go HIGH (rejected per-signal fallback, per-signal schemeless regression, trailing newline) had the same root cause: the SDK re-reads raw env and disagrees with the helper (ADR-001 second correction) |
| SDK's own log output of env values (Go `global.Error` for headers/URLs) | Out of the helper's control in Go (G7 forbids masking env); documented limitation in HOW-TO and CHANGELOG. Python masks the affected vars during exporter construction | Go/Python code-review round 2 *Extended 2026-10-29 (A18): the Go SDK also reads the TLS file variables at exporter `New()` and prints the **file path** in its own errors (`otlp*/internal/envconfig/envconfig.go:140`, `read tls ca cert file … file=<path>`; the log exporter: `failed to load TLS: open <path>`), even though the helper then passes its own TLS configuration — a documented Go limitation. Python and Node mask the TLS variables while the exporters are built, so their SDKs never read or print them* |
| Whitespace-only `OTEL_SERVICE_NAME` / `SERVICE_NAME` | Trimmed; whitespace-only = unset | Python used `"  "` as the name (dev L8) |
| Pre-fork setup on Python 1.42–1.44 (`--preload`) | `register_at_fork` child hook only **sets a flag** (never logs inside the hook — the OTel log pipeline may hold the parent's locks); the warning is emitted on the child's next helper call | Shared helper UUID would go unnoticed (observability M3) |
| Code option equal to the helper default (A13 validation, 2026-10-28): `WithSampleRatio(1.0)` / `sample_ratio=1.0`, `WithPrometheusMetricsPort(9464)` / `prometheus_metrics_port=9464`, `WithDisabledMetrics([])` / `disabled_metrics=[]`, `disabled_signals=[]`, `debug_level=False`, `extra_instrumentation="SQL"`, `minimum_log_level=0` (Python) | **Set in code wins, whatever the value.** "Was it set" is tracked explicitly — Go: an option flag set by the `With*` option (`WithoutMetricsListener` counts as setting the port; a **nil** slice passed to `WithDisabledMetrics`/`WithDisabledSignals` means "not set", like Python's `None`); Python: the field defaults to `None` and **only ever holds the code value** — resolution stores the effective value privately (`TelemetryOptions.resolved`), so a value assigned after construction counts as code, `dataclasses.replace()` of a resolved object and a second `setup_telemetry()` with the same object re-read the environment for every field code left unset, except `service_name` and `environment`, which are still written back in place (pre-existing; moving them to `resolved` is a follow-up API change) (A13 review H1/M1) — never by comparing the value to the default. Python code types (A13 review M3): `disabled_signals`/`disabled_metrics` accept a list or tuple of strings (normalized to a list), `debug_level` a bool or int (truthiness, as in 0.2); any other type fails fast naming the option. A code sample ratio (any value, 1.0 included) selects `ParentBased(TraceIDRatioBased(ratio))` and beats `OTEL_TRACES_SAMPLER` and `OTEL_HELPER_SAMPLE_RATIO`. An explicit empty list (`disabled_metrics`, `disabled_signals`) means "none" and beats the env list. Empty strings stay "not set" for string options (endpoints, protocol, compression): an empty endpoint is not a usable value, as already documented on each option. Go has no code-side "debug off" (`WithDebug()` only enables), so the `debug_level=False` row is Python-only API, not a parity gap | D1 "explicit code > env"; a value-equals-default check silently handed the decision back to the env (`go/config.go`, `go/tracing.go` buildSampler `< 1.0`, `python/otel_helper/config.py` resolve_from_env) |
| Code identity option vs the same key in code `resource_attributes` (Node B3 review, 2026-10-29): `service_name='a'` + `resource_attributes={'service.name':'b'}`; same for `environment` / `deployment.environment.name` | **The dedicated option wins**, in the resolved value **and** in the emitted resource (`a`) | Go and Python reported `a` but emitted `b` (Go `otelhelper.go` appends the option before the attribute loop; Python `setup.py` `update()`s attributes over the override) — the resolved value and the wire disagreed. Fix in Go/Python: task A16 |
| Blank identity value inside `OTEL_RESOURCE_ATTRIBUTES` or code `resource_attributes` (`service.name=`, `deployment.environment.name=`, `service.instance.id=` — empty or contract-trim-set only) (Node B3 review, 2026-10-29) | **Counts as not provided**: the next precedence level applies (`service.name` → … → SDK default + warning; environment → absent + ADR-003 warning; instance id → generated) | Go emitted `service.name=""` and warned `using=""`; Go/Python emitted `deployment.environment.name=""` and kept a blank instance id. A16 |
| Code-only `resource_attributes['service.name']` (no option, no env) (Node B3 review, 2026-10-29) | Resolves to that value, **no** "no service name configured" warning | Go resolved `unknown_service`, warned, and emitted the code value. A16 |
| `OTEL_RESOURCE_ATTRIBUTES` parsing (Node B3 review, 2026-10-29) | **Helper-owned in every language** (not the SDK detector): split on `,`; blank items ignored; per item split at the first `=`; key and value trimmed with the contract trim set **after** percent-decoding; an item without `=`, with an empty key or with a key that is not valid UTF-8 is skipped with a warning naming the **item position only**; an invalid percent sequence or invalid UTF-8 keeps that value literal (still trimmed with the contract set) with a positional warning; a blank item is ignored **without** a warning; values are never echoed (R8) | The SDK parsers echo raw invalid items (Go `otel.Handle`, Python SDK warning — an R8 leak when values carry secrets), use Unicode trimming, and disagree on bad `%` and empty keys. The Node **helper** already implements this rule (the Node SDK's env detector instead discards the whole variable); Go/Python: A16 (parity cases cover each sub-rule). *Rationale, 2026-10-29 (A16):* the OTel SDK environment-variable spec says an SDK SHOULD discard the whole variable when it cannot be parsed; the helper deliberately keeps the valid items, because dropping them silently loses `service.name` and `deployment.environment.name` — wrong service and wrong log level in production — while one malformed item is already reported loudly. Raw invalid bytes are replaced with U+FFFD one per byte (Go and Python agree; Node sees an already-decoded environment, so a non-UTF-8 key cannot be detected there). *Reverse when* the spec makes the discard a MUST, or backends start relying on all-or-nothing resource parsing *Note 2026-11-10 (.NET task C6):* .NET reads the environment already decoded, as Node: a raw invalid UTF-8 byte arrives as U+FFFD, so a non-UTF-8 key cannot be detected; an unpaired surrogate (possible only in-process) makes a key malformed and a value literal with U+FFFD |
| `telemetry.sdk.*` and the resource schema URL (A16, 2026-10-29) | **`telemetry.sdk.name`/`.language`/`.version` always come from the SDK**: a value for them in `OTEL_RESOURCE_ATTRIBUTES` (silently) or code `resource_attributes` (one warning per key, once per process, naming the key only) is ignored; other `telemetry.*` keys, e.g. `telemetry.distro.*`, are kept. The resource **declares the schema URL of the semconv version the helper targets**, one literal in every language: `https://opentelemetry.io/schemas/1.43.0` (Go `semconv/v1.43.0`, a test asserts the package matches; Python asserts it against `Schemas.V1_43_0` when the installed semconv package has it — on SDK 1.42–1.44 the literal is newer than that package, by design); bumping it is a contract change. Layering, lowest to highest: env parse < code attributes < resolved identity < `telemetry.sdk.*`. Parity cases `resource_attributes.telemetry_sdk_{env,code}_ignored`; the schema URL is asserted by unit tests (the fixture's `resolve` snapshot carries attributes only) | Go: the SDK won (telemetry detector last) and Go declared 1.43.0; Python and Node let env/code override them and declared no schema. Chosen direction: the SDK identifies itself — an app overriding `telemetry.sdk.*` would make backend SDK-version views lie, and Go already behaved this way, so only two languages move. Node D-JS14 row removed |
| Go: SDK providers re-read `OTEL_RESOURCE_ATTRIBUTES` (A16, 2026-10-29) | `sdktrace`/`sdkmetric`/`sdklog.WithResource` do `resource.Merge(resource.Environment(), r)`: the SDK parses the variable again under the helper's resource. **Echo: fixed by the helper.** When its own parse found something the SDK parser reports (an item without `=`, a blank item included, or a bad escape), Setup installs a scoped `otel.ErrorHandler` filter while it builds the three providers: it drops only `errors.Is(err, resource.ErrPartialResource)` and a bare `url.EscapeError` (type assertion — an exporter's wrapping `*url.Error` passes) and forwards everything else to the handler installed before (or, when that is the API's default delegator or a filter, to `log.Print`, avoiding the delegator recursion); afterwards the previous handler is restored unless the application installed another meanwhile. Race window (microseconds): another goroutine's partial-resource error is dropped too. **Comeback: documented Go limitation.** A key the helper leaves absent comes back from the SDK parse (blank `deployment.environment.name=` → `""`), and a key with surrounding Unicode whitespace appears twice (helper: verbatim key; SDK: `strings.TrimSpace`). Only masking the env (G7 forbids it) or an exporter wrapper (rejected: rewrites every signal's resource) would fix it. Go `skip:no-upstream-go-resource-env-merge` on `identity.blank_env_environment_absent` and `resource_attributes.unicode_space_key_verbatim`; `resource_attributes.values_never_echoed` passes | `sdk/trace/provider.go:390`, `sdk/metric/config.go:115`, `sdk/log/provider.go:301` (v1.47.0). *Upstream issue draft:* "`WithResource` merges `resource.Environment()` under a caller-supplied resource, so a caller that builds its resource from `OTEL_RESOURCE_ATTRIBUTES` itself cannot drop or normalize keys, and malformed items are reported through `otel.Handle` with their raw text. Proposal: an option (e.g. `WithResource(r, resource.WithoutEnvironment())`) or not merging the env when the caller passes a resource." |
| Python: SDK parse echo, resource detectors, after-fork refresh (A16, 2026-10-29) | The helper builds the resource itself (`Resource(attrs, schema_url)`, never `Resource.create()`). **SDK echo:** `opentelemetry.sdk._logs` calls `Resource.create({})` at import (a log-record class default), which runs the SDK env detector; a process-local `logging.Filter` on the `opentelemetry.sdk.resources` logger drops only its "Invalid key value resource attribute pair" record while the helper imports that module and while it sets up — the environment is never mutated. **Detectors:** see the detector-selection row. **Default service name:** helper-computed `unknown_service:<basename(sys.executable)>` (the ≥ 1.45 spelling) on every SDK version. **After fork (sdk ≥ 1.45):** the SDK's fork hook merges its process-dependent detectors on top of the resource, which replaced an explicit `service.instance.id` (pre-A16) and could re-add detector attributes; the helper registers its own `after_in_child` hook after the providers' (hooks run in registration order) that puts the helper's resource back, with the SDK's fresh per-process id unless code or env set one (private `_resource` / `_sdk_config.resource` + `_update_resource`, guarded by `hasattr`; the hook never logs or raises) | `opentelemetry/sdk/_logs/_internal/__init__.py:262` (1.42) / `:281` (1.45); `sdk/trace/__init__.py` `_handle_fork` (1.45). An app that imports the SDK log module before the helper still gets the SDK warning (out of the helper's control) |
| Detector-selection variables (A16, 2026-10-29) | **Not honored in any language**: the helper builds the resource itself (principle 4: host/process/cloud attributes come from the Collector). A warning, once per process and naming only the variable, when it lists anything beyond the env and service-instance equivalents — Python `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` beyond `otel`/`service_instance`; Node `OTEL_NODE_RESOURCE_DETECTORS` beyond `env`/`serviceinstance`/`none`. Go: no warning (`OTEL_GO_X_RESOURCE` only gates the SDK's instance-id detector, and the helper generates the id itself). Parity case `resource.detector_var_ignored_warned` (Go `skip:no-detector-variable`) | Python honored the variable through `Resource.create()` before A16 (breaking, migration item 19); Node never ran detectors (D-JS4) |
| Identity and resource-attribute warning cadence (A16, 2026-10-29) | **Once per process in every language** (.NET: once per diagnostics sink, see the 2026-11-12 note): "no service name configured", the ADR-003 environment warning, the two `OTEL_RESOURCE_ATTRIBUTES` parse warnings and the code `telemetry.sdk.*` warning — like the deprecations (D8). A later setup with the same problem stays silent | Node and Go wrote them on every setup, Python once per options object (Node D-JS14 row, removed) *Added 2026-11-12 (.NET C16):* .NET warns once per diagnostics sink (container); two hosts in one process each warn (.NET design D-NET5, C6 note (n)) |
| Invalid code `resource_attributes` (A16, 2026-10-29) | An empty or contract-trim-set-only key fails setup in every language (Go: `Setup` error naming `WithResourceAttributes`; Python `ValueError`; Node `TypeError`). Python only: a non-string value for `service.name`, `deployment.environment.name` or `service.instance.id` fails with `ValueError` naming the key (Go's map is typed; Node already rejects non-strings). Other non-string Python values (int, float, bool, sequences) are passed to the SDK as before — a deliberate Python-only API extension: Go's option is `map[string]string` and Node's `resourceAttributes` accepts strings only (A16 review, 2026-10-29; typed attribute values in Go/Node would be a separate, additive API change). Parity case `resource_attributes.code_empty_key_fails` | R8 fail fast on code values *Note 2026-11-10 (.NET task C6):* .NET enforces string-only values for the three identity keys too (`TelemetryOptions.ResourceAttributes[<key>] must be a string`), and fails on a `null` value or one the SDK `Resource` cannot hold; "Python only" now reads "Python and .NET" |
| Blank code identity option (C6 fix round 1, 2026-11-10; coordinator decision on the owner's parity mandate) | A code service name or environment that is empty or contract-trim-set-only **fails setup naming the option**, in every language: Go `WithServiceName`/`WithEnvironment` (`go/config.go:742-747`), Python `service_name`/`environment` (`config.py:853-857`), Node `serviceName`/`environment` (`checkNonBlankString`), .NET `TelemetryOptions.ServiceName`/`.Environment` (`TelemetryOptionsValidator`). "Not set" is the absent option (`null`/`None`/`undefined`). Parity cases `config.code_blank_service_name_fails`, `config.code_blank_environment_fails` | .NET C5 treated a blank code value as not set, unlike Go, Python and Node; R8 fail fast on code values. Migration (.NET): an `appsettings.json` placeholder `"ServiceName": ""` bound into `TelemetryOptions` now fails at start |
| Unparseable `OTEL_EXPORTER_OTLP[_<SIGNAL>]_INSECURE` with no endpoint configured (Node B4a, 2026-10-29) | **Warn when the INSECURE variable that would be consulted for a signal is set and unparseable**, whether or not an endpoint is configured (env parse errors are loud, principle 8). "Would be consulted" = per-signal, else generic; none when code `insecure` is set (a shadowed variable stays silent — Go and Node agree). *Clarified 2026-10-29 (B4a code-review L5)* | Go warned (it resolves every signal); Python read INSECURE only for a chosen endpoint and stayed silent. A17 |
| Control character inside an opaque-scheme endpoint (`unix:/x\x7f`) (Node B4a, 2026-10-29) | The control-character ruling applies first: the value is **invalid** (warn `<unparseable URL>`) and resolution falls back to the next level — not "unsupported scheme" | Go checked control characters first; Python classified the opaque scheme first and left the signal unconfigured. A17 |
| Empty code `otlp_protocol` / `compression` (`""`) (Node B4a, 2026-10-29) | **Not set** (the A13 "empty strings stay not set" ruling) — env, then default apply; no error | Go and Node follow the ruling; Python raised `ValueError`. A17 |
| Endpoint port outside 1–65535 (`http://h:70000`) (Node B4a, 2026-10-29) | **Invalid**: warn `<unparseable URL>`, fall back to the next level (env) or fail fast (code) | WHATWG URL (Node) and Python reject it; Go's `url.Parse` accepted it. A17 *Corrected 2026-10-29 (A17 refutation):* the port is compared after stripping leading zeros; nothing left or more than five digits remaining is invalid, so a port of any length is parsed without converting it whole (Python `int()` refuses more than 4300 digits and raised `ValueError` out of the resolver). Parity case `endpoint.port_long_digits` |
| Text used for an endpoint that can't be parsed (`http://:4317`, control characters, bad port) (Node B4a, 2026-10-29) | Always the constant `<unparseable URL>` in every language (never a partial or host-less rendering) | Go printed the host-less URL. A17 |
| Endpoint parsing follows RFC 3986, not WHATWG (Node B4a refutation, 2026-10-29) | The authority ends only at `/`, `?` or `#`; a **backslash** anywhere in the endpoint makes it **invalid** (`<unparseable URL>`, fall back / fail fast); a URL scheme must be followed by `//` and a **non-empty host**; a schemeless value starting with `/` or `\` is invalid; userinfo is cut at the **last** `@` of the RFC authority | Node's WHATWG parser treated `\` as an authority end: `http://user:12\pw@collector` leaked the password to diagnostics and onto the wire as a path (BLOCKING); `http:///x` and `//h:4317` resolved silently. Go already invalid; Python accepted some forms. A17 (Python), Node B4a |
| Leading-zero ports (`http://h:04318`) (Node B4a refutation, 2026-10-29) | Compared **numerically** (`04318` = 4318): port-4318 inference applies; the rendered URL uses the numeric port | Go compared the string and dialed gRPC. A17 (Go) |
| Percent-encoding in the endpoint path (`/%2F`, `/%zz`) (Node B4a refutation, 2026-10-29) | The path is kept **verbatim** (escaped form), never decoded; *(withdrawn 2026-10-29)* ~~an invalid escape in the path is kept as written, not an error~~ | Go decoded `%2F` (losing the segment) and rejected `%zz`. A17 (Go) *Corrected 2026-10-29 (A17 refutation):* "an invalid escape in the path is kept as written" is **withdrawn**. An invalid `%` escape (a `%` not followed by two hex digits) in an **http/protobuf** path is **invalid in every language**: env → warn `<unparseable URL>`, fall back; code → fail fast (gRPC drops the path, so it stays irrelevant there). Evidence: the Go OTLP/HTTP exporters `url.Parse` the endpoint in `WithEndpointURL` and on error `global.Error` the full URL and keep their **default endpoint** (otlptracehttp v1.47.0 `internal/otlpconfig/options.go:296-305`); Python `requests.utils.requote_uri` falls back to `quote(uri, safe=…without %)` once one escape is invalid, double-encoding **every** escape of the URL. Parity cases `endpoint.http_path_invalid_escape`, `config.code_http_path_invalid_escape_fails`. Go: see the row "Go: path escapes decoded" *Amended 2026-10-29 (A17 final review):* diagnostics render such an http/protobuf value as `<unparseable URL>` too (`redactURL`/`redact_url` take the protocol; without one, no escape check). |
| Host characters (Node B4a refutation, 2026-10-29) | An unescaped IPv6 zone id, a space, or a percent-encoded byte in the **host** makes the endpoint **invalid** | Python accepted zone ids and spaces; Node decoded `%68` to `h`; Python passed `%68` raw. A17 (Python), Node B4a |
| Empty query or fragment (`http://h:4317/?`, `#`) (Node B4a refutation, 2026-10-29) | Treated like any query/fragment: removed, with the userinfo/query warning (once per variable) | Python left `?` to the SDK (`…/?/v1/traces`). A17 (Python) |
| `@` in the endpoint path or query (`http://user:4317/secret@collector`) (Node B4a refutation, 2026-10-29) | **Warn** ("endpoint path contains '@' — misplaced credentials?") naming the variable only, never the value; the endpoint is used as parsed | All three silently sent `…/secret@collector…` as the request path. A17 (Go, Python), Node B4a *Amended 2026-10-29 (A17 refutation):* a percent-encoded `%40` counts as `@`, for the warning and for diagnostics (the path is not rendered) |
| Userinfo/query warning dedupe (Node B4a refutation, 2026-10-29) | Once per **variable and value** per setup (not per signal) | Node warned once per signal for a generic http/protobuf endpoint |
| Internationalized (IDN) hosts (`http://bücher.de:4317`) (Node B4a re-refutation, 2026-10-29) | The host is converted to **punycode** (IDNA/UTS-46, `xn--bcher-kva.de`) before dialing and in every rendering; a host that fails IDNA conversion is **invalid** | Node (WHATWG) already punycodes; Go rendered `b%C3%BCcher.de`, Python passed raw unicode. A17 (Go, Python) *Corrected 2026-10-29 (A17 refutation):* "IDNA/UTS-46" means **UTS #46 non-transitional** in every language (Go: `x/net/idna` profile with WHATWG options; Node: `url.domainToASCII`; Python: the `idna` package, `idna.encode(host, uts46=True, transitional=False)`, a core dependency `idna>=3.7,<4` — 3.7 fixes CVE-2024-3651; the stdlib codec is IDNA 2003 and mapped `ß` to `ss`). Deviation characters are kept (`straße.de` → `xn--strae-oqa.de`); a ZWJ/ZWNJ outside its CONTEXTJ context is invalid. IDNA runs on non-ASCII hosts only. Parity cases `endpoint.idn_deviation_char`, `endpoint.idn_zwj_invalid` |
| IDN hosts: Python residual divergence (A17 refutation, 2026-10-29) | **Recorded, not fixed.** The `idna` package validates labels by IDNA 2008 after the UTS #46 mapping, so it rejects some hosts WHATWG (Node) and the Go profile accept: emoji and other non-PVALID code points, `_` in a label that also holds non-ASCII text, labels longer than 63 characters, hyphens in the third and fourth position of a non-`xn--` label. Python treats them as invalid (warn `<unparseable URL>`, fall back / fail fast). No parity case on these hosts (they would fix the divergence in the fixture) | `idna` has no WHATWG profile (no `CheckHyphens=false`, no IDNA 2008 relaxation). *Reverse when* `idna` gains a WHATWG mode, or Go/Node move to IDNA 2008 validation *Corrected 2026-10-29 (A17 final review):* an **empty label** in a non-ASCII host and a non-ASCII host **longer than 253 characters** after punycode (one trailing `.` ignored) are now invalid in Go and Node too, matching Python's `idna`. What remains Python-only: emoji and other non-PVALID code points, `_` in a label that also holds non-ASCII text, labels over 63 characters, hyphens in the third and fourth position (recorded in the README gap list). *.NET residual divergence, recorded 2026-11-10 (task C7a fix round 1, not fixed):* .NET converts IDN hosts with `System.Globalization.IdnMapping`. (1) In globalization-invariant mode (no ICU, `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1`) `IdnMapping` only punycode-encodes without UTS #46, so the helper treats a non-ASCII host as invalid: an environment value warns "needs ICU" and falls back to the next endpoint, a code value fails start. (2) With ICU, labels over 63 characters and labels that start or end with `-` are invalid, as in Python (emoji, `_` and `--` in the third and fourth position are accepted, as in Go and Node.js). (3) The outcome depends on the ICU version of the image (measured on Linux with ICU 72, .NET 8); Windows uses its own IDN API and was not measured. Also .NET only: hosts that `System.Uri` refuses (sub-delims other than `-` and `_`, empty labels such as `a..b`) are invalid. No parity case, for the same reason as Python's (it would fix the divergence in the fixture). |
| One host rule (A17 refutation, 2026-10-29) | After the host-characters and IDN rows, the (ASCII) host must be an **IPv6 literal** (`[…]`, `net.ParseIP` / `ipaddress` / `net.isIPv6`) or an **RFC 3986 reg-name** (unreserved / sub-delims bytes only, so `a{b`, `"h"`, `h{` are invalid). A host that **ends in a number** (WHATWG term: its last label, a trailing empty label ignored, is decimal digits or `0x` + hex) must be a **canonical dotted-quad IPv4 address**, each octet 0–255 without leading zeros; otherwise it is invalid: `127.1`, `0x7f.0.0.1`, `2130706433`, `1.2.3.256`, `1.2.3.4.5`, `01.2.3.4` (`1.2.3.4.` was listed here; accepted since the correction below). Hosts are lowercased (IPv6 too, kept as written otherwise). Node implements the same rule itself instead of comparing with WHATWG `URL` output | Node normalized `127.1` to `127.0.0.1` (an address) while Go/Python passed it to the resolver as a DNS name, and Node accepted `{` and `"`, which Go/Python rejected — the same endpoint dialed different targets. Parity cases `endpoint.ipv4_shorthand_invalid`, `endpoint.ipv4_octet_out_of_range_invalid`, `endpoint.host_non_regname_invalid` *Corrected 2026-10-29 (A17 final review):* **one** trailing `.` is dropped before the canonical-quad check, so `10.0.0.1.` (and `1.2.3.4.`) is accepted, rendered as written; `1.2.3.4..` does not end in a number (WHATWG: last label empty after dropping one) and is a reg-name. Node runs `domainToASCII` on the host plus a guard label (`.x`, stripped afterwards): WHATWG `domainToASCII` also runs IPv4 parsing on its result, which turned fullwidth `１２７.１`, `２１３０７０６４３３` and `０１.２.３.４` into valid addresses in Node only; with the guard the rule sees `127.1` as Go and Python do. Parity cases `endpoint.ipv4_fullwidth_shorthand_invalid` and the export twins `export.{ipv4_shorthand,ipv4_octet_out_of_range,host_non_regname,ipv4_fullwidth_shorthand}_falls_back` (assert the fallback traces endpoint; Node `skip:B4b-otlp-endpoint`). Kubernetes: an all-digit namespace makes `collector.2024` end in a number — write the FQDN or the `.svc` form. |
| Opaque-scheme rendering (A17 refutation, 2026-10-29) | An opaque value (`unix:/…`, `collector:/…`) renders as **`<scheme>:` only** (lowercased) in every diagnostic and error; the text after the scheme is never shown (it may hold credentials, and cutting at the last `@` still showed the rest). A schemeless value with a later `://` keeps its current handling | Parity case `redaction.opaque_scheme_renders_scheme_only` |
| Rendering when the path or query holds `@` (A17 final review, 2026-10-29) | **Every diagnostic and error renders only `<scheme>://`** — the userinfo/query warning (`value` and `using`), the portless-gRPC warning, an unsupported-scheme value; a schemeless value renders as the constant **`<schemeless endpoint>`** (also the schemeless deprecation `value`), in every language. `%40` counts as `@` | `http://admin:1234/rest@collector?x` rendered `http://admin:1234` — the user name and the start of the password (R8). Parity case `redaction.at_in_path_numeric_password_prefix` |
| Go: path escapes decoded (A17 refutation, 2026-10-29) | **Documented Go limitation.** The helper keeps the path verbatim in the resolved URL, but the Go OTLP/HTTP exporters send `url.URL.Path`, the decoded path: `/a%2Fb` reaches the Collector as `/a/b` (an escape of a character a path needs escaped, e.g. `%20`, survives the re-encoding). The helper warns, once per variable and naming only the variable, when the http/protobuf path has an escape the exporter will change ("endpoint path has percent-escapes the Go OTLP/HTTP exporter sends decoded"). `export.http_path_escape_verbatim` is Go `skip:no-upstream-go-http-raw-path` | otlptracehttp v1.47.0 `internal/otlpconfig/options.go:296-305` (`WithEndpointURL`: `cfg.Traces.URLPath = u.Path`) and `client.go:292` (`url.URL{Scheme, Host, Path: c.cfg.URLPath}`); otlpmetrichttp v1.47.0 `internal/oconf/options.go:310-313` and `client.go:88-92`; otlploghttp v0.23.0 `config.go:195-198` and `client.go:83-86`. `WithURLPath` does not help (the `%` is re-escaped to `%25`). `WithHTTPClient` is **rejected**: it replaces the exporter's TLS (`OTEL_EXPORTER_OTLP_*CERTIFICATE`/`CLIENT_KEY`), proxy and timeout handling, which the helper would have to re-implement (ADR-001). *Upstream issue text (not filed):* "**`WithEndpointURL` drops `url.URL.RawPath`.** `otlptracehttp`/`otlpmetrichttp`/`otlploghttp` `WithEndpointURL(u)` stores `u.Path` and the client rebuilds the request URL from it, so an endpoint whose path contains percent-escapes of characters that do not need escaping (e.g. `https://h/tenant%2Fa/v1/traces`) is sent decoded (`/tenant/a/v1/traces`). Expected: the escaped path is sent as configured. Proposal: keep `u.EscapedPath()` (or `RawPath`) in the config and build the request URL with `RawPath` set." *Reverse when* upstream keeps the raw path |
| TLS files (Node B4b review, 2026-10-29; task A18) | Applies to gRPC and http/protobuf with a TLS endpoint. `OTEL_EXPORTER_OTLP[_<SIGNAL>]_CERTIFICATE`, `_CLIENT_KEY` and `_CLIENT_CERTIFICATE` each resolve **per-signal, then generic**; a per-signal file that cannot be read (or, for the CA, holds no PEM certificate) warns and falls back to the generic file, then to the default (system roots / no client certificate). The client key and certificate are **one pair**: when only one resolves, either cannot be read, or the TLS layer rejects them (bad PEM, mismatch, encrypted key), the helper never fails setup and never aborts the process — it warns naming **the variables only** (never the path, the file content or key material) and that signal uses **server authentication with the resolved CA**. A CA that cannot be read or has no PEM certificate warns and the system roots are used. The helper resolves the files itself and passes the result explicitly: Go a `tls.Config` (`WithTLSCredentials` / `WithTLSClientConfig`), Python gRPC channel credentials or the HTTP file paths (the TLS variables masked while the exporters are built), Node gRPC channel credentials or HTTPS agent options (`httpAgentOptions`; variables masked) | Python aborted the process on an incomplete pair (grpc C core CHECK, `grpc_tls_certificate_distributor.cc:344/345`); Go ignored it silently; the Go log exporter dropped the whole TLS config (CA included) on one bad file; Python ignored the generic CA when a per-signal one was set. Cases `export.grpc_certificate_unreadable_falls_back`, `export.grpc_certificate_not_pem_falls_back` (helper warning added), `export.grpc_client_key_without_certificate_server_auth`, `export.grpc_client_pair_mismatch_server_auth`, `export.grpc_certificate_per_signal_bad_generic_good`. Go limitation: SDK path printing (row "SDK's own log output"). *Python limitation (A18 final round, 2026-10-29): the pair is validated with CPython `ssl` (OpenSSL) while grpc uses BoringSSL; a pair one accepts and the other rejects fails every handshake (no abort, no export) instead of falling back to server authentication* |
| Export deadline (Node B4b review, 2026-10-29; task A18) | The resolved OTLP timeout of a signal (code > `_<SIGNAL>_TIMEOUT` > `OTEL_EXPORTER_OTLP_TIMEOUT` > 10 000 ms) is its **single export deadline**: the helper always passes it to the exporter, the batch span processor, the batch log record processor and the periodic metric reader (the default 10 000 ms included). `OTEL_BSP_EXPORT_TIMEOUT`, `OTEL_BLRP_EXPORT_TIMEOUT` and `OTEL_METRIC_EXPORT_TIMEOUT` are **not honored**; when one is set the helper warns once pointing to `OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT`. Node caps the reader timeout at the export interval with a warning naming the timeout's source (the SDK requires timeout ≤ interval; Node design D-JS14) | Supersedes the 2026-10-29 contract follow-up (tasks.md). Its premise "Python lets the SDK read those variables" was wrong: the Python SDK 1.4x batch processors accept `export_timeout_millis` but do not use it (`_shared_internal/__init__.py`: "Not used. No way currently to pass timeout to export"), and only the periodic reader honored `OTEL_METRIC_EXPORT_TIMEOUT`; Go passed the timeout only when one was set, so the SDKs' own env reading (30 s) applied otherwise. Cases `export.batch_export_timeout_env_ignored_grpc`, `export.code_export_timeout_wins_grpc` |
| Code export timeout bound (Node B4b review, 2026-10-29; task A18) | A code export timeout outside **[1, 86 400 000] ms** (the env clamp range) fails fast in every language. Go `WithExportTimeout` and Python `export_timeout_ms` take integers; Node `exportTimeoutMs` accepts any finite number in the range (decimals, as the env grammar) | Go and Python accepted any positive value; Node timers overflow above 2^31-1 ms. Case `config.code_export_timeout_above_24h_fails` |
| Header bytes (Node B4b review, 2026-10-29; task A18) | A decoded header value must be **printable ASCII (0x20–0x7E)**; any other value (a control character, a decoded `%C3%A9`, a raw non-ASCII character) warns naming the variable and the item position in the env value, and the item is skipped — both protocols, every language. A `-bin` gRPC metadata key gets no special handling beyond that: the ASCII value is sent as its bytes (gRPC base64-encodes binary metadata on the wire). Go already did; Python now passes `bytes` for `-bin` keys (grpc requires them); Node passes a `Buffer` | grpc-go and Python grpc failed the **whole export** on a non-ASCII metadata value; Python failed it on a `str` value for a `-bin` key. Cases `export.headers_value_non_ascii_skipped`, `export.headers_bin_key_sent_as_bytes`; `export.per_signal_headers_replace_generic` pins the existing per-signal-replaces-generic rule |
| Value-length limits (Node B4b review, 2026-10-29; task A18) | A value-length limit of **0 is invalid** (`OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT`, `OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT`, `OTEL_LOGRECORD_ATTRIBUTE_VALUE_LENGTH_LIMIT`): it warns once and the next level applies (per-signal → generic → no limit). The helper passes the limit explicitly only when a 0 is set (Go `WithRawSpanLimits` / log `WithAttributeValueLengthLimit`, Python `SpanLimits` / `LogRecordLimits`, Node the provider limits). *Batch size above queue size: ruled 2026-10-29, see the next row* | Before: Go and Python truncated every value to `""`; the JS SDK ignored 0 with a `diag.warn` per attribute. Go limitation: the Go log SDK reads only `OTEL_LOGRECORD_ATTRIBUTE_VALUE_LENGTH_LIMIT` (no generic fallback), so the generic variable affects Go logs only through the 0 rule. Python limitation: the SDK 1.42 `LoggerProvider` takes no limits (1.45 does: `log_record_limits`), so a 0 still empties log attribute values there. *Corrected 2026-10-29 (A18 final round): a non-zero per-signal value is kept when only the generic variable is 0 (Python passed the generic fallback over it).* Cases `config.attribute_value_length_limit_zero_warns`, `config.attribute_value_length_limit_zero_signal_wins` |
| Batch size above queue size (A18 final round, 2026-10-29) | When `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` is larger than `OTEL_BSP_MAX_QUEUE_SIZE` (likewise `OTEL_BLRP_*`; defaults 512 / 2048), the helper warns **once naming both variables** and uses the **queue size** as the batch size, passing it explicitly (Go `WithMaxExportBatchSize` / `WithExportMaxBatchSize`, Python `max_export_batch_size`, Node the processor options). Setup never fails. Unparseable values are left to the SDKs | Python's SDK raised `ValueError` at processor construction and failed setup (`sdk/trace/export/__init__.py:288`); the Go span processor clamped silently to min(512, queue), the Go log processor to the queue; the JS SDK clamped with a `diag.warn`. Cases `config.bsp_batch_size_above_queue_clamped`, `config.blrp_batch_size_above_queue_clamped` |
| Deprecated `OTEL_HELPER_DISABLED_SIGNALS` (Node B4c, 2026-10-29; task A19) | Each listed signal is disabled **unless that signal's `OTEL_<SIGNAL>_EXPORTER` is set** (non-blank): the standard variable wins for that signal (row "Signal on/off"). A code `disabledSignals` / `WithDisabledSignals` / `disabled_signals` still wins over the variable (`[]` included). An unknown entry **warns once** per setup in every language, echoing the entry (never a secret); the deprecation itself is warned once per process. *Amended 2026-10-29 (A19 fix round): (a) the standard variable counts as **set** only when it parses to at least one valid entry, `none` included — a blank value, only separators or only unknown entries count as unset (the unknown entries still warn), as the env spec ignores unrecognized values; (b) for metrics the **code** metric-exporter option wins over the deprecated variable too (principle 6); (c) code disabled signals are **trimmed, lowercased and de-duplicated** in every language (Go validated `" Traces "` and then disabled nothing); (d) a repeated unknown entry (`profiles,PROFILES`) still warns once. Cases `config.disabled_signals_unknown_only_standard_var_unset`, `config.disabled_signals_code_metric_exporters`, `config.code_disabled_signals_trimmed`* | Go applied the deprecated variable even when the standard one was set; Python dropped unknown entries silently. Cases `config.disabled_signals_standard_var_wins`, `config.disabled_signals_unknown_warns` |
| Propagation with traces off (.NET C10 fix round 1, 2026-11-10) | Traces **disabled** (`OTEL_HELPER_DISABLED_SIGNALS`, the code disabled-signals option) or `OTEL_SDK_DISABLED=true` behave as a **no-op tracer**: a root carries no trace context (nothing is injected), an inbound trace context is passed on unchanged (same `traceparent` and `tracestate`), and baggage keeps propagating. `OTEL_TRACES_EXPORTER=none` is not "disabled": an SDK tracer provider without an exporter stays, roots are sampled by the resolved sampler and their context is injected. Extraction and injection follow `OTEL_PROPAGATORS` on every path the helper configures, the runtime's own included (.NET: `HttpClient` and ASP.NET Core). *Amended 2026-11-18 (A35): Node.js follows — while traces are disabled the helper's global forwarding TracerProvider keeps no SDK delegate (its no-op tracer); a foreign TracerProvider is kept as for enabled traces unless `replaceGlobals`. Case `propagation.traces_disabled_root_no_traceparent` passes in every language* *Amended 2026-11-19 (A49): a root started by the helper's root-span function with traces disabled carries no context even when `ctx` holds an inbound one (Go `StartRootSpan` now clears the span context before `Start`: the Go no-op tracer ignores `WithNewRoot` and returned the parent). The pass-through half has a parity input: `propagation` takes `input.traceparent` / `input.tracestate`, extracted with the configured propagator before `parity-span` is started (Go, Python and Node.js drivers); the case `propagation.traces_disabled_inbound_passed_unchanged` (unsampled `-00`, two-member `tracestate`, both headers injected unchanged) is held out of the fixture until the .NET driver reads the input (.NET task C22), measured passing in Go, Python and Node.js* | .NET sent `traceparent …-01` of a new trace for a root with traces disabled, and continued inbound traces under `none`/`baggage`; Go and Python install a no-op tracer for disabled traces and keep an SDK provider for `none` (`go/otelhelper.go` Setup, `python/staffops_otel_helper/setup.py` `want_traces`). Cases `propagation.traces_disabled_root_no_traceparent`, `propagation.none_server_ignores_inbound_traceparent`, `propagation.baggage_only_server_ignores_inbound_traceparent`, `propagation.tracecontext_only_drops_baggage`, `propagation.default_server_continues_inbound_traceparent` |
| Exporter alias `logging` (Node B4c, 2026-10-29; task A19) | In `OTEL_{TRACES,METRICS,LOGS}_EXPORTER`, `logging` is a **deprecated alias of `console`** and warns. In code (the metric-exporter option, the only exporter list settable in code) `logging` is an **unknown exporter and fails fast**. *Amended 2026-10-29 (A19 fix round): code entries are de-duplicated after normalization in every language, so `["none", "none"]` disables metrics (Python raised "cannot be combined"). Case `config.code_metric_exporters_none_duplicated`* | Go mapped a code `logging` to `console` with a warning; Python and Node rejected it. Case `config.code_exporter_logging_fails` |
| Metric export interval (Node B4c, 2026-10-29; task A19) | `OTEL_METRIC_EXPORT_INTERVAL` is trimmed with the contract set, then must match **`^\+?[0-9]+$`** (ASCII digits only: no `_`, no `-`, no other sign, no non-ASCII digits) and be **> 0**; anything else warns and uses **30 000**. A value above **2 147 483 647 ms** (2^31-1, the Node.js timer limit) is **clamped** to it with a warning. A code interval (`WithExportInterval`, `export_interval_ms`, `exportIntervalMs`) outside **[1, 2 147 483 647] ms** fails fast. Formerly a Node-only bound (Node design D-JS14). *Amended 2026-10-29 (A19 fix round): any number of digits is accepted — the optional `+` and the leading zeros are dropped, more than 10 significant digits clamp, the rest is converted (the unreleased A19 draft of the Python helper raised in `int()` above 4300 digits; released Python fell back to 30 000). Case `metrics.interval_env_long_digits_clamped`* | Python `int()` accepted `5_000` and non-ASCII digits; Go `strconv.Atoi` rejected values beyond int64 and had no upper bound; neither bounded the code value. Cases `metrics.interval_env_underscore_invalid`, `metrics.interval_env_above_max_clamped`, `config.code_interval_above_max_fails` |
| `OTEL_CONFIG_FILE` (Node B4c, 2026-10-29; task A19) | Declarative configuration is **not supported**. When the variable is set (non-blank) every helper warns **once per process**, naming only the variable, never the path, and ignores it. *Amended 2026-10-29 (A19 fix round): `OTEL_EXPERIMENTAL_CONFIG_FILE`, the deprecated name, is warned the same way. Case `config.experimental_config_file_warns`* | Only the Node spec (JS2) had the rule; Go and Python ignored the variable silently. Case `config.config_file_warns` |
| Echoed values are truncated (A19 fix round, 2026-10-29) | A warning that echoes an environment value cuts it to **64 code points plus `…`** in every language (Go `truncateValue` in `warnEnv`, Python `_warn_once`, Node `truncateValue`). Secrets are never echoed at all | Go and Python echoed values of any length (a 5000-digit interval filled the log line) |
| `OTEL_SDK_DISABLED` INFO (A19 fix round, 2026-10-29) | With `OTEL_SDK_DISABLED=true` every helper logs one INFO line `OTEL_SDK_DISABLED=true: telemetry disabled, only propagators installed` on its own channel (Go the stderr slog logger, Python `staffops_otel_helper.setup`, Node the diagnostics sink; Node also keeps its context manager — *amended 2026-10-30: the "until task B5" note is gone since Node B5 installs the propagators; A20: when Node installed no propagator (one was registered first, D-JS14) it logs `OTEL_SDK_DISABLED=true: telemetry disabled; the helper installed no propagator` instead*) | Only Python logged it |
| Propagator diagnostics (Node B5 review, 2026-10-30; task A20) | Every `OTEL_PROPAGATORS` token is scanned (no early return at `none`). Each skipped token gets **one warning** with `variable`, `value` and `using`: `propagator not supported by the <language> helper, ignored` for spec values the helper does not link (`b3`, `b3multi`, `jaeger`, `xray`, `ottrace`), else `unknown propagator, ignored`. `none` with any other token (supported, unsupported or unknown) warns `"none" combined with other propagators; propagation disabled` (`using=none`) and wins. `using` names the **effective list, computed after parsing** (`foo,baggage` → `using=baggage`; nothing supported left → `tracecontext, baggage`; `none` → `none`). Cases `propagation.a20_none_combined_warns_each_token`, `propagation.a20_per_token_warnings`, `propagation.a20_warning_names_effective_list` | Python returned at the first `none` without warning and logged one combined line; Go and Node named the default as `using` |
| Deprecated sample ratio (Node B5 review, 2026-10-30; task A20) | `OTEL_HELPER_SAMPLE_RATIO` that is not a plain decimal in [0, 1] (garbage, NaN spelling, above 1) **warns and is ignored** in every language: message `sample ratio is not a number in [0, 1]`, `using=parentbased_always_on`; the default sampler applies. No clamping. Case `sampler.a20_sample_ratio_alias_out_of_range_ignored` | Python clamped values above 1 to 1.0 (same sampler, different message); Go named `1.0` as `using` |
| ASCII case folding (Node B5 review, 2026-10-30; task A20) | Environment enum values — sampler, exporter and propagator names, OTLP protocol, compression, booleans, the known environments — and **health paths** (request-path normalization of the health sampler and client exclusion) are **ASCII case-insensitive**: only A–Z/a–z fold. A non-ASCII letter never folds into a name (`PARENTBASED_TRACEİDRATIO`, U+0130, is unknown: warned, default). Go `asciiLower`/`asciiUpper` (`strings.ToLower` maps U+0130 to `i`, `strings.EqualFold` folds U+017F to `s`), Python `ascii_lower`/`ascii_upper` (`str.lower()` maps U+212A to `k`), Node `asciiLower`/`asciiUpper` (same). Python's `OTEL_SEMCONV_STABILITY_OPT_IN` token check also folds ASCII only. Hosts, schemes and header names keep their own rules. *Extended 2026-11-02 (B5 final review): health paths and the semconv opt-in tokens*. Case `sampler.a20_non_ascii_name_falls_back` | Go accepted `PARENTBASED_TRACEİDRATIO` silently |
| Bare `traceidratio` across languages (2026-10-30, A20) | Documented, not pinned: the SDKs do not derive the ratio decision from the trace id the same way (Go and Python compare the low 64 bits against the bound, the JS SDK an XOR of the four 32-bit words; .NET differs again), so a bare `traceidratio` keeps different traces in different services. Mixed-language deployments use `parentbased_traceidratio`, where the root decides for the whole trace. No parity case pins a ratio decision | Node B5 review |
| Disabled-metric patterns (Node B7, 2026-11-02; task A21) | `OTEL_HELPER_DISABLED_METRICS` is a comma-separated list; each item is trimmed with the contract set and blank items are ignored; the code option (`WithDisabledMetrics` / `disabled_metrics` / `disabledMetrics`) follows the same item rules, and a set one (`[]` included) wins over the variable. Each item is a **case-sensitive glob on the instrument name**: `*` matches any run of characters (`.` and `/` included), `?` exactly one character, **every other character is literal** (no `[...]` classes, no escapes). A matching instrument is dropped from **every** exporter. Go: own `globMatch` in a `Drop` View (was `path.Match`). Python: an SDK View per pattern, `[` escaped as `[[]` for `fnmatchcase`; the SDK stores instrument names lower-cased (`instrument.py` `self.name = name.lower()`) and lower-cases View patterns, so a pattern with an upper-case letter gets no View — the case-sensitive result against the name Python holds; a mixed-case instrument name therefore only matches a lower-case pattern in Python (SDK residual). Node: own matcher; a dropping wrapper around every push exporter (OTLP, console) plus the same filter on the scrape (the sdk-metrics 3.0 View wildcard expands only the first `*` and escapes `?`); dropped instruments are still aggregated in Node. Cases `metrics.disabled_metrics_glob_star_dot`, `_question_mark`, `_bracket_literal`, `_case_sensitive`. *Amended 2026-11-02 (B7/A21 fix round): Python warns once per process when it skips an upper-case pattern, naming `OTEL_HELPER_DISABLED_METRICS` / `disabled_metrics` but never the pattern; and because Python names are lower-cased, a lower-case pattern matches mixed-case instruments there (`parity.*` drops `Parity.Mixed`), where Go and Node keep it. Case `metrics.disabled_metrics_mixed_case_instrument` (Python `skip:no-upstream-python-case-preserving-names`)* | Go `path.Match` read `[...]` as a class and stopped `*` at `/`; Python `fnmatch` read `[...]` and folded case; Node did not implement the variable |
| Unit 1 (Node B7, 2026-11-02; task A21) | OTel Prometheus compatibility spec: a **Gauge** in unit `1` (after `{…}` annotations are dropped) gets the `_ratio` suffix; no other instrument type does (an UpDownCounter in `1` has no suffix). Go: the upstream exporter already does it. Node: the helper's unit-suffix adapter (design D-JS8). Python: the upstream exporter maps `1` to no suffix for every type (`opentelemetry/exporter/prometheus/_mapping.py` `"1": ""`), so the helper's Prometheus reader rewrites the unit of Gauge metrics in `1` to `ratio` in its `_receive_metrics` (the `MetricReader` hook every reader implements) before the exporter translates them. Case `metrics.scrape_gauge_unit_one_ratio`. *Corrected 2026-11-02 (B7/A21 fix round): annotations are handled differently. Node and Python drop `{…}` annotations before comparing, so a Gauge in `{x}1` gets `_ratio`; Go's `otlptranslator` compares the raw unit with `1` and drops an annotated main unit (`unit_namer.go:94-119`), so `{x}1` gets no suffix in Go. A recorded Go difference; no case* | Python wrote `parity_utilization`, Go `parity_utilization_ratio` |
| Metrics port grammar (Node B7, 2026-11-02; task A21) | `OTEL_HELPER_METRICS_PORT` is trimmed with the contract set, then must match **`^\+?[0-9]+$`** (ASCII digits only: no `-`, no `_`, no other digit scripts) with a value in [0, 65535]; leading zeros are allowed whatever the length (only the significant digits are converted, so a long digit string is never parsed); `0` = no listener. Anything else warns (`invalid port` / `is not a port`) and uses 9464. Code values outside [0, 65535] fail fast. Cases `metrics.port_env_underscore_invalid`, `_out_of_range_invalid`, `_long_digits_invalid`, `_leading_zeros_valid` | Go `strconv.Atoi` accepted `-0`; Python `int()` accepted `9_464` and non-ASCII digits |
| Metrics listener (Node B7, 2026-11-02; task A21) | The helper's standalone listener serves **only `GET` and `HEAD /metrics`** (query ignored): any other path answers 404, another method on `/metrics` 405 with `Allow: GET, HEAD` (Go's `GET /metrics` mux pattern). It binds **dual-stack** (`[::]` accepting IPv4) when the platform allows, else IPv4 (`0.0.0.0`); a port in use is an error, never retried on IPv4. Go: `net.Listen(":port")` with the mux pattern. Node: `listen(port)` with the host omitted (design D-JS8). Python: a helper-owned `ThreadingHTTPServer` (`IPV6_V6ONLY` off, IPv4 fallback) serving `prometheus_client.generate_latest` of the dedicated registry, replacing `start_http_server` (which bound IPv4 only and served every path); requests are not logged. The mounted handlers (`MetricsHandler()`, `metrics_app()`, `metricsHandler()`) are unchanged: the app's router decides their path and methods. Cases `metrics.listener_other_path_404`, `metrics.listener_get_head_only`. *Amended 2026-11-02 (B7/A21 fix round): **every** method goes through the same check (TRACE, PROPFIND: 405 on `/metrics`, 404 elsewhere; Python's `BaseHTTPRequestHandler` answered 501); 404 and 405 carry Go's `text/plain` bodies (`404 page not found`, `Method Not Allowed`); absolute-form targets (`GET http://host/metrics`) are matched by path. Go checks the method in a handler wrapper around `/metrics` (not a `GET /metrics` pattern), so `GODEBUG=httpmuxgo121=1` cannot change it. The listener never keeps a process alive and never waits on a stalled client: Node `unref()`s every accepted connection and checks its 5 s header / 10 s request timeouts every second (`connectionsCheckingInterval`, 30 s by default); Python closes a connection idle for 10 s (`timeout`) on daemon threads. A failed collection answers 500 and is logged on the helper's logger (Python `handle_error` too, never a stderr traceback). With a **foreign global MeterProvider** no listener runs (Node never starts it; Python stops it at install); the mounted handler answers 503. `//metrics` differs by router: Go's `ServeMux` cleans the path (307 to `/metrics`); Node answers 404; Python answers 200 (`BaseHTTPRequestHandler.parse_request` collapses leading slashes before the handler sees the path; unit-tested in `tests/test_a21.py`) — recorded, no case* | Python served every path on IPv4 only; Go and Node answered any method |
| Colliding label names (B7/A21 fix round, 2026-11-02) | Colliding label names are merged as Go does: attribute keys that are equal once sanitized (`a.b`, `a_b` → `a_b`) become **one** label whose values are joined with `;` ~~in the order of the original keys~~ *corrected 2026-11-02 (final round): **sorted as strings** — Go sorts the values, not the keys (`exporter.go:652` and `:692`, `slices.Sort(vals)`), so `a.b="y"`, `a_b="x"` give `a_b="x;y"`* (`a_b="x;y"`) *corrected 2026-12-07 (coordinator ruling: follow the specification): **in the lexicographical order of the original keys**, whatever the values and the insertion order, so `a_b="x"`, `a.b="y"` give `a_b="y;x"`. OTel specification v1.63.0, `compatibility/prometheus_and_openmetrics.md` "Metric Attributes": "the values MUST be concatenated together, separated by `;`, and ordered by the lexicographical order of the original keys". Go follows it since `exporters/prometheus` v0.70.0, .NET already did (measured with the keys inserted in reverse); Python and Node.js still sort the values (`xfail:SM4`, `xfail:SM5`, `specs/semconv-v1.45/tasks.md`)*, on data points and on the `target_info` resource attributes. Colliding non-string values are rendered as Go and Node render them: `true`/`false`, numbers as written (`5`), arrays as compact JSON (`["a","b"]`; Python uses `json.dumps(..., separators=(",", ":"))` for merged values). Go: the upstream exporter. Node: the helper merges before serializing (`mergedLabels`; the scope labels are added only when no attribute has their name). Python: the helper's reader adapter merges data-point and resource attributes before the exporter, which kept the last value. A data-point attribute named `otel.scope.name` (or `_version`, `_schema_url`) collides with the scope label: Node and Python keep the data-point value, Go fails the whole scrape (`duplicate label names in constant and variable labels`) — recorded Go difference, no case. Cases `metrics.scrape_colliding_label_names_merged`, `metrics.scrape_colliding_label_values_key_order` (until 2026-12-07 `metrics.scrape_colliding_label_values_sorted`) | Node wrote `a_b="x",a_b="y"` (Prometheus rejects the scrape), Python kept `a_b="y"` |
| Suffix semantics (B7/A21 fix round, 2026-11-02) | The unit word, `_total` and `_ratio` are appended **only when the name does not already end with them**; a trailing `_total` of a counter moves after the unit; a unit word or `total`/`ratio` inside the name is kept (`probe.bytes-sent` in `By` → `probe_bytes_sent_bytes_total`, `req.total.count` → `req_total_count_total`, a Gauge `ratio.load` in `1` → `ratio_load_ratio`). Node and Python. Go's exporter (`otlptranslator` v1.0.0, `metric_namer.go:273-276`, `removeItem`) works on name tokens and removes those words wherever they appear (`probe_bytes_sent_total`, `req_count_total`, `load_ratio`); no supported exporter option gives suffix semantics, so the Go cases are `skip:no-upstream-go-otlptranslator-tokens`. Cases `metrics.scrape_unit_word_inside_name`, `metrics.scrape_total_inside_name`, `metrics.scrape_ratio_inside_name` | — |
| Exposition details (B7/A21 fix round, 2026-11-02) | Not pinned: Go's `promhttp` negotiates the protobuf format and gzip from `Accept` / `Accept-Encoding`, Python and Node always answer text 0.0.4 uncompressed; Python writes float bounds and values as `le="5.0"` / `1.0`, Go and Node `le="5"` / `1`. *Amended 2026-11-02 (final round): a non-colliding array attribute is rendered by the upstream Python exporter as `[1, 2]` (`json.dumps` defaults), by Go and Node as `[1,2]`; not changed by the helper.* Equivalent for Prometheus; recorded, no case | — |
| Percent-encoded health paths (Node B6 fix round, 2026-11-02; task A22) | Health matching (D5) uses the **percent-decoded** path in every language, server spans and HTTP client exclusions alike: query and fragment cut on the raw target, then the path decoded, cut again at a decoded `?`/`#`, ASCII-lowercased and trailing slashes dropped. `/%68ealth` and `/HEALTH%2f` are `/health`. A malformed escape keeps the raw path. Go: the sampler and `NewHTTPTransport` see the decoded `req.URL.Path` (no change). Node: `normalizeHealthPath` decodes (instrumentation-http's `url.path` is raw). Python: the server sampler already sees the decoded path (the case passes with no change); the client `excluded_urls` regex is matched against the URL as sent, so an encoded client path is not excluded — recorded Python residual, no case. Case `http.health_percent_encoded_path` | Node traced `/%68ealth` and `/health%2F`; Go dropped them |
| gRPC server span status (Node B6 fix round, 2026-11-02; task A22) | A gRPC **SERVER** span ends with status ERROR only for UNKNOWN, DEADLINE_EXCEEDED, UNIMPLEMENTED, INTERNAL, UNAVAILABLE and DATA_LOSS (RPC semconv); any other non-OK code leaves it UNSET; `rpc.grpc.status_code` is kept. Client spans keep their instrumentation's rule (ERROR on every non-OK code). Go: `otelgrpc` `serverStatus` (`interceptor.go:86-98`, v0.72.0). Python: `_utilities.py`. Node: instrumentation-grpc 0.300 marks every non-OK code ERROR, so the helper's `GrpcServerStatusProcessor` resets the others to UNSET in `onEnding` (before every processor's `onEnd`, the app's own `spanProcessors` included); only spans of the helper's TracerProvider. Case `grpc.server_not_found_status_unset` (new snapshot field `server_span_status`) *Amended 2026-11-17 (design D16, R12, task A46):* ERROR gRPC spans, CLIENT and SERVER, also carry `error.type` = the canonical status code name. | Node marked NOT_FOUND, INVALID_ARGUMENT, … as ERROR |
| Stdout fallback time zone (Node B8, 2026-11-02; **ruled 2026-11-02, task A23**) | The stdout fallback writes the record time in **UTC**, RFC 3339 with milliseconds and **`Z`**, whatever the process zone (`TZ`), in every language. Go already did (`go/logging.go`, `stdoutTime`, `.UTC()`); Node does (`toISOString`). **Python changed (A23):** `_rfc3339_ms` (`python/staffops_otel_helper/_console.py`) formats an aware UTC datetime; before, it wrote local time with its offset (`TZ=America/Sao_Paulo`: `1969-12-31T21:00:00.000-03:00` for epoch 0, checked in `python:3.12-slim`) and `Z` only when the zone was UTC. Case `logging.stdout_time_utc_under_tz` (`TZ=America/Sao_Paulo`) | One timestamp form per pipeline: log processors parse a single layout, and comparing records across languages needs one zone. The A5 ruling ("`Z` for UTC") left the non-UTC case open; containers run in UTC, so it only showed on hosts or pods with `TZ` set |
| Stdout fallback fields (Node B8, 2026-11-02; **ruled 2026-11-02, task A23**) | (a) **Reserved keys — unified:** a top-level attribute named `time`, `level`, `msg` or `logger` is **dropped** from the stdout line in every language, so the record's own field is the only one. Python already skipped them (`_console.py`, `key not in entry`; `msg` cannot be an `extra` at all, the stdlib refuses to overwrite a LogRecord attribute); Node skips them (`logging.ts` `RESERVED`); **Go changed (A23):** its slog JSON fallback wrote a duplicate key (`{"time":…,"level":"WARN","msg":"m","msg":"dup",…}` from `slog.NewJSONHandler`, `golang:1.26`, 2026-11-02) and now drops the attribute (`go/logging.go` `reservedStdoutKeys`, `stdoutRecord`, `filterReserved`; record attributes and `With` attributes; an attribute inside a `WithGroup` nests in the group object and is kept; members of an inline `slog.Group("", …)` are filtered, a `LogValuer` resolved first). *Amended 2026-11-02 (A23 fix round, owner):* in Go a top-level **`logger` attribute becomes the line's `logger` field**, written once **before the record's own attributes** (after any `With` attributes, which slog writes first), the **last non-error** one winning (a record attribute over a `With` one; an error under `logger` is the exception or dropped, never the field); without one Go writes no `logger` field. An **error under a reserved key** is renamed to `exception` like any other error (the first error of the record, or a `With` error under a reserved key when the scope has no exception yet); it is dropped only when an `exception` key already exists — same rule in Node (`logging.ts`); in Python a reserved name cannot hold an error as an `extra` (the stdlib refuses `msg`; `time`/`level`/`logger` extras are skipped). (b) **`logger` — accepted difference:** written when the language has a logger name — Python (`record.name`) and Node (`createLogger({name})`); Go's `NewLogger` / `NewSlogHandler` have no name, so Go writes it only when the record or its `With` attributes carry a top-level `logger` attribute (amended 2026-11-02, see (a); README "Known emitted-telemetry gaps"). (c) **`exception` — accepted, native form per language:** Go the `Error()` text of the first error attribute (`errorText`), Python the traceback of `exc_info`, Node the `Error` `stack` (else `Name: message`) of the first `Error` attribute; an attribute already named `exception` is kept and nothing is renamed (Go and Node). *Corrected 2026-11-02 (A23 fix round):* in Python an `exception` **extra** is kept only when the record has no `exc_info`; with `exc_info` set, the traceback overwrites it (`_console.py` `JSONFormatter.format`). (d) **Non-JSON values — text in all three:** Python `json.dumps(default=str)`; Go's slog JSON handler writes the encoder error as a string (`"fn":"!ERROR:json: unsupported type: func()"`, `"cycle":"!ERROR:json: unsupported value: encountered a cycle via *main.node"`, `"nan":"!ERROR:json: unsupported value: NaN"`, `"cplx":"!ERROR:json: unsupported type: complex128"`; `golang:1.26` probe, 2026-11-02 — confirmed, no Go change); Node renders bigint and symbols with `String()`, functions as `[Function: name]`, a `Map` as an object (string keys), a `Set` as an array, a value whose read or `toJSON` throws as `[unreadable <type>]` (`[unreadable accessor]` for a throwing getter or Proxy trap). **Cycles (corrected 2026-11-02, A23 fix round):** Python and Node write `"[Circular]"` at the repeated container (Python: before the fix round `json.dumps` raised and the stdlib dropped the record with a traceback on stderr); Go's slog writes `"!ERROR:json: unsupported value: encountered a cycle via …"`. Python's fast path is `json.dumps(…, allow_nan=False, separators=(",", ":"))`; only when it raises does a sanitizer run (cycles, non-finite floats, dict keys json cannot encode as `str(key)`, a `RecursionError` falls back to `str(value)`). All three use compact separators (`,` and `:`; Python changed in the fix round). *Corrected 2026-11-02 (A23 review):* the functions are Go `stdoutRecord` / `filterReserved` (`go/logging.go`; `dropReserved` / `withoutReserved` no longer exist), Python `_dumps` / `_json_safe` / `_text` (`_console.py`; `_finite` no longer exists) and Node `convert` (`logging.ts`). Python passes `default=_text` to every `json.dumps` and catches any exception around the fallback, so no extra can lose the record (a raising `__str__`, a dict subclass whose `items()` raises → that value as text or `[unprintable <type>]`); a NaN or ±Infinity dict key becomes `str(key)`. Node: a value whose prototype lookup throws (a Proxy trap, a revoked Proxy) is `[unreadable object]`; a `toJSON` returning `this` lists the object's own keys; a top-level `undefined` is `null` on stdout. **Non-finite floats (ruled 2026-11-02, owner):** every language writes **valid JSON**, the value as text: Python's `json.dumps` wrote bare `NaN` / `Infinity` / `-Infinity` (invalid JSON; probe `python:3.12-slim`, 2026-11-02: `"nan": NaN, "inf": Infinity, "nested": {"a": [NaN]}`) and now writes `"nan"`, `"inf"`, `"-inf"` (`_console.py` `_json_safe`, nested dicts/lists/tuples too); Node wrote `null` (`JSON.stringify`) and now writes `"NaN"`, `"Infinity"`, `"-Infinity"`; Go writes `"!ERROR:json: unsupported value: NaN"` (accepted as Go's native form, no change). The text differs per language; only "never a crash, never an invalid line" is the contract. No parity case: the `logging` kind emits a message without attributes, so a value-level case would need a record input in three drivers. *Corrected 2026-11-11:* the `logging` kind has `attributes` (C13) and `in_span` (C14a round 3) inputs. *Amended 2026-11-11 (all four languages; from .NET C14a round 3 and [ADR-014](../decisions/ADR-014-exception-detail-in-correlated-logs.md)):* a stdout line for a record emitted in a **valid span context** carries `trace_id` (32 lower-case hex) and `span_id` (16 lower-case hex) right after `logger` (right after `msg` where the language writes no logger name), with exactly these names (the Loki / OpenTelemetry convention); an attribute of either name is then dropped (no duplicate key); without a span context neither field is written. A database exception record (ADR-014) uses the ids of its span, not of the span current when it is written, and the exception event's time as `time`. .NET implements it (C14a); Go, Python and Node.js in task A36 (case `logging.stdout_span_context`, `xfail:A36`; `logging` kind input `in_span`). | Duplicate keys are read differently by different log pipelines (first or last wins), so they are removed; the other three are presentation details where each language's native rendering is what its developers expect, recorded so nobody "fixes" them one language at a time |
| OTel log scope name (Node B8, 2026-11-02; **accepted difference, ruled 2026-11-02, task A23**) | On the OTel Logs API path, the instrumentation scope of a record is **the logger name** in Python (contrib `LoggingHandler.emit`: `get_logger(record.name, …)`, `opentelemetry-instrumentation-logging` 0.66b2 `handler.py:220`) and Node (`createLogger({name})`), and the fixed **`otel-helper`** in Go (`go/logging.go`, `otelslog.NewHandler("otel-helper", …)`; slog has no logger name). Severity text is `DEBUG`/`INFO`/`WARN`/`ERROR` in all three (Python maps `WARNING` → `WARN`, `CRITICAL` → `FATAL`, `handler.py:184-188`; Go `slog.Level.String()`; Node fixed table). Kept as is | Backends group or filter by scope; Go records cannot be told apart by logger without an API change. No fixture case asserts the scope (the `export` kind emits through the global LoggerProvider) |
| Explicit instance id in a worker (Node B9b fix round, 2026-11-02; **ruled 2026-11-02, task A24**) | When `service.instance.id` comes from code or `OTEL_RESOURCE_ATTRIBUTES` in a worker the helper can detect (Python: forked after the helper was imported; Node: a `cluster` worker), the value is kept (D4) and the helper warns once, worded as a **conditional**, the same wording except the worker kind (`forked`/`cluster`) in every language: `service.instance.id is set explicitly in a <forked\|cluster> worker: unless each worker sets a different value, every worker reports the same id; leave it unset so each process gets its own`. Python: `_build_resource` (`python/staffops_otel_helper/setup.py`); Node: `resolvePlan` (`nodejs/packages/otel-helper/src/internal/resolve.ts`). Go: no prefork model, no warning. Case `fork.env_instance_id_warns_and_kept` matches the shared wording with either worker kind (`in a (cluster\|forked) worker: unless each worker sets a different value`); `fork.instance_ids_distinct_post_fork` asserts its absence (`not_contains`) | The old Python text ("every worker reports the same id") was wrong for an app that gives each worker its own id from code or a per-worker env; the helper cannot see the other workers' values, so it states the condition instead of a fact. One wording, apart from the worker kind, keeps the fixture regex and log searches language-neutral |
| DB error status (Node B10a fix round, 2026-11-03; **ruled 2026-11-03, task A25**) | A database client span that fails keeps status **ERROR with no description** in every language: the description is the database's error text, which can quote a statement value (`Duplicate entry '<value>' for key …`, `invalid input syntax for type integer: "<value>"`). Go: XSAM otelsql sets `codes.Error, ""` (`utils.go:57-58`). Python: `ext/sql.py` passes contrib sqlalchemy a TracerProvider wrapper whose spans' `set_status` keeps the code and drops the description (contrib sets `Status(ERROR, str(exc))` in `engine.py` `_handle_error`; the `connect` span gets `"<type>: <exc>"` from `trace.use_span`) — scoped to the instrumentor's own tracer, no SDK hook. Node: `-sql` `dbTracerProvider` wraps each span's `setStatus` (pg and mysql2 set `message: err.message`) *Amended 2026-11-03 (second fix round, P1):* Python routes **both** paths through one helper, `ext.sql.wrapped_instrument_kwargs()` — `instrument_sql()` and the deprecated `SQL` flag of `setup_telemetry()` (`instrumentation.configure_instrumentations`; before, that default path called a bare `SQLAlchemyInstrumentor().instrument()` and kept the text, and a later `instrument_sql()` was a silent no-op). When SQLAlchemy was instrumented by other code without the wrapper, `instrument_sql()` keeps it and warns once instead of re-instrumenting: contrib `_uninstrument` removes the event listeners of every engine created so far (`EngineTracer.remove_all_event_listeners()`, 0.63b0 `__init__.py:296-304`, 0.66b1 `__init__.py:291-299`). Tests: `tests/test_a25_sql.py` setup-only, setup then `instrument_sql()`, instrumented elsewhere, failed `connect` (no description, exception event kept). Node also sets `error.type=_OTHER` when it drops a description and the span has none (N1); Go and Python set no `error.type` on DB spans (no change). *Amended 2026-11-03 (Node B10b ruling Q1, task A26):* the rule covers **every DB client, Redis included**. Redis errors can quote a command argument (`ERR unknown command 'X', with args beginning with: '<arg>'`; reproduced on redis:7.4.12-alpine). Go `ext/otelredis`: the `sanitizingProvider` tracer wraps each span so `SetStatus(codes.Error, d)` keeps the code and drops `d` (redisotel v9.23 `tracing.go:187-190` `recordError` sets `err.Error()`; spans from `tracing.go:95, 134, 176`). Python `ext.redis`: the `ext.sql` TracerProvider wrapper, moved to `_db_status`, on `instrument_redis()` and on the `REDIS` flag of `setup_telemetry()`; a Redis instrumented elsewhere without it is kept and warned once. Node `-redis`: `internal/db` `dbTracerProvider` with `error.type=_OTHER` (Go and Python set no `error.type`). Tests: Go `ext/otelredis/redis_test.go` `TestErrorStatusDropsDescription` (miniredis, and a real Redis with `OTELREDIS_TEST_ADDR`); Python `tests/test_a26_redis.py`; Node `-redis` `test/fixtures/scenario.cjs`. *Amended 2026-11-03 (A26 fix round, obs M4):* for **Redis** spans the dropped text's leading code, `^[A-Z][A-Z0-9_]{0,31}(?= )` (`WRONGTYPE`, `ERR`, `NOAUTH`, `WRONGPASS`, ...), becomes `db.response.status_code` and `error.type`; without one `error.type=_OTHER` (a dial error, `connect ECONNREFUSED`). Go: `statusSanitizingSpan.SetStatus`; Python: `_db_status` Redis wrapper, from the exception message (redis-py strips `ERR`, `NOAUTH`, `WRONGPASS` and other mapped codes from it, so those give `_OTHER` in Python); Node: `internal/db` `responseStatusCode`, set by `-redis` only (`-sql` unchanged). Caveat: a Lua `redis.error_reply()` can return any custom code of that shape (e.g. `MYCODE`), which then becomes `error.type`. Tests: Go `TestErrorStatusDropsDescription`, `TestDialErrorStatus`; Python `tests/test_a26_redis.py`; Node `test/fixtures/scenario.cjs`, `test/redis.test.cjs`. *Amended 2026-11-03 (A26 final round, rulings R1/R2; supersedes the Lua caveat above):* only a **known reply code** becomes `db.response.status_code`/`error.type`; anything else is `_OTHER`, so a Lua `error_reply(ARGV[1] .. ' bad')` — whose first word becomes the reply code (`script_lua.c` `luaPushErrorBuff`) — never puts data or a high-cardinality value in an attribute. The allowlist, the same in Go `replyCodes`, Node `REPLY_CODES` and Python `REPLY_CODES`, is every `-CODE` literal in Redis 7.4.12 `src/*.c` plus `MOVED`/`ASK` (`cluster.c:1205`) and redis-py's `BaseParser.EXCEPTION_CLASSES` keys (5.0.0 and 8.1.0): `ASK`, `BUSY`, `BUSYGROUP`, `BUSYKEY`, `CLUSTERDOWN`, `CROSSSLOT`, `DENIED`, `ERR`, `EXECABORT`, `INPROG`, `INVALIDOBJ`, `IOERR`, `LOADING`, `MASTERDOWN`, `MISCONF`, `MOVED`, `NOAUTH`, `NOGOODSLAVE`, `NOGROUP`, `NOMASTERLINK`, `NOPERM`, `NOPROTO`, `NOQUORUM`, `NOREPLICAS`, `NOSCRIPT`, `NOTBUSY`, `OOM`, `READONLY`, `TRYAGAIN`, `UNBLOCKED`, `UNKILLABLE`, `WRONGPASS`, `WRONGTYPE`. Verified against the source 2026-11-03 (e.g. `server.c:1875` NOSCRIPT, `cluster.c:1186` CROSSSLOT, `t_stream.c:2270` NOGROUP, `sentinel.c:4091` NOQUORUM); `NOTREADY` from the ruling's list is not a Redis reply code and is left out; `DENIED`, `INPROG`, `INVALIDOBJ`, `IOERR`, `NOGROUP`, `NOMASTERLINK`, `NOQUORUM`, `UNBLOCKED` were added from the source. **Python** resolves the code from the exception's `status_code` (redis-py 8.x, set for every code it maps — `ERR` included — and stripped from the message), else the message's leading token when allowlisted (`WRONGTYPE` stays in the text), else the class mapped back from `EXCEPTION_CLASSES` (unambiguous `ResponseError` subclasses: `NoPermissionError` → `NOPERM`), else — redis-py 5.x/7.x only — a plain `ResponseError` is `ERR` (redis-py strips it without a trace; so an ERR-stripped `EXEC without MULTI` or `DUMP payload …` is `ERR`, not `EXEC`/`DUMP`). A Lua first word is `_OTHER` on redis-py 8.x and `ERR` before (indistinguishable there; never the word). Tests: Go `TestReplyCodeAllowlist` and the `EvalRO` case, Python `test_reply_code_resolution` and the `SECRET_TOKEN42` case on both legs, Node `test/redis.test.cjs` and `scenario.cjs`. *Amended 2026-11-17 (design D16, R12, tasks A44/A46):* SQL client spans in Go (`ext/otelsql`), Python (`[sql]`) and Node.js (`-sql`) now carry `error.type` = the PostgreSQL SQLSTATE or the MySQL server error number (also as `db.response.status_code`), else `_OTHER`; the "Go and Python set no `error.type` on DB spans" and "`-sql` unchanged" statements above are superseded. Redis keeps the A26 allowlist rule. The R10 citation in this row means ADR-014 / A25 (R10 is the HTTP semconv generation requirement). | Bound values never reach attributes (R10); the status was the remaining channel. A span processor cannot change the status (it is read-only after end in Python and JS), so each language wraps the tracer the DB instrumentation uses |
| Database semconv opt-in (Node B10a fix round, 2026-11-03; **ruled 2026-11-03, task A25**) | The legacy `db.system` is emitted **unless `OTEL_SEMCONV_STABILITY_OPT_IN` holds `database` without `database/dup`**; tokens are trimmed with the contract set and ASCII-folded. Unset, empty, `http` or any database-less value: both keys. Go `ext/otelsql` `legacyKeysEnabled` (now `strings.Trim(trimChars)` + `asciiLower`, not `TrimSpace`/`ToLower`); Python normalizes the variable before contrib reads it (`_semconv.normalize_semconv_opt_in`: ASCII-fold, `database/dup` appended to an empty or database-less value, so contrib's own parser sees the rule); Node `-sql` `legacyKeysEnabled`, read once per process *Amended 2026-11-03 (second fix round):* an **empty or whitespace-only value is unset** (Python maps it to `http,database/dup`, as Node and the contract treat empty as unset; L-e). Python folds **every** token, so `HTTP` / `HTTP/DUP` now select stable / dup HTTP as well (M-a). In dup mode the full new attribute set and the full legacy set are emitted (L-f). Python writes the normalized value back to `os.environ` (contrib reads it there), so child processes started afterwards inherit the rewritten value (L-b). *Amended 2026-11-03 (A26 fix round, obs M1):* Go `ext/otelredis` applies the rule to its spans too (`legacyKeysEnabled`, copied from `ext/otelsql`: separate modules), read at each `Instrument` call: `database` without `/dup` drops redisotel's `db.system` from spans. Its **pool metrics keep `db.system`** in every mode — redisotel adds it to the metric attributes (`config.go:94`) and Go has no MeterProvider wrapper (recorded). Test: `TestSemconvStableModeDropsLegacySystem`. *Amended 2026-11-11 (.NET task C14a fix round 1):* .NET applies the rule to **spans** in its sanitizing processor (`DbSpanRules`, same trim set and ASCII folding, read once when the tracer provider is built): SqlClient and Npgsql (stable keys only upstream) get `db.system` (`mssql`, `postgresql`), MySqlConnector (legacy keys by default) gets `db.system.name=mysql` and `db.query.text` from its sanitized `db.statement`; in the stable mode the legacy `db.system` and MySqlConnector `db.statement` are removed. **Metrics are not patched**: a .NET view can drop attributes but not add them, so the driver metrics keep the keys each driver writes (SqlClient and Npgsql `db.system.name` only, MySqlConnector pool metrics none) — as Go's Redis pool metrics, a recorded difference. .NET also replaces literals in Npgsql and MySqlConnector query text (stricter than Go and Python, which record the client's statement text) and removes `db.query.parameter.*`. *Added 2026-11-11 (.NET C14a round 3):* the .NET view that drops the pool name from the `Npgsql` and `MySqlConnector` metrics departs from the semantic conventions (`db.client.connection.pool.name` is required on `db.client.connection.*`) and merges the gauges of several pools of one process into one series (an unnamed pool's name is its connection string, secret keys included); MySqlConnector legacy `db.name`, `net.peer.name`, `net.peer.port` also give `db.namespace`, `server.address`, `server.port` with the same rule, and `db.user` is removed. | Before A25 Python contrib switched to the legacy keys only for `http` or an empty value, and Go trimmed Unicode whitespace (U+00A0) |
| DB error text in exception events (Node B10a fix round, 2026-11-03; **accepted residual, task A25**) | The `exception` event is semconv-defined and kept, so a database's error text can still quote a value in `exception.message`: Go — XSAM `span.RecordError(err)` (the driver's text); Node pg — sanitized upstream (`PostgreSQL error of type '<name>' occurred (code: <SQLSTATE>)`); Node mysql2 — no exception event; Python — none on statement spans (contrib records no exception), the `connect` span's event from `trace.use_span` carries `str(exc)` *Amended 2026-11-03:* Python's statement spans carry no exception event on either path (`instrument_sql()` or the `SQL` flag), and a failed `connect` keeps its event (`tests/test_a25_sql.py`). *Amended 2026-11-03 (Node B10b ruling Q2, task A26):* Redis has the same residual in all three languages — the exception event keeps the server text, which for an unknown command quotes its arguments (Go `span.RecordError`, Python `trace.use_span`, Node contrib `recordException`); pinned by the A26 tests. *Amended 2026-11-03 (A26 fix round, dev H1):* **Python Redis pipelines** — redis-py's `Pipeline.annotate_exception` (sync and asyncio) rewrites the message on the client to `Command # N (<command and its arguments>) of pipeline caused error: <reply>` (asyncio: the reply as a tuple repr), so keys and values reached `exception.message` and `exception.stacktrace`. `_db_status` wraps `record_exception` on Redis spans: the command name and one `?` per argument (`Command # 2 (LPUSH ? ?) of pipeline caused error: WRONGTYPE ...`), the stacktrace rebuilt from the frames and the sanitized message (chained exceptions left out). Go and Node record the reply only. The reply text itself stays the residual (an unknown command, a Lua `error_reply`). *Superseded 2026-11-11 by [ADR-014](../decisions/ADR-014-exception-detail-in-correlated-logs.md) (owner decision during .NET C14a):* the residual is no longer accepted. On a failed DB client span the `exception` event keeps only `exception.type`; the message and the stack trace go to one log record at ERROR in the span's context (same `trace_id` / `span_id`; body = the message; attributes `exception.type`, `exception.message`, `exception.stacktrace`), through the normal log pipeline. .NET implements it in C14a (SqlClient, Npgsql, MySqlConnector); Go, Python and Node.js in task A36; HTTP, gRPC and messaging events are reviewed in A37 (deferred). *Amended 2026-11-18 (task A36, SQL part; Redis and AWS still open — superseded 2026-11-19: Redis is task A52, AWS task A53):* every language now follows the rule for SQL. **Event:** kept only where the instrumentation records one, with `exception.type` alone. Go — `ext/otelsql` passes XSAM a TracerProvider wrapper (`go/internal/exclog`) whose spans turn `RecordError(err)` into an `exception` event with only `exception.type`. Python — statement spans still have no event; the `connect` span's event keeps only `exception.type`. Node.js — pg's event (upstream records a sanitized string, so the SDK wrote no type) becomes `exception.type` from the name in that text; mysql2 has none. **Record:** one ERROR record on the D15 channel (Go `otel-helper` slog channel, Python logger `staffops_otel_helper.failure`, Node.js `otel-helper` `write()` path), in the span's context, recording or not. Go — one per `RecordError` call: body `errorText(err)`, `exception.type` = the event's type (the D15 `errorTypeOf`), `exception.stacktrace` = `debug.Stack()` without the helper's frames (it starts at XSAM's `recordSpanError`). Python — at the span's end when it is ERROR: the captured exception's `str()`, the D15 `error_type` (qualified, override honored; the event uses the same value) and `traceback.format_exception`; with no captured exception, the status description as body and `exception.message` only. Node.js — at `setStatus(ERROR)`: mysql2 (callback and promise) the held error's `message`, D15 `errorTypeOf` and `stack`; pg and the mysql2 streaming form the status message (`err.message`) with the type from the event (pg) or `Error`, and **no stack trace**: instrumentation-pg 0.77 and the streaming path hand the span no error object (documented gap). *Corrected 2026-11-19 (A36 review round):* "recording or not" held for Go and Node.js but not for Python, whose contrib sets no status on an unsampled span; the helper now arms the record from its own SQLAlchemy `handle_error` listener (`context.execution_context._otel_span`, contrib 0.63b0–0.66b2) and from its `start_as_current_span` (`connect`), so every language writes the record for unsampled spans. Also: the record carries `db.system.name` and, when known, `db.response.status_code` and `error.type` (the span's values, or the computed ones on an unsampled span); a cancellation writes no record (Go and Python, the D15 rule); Go skips a repeated `RecordError` with the same error on one span; Python's stack is the running frames above the traceback (helper and OpenTelemetry frames dropped), cut in the middle above 12 KiB; Node.js pg's `error` is reported as `DatabaseError`; mysql2 stacks hold no application frame (built in the packet parser). **Deviation (2026-11-19, coordinator decision D-a, the owner may revisit):** semantic conventions v1.45 (database client exceptions, as cited by the A36 review) suggest severity WARN for exceptions recorded on CLIENT spans and the event name `db.client.operation.exception`; the helper keeps severity ERROR and the `exception` naming on purpose, in parity with .NET C14a and the D15 failure records (one channel, one query for failures). *Corrected 2026-11-19 (re-review round):* Python writes a late-armed record only for the failure the span ended with (the exception active at `end()`, or one in its `__context__` chain), so a fetch failing after a successful statement (`stream_results`, `yield_per`) writes none; its stack starts at the callers of the traceback's first frame; its record maps dialect names to semconv v1.43 `db.system.name` values (`mssql` → `microsoft.sql_server`, `oracle` → `oracle.db`) and the unsampled `connect` record gets the dialect from the listener. *Superseded 2026-12-08 (task A52):* Redis follows the rule too; D16, amendment of 2026-12-08. | Recorded in README "Known emitted-telemetry gaps"; dropping semconv exception events would cost debuggability in every language |
| Redis span names (Node B10b ruling Q3, 2026-11-03; **parity gap**; *reworded 2026-11-03, A26 fix round obs M2/dev L2*) | Node and Python name a Redis command span by the command, uppercased (`SET`) — a **parity choice with Python, not semconv**: semconv captures `db.operation.name` as provided and names the span `{db.operation.name} {target}`. So the names differ from semconv in case (ioredis provides `set`), for MULTI/pipeline (ioredis `MULTI set` / `PIPELINE set`, node-redis `MULTI` / `PIPELINE`; Python one pipeline span `SET GET`) and by the omitted `{target}` (no language records the key). `db.operation.name` itself stays as provided. Node renames the contribs (`redis-SET`, `set`) and names connection spans `connect`; the Node contribs make one span per pipeline/MULTI command. **Go keeps redisotel's lower-case names** (`set`, `redis.pipeline set get`, `redis.dial`). **Backlog (not in A26):** rename Go `ext/otelredis` spans to the uppercased command (a tracer `Start` name rule in `sanitizingTracer`). *Ruled 2026-11-05 (task A30; backlog promoted):* **Go renames** in `sanitizingTracer.Start` (`ext/otelredis` `spanName`): a command span is go-redis's `cmd.FullName()` uppercased (`set` → `SET`, `cluster info` → `CLUSTER INFO`; redisotel v9.23 `tracing.go:134`), a pipeline span its command names uppercased (`redis.pipeline set get` → `SET GET`, `tracing.go:168-176`; go-redis lists each name once, at most 10, rediscmd `CmdsString`, where Python lists every command, `util.py:215`), the dial span `connect` (`tracing.go:95`; Node's connection-span name, Python has none). `db.operation.name` keeps the value as go-redis provides it (taken before the rename: `set`). Every language now names a Redis command span by the uppercased command. **Migration:** Go queries and dashboards on `set` / `redis.pipeline …` / `redis.dial` span names must use the new names. *Recorded 2026-11-08 (consumer run L1):* a subcommand differs: Go `CLUSTER INFO` (go-redis `FullName()`), Python `CLUSTER`. | parity with Python; a Go rename changes existing dashboards/queries, so it gets its own change |
| Redis `db.operation.name` (A26 fix round, 2026-11-03, obs M3; **parity gap**) | The command **as provided**: Node from the contribs (node-redis `SET`, `MULTI`, `PIPELINE`; ioredis `set`, `MULTI set`, `PIPELINE set`); Go adds it in `sanitizingTracer.Start` from the span name, which is redisotel's `cmd.FullName()`: go-redis lowercases the command and adds the subcommand only for `cluster` and `command` (`set`, `cluster info`; CLIENT SETINFO is `client`; go-redis `command.go:552-565`); none on `redis.pipeline …`/`redis.dial` spans or for an empty name (*corrected 2026-11-03, A26 final round obs LOW-2/LOW-3*). **Python emits none**: checked 2026-11-03 against contrib redis 0.63b0 (lower) and 0.66b2 (latest), in dup and stable mode. **Backlog:** Python `db.operation.name` (a contrib bump that adds it, or the `_db_status` wrapper setting it from the span name). *Ruled 2026-11-05 (task A30; backlog promoted):* **Python sets it** on command spans through the Redis tracer wrapper (`_db_status` `_set_operation_name_at_end`): the command as contrib names the span — redis-py's first argument as sent (`SET`; contrib `util.py` `_build_span_name`, 0.63b0:131-143, 0.66b2:129-141), `FT.SEARCH` / `FT.CREATE` for contrib's `redis.search` / `redis.create_index` — written when the span ends; none on a pipeline span (contrib sets `db.redis.pipeline_length`, `__init__.py:309`/`:427` in 0.66b2) or on a span contrib named by the database number (no command), as Go. The value is as provided by each client (Go and ioredis lower-case, redis-py and node-redis upper-case); Node also writes `MULTI`/`PIPELINE` forms. README gap row amended. | semconv: Required when the operation is known |
| AWS error status (Node B10c ruling Q1, 2026-11-03; **ruled 2026-11-03, task A27**) | The A25 DB error rule extends to **AWS SDK clients** in every language: a failed AWS call span keeps status **ERROR with no description**, and `error.type` is the **AWS error code** when it matches `^[A-Z][A-Za-z0-9]{1,63}$` (AWS codes are a bounded set of PascalCase identifiers: `NoSuchKey`, `AccessDenied`, `ValidationException`, `ThrottlingException`), else `_OTHER` (a dotted query code such as `AWS.SimpleQueueService.NonExistentQueue` does not match). An error without an AWS code (a transport error) may give its error class name when that matches (Python `EndpointConnectionError`, Node `Error`/`TypeError`); Go gives `_OTHER` (its Go type names are not identifiers of that shape). Go `ext/otelaws`: contrib otelaws v0.72 calls `span.SetAttributes(semconv.ErrorType(err))` and `span.SetStatus(codes.Error, err.Error())` (`aws.go:76-79`) on the span from its tracer (`aws.go:66`); the helper passes `WithTracerProvider` a wrapper whose span drops the description and owns `error.type`, and an inner Initialize middleware hands it `smithy.APIError.ErrorCode()`. Python `ext.aws`: contrib botocore sets `span.set_status(StatusCode.ERROR, str(error))` (`__init__.py` `_patched_api_call`, 0.66b1 lines 298 and 304); `_aws_status` wraps botocore's TracerProvider on `instrument_aws()` and the deprecated `AWS` flag of `setup_telemetry()`; `error.type` from `ClientError.response["Error"]["Code"]` when the exception is recorded; botocore instrumented elsewhere without the wrapper is kept and warned once. Node `-aws`: `internal/db` `dbTracerProvider` + the contrib's `exceptionHook` (`err.name`, else `Code`). The `exception` event keeps the AWS error message (the accepted residual, as "DB error text in exception events"). *Amended 2026-11-11 (.NET task C14c, ADR-014 decision 4):* .NET moves the AWS exception detail to a correlated log record (category `StaffOps.OtelHelper.Aws`), because DynamoDB quotes request literals in its messages (measured on DynamoDB Local 2.6.1); Python and Node.js keep the residual until their AWS packages are reviewed against ADR-014 — tracked in task A36 (scope extended to AWS SDK clients the same day). Tests: Go `ext/otelaws/aws_test.go` `TestErrorStatusDropsDescription`; Python `tests/test_a27_aws.py`; Node `-aws` `test/sdk.test.cjs` *Amended 2026-11-03 (A27 fix round, dev M1/obs M1/obs L3/dev L3/code-review G-L1, P-L1, P-L3):* **the same `error.type` in all three languages**, the modeled error name: Go takes `smithy.APIError.ErrorCode()` when it matches, else the modeled error's type name from `service/*/types` (`*types.QueueDoesNotExist` → `QueueDoesNotExist`), else `_OTHER`; Python takes `ClientError.response["Error"]["Code"]`, else `Error.QueryErrorCode` (the query-compatible code), else the modeled exception class botocore raises (`client.exceptions.QueueDoesNotExist`; botocore 1.34's SQS Query protocol has no `QueryErrorCode`), else — for an all-digit `Code` of a body-less error — the HTTP reason phrase without spaces (`404` → `NotFound`, `403` → `Forbidden`), else `_OTHER`; Node takes `err.name` (the modeled name), else `Code`. Tests in all three: SQS `QueueDoesNotExist` (with `x-amzn-query-error: AWS.SimpleQueueService.NonExistentQueue;Sender`) → `QueueDoesNotExist`; S3 `HeadObject` 404 without a body → `NotFound`. Python's Bedrock extension writes the exception class name as `error.type`; the wrapper drops that write, so every `error.type` comes from `aws_error_type()`. **Transport errors (no AWS error) differ, accepted:** Go `_OTHER`; Python the exception class name (`EndpointConnectionError`); Node the Node `code` (`ECONNREFUSED`) else the JS class (`Error`, `TypeError`). No parity case: the fixture has no AWS or HTTP-client kind. **Exception events:** Python and Node keep the AWS error message in the `exception` event (the residual); Go otelaws records no exception event. Python covers botocore/boto3 only: aiobotocore (`AioBotocoreInstrumentor`) is not instrumented by the helper and gets no wrapper. Go's wrapper keeps the original SDK span in the call context and passes the code through a private context value (`codeHolderKey`); `Instrument` must be called once per `aws.Config`. *Amended 2026-11-03 (A27 fix round 2, obs M-A, dev L4):* body-less errors use **one fixed status → name table** in all three languages, Go's `http.StatusText` values with the spaces removed (the Go SDK derives the code from it for an S3 HEAD error): Python maps an all-digit `Code` and Node an all-digit `name`/`Code`, or an error the SDK names `Unknown` (what Node's SDK raises for a body-less S3 HEAD 403/503) by its `$metadata.httpStatusCode`, through it (`STATUS_CODES`: `403` → `Forbidden`, `503` → `ServiceUnavailable`, `413` → `RequestEntityTooLarge`; Python's `HTTPStatus` phrases differ, e.g. `Content Too Large`); a code outside the table is `_OTHER`. Tests: HEAD 404/403/503 → `NotFound`/`Forbidden`/`ServiceUnavailable` in Go, Python and Node. **Presigning:** Node's `getSignedUrl` and Go's `s3.PresignClient` run the client's middleware stack without sending, so the SDK span middleware can record a phantom `S3.<Operation>` CLIENT span with no request behind it (reported by the B10c dev review; not reproduced in tests); Python's `generate_presigned_url` does not call `_make_api_call`. *Superseded 2026-12-08 (task A53):* Python and Node.js keep the type only in the event and write the correlated record; D16, amendment of 2026-12-08. | An AWS error message can quote request values (a DynamoDB `ValidationException` quoting the item) or name parameters; before A27 Go and Python kept it in the status description and Go wrote the Go error type (`semconv.ErrorType(err)`) as `error.type` |
| AWS payload attributes (Node B10c ruling Q2, 2026-11-03; **ruled 2026-11-03, task A27**) | `aws.dynamodb.item_collection_metrics` is **never recorded** (it holds `ItemCollectionKey`, the partition-key value of the written item): Python `_aws_status` drops it from span-start attributes and every `set_attribute`/`set_attributes` (contrib botocore `extensions/dynamodb.py` `_RES_ITEM_COL_METRICS`); Node `-aws` `attributes.ts`; Go records none (otelaws attribute builders read the request only, `dynamodbattributes.go`). An SNS `Publish` to a phone number writes the destination as `phone_number:**`: Python contrib already does (`extensions/sns.py:85-86`), Node `-aws` redacts it the same way, Go records no phone number (`snsattributes.go:41-48` takes the topic or target ARN only) *Amended 2026-11-03 (A27 fix round, obs M3):* Go otelaws records `aws.s3.key`, `aws.s3.copy_source` and `aws.s3.delete` (its S3 attribute builder reads them from the request); the Go wrapper drops them (`droppedKeys`), as Node and Python, which never record them (Node contrib writes the bucket only; Python botocore has no S3 key attribute). `aws.s3.bucket`, `aws.s3.upload_id` and `aws.s3.part_number` are kept. Node also writes the semconv `aws.extended_request_id` next to the contrib's `aws.request.extended_id` (obs L5). | A partition-key value is data, not a measurement; a phone number is PII |
| AWS RPC keys (Node B10c ruling Q3, 2026-11-03; **parity gap**, backlog) | Node (`@opentelemetry/instrumentation-aws-sdk` 0.79) and Python (botocore 0.63b0–0.66b1) write the legacy `rpc.system=aws-api`, `rpc.service`, `rpc.method=<Operation>`; Go (otelaws v0.72) writes the current `rpc.system.name=aws-api` and `rpc.method=<Service>/<Operation>`. Node AWS spans also lack Python's `server.address`/`server.port` and `retry_attempts` (the contrib does not see the endpoint or the attempt count). No change now. **Backlog:** align the AWS RPC keys when the Python and Node contribs move to the current RPC conventions (or map them in the helpers); add `server.address`/`server.port` to Node AWS spans *Ruled 2026-11-06 (task A30, owner Q2 (b); the 2026-11-05 owner question replaced):* the scheme of the database opt-in, with semconv `rpc-spans.md:20-43` (existing instrumentations keep their default; `rpc` and `rpc/dup` opt in; `rpc/dup` wins over `rpc`): **default = the legacy keys** in every language — `rpc.system=aws-api`, `rpc.service=<Service>`, `rpc.method=<Operation>` (the AWS SDK span of `aws-sdk.md` `span.aws.client`); **`OTEL_SEMCONV_STABILITY_OPT_IN=rpc`** = the current keys `rpc.system.name=aws-api`, `rpc.method=<Service>/<Operation>` (`registry/attributes/rpc.md:17`), no `rpc.system` / `rpc.service`; **`rpc/dup`** = both, where they can coexist: `rpc.system` and `rpc.system.name`, `rpc.service`, and **`rpc.method` holding the current, fully-qualified value** — one key cannot hold `GetItem` and `DynamoDB/GetItem`; the current value wins as in otelgrpc's dup mode (`stats_handler.go:117-118`) and `rpc.service` still carries the service, so the legacy method is `rpc.method` after the `/`. Tokens trimmed (contract set) and ASCII-folded, read once per instrumentation (Go `Instrument`, Python `aws_instrument_kwargs`, Node once per process); `rpc/old` (an otelgrpc-only value) means the default. Go: `ext/otelaws` `rpcAttributes` rewrites otelaws's span-start keys (otelaws v0.72 writes the current keys only and reads no opt-in, `attributes.go:35,46`) — **Go's default changes to the legacy keys** (migration note). Python: `_aws_status.aws_call_span`; Node: `-aws` `sanitizeAttributes` with `rpcMode`. gRPC spans are not affected (otelgrpc keeps its own default). **Node `server.address`/`server.port`: documented gap (ruled 2026-11-06, owner Q4 (a)).** instrumentation-aws-sdk 0.79 builds the request it hands to its hooks without the endpoint (`aws-sdk.cjs:130` `normalizeV3Request(serviceName, commandName, command.input, void 0)`; the endpoint is resolved later by the SDK's own middleware), so neither `preRequestHook` nor `responseHook` can see it; the helper adds **no** middleware to the SDK clients' `middlewareStack` (it would patch `@smithy/core` beyond the contrib). README gap row kept; Go now writes them (row "AWS service attribute values", A30), Python always did. *Corrected 2026-11-08 (reviews obs M2, code-review M1/M2, obs L5, L7):* (a) the sentence "gRPC spans are not affected" holds only for `rpc`: **otelgrpc reads the same variable** (`config.go:89-104`; its default is already the new mode, so `rpc` is harmless there), and **`rpc/dup` also switches Go gRPC to dup** — old and new RPC instruments, doubling the RPC metric series (`stats_handler.go:69,78,214,223`), and the old span attributes (`:113-118`). (b) **Set `http,rpc` / `http,rpc/dup`, not a bare `rpc`:** a value without an `http` token selects the old HTTP conventions in Python (`normalize_semconv_opt_in` appends only `database/dup`; A25 rule, unchanged) and warns in Node (`resolve.ts` `warnSemconvOptIn`); Go is unaffected. (c) `rpc.system.name=aws-api` is otelaws's shape, **not a v1.43 registry value** (`registry/attributes/rpc.md` lists no `aws-api`, and `aws-sdk.md` still defines the deprecated `rpc.system=aws-api`). (d) The helper folds tokens ASCII-case-insensitively, otelgrpc compares them exactly (`config.go:97-100`): `RPC/DUP` selects dup for AWS only. | Upstream generations differ; a rename changes dashboards and queries, so it gets its own change |
| AWS service attribute values (A27 fix round, 2026-11-03, obs M2; **parity gap**, backlog) | Recorded, not mapped: `messaging.system` is `aws_sns` (Go) vs `aws.sns` (Python, Node) and `aws.sqs` (Python) vs `aws_sqs` (Go, Node); DynamoDB `db.system.name` is `aws.dynamodb` (Go, semconv v1.43) vs `dynamodb` (Node; Python writes the legacy `db.system=dynamodb`); Go writes the SQS queue URL in `server.address` and `messaging.operation.name=publish_input` on SNS Publish; span kinds and names differ (Go: every call CLIENT, named `<Service>.<Operation>`; Node and Python: SQS/SNS send PRODUCER and receive CONSUMER, messaging names `<queue> send`, Lambda `<function> Invoke`). **Backlog:** map these to one semconv value set in the helpers (each a dashboard-visible change, so its own task) *Ruled 2026-11-05 (task A30; backlog promoted), semconv v1.43.0 (the version the helper targets, schema URL `1.43.0`):* (1) **`messaging.system`** = the registry values `aws.sns` and `aws_sqs` (`registry/attributes/messaging.md:80-81`): Go maps otelaws's `aws_sns` (`snsattributes.go:18`) in `errorSanitizingSpan.SetAttributes`; Python maps contrib's `aws.sqs` (`extensions/sqs.py:25` 0.63b0, `:26` 0.66b2) in the `_aws_status` wrapper (start attributes and every later write); Node already writes both (`services/sqs.cjs:13`, `sns.cjs:10`). (2) **DynamoDB `db.system.name=aws.dynamodb`** (`registry/attributes/db.md:156`; the legacy `db.system` value is `dynamodb`, `:314`): Node maps instrumentation-aws-sdk's `dynamodb` (`services/dynamodb.cjs:16`, `semconv.cjs:402`) in `sanitizeAttributes`; Python adds it next to contrib's legacy `db.system=dynamodb` (`extensions/dynamodb.py:353` 0.63b0, `:345` 0.66b2); Go already writes it (`dynamodbattributes.go:18`). The legacy `db.system=dynamodb` follows the row "Database semconv opt-in" (`OTEL_SEMCONV_STABILITY_OPT_IN`: kept unless `database` without `database/dup`) in every language: Go now adds it (it wrote none), Python drops contrib's in the stable mode, Node unchanged (`LEGACY_DB_SYSTEM` gains `aws.dynamodb` → `dynamodb`). (3) **`server.address` / `server.port`** = the host and port of the request (`messaging/sqs.md:27,66`: the broker's domain name, never a URL): Go writes them on every call from the finalized request URL (`ext/otelaws` `serverAddressMiddleware`; the URL's port, else 443 for `https`, 80 for `http`) and drops otelaws's SQS queue-URL `server.address` (`sqsattributes.go:21-47`); Python's contrib writes them on every call (`utils.py:22-23`; port `parsed.port or 443`, so a portless `http://` endpoint gave 443 there, 80 in Go — superseded by (5) below); Node has none (row "AWS RPC keys" amendment: upstream limitation). (4) **Span kinds and names — ruled 2026-11-06 (owner Q3 (b); the owner question replaced):** every AWS SDK call span is **CLIENT** named **`<Service>.<Operation>`** in every language (semconv `aws-sdk.md:25-35`, `span.aws.client`; Go otelaws already, `aws.go:69`): Python's wrapper rewrites contrib's SNS `<topic> send` PRODUCER (`extensions/sns.py:63-70` 0.66b2) and any other contrib name/kind at span start (`_aws_status.aws_call_span`, from the legacy `rpc.service`/`rpc.method` start attributes); Node's `-aws` binds `spanName`/`spanKind` rules (`awsSpanName`, `awsSpanKind`) that replace the contrib's SQS `<queue> send`/`receive` (PRODUCER/CONSUMER, `services/sqs.cjs:10-29`), SNS `<topic> send` (`sns.cjs:8-17`) and Lambda `<function> Invoke` (`lambda.cjs:20`). Bedrock spans (`gen_ai.*` attributes) keep their GenAI conventions name. **SNS `messaging.operation.name`** = the AWS operation, `Publish` / `PublishBatch` (`messaging/sns.md`: the system-specific operation name, Required): Go maps otelaws's `publish_input` / `publish_batch_input` (`snsattributes.go:26,34`); Python and Node, whose contribs write none, add it. (5) **Python portless `http://` endpoint port — ruled 2026-11-06 (coordinator decision Q6, revertible by the owner):** `server.port` follows the scheme (80 for `http`, 443 for `https`, the URL's port when present), as Go and URL semantics: the helper points contrib's module-level `get_server_attributes` (`utils.py:17-24`, `parsed.port or 443`; called by name at `__init__.py:263/423` 0.63b0, `:264/423` 0.66b2) at `_aws_status.server_attributes`. **Migration** for (1)–(5): queries on Go `messaging.system="aws_sns"` and `messaging.operation.name="publish_input"`, Python `messaging.system="aws.sqs"`, Node `db.system.name="dynamodb"`, Go SQS `server.address=<queue URL>`, Python/Node span names `<queue> send` / `<queue> receive` / `<topic> send` / `<function> Invoke` and PRODUCER/CONSUMER kinds, and Python `server.port=443` on a portless `http://` endpoint must use the new values; Go queries on `rpc.system.name` / `rpc.method="<Service>/<Operation>"` must use the legacy keys, or set `OTEL_SEMCONV_STABILITY_OPT_IN=rpc` (row "AWS RPC keys"). *Amended 2026-11-08 (owner decision; replaces the kind part of Q3 (b), task A30):* SQS and SNS spans use **PRODUCER on send/publish** (`SQS.SendMessage`, `SQS.SendMessageBatch`, `SNS.Publish`, `SNS.PublishBatch`) and **CONSUMER on receive** (`SQS.ReceiveMessage`), in every language, keeping the name `<Service>.<Operation>`; every other AWS call, the other SQS/SNS operations included, stays CLIENT. *Corrected 2026-11-08 (observability confirmation N1):* for **send** the specs disagree: `aws-sdk.md:35` says the AWS SDK span kind SHOULD be CLIENT, `messaging-spans.md:242` says `PRODUCER` when the send span's context is the creation context (Node and Python inject it into the message). For **receive** they agree on CLIENT (`aws-sdk.md:35`, `messaging-spans.md:243`; `:244` gives CONSUMER to `process`), so **CONSUMER on receive departs from both** and is a deliberate trade by the owner to keep a worker entered only by polling visible. The mechanism: Tempo pairs any client side (CLIENT or PRODUCER) with any server side (SERVER or CONSUMER) by span and parent ids (`servicegraphs.go:261-285`), so the kind does not decide the pairing; a root CONSUMER is a server-side edge that expires as `client="user"`, `connection_type=virtual_node`, while a root CLIENT receive has no peer attribute and expires uncounted. The cost: that edge counts polls, empty ones included, and its latency includes the long-poll wait. The long-term shape is receive CLIENT plus a process CONSUMER. **Reopen when** the helper or semconv gives a process span, or semconv rules on AWS messaging kinds. Go: the `ext/otelaws` tracer wrapper sets the kind at `Start` from otelaws's span name (`messagingSpanKinds`; otelaws has no kind option, `aws.go:69`), so no Go gap. Python: `aws_call_span` `_MESSAGING_KINDS` (contrib's SQS spans were CLIENT). Node: `awsSpanKind` `MESSAGING_KINDS` (the contrib's own kinds, kept). *Amended 2026-11-08 (reviews obs L6, code-review L4):* `messaging.operation.name` is the AWS operation on **every span with `messaging.system`** — SNS and SQS, semconv Required (`messaging/sqs.md:23`, `sns.md:23`) — in every language. An out-of-range port in the endpoint URL records **no `server.port`** in Go and Python (`http://h:99999`; Python's `urlparse` raises `ValueError`). *Recorded 2026-11-08 (consumer run L2, L3), still different:* SNS `messaging.destination.name` is the short topic name in Go (otelaws `extractDestinationName`) and the ARN in Python and Node; Node writes no destination on `PublishBatch` (`services/sns.cjs:11-18`); SQS `messaging.destination.name` is written by Node only (Python the legacy `messaging.destination`, Go none); `messaging.operation.type` by Go on SNS and Node on SQS receive only; an SNS `InvalidParameter` error gives `error.type` `InvalidParameter` in Go and Python and `InvalidParameterException` in Node (the SDK exception name). | Each value comes from its upstream instrumentation; a mapping changes queries and alerts |
| URL query redaction (Node B10c review obs H1, 2026-11-03; **ruled 2026-11-03, task A28**) | Every language writes the **values** of the same query-parameter names as `REDACTED`, on client `url.full` (and the legacy `http.url`) and on server `url.query` (and the legacy `http.target`) where the instrumentation records them: `sig`, `Signature`, `AWSAccessKeyId`, `X-Goog-Signature`, `X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token` (AWS SigV4 and SigV2, Google Cloud Storage, Azure SAS and the SigV4 session token — the instrumentation-http default Node already uses, `REDACTED_QUERY_PARAMS`). The set is a **superset of the semconv / contrib util-http default** (`AWSAccessKeyId`, `Signature`, `sig`, `X-Goog-Signature`). Names match **exactly (case-sensitive)** after percent-decoding the name, as Node's `URLSearchParams.has`; every other byte of the query stays as written (no re-encoding, no reordering). Go: `NewHTTPTransport` passes otelhttp a tracer provider wrapper (`redactingProvider`, resolving the global provider at each span start) whose span rewrites `url.full` in `SetAttributes` (otelhttp v0.72 sets it after start, `RequestTraceAttrs`); otelhttp server spans carry no `url.query`. Python: a `UrlQueryRedactionProcessor` (`_url_redaction.py`) first on the helper's TracerProvider rewrites the attributes in `on_start` (requests, httpx and ASGI set them at span start; contrib util-http `PARAMS_TO_REDACT` covers only four of the names, and ASGI writes `url.query` unredacted) — one rule for every span, no instrumentation patched. Node: unchanged (instrumentation-http/-undici defaults, server `url.query` in the helper). Not added: other token names (`access_token`, `X-Goog-Credential`, `GoogleAccessId`): Node's client list is upstream's fixed default; backlog. No parity case: the fixture has no HTTP-client kind and Go records no server `url.query` *Amended 2026-11-03 (A28 fix round: three reviews, HIGHs in Python):* Python's processor also **patches the live span** in `on_start` — `set_attribute`/`set_attributes` (ASGI 0.66b2 writes `url.query`/`http.target` again after start, `__init__.py:748-750`, which overwrote the start rewrite), `set_status`, `record_exception` and `add_event` (a failed `requests` call puts the presigned URL in the status description and the exception event: urllib3 `MaxRetryError`). Free text — the description, `exception.message`, `exception.stacktrace` and string event attributes — is rewritten by `(?<=[?&])(<name>)=[^&\s'"#)]*` → `<name>=REDACTED`, the name percent-decoded and matched exactly; the wrappers never raise. For `http.url`, `http.target` and `url.query` everything after the first `?` is query (ASGI unquotes the whole query, `#` included); `url.full` keeps its fragment. Tests go through the real instrumentations (requests to a local server, a refused-port requests call, httpx, a FastAPI app on both helper paths, `OTEL_SEMCONV_STABILITY_OPT_IN=http/dup`) and sweep every attribute, status and event. Go picks the provider as otelhttp does: the request context span's `TracerProvider()` when valid, else the global one; `RedactedQueryParams()` returns a copy. Kept by design in Go and Python: a lower-case name (`x-amz-signature`), `;` (not a separator), a listed name without `=` (no value). Python: a **foreign global TracerProvider** (another SDK registered first) gets no redaction. Node re-serialises the query (D-JS14 row): its shape differs, its redaction does not. *Amended 2026-11-03 (final round, code-review L1, dev L1):* Go's wrapper starts the client span from the **parent span's TracerProvider when the request context has one, else the global provider** (as otelhttp without `WithTracerProvider`). Python's free-text rule matches an HTML-escaped `&amp;name=` (the `amp;` prefix is stripped before matching); a URL percent-encoded as a whole inside free text (`%3F…%3D`) is kept by design. *Amended 2026-11-05 (task A30; A28 backlog promoted):* three more names in every language — `access_token` (the OAuth 2.0 bearer token as a URI query parameter, RFC 6750 §2.3), `X-Goog-Credential` (Google Cloud Storage V4 signed URLs, the service account and scope) and `GoogleAccessId` (V2 signed URLs, the service account) — ten in all, the same exact-name rule. Go `redactedQueryParams`, Python `REDACTED_QUERY_PARAMS`; Node `REDACTED_QUERY_PARAMS`, now passed to instrumentation-http 0.300 as `redactedQueryParams` (clients) and `redactedQueryParamsServer` (server `url.query`; `http.cjs:264, 321`, `types.d.cts:100,108`) and used by the undici hook, so Node no longer depends on upstream's fixed default. Other names (`token`, `api_key`, `key`, lower-case variants) stay kept by design. | A presigned SigV4 URL the app fetches carried its credential, signature and session token into `url.full` in Go (all of them) and Python (three of them) *Amended 2026-12-09 (task A69):* the query on a span has at most 2048 bytes, cut between parameters (section "Amendment 2026-12-09 — a bound on exported URL queries") |
| SDK error text: response bodies and header values (owner decision 2026-11-05; **ruled 2026-11-05, task A29**; Deferred row "Exporter response body on stderr, Go") | Text an OTel SDK hands to the error channel never carries an export **response body** or a **configured OTLP header value**. **Masking rule, every language:** the values of `OTEL_EXPORTER_OTLP_HEADERS` and `OTEL_EXPORTER_OTLP_{TRACES,METRICS,LOGS}_HEADERS`, read again at each record (the env only: no language has a code headers option), the raw item value (after the first `=`, trimmed) and its percent-decoded value, each also JSON-escaped once and twice, are replaced by `<redacted>` wherever they appear; a value shorter than **4** characters is skipped (masking `1` everywhere protects nothing). **Go:** `Setup` installs the helper's `otel.ErrorHandler` once everything is built (a failed `Setup` leaves the global handler as it was). For each error it (1) replaces the response body: the `body: <text>` error the OTLP/HTTP exporters wrap (`otlptracehttp`/`otlpmetrichttp` v1.47.0 and `otlploghttp` v0.23.0 `client.go`, `fmt.Errorf("body: %s", respStr)`, every non-2xx status) is found in the error chain (`Unwrap() error` and `Unwrap() []error`) and its text becomes `body: <response body omitted: N bytes>`; when a wrapper flattened the chain into text, everything from the first `body: ` to the end is replaced; (2) masks the header values (plus their `strconv.Quote` form). The error passed on keeps the original as `Unwrap()` (`errors.Is`/`As` still work; only `Error()` is sanitized). **Precedence:** (a) no application handler when `Setup` runs (the global is the SDK's default delegator): the helper writes one ERROR record `otelhelper: OpenTelemetry SDK error` with `error=<sanitized>` on the package's stderr `*slog.Logger` — never `log.Print`; (b) an application handler installed **before** `Setup`: the helper's handler wraps it and the application handler receives the sanitized error, never the raw one; (c) an application handler installed **after** `Setup`: `otel.SetErrorHandler` is last-writer-wins, so it replaces the helper's handler and receives raw errors (body included) — the helper cannot see them; documented in HOW-TO; (d) `Shutdown` puts back the handler `Setup` found, only while the helper's handler is still the global one (the rule of `quietResourceEnvEcho`); the error `Shutdown` returns is sanitized the same way (a last flush can fail with a body). Every error reaching the global handler is sanitized, gRPC ones too (`rpc error: … desc = <server text>`: header values masked). **Python:** not exposed to bodies — the OTLP/HTTP exporters log the status code and the HTTP reason phrase only (`opentelemetry-exporter-otlp-proto-http` 1.42.0 `trace_exporter/__init__.py:205-220` `reason = resp.reason`; 1.45.2 through `opentelemetry-exporter-otlp-common` 0.66b2 `http.py:202-218`) — but the reason phrase is server-controlled, and the gRPC exporter 1.45.2 logs `error.details()`, the server's status message (`exporter.py:467-484`; 1.42.0 logs the code only), so **masking applies**: setup adds a `logging.Filter` to the SDK OTLP exporter loggers (`opentelemetry.exporter.otlp.proto.{grpc,http}.*`, `opentelemetry.exporter.otlp.common.http`) that renders the message, masks the header values (also their `repr` form) in it and in the exception text (`exc_info`, set for gRPC `UNKNOWN`), and never raises. Installed once per process, kept after `shutdown_telemetry()` (it reads the env at each record). **Node.js:** already done (B14, nodejs design D-JS5 corrections of 2026-11-04): `withoutResponseBodies` drops a response body before rendering, `maskLiterals` applies this masking rule (plus the `util.inspect` form), then `redactText` (pattern-based; Node only). Cases `export.http_error_body_header_values_not_logged`, `export.grpc_error_details_header_values_masked` (fakeotlp answers an error echoing the `x-parity-*` headers when the request carries `x-parity-echo-error`) *Amended 2026-11-05 (A29 fix round; observability, code-review and dev reviews):* **Masked forms, the same in every language:** for each configured value **and each of its whitespace-separated parts of 4+ characters** (the credential of `Bearer <token>`, which an auth proxy echoes alone: dev H1, obs M3) — the text, JSON-escaped once and twice, JSON with Go's HTML escaping (`\u0026`, `\u003c`, `\u003e`; a Go collector or proxy writes it) and that form JSON-escaped once more (Node renders an SDK error as JSON), form-encoded (space as `+`, Go `url.QueryEscape` / Python `quote_plus` / Node `formEncode`), plus the runtime's own quote form (Go `strconv.Quote`, Python `repr`, Node `util.inspect`); the raw item value and its percent-decoded value are both inputs. All forms of all values are replaced **in one pass, longest first** (Go `strings.Replacer`, Python one `re` alternation, Node one `RegExp`): a value contained in another never cuts it open (Node replaced in insertion order, so `team` left `<redacted>-secret-token`: code-review H1) and `<redacted>` is never re-scanned. Python's `ensure_ascii` form is dropped (header values are printable ASCII). Accepted false positives: any configured value or part of 4+ characters is masked wherever it appears (a value `prod` masks `prod` in a host name). **Go chain:** the handler (and `Shutdown`'s error, and the `releaseOnFailure` log) gets a rebuilt chain whose every level has its own sanitized text: walking `Unwrap` (both forms) never reaches a response body or a configured value; `errors.Is` delegates to the original level; `status.FromError` returns the original code, the sanitized text and no details (server data); `errors.As` into the SDK's own error types no longer finds them (they hold the raw text) — documented in the Go HOW-TO. An `(empty)` body is reported as 0 bytes, and every `body: ` left in a flattened text (not already omitted) is cut to the end. **Python filter scope:** records logged on the listed loggers only — a child logger or another SDK logger (`opentelemetry.sdk._shared_internal`) is not masked (the SDK logs no server text there today); a traceback that needed masking is folded into the message and `exc_info` cleared, so `exc_info` readers (OTel `LoggingHandler` `exception.*`, error trackers) see no exception for that record. **Not covered (Go):** the Go SDK's own internal logger (`otel.SetLogger`, stdr on stderr) prints a malformed `OTEL_EXPORTER_OTLP_HEADERS` item or a value with a bad `%` escape at exporter `New()` (`otlp*/internal/envconfig/envconfig.go:166,181`, all four exporters) and an unparseable endpoint value (`parse url`) — the row "SDK's own log output of env values" above. Cases `export.http_error_reason_token_header_values_masked`, `export.grpc_error_token_header_values_masked`, `export.grpc_error_overlapping_header_values_masked`; the two error-text cases gain a body-only marker (`parity-body-marker`, never logged) and positive controls (the failure is logged: `400\|Bad Request`, `InvalidArgument\|INVALID_ARGUMENT`). *Amended 2026-11-05 (A29 final round, after two confirmation passes):* the masked values are **the union of the values captured when setup builds the exporters and the variables' current values** — "read again at each record" alone stopped covering what the exporters still send once the app deleted or rotated `*_HEADERS` (dev R2-M1); the cache is rebuilt when either changes (Go `captureHeaderValues` in `Setup`, Python `capture_header_values` in `setup_telemetry`, Node `captureHeaderValues` in `setup()`). Masking marks **every occurrence of every form, overlapping ones included, and replaces each marked run by one `<redacted>`** (dev R2-L1: two overlapping values left a tail with longest-first replacement; adjacent masked values now collapse into one `<redacted>`). A leading auth-scheme name (`Bearer`, `Basic`, `Digest`, `Negotiate`, ASCII case-insensitive) is not a part of its own (code-review L-b); the whole value still is. Node caches the forms on the header set (was: one RegExp per record). **Go:** `errors.As` fails for **every** typed error of the original chain, standard-library ones (`*url.Error`) included — only `errors.Is` and the gRPC status are preserved; an error whose gRPC status carries details is always wrapped, so the details never reach a handler even when no text changed (code-review L-a); the chain walk visits each pointer error once within a 256-level budget, and finds the gRPC status itself (stdlib `errors.As` never ends on a self-referencing chain), so a cyclic or shared chain is sanitized in linear time (dev R2-L5). | Go printed the whole response body of a failed OTLP/HTTP export to stderr through the SDK default handler (`log.Print`): a collector or proxy echoing the request put the header values in the log; Python 1.45 logged the gRPC status message verbatim |
| Path on a gRPC endpoint (owner decision 2026-11-05; **ruled 2026-11-05, task A29**; Deferred row "gRPC endpoint path warning") | When a signal's resolved protocol is `grpc` and the endpoint resolution **chose** (code `*Endpoint`, code generic, `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT`, `OTEL_EXPORTER_OTLP_ENDPOINT`; a schemeless value too) has a path other than empty or `/`, the path is ignored (the gRPC target is `host:port`, as before) and the helper warns **naming the variable only** (R8: never the value or the path), message `endpoint path is ignored by the gRPC exporter` (Go `otelhelper: …`, Python `[OtelHelper] <variable>: …`, Node sink record). Cadence: the other endpoint warnings' — once per variable per setup, so a generic variable serving three signals warns once and each per-signal variable warns once. A code value warns too: a path is ignored, not invalid, so it does not fail setup (R8's fail-fast is for unusable values). A value the resolution skipped (an invalid per-signal endpoint that fell back) does not warn. HTTP endpoints are unchanged (the path is the URL prefix, D1). Cases `export.grpc_endpoint_path_ignored_warned`, `export.grpc_per_signal_endpoint_path_ignored_warned`, `export.grpc_code_endpoint_path_ignored_warned`, `export.grpc_endpoint_root_path_not_warned` *Amended 2026-11-05 (A29 fix round):* cadence confirmed by the owner (once per variable per setup). Cases `export.grpc_schemeless_endpoint_path_ignored_warned`, `export.grpc_skipped_endpoint_path_not_warned`, `export.http_endpoint_path_not_warned`; the variable or option is matched on the warning line itself (`log` regex). The Go SDK's internal logger still prints a schemeless value it cannot parse (row "SDK's own log output of env values"). | Go (SDK otlpconfig `options.go:303` "URLPath is ignored by gRPC exporters"), Python (`opentelemetry-exporter-otlp-proto-grpc` `exporter.py:315-327` keeps `netloc` only) and Node dropped the path silently: `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://collector:4317/v1/traces` looked accepted |
| Prometheus exporter variables (owner decision 2026-11-05; **ruled 2026-11-05, task A29**; Deferred row "Prometheus exporter variables") | The helper honors the standard variables of the OTel spec "Prometheus Exporter" section (`specification/configuration/sdk-environment-variables.md`, status Development: `OTEL_EXPORTER_PROMETHEUS_HOST`, "Host used by the Prometheus exporter", default `"localhost"`, String; `OTEL_EXPORTER_PROMETHEUS_PORT`, "Port used by the Prometheus exporter", default `9464`, Integer; numeric values the implementation cannot parse SHOULD warn and be treated as not set; an empty value is unset) for the **standalone `/metrics` listener** (principle 6). **Port:** code (Go `WithPrometheusMetricsPort` / `WithoutMetricsListener`, Python `prometheus_metrics_port`, Node `prometheusMetricsPort`) > `OTEL_EXPORTER_PROMETHEUS_PORT` > `OTEL_HELPER_METRICS_PORT` > `9464`. Both variables use the row "Metrics port grammar" (`^\+?[0-9]+$`, [0, 65535], leading zeros allowed); **`0` = no standalone listener** on either (the helper's meaning, not an ephemeral port: a random port cannot be scraped — recorded deviation). An invalid `OTEL_EXPORTER_PROMETHEUS_PORT` warns once (`invalid port`, the variable and the truncated value) and resolution falls to the next level (`OTEL_HELPER_METRICS_PORT`, else 9464). `OTEL_HELPER_METRICS_PORT` stays supported, not deprecated; no warning when both are set. **Host:** `OTEL_EXPORTER_PROMETHEUS_HOST` sets the listener's bind address. Accepted, after the contract trim: an IPv4 literal (dotted quad, no leading zeros), an IPv6 literal with or without brackets and without a zone id, and `localhost` (ASCII case-insensitive), bound as `127.0.0.1`. `0.0.0.0` binds IPv4 only; `::` (or `[::]`) is the same as unset. **Unset: every interface** (dual-stack, else IPv4 — row "Metrics listener"), a **recorded deviation from the spec default `localhost`**: a loopback-only listener cannot be scraped from another pod, and the fallback exists for in-cluster scraping (ADR-007). Any other value — another host name (not resolved: names bind differently per runtime), `*`, a URL, a value with a port, a zone id — warns once (`invalid host`, the variable and the truncated value) and binds every interface. A valid address the host does not own fails like a busy port (Go: `Setup` error; Python: setup raises; Node: an error record, the mounted handler keeps working — design D-JS8). No code option for the host (backlog). **When the listener runs: unchanged** — the `prometheus` metrics exporter is active (no metrics OTLP endpoint and no `OTEL_METRICS_EXPORTER`, or `prometheus` listed in `OTEL_METRICS_EXPORTER` or code), metrics and the SDK are enabled, the resolved port is > 0 (Python: no foreign MeterProvider; Node: main thread). The two variables never select the exporter; they are parsed, and warned, at every setup as `OTEL_HELPER_METRICS_PORT` is. The mounted handlers are unaffected. Parity snapshot `prometheus_metrics_host` (kind `resolve`): `""` = every interface, else the literal without brackets, ASCII-lowercased (`localhost` → `127.0.0.1`). **.NET:** Phase C task C12 adopts this rule (superseding O10 (a), `specs/dotnet-otel-helper` note of 2026-11-05). Cases `metrics.port_prometheus_*`, `metrics.listener_prometheus_host_loopback` *Amended 2026-11-05 (A29 fix round):* **an invalid host fails open by design** (owner decision, confirmed): `OTEL_EXPORTER_PROMETHEUS_HOST` is set to restrict exposure, and a rejected value widens it to every interface; the warning says so in every language — `invalid host, not applied: the listener binds every interface, wider than a restriction (use an IP address or localhost)`. An echoed invalid host or port loses URL userinfo, query and fragment (obs L2). An IPv4-mapped address (`::ffff:a.b.c.d`, any spelling) binds as its IPv4 address in every language (Go `Unmap`, Python `ipv4_mapped`, Node WHATWG canonical form); only the all-zero IPv6 address is "every interface" (Python's `is_unspecified` also matched `::ffff:0.0.0.0`). Bind-failure hints and the Node worker/cluster notices name what set the port (`prometheus_metrics_port`/`prometheusMetricsPort`, `OTEL_EXPORTER_PROMETHEUS_PORT`, `OTEL_HELPER_METRICS_PORT`; the default → `OTEL_EXPORTER_PROMETHEUS_PORT`) and, when a host was set, `OTEL_EXPORTER_PROMETHEUS_HOST`. Python binds without `HTTPServer`'s reverse DNS (`getfqdn`) and its startup line names the host. Not cited: listener defaults of other SDKs (Node exporter, Java) as precedent for the unset-host deviation — not verified. The fixture `code` key `prometheus_metrics_port` is added. Cases `metrics.port_prometheus_code_beats_standard`, `_port_both_invalid`, `_host_ipv4_any`, `_host_ipv4_mapped`, `_host_leading_zeros_invalid`, `_host_bracketed_ipv4_invalid`, `_host_with_port_invalid`, `_host_name_invalid`, `_host_userinfo_not_echoed`. `metrics.listener_prometheus_host_loopback` cannot show that other addresses are refused (the runners connect to 127.0.0.1): the unit tests of each language carry that negative control. *Note 2026-11-11 (.NET task C12 fix round 1, coordinator decision): **.NET has no IPv6 bind.** The managed `HttpListener` refuses every IPv6 literal prefix, `[::]` included (measured on .NET 8.0.33 and 10.0.14), and binds every interface as IPv4 only. So .NET binds `::1` as `127.0.0.1` with one warning, `::`/`[::]` as every IPv4 interface with one warning, and any other IPv6 address not at all (one ERROR; never widened, never a failed start); the snapshot `prometheus_metrics_host` follows this row unchanged. The .NET listener routes a specific-host bind by the request's `Host` header, so `127.0.0.1` also registers `localhost` (answered for Go and .NET clients, which dial `::1` first; curl and Node.js, resolving with `AI_ADDRCONFIG` on a host whose only IPv6 address is `::1`, get 404 and must use `127.0.0.1`); any other IPv4 address answers only requests naming it. Case `metrics.listener_prometheus_host_ipv6_loopback` (the runner connects to `localhost`) passes in every language; `specs/dotnet-otel-helper` D-NET15.* | The contract ruled only `OTEL_HELPER_METRICS_PORT`: a standard variable set by an operator had no effect in Go, Python and Node (.NET read it from the exporter options, then the helper overrode it) |
| gRPC span names (A22 follow-up a; **ruled 2026-11-05, task A30**) | Every language names a gRPC CLIENT and SERVER span `<package.Service>/<Method>` — the full method without its leading `/`: semconv v1.43 names an RPC span `{rpc.method}` (`docs/rpc/rpc-spans.md:49-53`), and `rpc.method` is the fully-qualified method (`registry/attributes/rpc.md:17`); the pre-1.39 rule `{rpc.service}/{rpc.method}` gives the same name. Go: otelgrpc v0.72 already (`internal/parse.go` `ParseFullMethod`/`ParseFullMethodOld` return `fullMethod[1:]` in every `OTEL_SEMCONV_STABILITY_OPT_IN` mode, `stats_handler.go:110-123`). Python: contrib grpc 0.63b0–0.66b2 names spans by the full method (`_server.py:264`/`:247` `name=handler_call_details.method`, `_client.py:97`/`:91` `name=method`) and passes `rpc.system=grpc`, `rpc.service`, `rpc.method` as span-start attributes; `GrpcSpanNameProcessor` (on the helper's TracerProvider, before any exporting processor) renames in `on_start` a span named exactly `/<rpc.service>/<rpc.method>` with `rpc.system=grpc`; other spans are untouched. Node: instrumentation-grpc 0.300 names spans `grpc.` + the path without its leading `/` (`instrumentation.cjs:60, 158, 181`) and sets `rpc.*` after `startSpan`, so the helper binds instrumentation-grpc to a TracerProvider wrapper (`grpcNamingTracerProvider`) that starts each span as `<service>/<method>` (`grpcSemconvSpanName`: the `grpc.` prefix removed when the rest is `<service>/<method>`); the sampler, every processor and every exporter see the semconv name. **Health sampler:** every language matches the name prefix `grpc.health.v1.Health/` (Python with the leading `/` stripped); Node matched `grpc.grpc.health.v1.Health/` before. A user service in package `health.v1` (`health.v1.Health/Check`) is still not health. Attributes are unchanged (Python and Node keep the legacy `rpc.*`; README gap row). Under a foreign global TracerProvider Node still renames (the wrapper is on the instrumentation), Python does not (the processor is on the helper's provider). Case `grpc.server_span_name_semconv` (new snapshot field `server_span_name`). **Migration:** Python queries on `/pkg.Svc/Method` and Node queries on `grpc.pkg.Svc/Method` span names must use `pkg.Svc/Method` | Python `/pkg.Svc/Method`, Node `grpc.pkg.Svc/Method`, Go `pkg.Svc/Method` |
| HTTP opt-in metrics: `http.server.active_requests` and body sizes (A22 follow-ups b and c; owner question opened 2026-11-05; **ruled 2026-11-06, owner Q1 (b), task A30**) | By default every language records **only `http.server.request.duration` and `http.client.request.duration`** — the two metrics semconv v1.43 recommends (`docs/http/http-metrics.md:60-62`, `:569-571`). The opt-in set — `http.server.active_requests` (`:204-206`), `http.client.active_requests` (`:1012-1016`), `http.{server,client}.{request,response}.body.size` (`:283-285`, `:425-427`, `:692-694`, `:813-815`) and the old-generation `http.{server,client}.{request,response}.size` — is switched on **together** by one helper switch: **`OTEL_HELPER_HTTP_OPT_IN_METRICS`** (boolean, the D1 "Boolean env value" grammar: ASCII case-insensitive `true`, anything else false with a warning) and the code option (Go `WithHTTPOptInMetrics(bool)` / `Options.HTTPOptInMetrics`, Python `TelemetryOptions.http_opt_in_metrics`, Node `httpOptInMetrics`), code > env > `false`. **Name by principle 6:** neither the OTel SDK environment spec nor semconv defines a variable for opt-in metrics (`OTEL_SEMCONV_STABILITY_OPT_IN` selects convention generations, not optional instruments), so a helper variable plus a code option. The names are dropped from **every scope** by an SDK view (Go `httpOptInMetricsView`; Python `HTTP_OPT_IN_METRICS` `View(DropAggregation)`), after `OTEL_HELPER_DISABLED_METRICS` (a disabled pattern still drops a switched-on metric); an application instrument with one of these semconv names is dropped too. What the switch brings back is what upstream records: Go otelhttp v0.72 the server request/response body sizes and the client request body size, **no active requests** (`internal/semconv/server.go:40-55`, `client.go:28,36`; semconv `httpconv.NewServerActiveRequests` exists, `httpconv/metric.go:1276`, otelhttp does not use it — `skip:no-upstream-go-otelhttp-active-requests`); Python contrib active requests and body sizes; Node instrumentation-http 0.300 **nothing** (only the durations, `http.cjs:24, 45`): Node accepts the switch (`Resolved.httpOptInMetrics`) with no effect — `skip:no-upstream-node-http-opt-in-metrics`, README gap row. New snapshot field `resolve.http_opt_in_metrics` and code key `http_opt_in_metrics`; cases `http.opt_in_metrics_*`. **Migration:** Go and Python services lose the body-size series (and Python `http.server.active_requests`) until they set `OTEL_HELPER_HTTP_OPT_IN_METRICS=true` *Amended 2026-11-08 (reviews obs M3, M4, code-review L6, obs L8):* the views are **scoped to the contrib instrumentations**, so an application's own instrument of one of these names is kept: Go `inst.Scope.Name` under `go.opentelemetry.io/contrib/instrumentation/`; Python one `View` per name and per scope the helper installs (`opentelemetry.instrumentation.{asgi,fastapi,requests,httpx}`; a `View` matches one scope name exactly, so another contrib instrumentation added by the app keeps its opt-in series). This replaces the "every scope" text above. The list also holds `http.client.open_connections` and `http.client.connection.duration` (semconv opt-in, `:934-936`, `:977-981`; recorded today only by .NET's `System.Net.Http` meter, which Phase C must also filter, with its `http.client.request.time_in_queue`). .NET records no body sizes in either meter (ASP.NET Core `Microsoft.AspNetCore.Hosting`, `System.Net.Http`, docs read 2026-11-08), so `http.opt_in_metrics_scrape_body_size_on` is `skip:no-upstream-dotnet-http-body-size`. Node logs one INFO line and Go one INFO line when the switch is on and upstream has less to give. Go resolves the variable only when no option set the field (`Options.HTTPOptInMetrics=true` from a custom `Option` is kept). *Recorded 2026-11-08 (confirmation LOW, consumer run L4):* "every language records only the durations" holds for the instrumentation the helper installs; the Python scope list is closed (asgi, fastapi, requests, httpx). With the switch on Python records no client body sizes. | Go, Python and Node recorded different HTTP metric sets |
| Redis legacy keys in dup mode (Node design D-JS14, Q4 2026-11-03; **ruled 2026-11-05, task A30**) | In the legacy-keys mode (`OTEL_SEMCONV_STABILITY_OPT_IN` without `database`, or with `database/dup` — the helper default) Node `-redis` writes the legacy `db.statement` next to `db.query.text`, the same sanitized text (`SET ? ?`), as Python contrib redis does in `database/dup` (`util.py` `_set_db_statement`); semconv dup mode emits both generations. Core `dbTracerProvider` option `legacyStatement`, applied to the span-start attributes (both contribs set `db.query.text` there: instrumentation-ioredis 0.72 `instrumentation.cjs:78`, instrumentation-redis 0.72 `v4-v5/instrumentation.cjs:243`). *Extended 2026-11-06 (coordinator decision Q5, revertible by the owner):* `-sql` writes it too (instrumentation-pg sets `db.query.text` after start, `utils.cjs:99`, so the copy also runs on `setAttribute`/`setAttributes`; mysql2 at start), matching Python contrib's dup mode. Still recorded differences: Python's other legacy-only Redis keys (`db.redis.database_index`), Go records no statement at all (`WithDBStatement(false)`). Supersedes the Q4 "kept" ruling for `db.statement` only | Node copied only `db.system` in dup mode |
| OTLP export redirects (owner decision 2026-11-10, from .NET task C8; **task A31**) | An OTLP export answered with any `3xx` is a **failed export**: the helper never follows a redirect, on either protocol, and writes a loud diagnostic (ERROR) once per signal and status code naming both — never the `Location` value, which may carry credentials. Headers and credentials must never travel to another host. Case `export.http_redirect_refused_warned` (an `http/protobuf` endpoint answering 307 with a `Location` carrying a token) | Owner decision. OpenTelemetry .NET 1.20.1 already refuses redirects in the exporter's own client (upstream #7958, OTLP CHANGELOG `1.20.1-rc.1`), and the .NET helper's client does so loudly since C8. Today Go and Python follow 307/308 (net/http, urllib3/requests; Go also forwards the custom OTLP headers to the new host); Node fails the export but writes no helper line. Until A31 lands those three languages carry `xfail:A31` *Amended 2026-11-10 (.NET C8 fix round 2, observability and code-review):* (1) **Shared wording** (as A29): the helper's line contains the fragment `redirects are not followed` and the fields `signal=<signal>` and `status=<code>`, in that order, on the same line; .NET writes `otelhelper: ERROR the OTLP endpoint for traces answered HTTP 307 (a redirect); redirects are not followed, so these traces are not exported: configure the final endpoint URL signal=traces status=307`. (2) **Both protocols**: on gRPC the rule applies when the HTTP/2 response status is 3xx. (3) **Once** means once per process in Go, Python and Node.js, once per container in .NET (D-NET7 (n), the diagnostics sink). (4) Node.js evidence: `@opentelemetry/otlp-exporter-base` 0.300.0 `dist/platform/node/transport/http-transport-utils.cjs` sends with plain `http`/`https` and resolves any status above 299 that is not 429/502/503/504 as a non-retryable failure (checked 2026-11-10 in the repo's `node_modules`); for Node.js, A31 is only the helper ERROR line. *Amended 2026-11-18 (task A31 done):* (5) **Go** passes its own `http.Client` to the three OTLP/HTTP exporters (`WithHTTPClient`): `CheckRedirect` returns `http.ErrUseLastResponse`, the transport repeats the SDK default client of v1.47.0 (proxy from the environment, the SDK dial, idle and TLS-handshake timeouts, HTTP/2), with the helper-resolved TLS configuration and the export timeout as client timeout (that option replaces the SDK client and its timeout and TLS options); a wrapping `RoundTripper` writes the line. (6) **Python** passes a `requests.Session` (`session=`) whose `get_redirect_target` returns nothing, with a response hook writing the line on `staffops_otel_helper.export`; a credential-provider session (`OTEL_PYTHON_EXPORTER_OTLP_HTTP[_<SIGNAL>]_CREDENTIAL_PROVIDER`) is loaded by the SDK loader and refused the same way. Correction to the evidence above: exporter 1.42 follows a 307/308 (`session.post` with redirects allowed), but 1.45 already sends with `allow_redirects=False` (`opentelemetry/exporter/http/transport/_requests.py`), silently. (7) **Node.js** wraps each OTLP/HTTP exporter's `export` and writes the line when the result error is an `OTLPExporterError` with a `3xx` `code`. (8) **gRPC, not done in Go, Python and Node.js:** none of them follows a redirect on gRPC (the export fails with the SDK's own error), but they write no helper line for an HTTP/2 `3xx`, unlike .NET; amendment (2) is met by .NET only, no parity case covers it. (9) **Python export result:** the exporter reports a refused redirect to the processor as SUCCESS on both bounds — 1.42 checks requests' `Response.ok` (status < 400; `trace_exporter/__init__.py:203`, metrics `:281`, logs `:210`), 1.45.2 counts `200 <= status < 400` as success (`opentelemetry/exporter/otlp/common/http.py:203`); measured 2026-11-18 on all three signals. The export is still not followed and the helper ERROR is written, which is what the parity case asserts. Upstream behavior; the helper does not change it. *Corrected 2026-11-18 (A31 review round: observability refuter, code-review, dev repro):* (10) **Supersedes (9).** Counting a refused redirect as SUCCESS contradicts this row (a `3xx` is a failed export) and made the SDK self-metrics (`OTEL_PYTHON_SDK_INTERNAL_METRICS_ENABLED`) record the lost batch as exported. The Python response hook now also closes the response unread and raises a helper subclass of `requests.exceptions.RequestException` (`_redirect_refused_error`, not a connection error or timeout) whose text names only the signal and status: 1.42 catches `RequestException` in `export()` and retries only a `ConnectionError`; 1.45 turns it into a transport error and retries only its connection-error types. Both bounds return FAILURE without a retry and write their own export error (`Failed to export … batch code: None, reason: OTLP export answered HTTP 307, a redirect; not followed (signal=traces status=307)`) for every refused batch (the logs exporter's own errors pass through the SDK `DuplicateFilter`: one per message template per 20-second window, both bounds). A credential-provider loader that returns no session gets a plain refusing session; a missing private loader warns once (variable name only) and leaves that provider's session to the SDK, since a plain session would drop its credentials. (11) **Response body (Go, Node.js):** Go's reporting `RoundTripper` of (5) hands the exporter the `3xx` response with an empty body (at most 64 KiB read and discarded; the SDK copies a body into its export error) and forwards `CloseIdleConnections`; Node.js: the wrapper of (7) also replaces the error's `data` (the raw `3xx` body, where redirectors often repeat the `Location`) with the diag form `<response body omitted: N characters>` before the processor, `shutdown()`'s `AggregateError` or a logger sees it. (12) **gRPC:** the scope of (2) and (8) for Go, Python and Node.js moved to task A51; case `export.grpc_redirect_status_warned`, `xfail:A51` (.NET `pass`, measured 2026-11-18: `ParityTests` with `PARITY_ONLY`, 7/7, receiver built from this branch's fakeotlp). *Amended 2026-12-09 (task A51, implemented, review open):* (13) **gRPC line in Go, Python and Node.js.** Each gRPC exporter turns an HTTP/2 `3xx` answer without a gRPC content type into a status of its own, code `UNKNOWN`, never followed, not retried; the helper reads that status where the exporter's call returns and writes the line of (1) once per process, signal and status, with the export still failing as before. The status text names only the HTTP status, never the `Location`. **Go** (grpc-go v1.85.0 `internal/transport/http2_client.go` `operateHeaders`: `unexpected HTTP status code received from server: 307 (Temporary Redirect)`, optionally followed by `; malformed header: missing HTTP content-type`; a `3xx` is not in `HTTPStatusConvTab`, so `codes.Unknown`): a unary client interceptor per signal (`grpcRedirectInterceptor`, `go/redirect.go`), passed in the one `WithDialOption` of each OTLP/gRPC exporter (each `WithDialOption` call replaces the dial options of the last, `otlptracegrpc`/`otlpmetricgrpc` v1.48.0, `otlploggrpc` v0.24.0, so the identity-compressor option of `none` moves into the same call). grpc-go also appends up to 1024 bytes of the non-gRPC response body to that status message (`internal/transport/client_stream.go` `finalizeNonGRPCStatus`: `"%s\ndata: %q"`), and a redirector's body usually repeats the `Location`, userinfo and token included: the A29 sanitizer (`go/errorhandler.go` `dropGRPCData`) replaces each such quoted body by `<response body omitted: N bytes>` at every level of the chain and in the rebuilt status, so neither the helper's SDK error line nor an application handler sees it (found in the A51 review; it predates A51). **Python** (grpcio C-core, measured 2026-12-09 on grpcio 1.63.2 with exporter 1.42.0, 1.66.2 with 1.42.0 and 1.86.0 with 1.45: `StatusCode.UNKNOWN`, details `Received http2 header with status: 307`): the exporters (1.42 to 1.46, the helper's range `<1.47`; 1.46.0 checked in review) build their stub as `self._client = self._stub(self._channel)` at construction and again on reconnect; the helper wraps `_stub` and replaces the built `_client` with a stub whose `Export` writes the line and raises the same `RpcError` (`_exporters._report_grpc_redirects`); another exporter layout leaves the exporter as it is and warns once per signal (task A70 rule). **Node.js** (`@grpc/grpc-js` 1.14.7 `subchannel-call.js` `mapHttpStatusCode`: code 2 `UNKNOWN` for a `3xx`, details `Received HTTP status code 307`; `@opentelemetry/otlp-grpc-exporter-base` 0.300.0 passes that `ServiceError` to the export result as is): the A31 export wrapper of (7) also wraps the three OTLP/gRPC exporters and reads `code === 2` with those details (`grpcRedirectStatus`); the gRPC error has no response body, so (11) does not apply. Not a redirect, and no line: `UNAVAILABLE` (a refused connection, or an HTTP 429/502/503/504), any other status code, any `UNKNOWN` whose text is not exactly that form. Case `export.grpc_redirect_status_warned` passes in the four languages. |

### Decision D1.a: keep the port-4318 → `http/protobuf` inference

**Choice**: with no protocol configured and endpoint port exactly 4318, select
`http/protobuf` and log it once at INFO.

**Justification, strongest first**:
1. 4318 is the IANA-registered OTLP/HTTP port; gRPC on 4318 always fails, so
   the inference cannot pick a working config over a broken one.
2. Shipped in 0.2.0; consumers already rely on it.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| Not in the OTel spec | Only fires on an unambiguous port; logged |

**When this decision would be wrong**: a consumer runs gRPC on 4318 behind a proxy.
**Reversal action**: document `OTEL_EXPORTER_OTLP_PROTOCOL=grpc` (already wins).
**Alternatives rejected**: drop inference (breaks 0.2.0 users); default
`http/protobuf` as the spec suggests (breaks every in-cluster gRPC collector on
4317). Note: the Go SDK has no protocol default (chosen by package) and Python's
`otlp` exporter entry point maps to gRPC — the helper's `grpc` default matches
the current behavior of both, not "most SDKs" (unmeasured beyond these two).

### Decision D1.b: portless gRPC URLs keep 4317 (reversed)

> **Reversed 2026-10-27.** First version: "scheme default in 0.3.0, `http://otel-collector` → 80".
> Wrong on the fact (gRPC dials 443) and on the policy (silent breakage).

**Choice**: `http/protobuf` + URL without port → scheme default (443/80) via
the SDK. `grpc` + URL without port → the helper adds **:4317** and warns
"set an explicit port".

**Justification, strongest first**:
1. gRPC has no scheme-default port: both SDKs dial 443 regardless of scheme, so
   `http://otel-collector` (common in-cluster) would go to **443 plaintext** and
   fail — a silent loss of telemetry (principle 8).
2. 4317 is the IANA OTLP/gRPC port and today's behavior: no consumer breaks.
3. For HTTP the scheme default is the SDK's spec behavior and fixes the real
   bug (`https://vendor` → `:4317`).

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| Another helper-owned shim against ADR-001's guiding rule | One line, fixture-covered, warned |
| gRPC behind a 443 ingress needs `:443` explicitly | Warning says so; explicit is correct |

**When this decision would be wrong**: consumers commonly point gRPC at
`https://<ingress>` expecting 443.
**Reversal action**: drop the shim (SDK behavior = 443), keep the warning.
**Alternatives rejected**: scheme default for gRPC (443 plaintext breakage);
warn in 0.3 / flip in 0.4 (no flip is planned now).

### Decision D1.c: TLS conflicts are normalized — scheme wins (revised)

> **Revised 2026-10-27.** First version only warned and accepted per-language
> SDK behavior. Validation showed both SDKs violate the spec rule, in
> different directions, so "accept" meant shipping a parity break.

**Choice**: when `OTEL_EXPORTER_OTLP[_<SIGNAL>]_INSECURE` contradicts the URL
scheme, the helper resolves that signal per spec (the scheme wins), passes
explicit consistent options for **that signal only** (Go: `WithEndpointURL`
+ `WithInsecure`/TLS default; Python: `endpoint=` + `insecure=`), and warns.
Non-conflicting configs stay with the SDK (ADR-001). Also warn when
`OTEL_EXPORTER_OTLP_CERTIFICATE` is set with a plaintext endpoint.

**Justification, strongest first**:
1. Spec: `http`/`https` schemes "take precedence over the insecure
   configuration setting"; `INSECURE` applies only to schemeless gRPC
   endpoints ([exporter.md](https://github.com/open-telemetry/opentelemetry-specification/blob/main/specification/protocol/exporter.md)).
2. Measured (dev prototype, otel-go v1.47, Python 1.42/1.45):

   | Combination | Go gRPC | Go HTTP | Py gRPC | Py HTTP |
   |---|---|---|---|---|
   | `https://` + `INSECURE=true` | plaintext ✗ | plaintext ✗ | TLS | TLS |
   | `http://` + `INSECURE=false` | TLS ✗ | TLS ✗ | TLS ✗ | plaintext |

   With scheme and `INSECURE` consistent, all four exporters agree.
3. Detection is a URL parse plus a comparison; the override is per signal, so
   per-signal env handling for other signals is untouched.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| A fourth helper-owned shim | Only on conflicting (misconfigured) input; warned; fixture-covered by `export` TLS cases |
| Go: `CERTIFICATE` + `http://` fails at exporter `New()` (`insecure HTTP endpoint cannot use TLS client configuration`) | Warned before construction; the config is contradictory |

Corollary (A3, 2026-10-28): `OTEL_EXPORTER_OTLP_CERTIFICATE` with a plaintext
`http://` endpoint under `http/protobuf` makes the Go SDK's `New()` fail
(`insecure HTTP endpoint cannot use TLS client configuration`). The helper
drops the TLS client config for that signal and warns, so env-only config
never fails setup (R8) — Python's HTTP exporter already ignores the cert there.

**When this decision would be wrong**: upstream fixes the SDKs (file issues:
opentelemetry-go, opentelemetry-python). **Reversal action**: delete the shim
once both SDK versions in range comply; keep the fixture cases.
**Alternatives rejected**: warn only (parity break); helper parses every
endpoint/TLS env var (re-implements the SDK, against ADR-001).

### Decision D1.d: helper default compression `gzip`

**Choice**: when neither code nor `OTEL_EXPORTER_OTLP[_<SIGNAL>]_COMPRESSION`
set compression, pass `gzip` — in Go and Python alike.
**Justification**: Go forces gzip today (`tracing.go:49,61`, `metrics.go:92`);
deferring to the SDK default (`none`) would silently raise egress; Python
never set it, so this also closes a parity gap. Same pattern as the helper's
30 s export interval.
**Trade-offs**: CPU cost of gzip on the app — negligible relative to egress.
**When wrong**: a Collector receiver without gzip support. **Reversal action**:
`OTEL_EXPORTER_OTLP_COMPRESSION=none`.
**Alternatives rejected**: SDK default `none` (egress regression for Go users).

Python corollary (A3, 2026-10-28): the Python gRPC exporters (1.42 and 1.45)
raise `InvalidCompressionValueException` on the spec value
`OTEL_EXPORTER_OTLP_COMPRESSION=none` (their map only has `gzip`), so the
Python helper always resolves compression itself and passes `compression=`
explicitly. The Go trace/metric gRPC exporters reject a `"none"` compressor
via `otel.Handle`, so the Go helper translates `none` into "no compressor option".

### Decision D1.e: Python timeout env is converted from milliseconds

**Choice**: in Python, when `OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT` is set and
no code value overrides it, the helper reads it as **milliseconds** (spec),
converts to seconds and passes `timeout=` explicitly for that signal.

**Justification, strongest first**:
1. Spec: the OTLP timeout env vars are in milliseconds (default `10000`).
   Python sdk 1.42/1.45 parse them as seconds —
   `float(environ.get(OTEL_EXPORTER_OTLP_TIMEOUT, 10))`
   (`exporter/otlp/proto/grpc/exporter.py:354` in 1.42, `:325` in 1.45; per
   signal `trace_exporter/__init__.py:113-115`) — so `500` becomes 500 s.
2. Same pattern as D1.c: where an SDK violates the spec, the helper owns that
   one input; Go already behaves per spec once G10 lands.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| Behavior differs from a bare Python SDK with the same env | The bare SDK is the non-compliant one; documented |
| Consumers who set seconds intentionally (e.g. `10`) get 10 ms | Migration note; values < 100 log a warning ("looks like seconds") |

**When this decision would be wrong**: upstream changes the unit.
**Reversal action**: drop the shim once every SDK version in range parses
milliseconds (file an opentelemetry-python issue; keep the fixture cases).
**Alternatives rejected**: document as a parity gap (silent 1000× timeout
difference across languages); follow the SDK (contradicts the spec).

Corollary (A3, 2026-10-28): the Python gRPC exporters parse
`OTEL_EXPORTER_OTLP_<SIGNAL>_TIMEOUT` with an unconditional `float()` even when
`timeout=` is passed, so a garbage value crashes construction. The helper hides
that variable from `os.environ` only while constructing the exporter and
restores it immediately (warned as an unparseable env value, R8).

### Amendment 2026-12-09 — a bound on exported URL queries (task A69)

*Amends the D1 row "URL query redaction" (A28, A30) and `specs/semconv-v1.45`
SV-D14 item 3. Not reviewed yet.* Redaction makes a short value longer: `sig=&`
became `sig=REDACTED&` in Go and Python, ASP.NET Core writes `a=Redacted&` for
`a=&`, and Node.js percent-encodes the query again. A client chooses the query,
and a proxy forwards it. The measurements are in the A69 row of `tasks.md`: exports above a
receiver's 4 MiB limit, refused together with unrelated spans.

**Choice.** In every language the query in `url.full` and `url.query`, and in
the older `http.url` and `http.target` where they are written, has at most
**2048 bytes** of UTF-8, without its `?`. One rule, applied to the text that the
language exports today:

1. The query is read part by part, split at `&` only. Each part is rewritten as
   before (Go server: names only; Go client, Python, Node.js: the ten names; .NET:
   the upstream text, then the ten names).
2. A result that fits is written whole.
3. At the first part that does not fit the reading stops. The result is the
   parts that leave room for a closing `&REDACTED`, and then that closing part.

So a query whose redacted form has at most 2048 bytes is exported as before, byte
for byte (Node.js `fetch`: a query without a listed name in its first 2048 raw bytes
is taken as written); a cut is only ever between two parameters, never inside a value, a
percent escape or a character; and the rule gives its own output back when it
runs twice (.NET runs it in the processor and in the exporter, Python at the start
and on a later write). Go's server rule reserved the closing room in every case;
it now follows this text, which differs only for results of 2040 to 2048 bytes.

A **fragment** in `url.full` (.NET: `http.url` too) longer than 2048 bytes becomes
`#REDACTED`. A raw `#` in a received query turns the rest into a fragment when a
proxy builds a URL from it, so without this the bound could be passed by.

**Work.** Each part gives at least one byte of output, so at most 2050 parts are
rewritten. What is left is linear passes over the text in the instrumentation.
Node.js needs two more rules:

- a repeated listed name is written once (as `URLSearchParams.set` did) and gives
  no output, so at most 2049 parts are read whatever they give;
- `URLSearchParams`, which instrumentation-http runs on every query, takes
  quadratic time for names without `=` on Node.js 24 and 26 (measured 2026-12-09:
  1 MB of `a&` 4.5 s on 26, 29 ms on 22.15.0). For a raw query above 2048 bytes
  the helper computes the attribute itself and hands instrumentation-http the URL
  without its query while it collects the attributes: the span hooks
  (`startIncomingSpanHook`, `startOutgoingSpanHook`) take the query away, and the
  tracer that starts the span, which the instrumentation calls in the same
  synchronous step, puts it back before anything else. The handler, samplers and
  processors never run in between. A shorter query takes the path of today. If
  the bound fails there, the query is put back first, the span starts with the
  attributes the instrumentation wrote, and one diagnostics line names the error's type.

**The Node.js text differs.** Node.js writes what `URLSearchParams` gives once a
listed name is present (instrumentation-http on every server and `node:http`
client query; the helper for `fetch`), so five inputs come out unlike Go, Python
and .NET (measured 2026-12-09 on 48 hostile queries, independent review):

| Input | Node.js | Go, Python, .NET |
|---|---|---|
| a listed name without `=`: `sig&a=1` | `sig=REDACTED&a=1` | `sig&a=1` |
| a percent-encoded listed name: `%73ig=x` | `sig=REDACTED` | `%73ig=REDACTED` |
| a raw `#` in the query: `a=1#frag&sig=x` | `a=1%23frag&sig=REDACTED` | `a=1#frag&sig=REDACTED` |
| `sig=&` repeated | `sig=REDACTED` once | `sig=REDACTED` each time, up to the bound |
| a listed name repeated: `sig=1&sig=2&sig=3` | `sig=REDACTED` | `sig=REDACTED&sig=REDACTED&sig=REDACTED` |

No value leaks in any of them; the bound holds in all. Not changed: the Node.js
text is that of 0.3.0-rc.2, and making it equal would rewrite every Node.js query.

| Language | Where |
|---|---|
| Go | `urlredact.go` `boundQuery`, used by the server and the client rule |
| Python | `_url_redaction.py` `redact_query`, for every attribute of the processor |
| Node.js | `url-query.ts`: start attributes of instrumentation-http in the A37 tracer, `fetch` in the undici hook |
| .NET | `UrlQueryRedaction`, in the sanitizing processor and again in the helper's exporters, so after upstream's rewrite |

**Justification.** The limit and the cut of SV-D14 were reviewed and measured;
one number in four languages can be documented and tested once. `REDACTED` as the
closing part says that something was left out with the text readers already know.

**Trade-offs.** A legitimate query whose redacted form is longer than 2048 bytes loses its
last parameters on the span (Python, Node.js, Go client: before, whole). The
path is not bounded: redaction does not make it longer, and the server's own limit
on the request applies (by default about 1 MB in Go, 16 KiB in Node.js, 8 KiB in
Kestrel; in Python it depends on the ASGI server). Spans of an application's own instrumentation are covered
where the redaction already covered them, and only there.

**When it would be wrong.** A consumer searches traces by a parameter that comes
late in a long query; a receiver accepts less than the batches this still allows
(512 spans of 2 KiB each are about 1 MiB, unless an application raises the batch size).

**Reversal action.** Remove the length check in the function named in the table;
the per-part rewriting stays. Node.js: also remove the two hooks.

**Alternatives.** The SDK's `OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT`: rejected, it
cuts in the middle of a value or an escape, applies to every attribute, and runs
after the work is done. Dropping a long query: rejected, the parameters that fit are useful.
A longer limit for clients: rejected, no reason was found for two numbers. In
Node.js, an empty redaction list for instrumentation-http and the helper's own rule
after it: rejected, the instrumentation still parses the query.

**Tests.** Per language: the bound for hostile parts at 1 MB, every length around
the cut, whole parts only, the same text for a result that fits, twice the same,
fragments, multi-byte text, a time limit on 1 MB; real requests (server and
client); parity case `http.server_url_query_bounded`.

### Amendment 2026-12-09 — a bound on exported URL paths (task A71, part 2)

*Amends the amendment above ("The path is not bounded") and the D1 row "URL query
redaction". Implemented, review open.* A client chooses the path as it chooses the
query; the server's own limit on the request line (about 1 MB in Go, 16 KiB in
Node.js, 8 KiB in Kestrel) is what reaches the span today.

**Choice.** In every language the path in `url.full`, `url.path`, and in the older
`http.url` and `http.target` where they are written, has at most **2048 bytes** of
UTF-8 — the number of the query bound, for the same reasons and so that one number is
documented and tested. The path is what lies between the authority (`scheme://host:port`)
and the first `?` or `#` (`url.full`, `http.url`), the whole value (`url.path`), or what
comes before the first `?` (`http.target`). One rule:

1. A path of at most 2048 bytes is written as it is, byte for byte.
2. A longer path keeps its longest prefix that ends just before a `/` and leaves room
   for a closing `/REDACTED` within the 2048 bytes, and then that closing part. A path
   that has no such `/` (one segment longer than the bound) becomes `/REDACTED`
   (`REDACTED` when it did not start with `/`).

So the cut is only ever between two segments, never inside a segment, a percent escape
or a character; the result gives itself back when the rule runs twice; the scheme, the
authority, the query (bounded and redacted by A69) and the fragment are written as
before, so nothing that A28, A69 or A70 masked comes back. The rule runs on the text the
language exports (after upstream's encoding), in the same functions as the query bound.
`http.route` and the span name are taken by the instrumentation from the route, not from
these attributes: the cut changes neither.

*Review corrections (same date).* A scheme is recognised only at the start of a value
(`[A-Za-z][A-Za-z0-9+.-]*://`), and `http.target` is never read as a URL: a `://` further in
is part of the path (M1: `"/" + "a/"*3000 + "x://h/y"` passed the bound in Python and .NET).
The fail-closed values of A70 bound their path too: a path above 2048 bytes is `/REDACTED`
(Python `_closed_attribute`, `_close_start`, which now also writes `url.path`; Node.js
`closedUrl` and `closedAttributes`, which now also closes `http.url`, `http.target` and
`url.path`) (L1). **The text differs by language (L3):** the cut runs on the value each
language exports, so one request can be cut at different segments: Go `url.path` and Python
`url.path` are decoded (`%2F` is a `/`), Node.js keeps the raw request text, ASP.NET Core
decodes all but `%2F`. **Order (L2):** Go bounds the server's start attributes before the
sampler; Python and .NET bound in a span processor or exporter, after the sampler, and Go
sets the client `url.full` after `Start`: a custom sampler that reads these attributes sees
the unbounded values there.

| Language | Where |
|---|---|
| Go | `urlredact.go` `boundPath`: the server start attributes (`url.path`, with the query rule) and the client `url.full` |
| Python | `_url_redaction.py` `bound_path`, for `url.full`, `url.path`, `http.url` and `http.target` of the processor, at start and on later writes |
| Node.js | `url-query.ts` `boundPath`: start attributes of instrumentation-http in the A37 tracer (`url.full`, `url.path`, `http.url`, `http.target`), `fetch` in the undici hook |
| .NET | `UrlQueryRedaction.BoundPath`, in the sanitizing processor and the helper's exporters (`url.full`, `http.url`, `url.path`, `http.target`) |

**Justification.** 2048 bytes holds every route of an ordinary API with room to spare;
a path above it is a value the client chose (a scanner, an encoded payload). Cutting
between segments as the query cuts between parameters keeps the segments that fit
readable and never writes half of an identifier or a token. `REDACTED` as the closing
part says that something was left out with the word the query already uses.

**Trade-offs.** A legitimate path above 2048 bytes loses its last segments on the span.
With the query and fragment bounds, `url.full` is at most about 6 KiB plus the authority.

**When it would be wrong.** A consumer searches traces by the end of very long paths.

**Reversal action.** Remove the `boundPath` calls named in the table.

**Alternatives.** `OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT`: rejected for the reasons of
the query bound. A cut at the byte limit (inside a segment): rejected, it writes part of
an identifier and needs its own escape and UTF-8 rules. A different number: no reason
was found for a second one.

**Tests.** Per language: a path that fits is unchanged, every length around the cut,
whole segments only, one long segment, multi-byte and percent-encoded segments, twice the
same, the query and fragment unchanged next to a cut path, a time limit on 1 MB; real
requests (server and client) whose span name and `http.route` stay; parity case
`http.server_url_path_bounded`.

---

## D2 — Parity fixture ([ADR-008](../decisions/ADR-008-shared-parity-fixture.md))

```json
{
  "cases": [
    {
      "id": "endpoint.https_no_port_http",
      "kind": "export",
      "env": {"OTEL_EXPORTER_OTLP_ENDPOINT": "https://{receiver}",
              "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
              "OTEL_EXPORTER_OTLP_CERTIFICATE": "{receiver_ca}"},
      "code": {},
      "expect": {"received": {"traces": {"port": 443, "path": "/v1/traces"}}},
      "status": {"go": "xfail:A3", "python": "xfail:A3",
                 "dotnet": "xfail:phase-c", "nodejs": "skip:phase-b"}
    }
  ]
}
```

- `kind`:
  - `resolve` — snapshot of **decisions the helper owns** only:
    `service_name`, `environment`, `service_instance_id_source`,
    `otlp_signals[]`, `protocol{signal}`, `endpoint_source{signal: code|env|none}`,
    `code_endpoint_url{signal}` (only URLs the helper itself passed),
    `sampler{type,ratio}`, `metric_exporters`, `compression`, `log_level`,
    `warnings[]`.
  - `export` — fake OTLP receiver asserts proto/TLS/port/path of what was
    actually received. **Final URLs and TLS are asserted only here.** Receiver:
    one small Go binary (`testing/fakeotlp/`, run as a `docker compose`
    service) — every port accepts gRPC and HTTP (dispatch on
    `content-type: application/grpc`, h2c for plaintext), generates a test CA
    at startup (`/out/ca.pem`), binds 80/443 as non-root (Docker
    `ip_unprivileged_port_start=0`), and exposes `GET/DELETE :8888/requests`.
    Assert on the recorded port, not `Host` (Python HTTP omits the port).
    Prototyped: 132 lines; Go and Python exporters recorded all four modes.
    Plus unit tests of the helper's pure resolution functions (upstream's
    two-layer pattern: config-struct tests + mock collector).
  - `sampler`, `http_server` / `grpc_server` (health: span + metric
    assertions), `metrics_scrape`, `logging`.
- `code` keys are snake_case; each runner maps them to its API.
- `expect` operators: exact value, `{"prefix": …}`, `{"regex": …}`,
  `{"absent": true}`; `error: "<substring>"` = code-level failure;
  `warning: "<substring>"` = env value warned and ignored.
- `status`: `pass` | `xfail:<task-or-phase>` | `skip:<reason>`; strict — an
  `xfail` that passes fails the build. A1 lands the fixture describing today's
  behavior; target cases carry `xfail:<task>` until that task flips them.
- Runners: Go `go/parity_test.go`; Python `python/tests/test_parity.py` (one
  subprocess per case — OTel globals are set-once). Docker test commands mount
  the repo root.
- Adapters read helper-owned state only; never private SDK fields, never a
  re-derivation of SDK resolution.

---

## D3 — Sampler → [ADR-002](../decisions/ADR-002-parentbased-sampler.md)

Ownership (A4, 2026-10-28; numeric grammar unified after validation): both
helpers parse `OTEL_TRACES_SAMPLER`/`_ARG` themselves; `_ARG` and the deprecated
`OTEL_HELPER_SAMPLE_RATIO` use the same plain-decimal grammar as timeouts
(`^[0-9]+(\.[0-9]+)?$`, no hex/sign/exponent/full-width digits), NaN rejected,
out-of-range values warn; spec-listed but unsupported names (`jaeger_remote`,
`parentbased_jaeger_remote`, `xray`) warn "unsupported by this helper". Both helpers parse (ADR-001 owned-inputs list): six spec names, case-insensitive,
trimmed; unknown name → warn + default; invalid/out-of-range/NaN `_ARG` → warn +
1.0; one `build_sampler`/`buildSampler` function returns the sampler so the D5
health wrapper can wrap it. P17 ("no `_internal` imports") applies to the
package, not to test fixtures.

*(Superseded by the Ownership paragraph above — kept for history:)* Implementation note: the Python SDK already defaults to `parentbased_always_on`
and parses `OTEL_TRACES_SAMPLER` (`sdk/trace/sampling.py`); the Python bug is
the helper passing a bare sampler. Fix = stop passing one unless code or the
deprecated ratio alias sets it (then wrap in `ParentBased`).

---

## D4 — `service.instance.id`

**Choice**: code > `OTEL_RESOURCE_ATTRIBUTES` > SDK > helper.
- Go: the helper generates a per-process UUID (the Go SDK detector is behind
  `OTEL_GO_X_RESOURCE`, `sdk/resource/resource.go:261`).
- Python ≥ 1.45: the SDK's `ServiceInstanceIdResourceDetector` is on by
  default and refreshes the id after fork — the helper adds nothing.
  *Amended 2026-10-29 (A16): the SDK's fork refresh also replaced an
  explicit (code/env) id; the helper now restores its resource after the
  SDK hook, so an explicit id survives the fork (and still collides across
  workers, as warned) — D1 row "Python: SDK parse echo, resource detectors,
  after-fork refresh".*
- Python 1.42–1.44: the helper generates a per-process UUID at setup.
- Documented model for pre-fork servers: call setup in each worker
  (gunicorn `post_fork`, uWSGI `@postfork`), per the OTel Python fork docs.
- An env/code-provided id in a multi-worker server is a collision risk: the
  helper warns when it can detect the fork (it was imported before forking,
  e.g. `--preload`; when first imported inside the child it cannot tell) and
  docs mark it unsupported. The
  value is never rewritten by the helper.
- Pod identity lives in `k8s.pod.uid` (via `k8sattributes`), not in
  `service.instance.id`.

**Justification, strongest first**:
1. Semconv: the id MUST be unique per `service.namespace,service.name`; one id
   for several processes is explicitly not recommended
   ([service registry](https://opentelemetry.io/docs/specs/semconv/registry/attributes/service/)).
   Shared ids make worker counters collide in VictoriaMetrics.
2. Measured (dev, gunicorn 26.2, 2 workers):

   | Case | sdk 1.42 | sdk 1.45 |
   |---|---|---|
   | `post_fork` setup, helper id | unique per worker | unique per worker |
   | `--preload`, setup at import | **same id** in both | SDK replaces the helper's id with a fresh one per worker |
   | `post_fork` + env id | collision | collision |
   | `--preload` + env id | collision | env id **overwritten** per worker |

3. Following the SDK where it already behaves correctly is ADR-001.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| VictoriaMetrics promotes all resource attributes to labels → series × workers, churn per restart (and per gunicorn `max_requests` recycle) | Required for correctness; platform drops other volatile attrs with `-opentelemetry.ignoreResourceAttributes` (D11) |
| Behavior depends on SDK version in range | Fixture covers 1.42 and 1.45 legs |

**When this decision would be wrong**: measured VM cardinality from worker
churn becomes a problem. **Reversal action**: recommend one process per pod
(horizontal scaling) for OTLP-push workloads.
**Alternatives rejected**: `-<pid>` suffix on env ids (invented, mutates user
data); raise the floor to 1.45 only for this (collapses the supported range to
one minor); pod-level UUIDv5 recipe (per container — wrong for multi-worker).

---

## D5 — Health-check exclusion

**Choice**: a **sampler wrapper** (both languages), deciding for SERVER spans
with **no local parent** (absent or remote — a probe carrying a sampled
`traceparent` is still dropped); children follow via ParentBased, so a DB call
inside `/ready` is dropped too; returns DROP when the path — `url.path`, falling back to
`http.target` (Python default semconv) — is a health path (exact,
case-insensitive, trailing slash and query ignored), or when the gRPC span name
(leading `/` stripped) is `grpc.health.v1.Health/Check|Watch`. Python gRPC
instead uses the native `filters.negate(filters.health_check())`: that
instrumentation emits no metrics at all (grep for any meter/histogram in
`opentelemetry-instrumentation-grpc` 0.63b0 and 0.66b1 returns nothing), so
there is nothing to keep. The parent's tracestate is kept on DROP. Defaults:
`/health /healthz /ready /readyz /live /livez /ping /metrics`; list overridable
in code. Instrumentation middleware keeps running, so metrics still count.
Clarified 2026-10-28 (A7-go): the overridable list (`WithHealthPaths` /
`health_paths`) covers **HTTP paths only**; the standard
`grpc.health.v1.Health` service is always dropped (it has one well-known name).
Children of a dropped health span are dropped only under a parent-based
sampler (the default and both ratio aliases); with an explicit `always_on` or
`traceidratio` they are sampled again — documented, since a sampler cannot
mark the context.

**Justification, strongest first**:
1. Both instrumentation-level filters drop metrics too: Python
   `instrumentation-asgi` returns before any span **or metric** when
   `excluded_urls` matches; Go otelhttp `WithFilter` (`handler.go:88-90`) and
   otelgrpc `WithFilter` skip metrics as well. Probe failures must stay visible.
2. One mechanism, identical in both languages, sitting next to the sampler the
   helper already builds.
3. Exact matching keeps real routes (`/users/ping`) traced.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| Relies on path/method at span start | Verified by dev prototype: Python 1.42/1.45 (`http.target` default, `url.path` with `OTEL_SEMCONV_STABILITY_OPT_IN=http`), Go otelhttp v0.72 (`url.path`, query stripped), otelgrpc v0.72 (span name) — health spans dropped, `http.server.(request.)duration` / `rpc.server.call.duration` still counted |
| Case-insensitive match also drops spans for unserved paths like `/HEALTH` (404) | Harmless; still counted in metrics |
| Market practice mostly drops health from both signals (`excluded_urls`, Collector `filterprocessor`) | Keeping metrics is defensible (probe failures visible); SLI queries must exclude health routes — documented. Precedent for the sampler: java-contrib `RuleBasedRoutingSampler`, spec `ComposableRuleBased` (Development) |
| Dropped health spans still propagate a non-sampled context downstream | Health handlers don't call downstream |
| Users' own `OTEL_PYTHON_*_EXCLUDED_URLS` keep upstream meaning (drop span **and** metric) | That is what those vars mean upstream; documented |

**When this decision would be wrong**: the span-start attributes don't carry
the path in some instrumentation version.
**Reversal action**: drop at a SpanProcessor/exporter stage (span is recorded
but not exported), still keeping metrics.
**Alternatives rejected**: `excluded_urls` / `WithFilter` (drop metrics);
second otelhttp handler with a no-op TracerProvider (Go-only, no Python
equivalent); prefix matching (drops real routes).

---

## D6 — Logging

| Situation | Behavior |
|---|---|
| Logs exporter active | OTLP only |
| No endpoint / `OTEL_LOGS_EXPORTER=none` | stdout only; never an OTel handler without a processor |
| `OTEL_LOGS_EXPORTER=otlp,console` | both |
| Helper self-diagnostics | always stderr |

*Added 2026-11-02 (A23 fix round):* `OTEL_LOGS_EXPORTER=console` is the SDK's
**debugging** format — multi-line in Node (`console.dir` of the record) and
not line-parseable in any language; the **ingestible** stdout form is the
helper's JSON fallback (one JSON object per line), which is what a no-exporter
or `OTEL_LOGS_EXPORTER=none` process writes. Pipelines that tail stdout must
not rely on the console exporter's output.

*Note 2026-11-11 (.NET task C13 fix round 1):* the stdout `level` word set is
four words in every language — `DEBUG`, `INFO`, `WARN`, `ERROR` — and a level
above ERROR is written `ERROR`: Python maps CRITICAL to ERROR (`_console.py`
`_slog_level`), Go's slog and the Node.js logger have no fifth level, and .NET
writes `Critical` as `ERROR` (`JsonLine.LevelWord`). OTLP records keep each SDK's
severity.

**Choice**: OTLP-only when an exporter is active; stdout is the opt-in via the
standard `OTEL_LOGS_EXPORTER` list.

**Justification, strongest first**:
1. Fluent Bit/filelog commonly tail stdout — teeing would ingest every log
   twice into Loki.
2. The real `kubectl logs` need (startup failures, collector unreachable) is
   covered by stderr self-diagnostics.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| Logs emitted while the collector is down are lost after SDK retries | Same as traces/metrics; `otlp,console` exists |
| New core dependency `opentelemetry-instrumentation-logging` (Apache-2.0) | Replaces the deprecated SDK `LoggingHandler`; same maintainers, lockstep-bounded with contrib (D9.a) — **approved by the owner 2026-10-27** |

**When this decision would be wrong**: incidents where app logs were needed and
the collector was down.
**Reversal action**: default logs to `otlp,console`.
**Alternatives rejected**: always tee (double ingestion); new `OTEL_HELPER_*`
knob (spec already has one).

Python level rule: the helper sets the root level only when, at setup, root
has no handlers and `logging.root.level == WARNING` (stdlib default); helper
handlers use the environment level (R4); the no-exporter stdout fallback is `logging.lastResort` (see A5 rulings below). Go: one handler deciding **per record** (atomic flag),
used by `NewLogger` and `NewSlogHandler`, reset on `Shutdown`.

Helper-diagnostics channel (decided 2026-10-28, A2 review L1): **Go** — one
package-level `*slog.Logger` writing to **stderr** (`slog.NewTextHandler(os.Stderr, …)`),
never `slog.Default()` (an app may have pointed it at the OTel bridge), never
`fmt.Fprint*`; `otel.Handle` stays only for exporter/runtime errors raised by
the SDK pipeline. The logger is a package var so tests can hook it.
**Python** — named loggers under `otel_helper` (stdlib library convention, no
handlers added by the library for its own diagnostics; with no app config,
WARNING+ reaches stderr via `logging.lastResort`). Both are what the parity
`helper_log` field captures; a test enforces it (A3).

> **Amended 2026-10-29 (ADR-011).** The Python package is renamed
> `staffops_otel_helper` (distribution `staffops-otel-helper`), so the
> diagnostics channel is the named loggers under **`staffops_otel_helper`**;
> every `otel_helper.*` logger name in this design (D6 A5 rulings, D14 ext
> hints) reads `staffops_otel_helper.*`. The parity `helper_log` capture
> (`python/tests/parity_driver.py`) keys on the new hierarchy. The
> `otel_helper` compatibility module (0.3.x only, removed in 1.0) re-exports
> the API but does **not** alias logger names: filters on `otel_helper.*`
> must move.
The enforcement test is a **backstop, not a sandbox**: after four review rounds
it catches every realistic accidental pattern; deliberately obfuscated writes
(paths in constants, function values of `os.WriteFile`, `vars(sys)`…) are out
of scope and code review covers them (decided 2026-10-28 — further hardening
has diminishing returns).

A5 validation rulings (2026-10-28):
- **Helper diagnostics always reach stderr** in both languages, INFO and above
  (Go: the stderr diag logger; Python: while a logs exporter is active, a
  root-level filter handler sends `otel_helper.*` and `opentelemetry.*` records
  at INFO+ (`otel_helper.*`; Python sets that logger to INFO when it is NOTSET,
  restored on detach) / WARN+ (`opentelemetry.*`, kept at WARN as noise) to the
  original stderr `lastResort`, removed when the app configures root; loggers
  of both hierarchies are re-enabled after an app `dictConfig`/`fileConfig`
  with `disable_existing_loggers=True`). `opentelemetry.*` SDK/exporter records are **never** exported via OTLP
  (avoids the export-failure feedback loop; Go equivalent: `otel.Handle`);
  `otel_helper.*` records go to stderr and, additionally, to OTLP.
  *Amended 2026-11-17 (A45, design D15):* one exception. The Python logger
  `staffops_otel_helper.failure` carries **application** failure records
  (R11), not diagnostics:
  - The routing checks (`ConsoleFallback.handle`, `DiagnosticsToStderr.handle`,
    `SetupDiagnostics.handle`, through a separate predicate) send it the
    application way: to the stdout JSON fallback without an exporter, to
    OTLP only with one, and never to stderr.
  - It is not a feedback loop: it never logs SDK or exporter errors.
  - `is_diagnostic` still covers it, so it is re-enabled after an app
    `dictConfig`.
  - *Corrected 2026-11-17 (A45 implementation review):* its level no
    longer follows the `staffops_otel_helper` diagnostics level. At the first
    record, when the logger has no level of its own (NOTSET), the helper sets
    it to DEBUG, so quieting the helper's diagnostics does not drop failure
    records. A level the app sets on `staffops_otel_helper.failure` itself
    applies. This level is not restored on detach; that is intentional, since
    the records are ERROR. `propagate=False` with handlers on
    `staffops_otel_helper` still captures them (documented).
  - The parity driver's `helper_log` capture and the A3 diagnostics-channel
    test exclude it.
  - Before `setup_telemetry()`, a record goes through the stdlib
    `lastResort` to stderr as plain text, while Go and Node.js write stdout
    JSON before setup. This known difference is documented in the Python
    HOW-TO.
- **Stdout fallback shape is identical**: single-line JSON with `time`
  (RFC 3339, millisecond precision, `Z` for UTC — both languages),
  `level` (`DEBUG/INFO/WARN/ERROR`), `msg`, the logger name (`logger`, Python) and
  extra attributes, plus `exception` for tracebacks (one line); both languages
  apply the environment level to it (R4).
- Python installs the no-exporter fallback as `logging.lastResort` (not a root
  `StreamHandler`) so a later `logging.basicConfig()` still works (P10).
- **Client-side health exclusion**: exact path match only (same normalization
  as D5), in both languages; Python passes anchored patterns via
  `instrument(excluded_urls=…)` for requests; httpx only reads env, so its
  variable is set **only during setup** and restored (does not cover
  `instrument_client()`/transports the user builds later — documented); health
  paths may not contain commas (they would split the upstream list). Client exclusion drops
  the client span and metric (upstream behavior) — documented.
  *Note 2026-11-10 (.NET C11 fix round 1):* .NET drops the client span and, like Go's
  `NewHTTPTransport`, sends no context on a health request (the helper's HttpClient filter
  removes the headers the instrumentation injected and its runtime propagator writes none);
  it still counts the call in `http.client.request.duration`, because the `System.Net.Http`
  meter has no path attribute to filter on (README gap row).
  *Note 2026-11-10 (.NET C11 fix round 2):* only what the propagators wrote is removed (a
  `traceparent`/`Request-Id` naming the client activity, its `tracestate`); headers the
  application set and propagated baggage are kept. An unsampled client call (the filter does
  not run) keeps `traceparent …-00`, which names no exported span.
- gRPC health matching is the whole service in both languages: method name
  (leading `/` stripped) starts with `grpc.health.v1.Health/` (covers Check,
  Watch and List).
- Go's stdout fallback renders error values like `slog` does (typed-nil error →
  `<nil>`, a panicking `Error()` → `!PANIC: …`), never crashing the caller.
- **gRPC client** health calls (`grpc.health.v1.Health/*`) are excluded on the
  client side too, in both languages — same rule as HTTP clients: the client
  span **and** the client metric are dropped (the only upstream client-side
  mechanism is a filter); server-side RED metrics still count health calls.
- Go trace↔log correlation needs the `*Context` slog calls (`InfoContext`…);
  Python correlates implicitly. Documented in both HOW-TOs.

A13 validation ruling (2026-10-28):
- **Go `NewSlogHandler` level-filters both paths.** The handler applies the level of the environment the last successful `Setup` resolved (`DefaultLogLevel`; Info before the first `Setup`) to records going through the OTel bridge too, not only to the stdout fallback — the LoggerProvider enables every level, so a `nil` minimum exported DEBUG/INFO in PRD. The level is read per record (a `slog.LevelVar` updated by `Setup`), so a handler created before `Setup` picks up the level `Setup` resolves. This is the Python behavior (`HelperLogHandler(level, …)`) and R4 ("helper-created log handlers SHALL use the environment level"). `NewLogger(env, debug)` keeps its explicit level. Parity fixture: not expressible yet — the `logging` kind is console-only and emits one WARN through `NewLogger`, and the `export` kind emits its log record on the global LoggerProvider, bypassing the handler; covered by Go unit tests until a wire-capturing logging kind with a record-level input exists.

Coupling note: `OTEL_HELPER_DEBUG_LEVEL=true` turns on both DEBUG logs and the
`debug=true` span marker — documented as coupled (ADR-006).

---

## D7 — Debug marker → [ADR-006](../decisions/ADR-006-debug-span-attribute.md)

---

## D8 — Deprecations

**Choice**: warn once from 0.3, remove at 1.0: `SERVICE_NAME`, `ENVIRONMENT`
(alias), `OTEL_HELPER_SAMPLE_RATIO`, `OTEL_HELPER_DISABLED_SIGNALS`, schemeless
endpoints **for `http/protobuf` only** (schemeless gRPC is legal per spec and
supported — D1, R1). `OTEL_HELPER_EXTRA_INSTRUMENTATION`: removed in Go (no effect
today; warns if set — G9), deprecated in Python.

**Justification**: standard vars already win, so duplicates add surface without
capability; a dead knob silently accepted misleads users.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| Log noise for configs still on legacy vars | Once per process; the migration note gives the replacement |

**When wrong**: consumers can't migrate before 1.0. **Reversal action**: extend
the window; never drop silently.
**Alternatives rejected**: remove now (no warning period).

> *Added 2026-11-12 (.NET C16):* .NET warns once per diagnostics sink (container); two hosts in one process each warn (.NET design D-NET5, C6 note (n)); the message text matches Go and Node.js.

> **Amended 2026-10-29 (ADR-011).** The deprecated **import path** `otel_helper`
> (Python, 0.3.x, removed in 1.0) is a code-level deprecation, so it uses the
> stdlib channel for those: one `DeprecationWarning` attributed to the importing
> line (Python ≥ 3.12 via `skip_file_prefixes`). Because the default filters hide
> it outside `__main__` (an app module loaded by uvicorn/gunicorn), the same
> notice is also logged once per process on the `staffops_otel_helper.compat`
> logger, like the env-var deprecations above.

---

## D9 — Dependencies

Go → [ADR-005](../decisions/ADR-005-go-1-26-floor-grpc-stats-handlers.md).

### Decision D9.a: Python lockstep bounds

**Choice**: api/sdk/otlp exporters `>=1.42,<1.46`; all contrib (core, extras,
and `opentelemetry-instrumentation-logging`) `>=0.63b0,<0.67b0`. CI: py
{3.10, 3.13} × {lower-bound constraints file, latest}.

**Justification, strongest first**:
1. Contrib betas pin the SDK exactly (`exporter-prometheus 0.66b1` →
   `opentelemetry-sdk~=1.45.1`, `0.63b0` → `~=1.42.0`; `semantic-conventions
   0.63b0` → `api==1.42.0`), so an unbounded `>=0.63b0` drags the SDK past
   what was tested.
2. Measured (dev prototype): all 4 matrix cells pass 153 tests (suite run with
   `--ignore=tests/test_propagation.py`) at 95–96% once the private
   `_metric_readers` assertion is removed.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| Caps must be raised by PR | That PR runs the latest leg — the point of the cap |

**When wrong**: a consumer needs an SDK above the cap urgently.
**Reversal action**: raise the cap in a patch release after the latest leg passes.
**Alternatives rejected**: exact pins (packaging rule); no caps (status quo bug).

---

## D10 — Release

> **Amended 2026-10-28 (owner):** there is no DEV/HML environment; the rc
> soak is the local simulation in [`specs/soak-simulation/`](../soak-simulation/)
> (Docker Compose; Kubernetes deferred as its Phase K). Its acceptance replaces
> "soaked in DEV/HML" below.

> **Amended 2026-11-19 (owner rulings, soak spec r6 — not yet reviewed, task
> K0c):** Phase S (Docker Compose) is dropped. The rc soak evidence is Phase K
> on the homelab cluster `k8s01`
> ([`specs/soak-simulation/`](../soak-simulation/) r6, Acceptance "in Phase K
> terms"): the demo apps in **all four languages** (Go, Python, Node.js,
> .NET) through a dedicated agent-only Collector copy, a ≥ 24 h passive
> window and a 2 h loaded window. Changes against the text below and the
> 2026-10-28 amendment: (1) the artifact is the **branch HEAD**, not a
> released rc — no rc cut this round, the soaked commit and image digests are
> recorded (soak design S-D9 deviation, K-D16); (2) `0.3.0` may differ from
> the soaked commit only in version strings, `CHANGELOG.md` and documentation
> (`*.md`, `docs/site/`), diff checked — any other change needs a new loaded
> window or an owner ruling; (3) what the cluster cannot show is an
> owner-signed accepted gap (soak requirements "Accepted gaps"): TLS with a
> private CA, gateway tail sampling and trace-ID load balancing (D11.1–D11.3),
> a backend outage, VictoriaMetrics (the homelab Prometheus is the
> reference) — *signed 2026-11-20 (owner), with a fifth: only the `dev`
> environment runs (soak AG5); the other proposed gaps were not accepted and
> are covered by soak tasks*; (4) the soak summary `specs/soak-simulation/reports/<run>.md` is
> what this section and the CHANGELOG link. The .NET and Node.js release
> lines are soaked in the same run; that does not change ADR-004's rollout
> order for contract changes.
>
> *Amended 2026-11-23 (owner, soak r6.2 "lean soak" — not yet reviewed, task
> K0e):* the soak scope is cut after two reviews BLOCKED r6.1. Its counts are
> **bounds on the span families fixed per request** (SERVER, CONSUMER,
> PRODUCER, the demo-scope and RPC spans); other spans and all log counts are
> report-only. The owner accepted six more gaps — per-severity logs, burst,
> multi-worker Python, health-span absence, the mesh toggle and the
> NetworkPolicy black hole (soak AG6–AG11), and no Node.js runtime metrics
> (AG12) — so the signed list is AG1–AG12.
> A code freeze binds the soaked commit (local tag `soak/<run>`, pushed by the
> owner): from the start of the passive window
> to the report, no change under `go/`, `python/`, `nodejs/packages/` or
> `dotnet/`, or the loaded window is re-run. Rule (2) above is unchanged.
>
> *Amended 2026-11-26 (owner, soak K11):* the soak evidence is
> [`specs/soak-simulation/reports/README.md`](../soak-simulation/reports/README.md),
> with per-run reports beside it. The signed list is **AG1–AG17**: AG13 (the
> cluster failure modes K10 + K10b, deferred to after `0.3.0` final, ruling
> of 2026-11-25), AG14 Python without `db.client.operation.duration` (fix
> A54), AG15 .NET DB duration attributes (A55), AG16 Go HTTP client duration
> without `error.type` (A56) and AG17 the Go demo worker's 3600 s interval cap
> (demo DE16; Go report-only in the soak; one drive per ≈ 5 s, measured in
> K8b, inferred for K-cal — corrected 2026-11-27). *Correction to rule (2), same
> date:* files that are neither a library input nor a demo image input may
> also change between the soaked commit and `0.3.0` — `testing/`, `tools/`,
> `.github/`, `mkdocs.yml` and the specs. The freeze check over `go/`,
> `python/`, `nodejs/packages/`, `dotnet/` and `demo-tag.sh`'s input list is
> unchanged.
>
> *Amended 2026-11-27 (owner, soak SR10 span classification):* the signed list
> is **AG1–AG19**, adding AG18 SQL query span names not per semconv v1.43
> (fix A57, all languages) and AG19 the Go HTTP client span name `HTTP POST`
> (fix A58); then **AG1–AG20**, with AG20 the K8a start-of-window
> `verify.py demo` (only the end-of-window reading is recorded). Rule (1)'s
> image digests: the soak runs recorded none; Harbor shows all twelve
> `otel-libs-demo-*:7080d19` tags pushed on 2026-11-23, before K8a started
> (2026-11-24T14:26:14Z), at the digests the pods run (soak summary).
>
> *Correction to rule (2), 2026-11-27 (owner, demo DE12):* the example
> directories `go/example/`, `python/example/`, `nodejs/example/` and
> `dotnet/example/` may also change between the soaked commit and `0.3.0`.
> They are not library inputs, and DE12 replaces their apps with the demo
> apps. `demo-tag.sh` takes all of `go/` as input, so a change under
> `go/example/` moves the demo tag even though the Go demo binaries do not
> change (the Python, Node.js and .NET example trees are outside its list).
> The freeze check runs over `demo-tag.sh`'s input list minus
> `go/example/`, plus `go/`, `python/`, `nodejs/packages/` and `dotnet/`
> without their `example/` trees, and must stay empty.
>
> *Note 2026-11-27 (owner, demo DE12):* `dotnet/StaffOps.OtelHelper.sln`
> may also change (DE12 removes its three example projects). It matches
> `demo-tag.sh`'s `dotnet/StaffOps.*` glob, so it moves the demo tag, but it
> is neither a library input (CI and the pack jobs build the project files,
> never the sln) nor a demo image input (the demo Dockerfiles copy only
> csproj trees, `dotnet/demo/*/Dockerfile`). The freeze check excludes it.
> DE12 also changes `nodejs/ci/` (the version tool checks the demo pins),
> `nodejs/.dockerignore` and the root `.gitignore`; none is a library or a
> demo image input (the demo images use their own `Dockerfile.dockerignore`),
> so they are allowed too. Spec citations of `*/example/` app files made
> before the DE12 commit refer to the tree before DE12
> (`git show soak/kshut-20261126c:<path>`).
>
> *Correction to rule (2), 2026-11-30 (owner, .NET parity):* the owner opens
> the code freeze for the **.NET library only** ("Tudo agora, abre o freeze
> .NET"). Library and test changes under `dotnet/StaffOps.OtelHelper*/`
> (the libraries, `StaffOps.OtelHelper.Tests` and
> `StaffOps.OtelHelper.ParityDriver`) may differ from the soaked commit for
> .NET tasks C20, C21, C22 and C23 (the .NET counterpart of A45,
> [`specs/dotnet-otel-helper/tasks.md`](../dotnet-otel-helper/tasks.md)),
> together with their specs and `parity/cases.json`. In exchange, the .NET
> soak evidence — the .NET cells of K8b and K-shut — is re-run on the new
> commit before .NET `0.3.0` final, after a new .NET release candidate.
> *Corrected 2026-11-30 (fix round, observability H1):* "K8b and K-shut"
> was too narrow and contradicted the soak spec's freeze rule. The .NET
> soaked commit is a separate .NET re-soak run `soak/<dotnet-run>` covering
> the .NET cells of K8a (runtime behavior changed), K8b with K8b-x, and
> K-shut + K3 + K5; K11 runs the freeze diff per line (.NET against its own
> tag) — `specs/soak-simulation/requirements.md` "Evidence (r6.2)",
> amendment of 2026-11-30. Go,
> Python and Node.js stay frozen (`go/`, `python/`, `nodejs/packages/`, the
> check above unchanged). `dotnet/demo/` stays frozen too: none of the four
> tasks needs a demo change (the demo already calls
> `services.AddOtelHelper()`, which carries C20/C21; C23 is a new API the
> demo need not adopt). If one turns out to be needed it is raised to the
> owner, not made. The freeze check for the .NET line runs over
> `dotnet/demo/` and `demo-tag.sh`'s non-.NET inputs and must stay empty;
> a library change under `dotnet/StaffOps.*` moves the .NET demo image tag,
> which the .NET re-soak uses.
> *Superseded in part 2026-11-30 (later, owner), by the next correction:*
> the .NET-only re-soak (`soak/<dotnet-run>`), the per-line freeze check,
> and the sentences "Go, Python and Node.js stay frozen (`go/`, `python/`,
> `nodejs/packages/`, the check above unchanged)" and "`dotnet/demo/` stays
> frozen too: … If one turns out to be needed it is raised to the owner, not
> made" no longer hold. The .NET library opening for C20–C23 stands.
>
> *Correction to rule (2), 2026-11-30 (later; owner rulings: the tasks
> scheduled "after 0.3.0 final" / "after K11" move before the release, and
> .NET C0 lands before the re-soak) — not yet reviewed:* the freeze is
> reopened for contract tasks A54–A59, demo tasks DE16–DE22
> ([`tasks.md`](tasks.md), [`specs/demo-environment/tasks.md`](../demo-environment/tasks.md),
> rows marked "Promoted 2026-11-30") and .NET task C0 (`net10.0` only,
> [`specs/dotnet-otel-helper/tasks.md`](../dotnet-otel-helper/tasks.md)), so
> the soaked .NET line is `net10.0`. Reopened paths, each with its tests,
> specs and `parity/cases.json` cases:
>
> | Task | Paths |
> |---|---|
> | A54 Python | `python/staffops_otel_helper/` (SQL extra) |
> | A55 .NET | `dotnet/StaffOps.OtelHelper.Sql/`, `dotnet/StaffOps.OtelHelper.Tests/` |
> | A56, A58 Go | `go/` helper sources (otelhttp transport options) |
> | A57 all four | `go/ext/otelsql/`, `python/staffops_otel_helper/`, `nodejs/packages/otel-helper-sql/`, `dotnet/StaffOps.OtelHelper.Sql/` (or `dotnet/StaffOps.OtelHelper/` if the fix is a core processor), and `nodejs/demo/backend/app.js` (the schema sent as one query) |
> | A59 Python | `python/staffops_otel_helper/` or `python/demo/api/`, whichever the evaluation picks |
> | C0 .NET | `dotnet/StaffOps.*/*.csproj` target frameworks (and `dotnet/Directory.Build.*` if needed); already outside rule (2): `testing/docker-compose.yml` (sdk 8.0 at `:137-138`, `:370`), `dotnet/example/*/Dockerfile*`, `.github/`; the demo images need no base-image change (already sdk/aspnet 10.0 and `net10.0`, `dotnet/demo/Directory.Build.props:12`) |
> | DE16, DE18, DE19 | `go/demo/`, `python/demo/`, `nodejs/demo/`, `dotnet/demo/` (worker env parsing, scheduling, shutdown) |
> | DE17 | the Go and Node.js demo test setup (`go/demo/`, `nodejs/demo/package.json`), `go/demo/*/Dockerfile`, `dotnet/demo/` lock files, and (c) `testing/k8s/demo/demo-tag.sh`'s own input list |
> | DE20 | `testing/k8s/demo/` fixtures and `verify.py` (already outside rule (2)) |
> | DE21 | `python/example/` (already allowed, correction of 2026-11-27) |
> | DE22 | `go/demo/go.mod`, `python/demo/`, `dotnet/StaffOps.OtelHelper.ParityDriver/`, `go/.dockerignore`, `python/.dockerignore`, `dotnet/.dockerignore` |
>
> **Consequence: one combined re-soak of all four languages on the final
> commit** replaces the .NET-only re-soak and the per-line freeze check of
> the correction above. With DE16 (the Go demo accepts intervals > 3600 s;
> the `soak.py` refusal is lifted with it, soak task K-go-int) and one
> `demo-tag.sh` tag for all four rebuilt languages, the normal soak tooling
> runs all four languages hooked to the copy and loaded by k6 (no mixed
> tags). Order: **K-cal → K8b + K8b-x → K-shut + K3 + K5 → K8a (2 h** =
> 30 min warm-up + 90 min judged, owner ruling 2026-11-30, later**)**, then
> K11.
> - K-cal is re-run in full for all four languages on the combined tag;
>   `kcal-20261125d` is not reused. Not because A57/A59 change k — the fixed
>   families are SERVER, CONSUMER, PRODUCER, `demo.order.accept` /
>   `demo.order.process` and RPC CLIENT spans (`testing/k8s/soakcount.py:67-69`,
>   `:218-226`), which neither SQL CLIENT nor ASGI INTERNAL spans are — but
>   because Go is calibrated for the first time (DE16, worker interval
>   ≥ 21 600 s, `testing/k8s/soak/cal.py:73`), the drain and loaded rate were
>   measured on the old images, and DE18/DE19 change worker behavior.
> - K11 runs against the new `soak/<run>` tag: the freeze diff over the
>   library paths and `demo-tag.sh`'s input list **at that tag**, as before the
>   .NET correction. The run-start dirty check is `soak.py`'s `FREEZE_PATHS`
>   (`go`, `python`, `nodejs`, `dotnet`, `testing/k8s/demo`); K11's diff is
>   the library paths plus that list.
> - SR10 is re-judged on that run (allowlist rules and the A56/A58 measuring
>   window: soak requirements "Evidence (r6.2)", note of this date). The
>   run-scoped `sr10-gaps.json` entries of `k8b-20261125` do not carry over.
>
> Rule (2), as corrected 2026-11-26 and 2026-11-27 (tooling, CI, specs,
> `*/example/` and `dotnet/StaffOps.OtelHelper.sln` may also differ), then
> applies between the re-soaked commit and `0.3.0`.
> *Trade-offs:* the 2026-11-23…26 soak evidence (12 h K8a, Go/Python/Node.js
> verdicts) no longer covers the shipped commit; the 2 h K8a gives a weaker
> leak (SR4) verdict than the 12 h window, so the K11 report states the
> window next to each K8a verdict; more change lands before the release.
> *When wrong:* a promoted task takes long enough to hold back the release
> for every language, or the combined run fails on one language for a cause
> outside the promoted tasks. *Reversal action:* revert that language's
> promoted tasks (or C0) and re-run only that language's cells on the same
> tooling, or the owner rules the item an accepted gap with its cause. Soak
> record: `specs/soak-simulation/requirements.md` "Evidence (r6.2)", note of
> this date.
>
> *Note 2026-12-04 (owner; soak K11):* the combined re-soak's evidence is
> [`specs/soak-simulation/reports/README.md`](../soak-simulation/reports/README.md),
> section "Combined re-soak, 2026-12-02 … 2026-12-04", with the per-run
> reports beside it: tag `soak/combined-20261202` (`4d8004b`), demo images
> `ef67962`, all four languages judged; K8a ran at 12 h (`k8a-20261204c`,
> owner rulings 2026-12-03 later and 2026-12-04 in the soak design S-D5
> notes). Rule (2) applies from that tag.
>
> *Correction to rule (2), 2026-12-04 (owner, [ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md))
> — not yet reviewed:* the 0.3.0 scope grows (ADR-018 R1–R14), so "rule (2)
> applies from that tag" no longer holds: `soak/combined-20261202` is not
> the shipped commit. The freeze is reopened for tasks A61–A65 and A51–A53
> ([`tasks.md`](tasks.md), rows added or noted 2026-12-04), each with its
> tests, specs and `parity/cases.json` cases. Package directory names for
> the new opt-ins are fixed by their specs; the names below are working
> names. Reopened paths:
>
> | Task | Paths |
> |---|---|
> | A61 MongoDB, all four | `go/ext/otelmongo/` (new module), `python/staffops_otel_helper/ext/mongo.py` and `python/pyproject.toml` (extra), `nodejs/packages/otel-helper-mongo/` (new), `dotnet/StaffOps.OtelHelper.Mongo/` (new) and the .NET core `dotnet/StaffOps.OtelHelper/` where the MongoDB rules need it (R1); core error-record surfaces where the spec needs them (`go/internal/exclog/`, Python `_failure.py`, Node.js `nodejs/packages/otel-helper/src/internal/`) |
> | A62 Kafka, A63 RabbitMQ, all four | new Go modules under `go/ext/` (e.g. `otelkafka/`, `otelrabbitmq/`), new Python extras under `python/staffops_otel_helper/ext/` and `python/pyproject.toml`, new npm packages under `nodejs/packages/`, new .NET packages under `dotnet/StaffOps.OtelHelper.*/`; for .NET the OpenTelemetry core bump 1.20.1 → 1.21.x (R6): every `dotnet/StaffOps.OtelHelper*/*.csproj`, `dotnet/Directory.Build.*` and the demo lock files `dotnet/demo/*/packages.lock.json` |
> | A64 semconv v1.45, A43 Go, Python DB-API, MySQL | `go/ext/otelsql/`, `go/ext/otelredis/`, `go/ext/otelaws/`, the Go core where it emits semconv keys (`go/*.go`, `go/internal/`); `python/staffops_otel_helper/` (core and `ext/sql.py`, `redis.py`, `aws.py`, the DB-API instrumentations) and `python/pyproject.toml`; `nodejs/packages/otel-helper/`, `-sql/`, `-redis/`, `-aws/`; `dotnet/StaffOps.OtelHelper/`, `.Sql/`, `.Redis/`, `.AWS/`; `parity/sql-query-summary.json`; a MySQL check on k8s01 under `testing/k8s/` (already outside rule (2)) |
> | A65 scope-ignore option, all four | the core setup of each language: `go/` helper sources, `python/staffops_otel_helper/`, `nodejs/packages/otel-helper/`, `dotnet/StaffOps.OtelHelper/` |
> | A51 gRPC 3xx line | the OTLP export paths of `go/`, `python/staffops_otel_helper/`, `nodejs/packages/otel-helper/`; `testing/fakeotlp` if the case needs it |
> | A52 Redis, A53 AWS exception detail | `go/ext/otelredis/`, `python/staffops_otel_helper/ext/redis.py` and `aws.py`, `nodejs/packages/otel-helper-redis/`, `nodejs/packages/otel-helper-aws/` (and the core `internal/` record code they reuse) |
> | Tests and parity, every task | `go/**/*_test.go`, `python/tests/`, `nodejs/packages/*/test/`, `dotnet/StaffOps.OtelHelper.Tests/`, `dotnet/StaffOps.OtelHelper.ParityDriver/`, `parity/cases.json` |
> | Demo, only where a task's spec names a change | `go/demo/`, `python/demo/`, `nodejs/demo/`, `dotnet/demo/`, `testing/k8s/demo/` (a new demo tag for all four languages from `demo-tag.sh`) |
>
> **Final validation (task A66, R14):** one **full** combined four-language
> re-soak on the final commit, run from the VPS (the 2026-12-04 deviation
> from K-D15's laptop becomes the plan), in the order **K-cal → K8b +
> K8b-x → K-shut + K3 + K5 → K8a**, then K11, after A61–A65 and A51–A53 are
> done. K-cal is re-run in full (the demo tag changes). **K8a runs at 30 h
> = 12 h warm-up + 18 h judged** (owner ruling K0e-1 restored; it answers
> the fired 2026-11-25 reversal, R14 B1). **Memory (R14 B2):** node-worker
> and every other container are judged with the normal S-D5 rules — no
> report-only memory rows; a step in the last 60 min of the judged span
> extends the window; V8 heap metrics are read if the demo can emit them
> (AG12). The rules are recorded in the soak design S-D5 note "Owner ruling
> 2026-12-04 (later, options round)". The K11 freeze diff and `soak.py`'s
> `FREEZE_PATHS` check run against the new `soak/<run>` tag as in the
> 2026-11-30 later correction; SR10 is re-judged on that run. Rule (2), as
> corrected 2026-11-26 and 2026-11-27, then applies from that tag. Whether
> the demo loads the MongoDB, Kafka or RabbitMQ packages (and so whether
> the soak covers them) is decided in the A61–A63 specs; a package the demo
> does not load is validated by its tests, its parity cases and its k8s01
> check, not by the soak.
> *Trade-offs:* the 2026-12-02 combined re-soak (12 h K8a, all four
> languages PASS) no longer covers the shipped commit; the release moves
> back by the feature work plus at least the 30 h K8a and the loaded
> windows (duration `unmeasured`); the reopening is the widest since the
> soak began (core code in all four languages, three new packages per
> language, a .NET SDK minor bump); judging memory normally over 30 h can
> fail on settling steps that the 12 h ruling made report-only, and the
> extension rule can lengthen the run.
> *When wrong:* one feature holds the release for every language; the
> alpha ConfluentKafka instrumentation or the .NET 1.21.x bump breaks a
> validated 0.3 behavior; the 30 h window fails for a cause inside one new
> package. *Reversal action:* as ADR-018 — drop the late or failing package
> from 0.3.0 (revert its paths, 0.4.0 under ADR-017 as first accepted) and
> re-run only the soak cells its revert touches; if A64 is the cause, revert
> it in every language and re-run the full A66 re-soak; or the owner rules
> the item an accepted gap with its cause.

**Choice**: one coordinated `0.3.0` for Go + Python, preceded by
`0.3.0-rc.1` soaked in DEV/HML; no legacy-behavior flag; .NET stays on 0.2.x
until Phase C ([ADR-004](../decisions/ADR-004-phased-rollout-go-python-first.md)).

**Justification**: the Go interceptor removal forces a breaking release anyway;
staged flips would make users migrate twice; a legacy flag keeps two code
paths in every language with no removal date.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| One large migration for Go/Python consumers | Single migration guide; rc soak first |
| Go/Python and .NET versions diverge (0.3.x vs 0.2.x) | Tracked by fixture xfails; per-language docs |

**When wrong**: rc soak shows widespread breakage from one change.
**Reversal action**: hold that change behind a one-release compat shim, ship the rest.
**Alternatives rejected**: staged 0.3/0.4 flips; `OTEL_HELPER_LEGACY_PRECEDENCE` flag.

**A11 ruling (2026-10-28, owner approved the rc cut).** Release tags per
language, because versions now diverge (ADR-004): `vX.Y.Z[-rc.N]` publishes the
Python wheel/sdist to the GitHub Release (PEP 440 version in `pyproject.toml`,
e.g. `0.3.0rc1`); `go/vX.Y.Z[-rc.N]` plus `go/ext/<module>/vX.Y.Z[-rc.N]` for
each ext module (Go submodule tag rule); `dotnet/vX.Y.Z` publishes NuGet. Before
this ruling every `v*` tag also published .NET under that version, so
`v0.3.0-rc.1` would have shipped the unchanged 0.2.x .NET code as 0.3.0-rc.1.

---

## D12 — Python defaults HTTP semconv to stable

> **Corrected 2026-10-28 (A13).** The default became `http,database/dup` in
> A9/A10 (DB semconv parity with Go's `ext/otelsql`, requirements.md R-DB
> bullet); this section still said `"http"`. The HTTP reasoning below is
> unchanged; `database/dup` emits both `db.system` and `db.system.name`.

**Choice**: `_ensure_semconv_default()` does
`os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN", "http,database/dup")`; called first
in `setup_telemetry` and at the top of each `ext.*` entry point; detects late
initialization via the private
`_OpenTelemetrySemanticConventionStability._initialized` (guarded by
try/except) and warns once.

**Justification, strongest first**:
1. Go can no longer emit the old generation (otelhttp v0.72), so without this
   the two languages emit different metric names and units — no shared query.
2. Contrib reads the variable once, at first `instrument()`
   (`opentelemetry/instrumentation/_semconv.py`, identical in 0.63b0 and
   0.66b1); there is no public programmatic API, and the helper already uses
   `os.environ.setdefault` for `OTEL_PYTHON_*_EXCLUDED_URLS`.
3. `http` over `http/dup`: dup doubles HTTP histogram series; the semconv HTTP
   migration guide positions dup as a user opt-in transition phase.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| Breaking for Python dashboards on `http_server_duration_milliseconds` / `http_target` | Repo `dashboards/` use no HTTP metrics; `python/example/EXAMPLES.md` already uses stable names; escape hatch `http/dup` documented |
| Affects every contrib instrumentor in the process and child processes | Desirable (one generation); documented |
| Relies on a private attribute for the late-init warning | try/except; worst case no warning |

**When this decision would be wrong**: a consumer must keep old names and
cannot set an env var. **Reversal action**: code option to skip the default.
**Alternatives rejected**: `http/dup` default (series ×2); leave Python old
(parity break).

---

## D13 — Lifecycle: setup after shutdown (A6)

**Choice**: Go rebuilds the whole pipeline on `Setup` after `Shutdown` — but only
code that obtains tracers/meters **after** the new `Setup` uses it: the Go global
delegates forward from their first provider once, so tracers, meters,
instruments and otelhttp/otelgrpc handlers created before stay bound to the
shut-down providers. Python rebuilds logs and propagators only; traces and metrics stay off after a
successful shutdown in the same process, with a warning — a **documented parity
gap**.

**Justification, strongest first**:
1. The Python API installs global tracer/meter providers once per process
   (`set_tracer_provider`/`set_meter_provider` are guarded by a set-once flag);
   resetting it needs private API (`_internal` for metrics/logs), which P17
   forbids in the package.
2. The only alternative — helper-owned forwarding providers installed once,
   swapping SDK providers behind them — changes what `get_tracer_provider()`
   returns (breaks `isinstance(..., sdk.TracerProvider)` in user code) and needs
   forwarding instruments for metrics: high risk for a rare use case.
3. Re-setup after shutdown is rare in production (tests, hot reconfiguration);
   failure rollback — the common case — works fully in both languages because
   nothing global is installed until every signal is built.

**Trade-offs accepted**:
| Cost | Why acceptable |
|---|---|
| Python: no traces/metrics after shutdown→setup in one process | Warned at setup; documented in HOW-TO and CHANGELOG |
| Python has one global `shutdown_telemetry()` instead of a per-setup function, so the Go "stale shutdown" guard has no Python equivalent | Shutdown is serialized with setup under a lock |

**When this decision would be wrong**: a consumer needs in-process
reconfiguration of traces/metrics in Python (e.g. long-running workers that
rotate collectors).
**Reversal action**: implement forwarding providers behind an opt-in.
**Alternatives rejected**: forwarding providers by default (isinstance break,
metrics forwarding complexity); private-API reset (violates P17); reviving the
old global Python `TracerProvider` with a new span processor via public
`add_span_processor()` (works for traces — measured — but metrics cannot come
back: a shut-down `MeterProvider` refuses new meters; a traces-only revival would
be its own parity gap). After the downgrade `options.is_signal_enabled("traces")`
/`("metrics")` must report False.

### Shutdown result semantics (A6 validation)
Both languages: the first shutdown call does the work; every later or
concurrent call returns **the same result** (Go: the same `error`; Python:
re-raises the same `RuntimeError`) until the next successful setup. A `Setup`
called while a shutdown is in flight **waits** for it to finish and then builds
a fresh pipeline (never returns the dying one).

### .NET flush result (added 2026-11-11, .NET task C12 fix round 1)
.NET-only public API: `TelemetryFlushExtensions.ForceFlushOtelHelper(IServiceProvider, int timeoutMilliseconds)`.
Reason: .NET has no helper `Shutdown` of its own (the host owns the providers), and
the SDK's `MeterProvider.ForceFlush()` / `Shutdown()` return `false` whenever a
pull-only reader is registered (the helper's Prometheus listener in dual mode
`otlp,prometheus`, or an application's mounted scraping endpoint), whatever the
OTLP result. The helper method flushes the tracer and logger providers (their
result is the SDK's: handed to the exporter in time) and collects only the push
metric readers the helper built, so its result is the OTLP metric export's. No
case (the fixture has no flush kind).

### Shutdown concurrency (A6 validation)
Both languages shut down logs, metrics and traces **concurrently** under the
caller's single deadline (Go previously ran them sequentially, so a logs exporter
retrying against a dead collector could consume the whole deadline and traces
would lose their buffer).

### Process termination (A6 validation)
Neither helper installs signal handlers (a library must not take over the app's
signals). Documented in both HOW-TOs: Go — default SIGTERM kills without running
deferred `Shutdown`; use `signal.NotifyContext` and call `Shutdown`. Python —
default SIGTERM skips `atexit`, so buffered spans/logs (up to the batch delay)
and the last metric interval are lost; handle SIGTERM (`sys.exit(0)` or the event
loop's signal handler) or run under gunicorn/uvicorn, which do. The examples
show the pattern (verified on the wire with `docker stop`).

### Mounted `/metrics` handler status (A6/A8 validation)
| State | Status |
|---|---|
| Before setup, or setup failed | 503 (transient — scrape retries) |
| Prometheus deliberately not active (`OTEL_SDK_DISABLED=true`, or `OTEL_METRICS_EXPORTER` without `prometheus`) | **200 with an empty body** — a 503 would mark the target `up=0` and fire TargetDown-style alerts for a configuration choice |
| After shutdown | 503 |
Same in Go `MetricsHandler()` and Python `metrics_app()`; CHANGELOG marks the
change BREAKING (0.2.0 served the global registry, incl. `process_*`/`python_*`).

---

## D14 — Go ext modules API (A10 validation)

- `otelsql.Open(driver, dsn) (db *sql.DB, closeDB func() error, err error)`:
  `closeDB` unregisters the pool-metrics callback and closes the pool (call it
  instead of `db.Close`, mirroring `Setup`'s shutdown func) — otherwise every
  open/close cycle leaks a callback that keeps exporting a closed pool.
- `otelredis.Instrument`: tracing + metrics with
  `redisotel.WithSemConvCompliantMetrics(true)` (metrics are new in 0.3, so no
  consumer depends on the old instrument types); spans also carry
  `db.system.name=redis` and never carry command values or the connection
  string (`WithDBStatement(false)` or a sanitizer equivalent to Python's
  `SET ? ?`). Metric names are `db.client.connections.*` (as emitted
  by redisotel v9.23) — documented with their Prometheus names. Call once per
  client; on a metrics error tracing may already be installed (documented).
- Debug marker limit (ADR-006): under the default ParentBased sampler an entry
  span with an unsampled remote parent is dropped before the marker runs, so
  debug mode cannot force retention of traces an upstream caller didn't sample.

**Reversal action** (added 2026-10-28, spec lint): if `closeDB` proves
unwanted, keep `Open` returning it but make `db.Close` sufficient by
registering the callback on a wrapper driver (one release with both paths);
if semconv redis metrics churn, pin `WithSemConvCompliantMetrics(false)` and
document the old instruments — the ext modules are versioned with the core,
so either ships in the next minor.

Python ext import failures (A13 validation, 2026-10-28): `otel_helper.ext.{aws,redis,sql}` raise an `ImportError` whose message claims a cause only when it is certain:
- `ModuleNotFoundError` for the extra's instrumentor module (`opentelemetry.instrumentation.<lib>`, passed in by the entry point) or one of its parent packages → "instrumentation not installed. Install the staffops-otel-helper wheel with the [<extra>] extra (not on PyPI; see CONSUMING.md)" *(wheel name amended 2026-10-29, ADR-011; was "the otel-helper wheel")*. *(Corrected 2026-10-28, repo-tooling review H2: the first wording, "Run: pip install otel-helper[<extra>]", told users to install by name from PyPI, where `otel-helper` is not registered — a dependency-confusion vector in a public repo. The hint now points to the wheel and CONSUMING.md.)* *(Amended 2026-10-29, ADR-011: the module is `staffops_otel_helper.ext.*` and the hint names the `staffops-otel-helper` wheel; `otel_helper.ext.*` resolves to the same modules through the 0.3.x compatibility module.)*
- `ModuleNotFoundError` whose missing top-level module is the instrumented library of that extra (`botocore` / `redis` / `sqlalchemy`, passed in by the entry point) → "library '<lib>' is not installed" (the extra does not pull it in).
- Anything else — another `opentelemetry.*` module (`opentelemetry.semconv._incubating.attributes`: version skew inside the OTel namespace), a submodule of the instrumentor, no module name (A13 review M2), a plain `ImportError` (version skew: `cannot import name 'X' from 'sqlalchemy'`), a missing transitive dependency (`wrapt`) — → "failed to import the <label> instrumentation: <error>", without guessing a cause. Before this ruling both cases were reported as "library not installed".

Node `@staffops/otel-helper-sql` (B10a fix round, 2026-11-03; Node design D-JS14): the same certainty rule, with one difference forced by npm layouts — a library is never reported missing on resolution alone (a nested, non-hoisted copy is invisible to the helper). `sqlInstrumentation()` throws only when a contrib module does not load (`SQL instrumentation not installed: <module> is missing…` when that module itself is not found, else `failed to import the SQL instrumentation: <first line>`), for the library named `true` or when none loads. An unresolved library is still instrumented and reported once: WARN when named `true`, `diag` debug in default mode.

## D15 — Application span failure status (R11, ADR-016, task A45)

Added 2026-11-17. Go, Python and Node.js; .NET follows when its parked
backlog is picked up (`specs/dotnet-otel-helper/tasks.md` "Promotion
triggers").

> *Note 2026-11-30 (owner, .NET parity; D10 correction of the same date):*
> .NET implements this decision in task C23 (API and .NET specifics in
> `specs/dotnet-otel-helper/design.md` D-NET17: `ActivitySource.WithSpan` /
> `WithSpanAsync`, `Failures.RecordFailure`, override
> `Exception.Data["otel.error_type"]`, default `GetType().FullName`), and
> the 2026-11-19 amendment below in tasks C20 / C21 (D-NET18). The table
> "API" and the `error.type` table gain a .NET row there; this section's
> rules are unchanged.

> **Corrected 2026-11-17 (A45 spec review, round 1: `observability` +
> `spec-refuter`).** Six things in the first draft were wrong or would not
> work:
> 1. The Python log channel: a `staffops_otel_helper.*` logger is a
>    diagnostics logger. It goes to stderr, not to the stdout fallback, and
>    `exc_info` rewrites the attributes.
> 2. The Python nesting mechanism: built-in exceptions cannot be weakly
>    referenced.
> 3. The Go type name: the SDK `typeStr` gives `*fmt.wrapError` for every
>    `%w` wrap.
> 4. The Go nesting rule: `errors.Is` matches sentinels, and comparing panic
>    values can panic.
> 5. Cancellation was left open.
> 6. The type-only `exception` span event duplicated `error.type`.
>
> The sections below replace the first draft.
>
> **Corrected again 2026-11-17 (review round 2).** Two changes were made
> because of crashes or silent drops:
> - Go `==` on a "comparable" struct can panic, so it is now a
>   recover-guarded compare.
> - Exempting the Python logger in `is_diagnostic` would let `dictConfig`
>   disable it, so the exemption is now routing-only.
>
> Other changes in this round:
> - A gRPC `CANCELLED` status is a cancellation in every language.
> - A wrapped error whose chain holds an already-recorded failure is not
>   recorded again.
> - Go nesting is scoped to the trace.
> - The Python and Node.js override names are namespaced.
> - A Go panic with an `error` value uses the error rule.
> - The D6 note was added.
>
> **Round 3, 2026-11-17.** Python walks `__cause__` only. Go walks
> `Unwrap() error` only. Groups are new failures. The chain walk is bounded.
> The failure logger is re-enabled at emit time when there is no exporter.
> The gRPC `code()` call is guarded.

### Choice

**API** (same shape in every language; the failure comes first, the span is
optional):

| | Run work in a span (applies the rule) | Mark a span the app holds |
|---|---|---|
| Go | `otelhelper.WithSpan(ctx, tracer, name string, fn func(context.Context) error, opts ...trace.SpanStartOption) error`. `trace.WithNewRoot()` in `opts` makes a root. | `otelhelper.RecordFailure(ctx context.Context, err error)`; the span is `trace.SpanFromContext(ctx)`. |
| Python | `staffops_otel_helper.traced(name, *, tracer=None, root=False, **span_kwargs)`: a context manager, and a decorator for plain functions and `async def`. | `staffops_otel_helper.record_failure(exc, *, span=None)`; the default span is `trace.get_current_span()`. |
| Node.js | `withSpan(name, fn, { tracer?, root?, kind?, attributes?, links? })`: sync or thenable `fn`, with the same settlement rules as `startRootSpan`. | `recordFailure(err, span?)`; the default span is `trace.getActiveSpan()`. |

- **Python decorator.** `traced` checks `inspect.iscoroutinefunction` and
  wraps coroutines with an async wrapper. Generator and async-generator
  functions raise `TypeError` when decorated, because a span cannot wrap
  lazy work. State is per call.
- **Sync result is awaitable or a generator.** This happens with a callable
  object that has `async def __call__`, or a sync wrapper around a
  coroutine. The span ends when the call returns, so one diagnostic warning
  is written once per decorated function, and the value is returned
  unchanged. Documented.
- **Python keyword arguments.** `traced(**span_kwargs)` and
  `start_root_span(**kwargs)` reject `record_exception` and
  `set_status_on_exception` with `TypeError` (R8: invalid code input fails
  fast).
- The names avoid `RecordError`, which is the SDK span method that writes
  the message ADR-014 forbids.

**Which failures mark the span.** The span function marks a failure when
the work throws or rejects, when Go `fn` returns a non-nil error, or when Go
`fn` panics. The record function marks whatever it is given.

- **Cancellation is not a failure.** The span stays Unset, nothing is
  recorded, and the value propagates unchanged:
  - Go: every leaf of the error tree is `context.Canceled` or a gRPC status
    with `codes.Canceled` (`status.Code`). The tree is the `Unwrap() error`
    and `Unwrap() []error` links. So `errors.Join(ownErr, ctx.Err())` is a
    failure, not a cancellation. A panic whose value is `http.ErrAbortHandler`
    (the `net/http` sentinel that aborts a handler) is a cancellation too:
    Unset, no record, re-panicked unchanged.
  - Python: every `BaseException` that is not an `Exception`
    (`asyncio.CancelledError`, `KeyboardInterrupt`, `SystemExit`,
    `GeneratorExit`), and a `grpc.RpcError` whose `code()` is
    `StatusCode.CANCELLED`. That check runs only when `grpc` is already
    imported, and the helper never imports it. `code()` is called under
    `try`: the base `RpcError` has no `code()`, and any error means "not
    cancelled".
    A `BaseExceptionGroup` (an `ExceptionGroup` too) is a cancellation only
    when every leaf is one (the helper recurses into `.exceptions`, bounded
    at 256 groups and leaves); otherwise it is a failure. *Added 2026-11-17
    (A45 Python fix round).*
  - A wrapped cancellation differs by language (documented):
    - Go applies the leaf rule through `%w`, so
      `fmt.Errorf("x: %w", ctx.Err())` is a cancellation;
    - Python `raise X from CancelledError()` and a Node.js
      `new Error(m, { cause: abortErr })` are failures.
  - Node.js: `name === 'AbortError'`, or a grpc-js `ServiceError`, meaning
    numeric `code === 1` (`CANCELLED`) together with a `metadata` property.
    Exception (A45 fix round, 2026-11-17): an `AbortError` whose `cause` is a
    `TimeoutError` is a timeout, so a failure with `error.type` `TimeoutError`
    (unless overridden). Node core APIs (`timers/promises`, `fs`, `events`,
    `stream`) reject that way when given `AbortSignal.timeout()`.

  With the gRPC rule, a cancelled call gives the same helper span in all
  three languages.
- **Timeouts and deadlines are failures:** Go `context.DeadlineExceeded`,
  Python `TimeoutError` (`asyncio.TimeoutError` is the same class from 3.11,
  and a separate `Exception` subclass on 3.10, also a failure), Node.js
  `TimeoutError` from `AbortSignal.timeout()`.
- **Go panic.** The span function recovers, marks the span, ends it and
  re-panics with the same value.
  - A value that implements `error` uses the error rules below: the type
    rule, the cancellation rule and `errorText`.
  - Any other value: the type is `%T` and the message is `fmt.Sprint(value)`.
  - The stack is taken at the recover, so it includes the panic site. On `runtime.Goexit` (no recover value) the span
  ends Unset.

**What a marked span gets:**
- status ERROR with an empty description;
- `error.type`;
- **no `exception` event.** semconv `exceptions-spans` is deprecated in
  favor of exception log records, the event would only repeat `error.type`,
  and these are new APIs with no compatibility burden. A36 decides whether
  DB spans keep their type-only event (open in the A36 row).

**`error.type` value.** It is also the `exception.type` of the log record:

| Language | Override (wins) | Default |
|---|---|---|
| Go | an `ErrorType() string` method anywhere in the Unwrap chain (the upstream semconv convention) | `semconv.ErrorType(err)` from the pinned `semconv/v1.43.0` (`error_type.go`), called under `recover` because a typed-nil receiver can panic (fallback `%T`). It honors the method and strips a single-`%w` `*fmt.wrapError`; `*fmt.wrapErrors` (several `%w`), `*errors.joinError` and `*errors.errorString` (`errors.New`) stay shared buckets, so the docs recommend `ErrorType()` on application error types. Naming quirk: a pointer type prints the package name (`*fs.PathError`), a value type the full import path. |
| Python | a non-empty `str` class or instance attribute `__otel_error_type__` (namespaced, so library fields such as `error_type` are never read) | `_db_status._qualified`: `module.qualname`, bare for `builtins` / `__main__`. Contrib instrumentations use `__qualname__` (unqualified) and the SDK keeps `__main__.`. Both differences are documented. |
| Node.js | a non-empty string under `Symbol.for('otel.error_type')` (own or inherited, e.g. a `static`/prototype getter), so payload fields such as `errorType` are never read | `name` when it is not `"Error"`, else a non-empty `constructor.name`, else `"Error"`. A non-`Error` value gives `"Error"`. |

The defaults are native to each language. Cross-language grouping (one
query for every language) needs the override; the demo uses it to keep its
pinned literals (`OrderRejectedError`, …). Every A45 test suite checks that
the override wins.

**The log record.** The span function or the record function hands the
helper's log channel exactly one record per marked span (nesting below). The
channel's level and exporter rules then apply (ADR-014 Negative: with logs
disabled the detail is kept nowhere; the span is still marked).

- **Content:**
  - severity ERROR;
  - event name `exception` where the helper's channel exposes one: Node.js
    `eventName`. Python logging and the Go slog bridge expose none. The Go
    log API has `Record.SetEventName`, but the record stays on the slog
    channel so that it shares the stdout fallback and the A36 path.
    Documented.
  - body = the message: Go `errorText(err)` (`go/logging.go:418`, safe for a
    typed nil), Python `str(exc)`, Node.js `err.message`, or the string form
    of a non-`Error` value;
  - attributes `exception.type` (= `error.type`), `exception.message` (= the
    body) and `exception.stacktrace`. Go uses `debug.Stack()` at the marking
    call, so for a returned error it shows the `WithSpan` frames, not where
    the error was made (documented). *Corrected 2026-11-17 (A45 follow-up,
    DE12a scorecard, review round 1):* Go keeps the `runtime.Stack` format
    (the semconv Go representation) with the leading helper frames removed,
    as `cloud.google.com/go/errorreporting` `chopStack` does: the marking
    path (`runtime/debug.Stack`, `failureStack`, `emitFailureRecord`,
    `applyFailure`, `failSpan`, `RecordFailure`, `WithSpan` and its
    closures), then each leading `panic(...)` + `WithSpan` closure pair (an
    inner layer's re-panic). The first frame is the caller of `WithSpan` or
    `RecordFailure`, or for a panic the original `panic(...)` frame followed
    by the panic site, in every layer. The `goroutine N [running]:` header
    stays. `debug.Stack` keeps at most 100 frames, but long paths can make
    it tens of KiB: above 12 KiB it is cut in the middle (the innermost and
    outermost frames, one `...N frames elided by otel-helper...` line), so
    the record stays under Loki's 64 KiB structured metadata and the stdout
    line under containerd's 16 KiB split (review round 2). A text of helper
    frames only is kept. The package prefix is read from the running code.
    Python uses
    `traceback.format_exception(exc)`. Node.js uses `err.stack`.
    *Corrected 2026-11-17 (same round):* Python formats the traceback without
    its leading frames from the helper's own modules, matched by module name
    (the `_span_scope` `yield`
    the exception is thrown into and a decorator wrapper), so it runs from the
    frame of the `with traced(...)` block or the decorated function to the
    raise site; the exception's own `__traceback__` is not changed. Node.js
    `err.stack` is cut at V8's `Error.stackTraceLimit` (10). An error made
    synchronously in a `withSpan` callback spends 8 of them on helper and
    OpenTelemetry frames; an error made after an `await` keeps only the
    callers that `await` the result (as `async` frames). Documented; the helper does not change the limit (a process-wide
    setting).
- **Ids.** The record is emitted in the context of the marked span, even
  when the record function gets an explicit span that is not current:
  - Python logs inside `trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False)`;
  - Node.js passes `trace.setSpan(context.active(), span)`.

  It is emitted whether or not the span is recording. An unsampled span
  still has its ids, and principle 8 says no telemetry is dropped silently.
- **Channel**, one per language, shared with A36:
  - Go: the helper's per-record slog handler (`go/logging.go` `switchHandler`).
    It writes through the OTel bridge while a log pipeline is installed,
    otherwise to the stdout JSON fallback.
  - Python: the logger `staffops_otel_helper.failure`, routed as an
    application record by the routing checks only, through a separate
    predicate in `ConsoleFallback.handle`, `DiagnosticsToStderr.handle` and
    `SetupDiagnostics.handle`. It goes to the stdout JSON fallback without an
    exporter, to OTLP only with one, and is never copied to stderr.
    `is_diagnostic` still covers it, so `_reenable_diagnostic_loggers`
    re-enables it after an application `dictConfig` (see the D6 note of
    2026-11-17). Its own level is set to DEBUG at the first record when it is
    NOTSET, so it does not follow the diagnostics level (D6 note). With no exporter that guard is not installed
    (`logging_setup.py:242-247`), so at emit time the helper also sets
    `disabled = False` on this logger, which it owns. Test: `dictConfig`
    with and without an exporter, and the record reaches the app's handler
    or the fallback. The three attributes go through `extra=`,
    without `exc_info`. The contrib bridge's `exc_info` path would overwrite
    `exception.type` with `__name__`, and `exception.message` with
    `args[0]`.
  - Node.js: the helper's `write()` path (`logging.ts`), with the three
    attributes set explicitly. sdk-logs 3.0.0 `_setException` prefers `code`
    for `exception.type` unless the attribute is already set.
- **Stdout ids.** Records on the stdout fallback carry `trace_id` and
  `span_id` (contract A23 amendment of 2026-11-11, parity case
  `logging.stdout_span_context`). None of the three languages does this yet.
  A45 implements that part and the case's marker moves from `xfail:A36` to
  pass; A36 reuses it.

**Nesting.** *Ruled 2026-11-17 by the owner after the implementation review
(replaces the once-per-failure mechanism of review rounds 1–3).* **One
record per helper span that marks the failure.**
- When a failure crosses several helper spans (A calls B, B calls C, C
  fails), every span it crosses gets status ERROR and `error.type`, and every
  one of them hands its own record to the channel, in its own span context.
  A failure through 3 helper spans gives 3 records, one per span.
- `RecordFailure` / `record_failure` / `recordFailure` always records.
- There is no marker, no object mark and no chain walk for deduplication.
  Go still walks the error tree for the cancellation-leaf rule and for
  `error.type`, bounded at 256 with cycle tracking and `Unwrap` under
  `recover`.
- Applications control the volume: use the span function only at the layers
  that should report, and call the record function where a handled failure
  should report.
- **Why:** the implementation review found that deduplication caused most of
  the defects:
  - a check-then-act race in Go under fan-out (8 records for one sentinel);
  - double records when no `WithSpan` enclosed the second marking (Go only);
  - lost records for distinct value-typed Go errors;
  - extra records with concurrent traces sharing an exception object
    (Python, Node.js);
  - different behavior per language without a valid trace.

  Per-span recording is simple, predictable and the same in every language.
- **Deviation:** semconv recording-errors says an exception propagated to
  the caller SHOULD be recorded (or logged) once. The helper records once per
  operation that failed, and each record names its own span. Documented.

**Root-span functions.** Python `start_root_span` and Node.js `startRootSpan`
apply this rule: no message, no stack, no description and no event on the
span, plus one record. This is a behavior change, so it goes in the
CHANGELOG (Python, Node.js). Go `StartRootSpan` stays a plain span starter;
callers use `WithSpan` with `trace.WithNewRoot()`.

**Documented behaviors** (HOW-TO per language):
- **Counting.** An error rate per span name counts every layer a failure
  crosses. To count failures, use SERVER/CONSUMER or root spans, or the log
  records.
- **Handled failures.** A failure the outer code handles leaves the inner
  span ERROR and the outer span Unset, as semconv recording-errors says.
- **Ok.** If the application set Ok earlier, the API ignores the ERROR (Ok is
  final), but `error.type` and the record are still added.
- **Plain SDK spans are outside the rule.** A Python `start_as_current_span`
  inside a helper span still writes the message (SDK `use_span`), and the
  helper's nesting does not see it.
- **HTTP mapping.** A thrown `HttpError(404)` makes the helper span ERROR
  while the SERVER span stays Unset (semconv: 4xx is Unset on SERVER). A 500
  returned without throwing leaves the helper span Unset.

**Tests per language:**
- failure → ERROR, empty description, `error.type`, no event, one record
  with the span's ids and the three attributes (also on the stdout
  fallback), failure propagated by identity;
- success → Unset, no record; never Ok;
- override wins;
- cancellation → Unset and no record; timeout → ERROR;
- nested (3 spans) → 3 records, one per span with that span's ids, all
  spans ERROR. Python uses a built-in `ValueError` and a dataclass
  exception;
- gRPC `CANCELLED` → Unset and no record; Go `errors.Join(own, ctx.Err())`
  → ERROR;
- override under the namespaced key wins, and a plain `error_type` /
  `errorType` field is ignored;
- explicit span that is not current → that span's ids; unsampled parent →
  record emitted;
- span marking without a log pipeline;
- Go:
  - a panic with a slice value is re-raised by identity, with 1 record per
    span it crosses;
  - a panic with an `error` value uses the override;
  - a typed-nil `ErrorType()` falls back to `%T`;
  - `Goexit` → Unset; errgroup under `-race`;
- Python:
  - an `async def` function decorated;
  - decorating a generator function → `TypeError`;
  - a sync function returning an awaitable → one warning;
  - forbidden kwargs → `TypeError`;
  - after `logging.config.dictConfig({"version": 1})`, a failure record is
    still exported;
- Python and Node.js: the root-span functions follow the rule.

No parity case beyond `logging.stdout_span_context`: the fixture has no kind
for application spans (none invented here).

### Justification
- One rule, written once per language and used by every application, gives
  the same span for the same failure (ADR-016 Rationale).
- ERROR without a description is a **deliberate deviation** from semconv
  recording-errors ("description SHOULD be the exception message"), under
  that page's sensitive-data carve-out and ADR-014.
- Cancellation as Unset follows semconv: HTTP client spans say "the
  cancellation SHOULD NOT be treated as an error", gRPC SERVER spans leave
  `CANCELLED` out of the error codes, and the Python API's `use_span` already
  catches only `Exception`. The trade-off: the instrumentation's gRPC CLIENT
  span still marks `CANCELLED`, while the helper span above it stays Unset.
- Severity ERROR for every record is a deliberate deviation from semconv
  `exceptions-logs` (WARN for exceptions the caller is expected to handle):
  the helper cannot know whether a caller handles a propagated failure.

### Trade-offs
- The defaults differ by language; cross-language grouping needs the
  override.
- A wrapped failure whose chain holds no recorded link gets its own record.
  A group of failures is recorded again even when its members were recorded.
- Go records a returned error's stack at the marking point, not where the
  error was made.
- One more ERROR record in applications that already log the same failure.

### When it would be wrong
- Applications mostly need the origin stack of Go errors. Then a stack-
  carrying error type would be needed, and that is out of scope.
- The `exception` event turns out to be read by a backend feature the
  platform uses. Then restore a type-only event (additive).

### Reversal action
- **Delegate to upstream when it exists:** when the SDKs and instrumentations
  ship the exception-as-log mode (`OTEL_SEMCONV_EXCEPTION_SIGNAL_OPT_IN=logs`,
  OTEP 4430, the 2026 span-events deprecation), the helper's record moves to
  that mode instead of its own channel. Revisit also when spec issue #5005
  (error-status APIs) lands an API that sets status on failure.
- If the owner reverses ADR-016 decision 4 (handled business errors count
  by default), add a classification callback to the span function.
- If the record is noisy for applications that already log, add an option
  to skip the record; span marking stays.
- If the event is needed, restore it with only `exception.type`.

All of these are additive in the next minor.

### Alternatives
- **Mark only in a SpanProcessor** (no API): rejected. A processor cannot
  see the exception, and status cannot change in `OnEnd`.
- **Record once per failure** (dedup by object identity and a cause-chain
  walk, review rounds 1–3): implemented, then rejected by the owner on
  2026-11-17 after the implementation review. It was complex in three
  languages, and its races and edge cases lost or duplicated records (see
  "Nesting").
- **A fully qualified type everywhere:** rejected. Go has no stable
  qualified name, and contrib instrumentations do not use one.


### Amended 2026-11-19 — HTTP, gRPC and framework spans (task A37, ADR-014 decision 4)

Owner decisions of 2026-11-19 (A37 row of `tasks.md`). The D15 record rule
and the A36 event rule extend to the spans of the helper's HTTP and gRPC
instrumentations. Two roles:

| Role | Spans | Event | Description | Record |
|---|---|---|---|---|
| **Server / framework** | Python FastAPI / ASGI SERVER spans, gRPC SERVER spans (sync and aio); Node.js instrumentation-http SERVER spans, instrumentation-express spans, instrumentation-grpc SERVER spans | kept, `exception.type` only; at most one per exception object per span | dropped (ERROR kept) | one ERROR record per span on the D15 channel, in the span's context, sampled or not; none for a cancellation |
| **Client** | Python requests, httpx, gRPC client (sync and aio), the other ASGI spans (INTERNAL, `send` / `receive`); Node.js instrumentation-http CLIENT, instrumentation-undici, instrumentation-grpc CLIENT | kept, `exception.type` only (none where the instrumentation records none) | dropped | none |
| **Go otelgrpc** (client and server) | — (otelgrpc records no event) | — | dropped | none |
| **.NET gRPC SERVER** *(row added 2026-11-30, owner ruling C21 (a))* | Grpc.AspNetCore calls (the ASP.NET Core SERVER span) | none: Grpc.AspNetCore catches the handler's exception, so it never reaches ASP.NET Core | dropped (none is set) | **none** from the helper; Grpc.AspNetCore's own `ErrorExecutingServiceMethod` ERROR log (category `Grpc.AspNetCore.Server.ServerCallHandler`, in the request's activity) carries the detail, without `error.type` / `rpc.*` — a documented .NET difference (`specs/dotnet-otel-helper/design.md` D-NET18) |

**Record content.** Body and `exception.message`: the first recorded
exception's message (Python `str(exc)`, Node.js `err.message`); `exception.type`:
the D15 `error_type` / `errorTypeOf`; `exception.stacktrace`: Python the
exception's traceback without the helper's frames, Node.js `err.stack`.
Without an exception object, the dropped description is the body and
`exception.message` (Node.js gRPC server: `grpc.error_message`, type
`grpc.error_name`, no stack, as instrumentation-grpc hands the span no error
object); neither: no record. Python gRPC aborts (`grpc.aio.AbortError`, the
bare `Exception()` of the sync `context.abort`) carry no details in their own
message (`Locally aborted.`): their body is the dropped description
(`<code>:<details>`) when contrib set one (the six server codes). Attributes:
`error.type` (the span's value when it has one at the end, else the
exception's type) and, where present on the span or in its start attributes,
`http.request.method`, `http.route`, `http.response.status_code`,
`http.method`, `http.status_code`, `rpc.system`, `rpc.system.name`,
`rpc.service`, `rpc.method`, `rpc.grpc.status_code`,
`rpc.response.status_code` — never URL or query keys. A cancellation (the
D15 rule: Python `is_cancellation`, Node.js `isCancellation`, and a gRPC
`CANCELLED` status on a Node.js server span) writes no record and keeps its
type-only event.

**Mechanics.**
- *Python:* the helper's TracerProvider (an SDK subclass) wraps the tracers
  of the scopes `opentelemetry.instrumentation.fastapi`, `.asgi`, `.requests`,
  `.httpx` and `opentelemetry.instrumentation.grpc*`; their spans' instance
  methods are patched (the A25/A36 pattern). Recording spans write the record
  at `end()` (after `error.type`, A46). Unsampled spans: contrib checks
  `is_recording()` before it records anything, so the helper's unsampled
  server span answers `is_recording()` — still `False` — by arming the record
  when it is asked from `trace.use_span`'s exception handler (the frame is
  checked against `use_span`'s code object; ASGI and gRPC both pass the
  escaping exception through `use_span`), and from contrib calls that do not
  check (`record_exception` of the gRPC interceptors), then writes it at once
  or at `end()`. A foreign global TracerProvider gets none of this (as A28).
- *Node.js:* `bindProviders` hands each core instrumentation a forwarding
  TracerProvider whose spans (recording or not; Node.js instrumentations call
  the span API without checking) are patched: `recordException`, `setStatus`,
  `setAttribute(s)` (drop `grpc.error_message`, keep the record attributes)
  and `end()` (write the record).
- *Go:* `grpcErrorTypeHandler.HandleRPC` passes otelgrpc a copy of
  `*stats.End` whose error has the same code and an empty message
  (`status.Error(code, "")`); status code, `error.type`,
  `rpc.response.status_code` and the RPC metrics are unchanged. Not a span
  wrapper: a non-SDK span in the RPC context fails the `sdktrace.ReadOnlySpan`
  assertions of `spanErrorType` (`errortype.go:28-42`) and of application code.
- *.NET:* parked (`specs/dotnet-otel-helper/tasks.md` C20, C21).
  *Un-parked 2026-11-30 (owner):* `RecordException = false` on ASP.NET Core
  and HttpClient, a helper type-only event, the server record from the
  `Microsoft.AspNetCore` DiagnosticListener unhandled-exception events
  (sampled or not), descriptions dropped in the sanitizing processor
  (`specs/dotnet-otel-helper/design.md` D-NET18). Difference: Grpc.AspNetCore
  catches handler exceptions itself, so .NET writes no helper record for a
  gRPC server failure (the framework's own correlated ERROR log stands in;
  owner ruling C21 (a) of 2026-11-30: keep it documented, table row above).
  The same change applies contract A42 on .NET: a 5xx SERVER span's
  `error.type` is the status code (the sanitizing processor).

**Documented only (decision 6):** Python `uvicorn.error` writes its own
ERROR record with the traceback and no trace context for every unhandled
exception, and .NET Kestrel writes a duplicate correlated one; the HOW-TOs
give the application-side fix (Python: a `logging.Filter` on `uvicorn.error`
dropping its `Exception in ASGI application` records — an
`@app.exception_handler(Exception)` does not help, as Starlette's
`ServerErrorMiddleware` re-raises after calling it, and raising the logger's
level also hides uvicorn's startup errors; .NET: `UseExceptionHandler` or a
logging middleware, or a filter on the `Microsoft.AspNetCore.Server.Kestrel`
category).

*Amended 2026-11-19 (A37 review round: observability and code-review;
coordinator rulings R1–R3):*

- **R1 — a record only for a failed server span.** HTTP (Python FastAPI /
  ASGI, Node.js http SERVER and express): the span was set ERROR (a 5xx
  response), or, in Python, an exception escaped the span (seen in
  `trace.use_span`'s handler; Starlette then answers 500); an exception the
  application recorded and answered with 2xx / 4xx writes none; Node.js
  express also skips an error carrying an integer `status` / `statusCode`
  in 400–499. gRPC (Python and Node.js): the status code set after start by
  the application or the instrumentation (`rpc.grpc.status_code`; the start
  value is contrib's placeholder `0` and is never used) is one of `UNKNOWN`,
  `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`,
  `DATA_LOSS` (2, 4, 12, 13, 14, 15); with no code, a handler failure that
  escaped (Python) or that instrumentation-grpc reported (Node.js) writes one,
  as the client sees `UNKNOWN`. So `NOT_FOUND`, `INVALID_ARGUMENT`, a
  cancellation and a handled exception write none. contrib gRPC's servicer
  context sets the code and the status on unsampled spans too (it does not
  check `is_recording()`); ASGI does not, so an unsampled ASGI span decides
  from the escaping exception alone.
- **R2 — the record's `error.type` does not depend on sampling.** HTTP: the
  response status when a 5xx is known on the span, else `500` (an escaping
  exception is answered with 500); gRPC: the D16 code name of that code
  (`grpc_error_type` / `grpcErrorType`), `UNKNOWN` without a code. An
  unsampled Python ASGI record also gets `http.response.status_code` = `500`.
  Record attributes keep their integer / boolean types.
- **R3 — Go otelhttp client spans drop the description too.** otelhttp v0.72.0
  writes `err.Error()` of a failed round trip as the description
  (`transport.go:302,378,395`); a `*url.Error` quotes the whole URL, so a
  presigned URL's credential, signature and session token reached the span
  (A28 redacts only `url.full`). `NewHTTPTransport`'s span wrapper
  (`go/urlredact.go` `redactingSpan.SetStatus`) keeps the code and drops the
  text; the request context keeps the SDK span. A security fix, and defense
  in depth: a custom `RoundTripper`'s error and a body read/write error can
  quote the URL too.
- *Amended 2026-11-19 (re-review round: observability N1, N2, N5, N6;
  code-review L3):* **HTTP failed-span rule (Python):** the response status
  decides when one is known — the helper wraps contrib asgi's module-level
  `set_status_code`, which `otel_send` calls for sampled and unsampled spans
  alike (contrib 0.63b0 and 0.66b2), so an unsampled span that records an
  exception and answers 5xx itself writes its record as a sampled one does;
  without a known status only an escaping exception counts (an app's own
  `set_status(ERROR)` alone does not), so sampled and unsampled agree.
  **R2 wording:** the record's HTTP `error.type` is the 5xx status when
  known, else the span's `error.type` (Node.js http SERVER: the error's
  `name`), else the exception's type (D15 `error_type` / `errorTypeOf`); an
  exception escaping after a response below 500 started keeps that status
  and gets its type; `http.response.status_code=500` is added (Python) only
  when no response started. Python `record_exception` attributes passed by
  the application are dropped on covered spans (type-only event). grpcio's
  `grpc._server` "Exception calling application" log is documented only, as
  `uvicorn.error`.
- **An application's own description.** Python and Node.js drop every ERROR
  description on the covered spans, the application's own `set_status` /
  `setStatus` on a server span included. Go keeps an application's
  `SetStatus` description on the RPC span when the RPC ends OK or with a code
  otelgrpc leaves Unset; on a failure otelgrpc's own `SetStatus` replaces it,
  now with an empty description.
- **Loud internal failures.** A swallowed internal error in the record or the
  event path is one warning per process on the diagnostics channel, naming
  only the exception type. Python also self-tests the `use_span` hook when
  the provider is built and warns once (naming the effect: unsampled HTTP
  and gRPC server spans write no record) when it does not arm.

**Reversal action:** restore the previous behavior per role by removing the
span patch (Python: the scope list in `_exception_detail.py`; Node.js: the
`bindProviders` wrap; Go: the `*stats.End` copy). If the upstream
exception-as-log mode (`OTEL_SEMCONV_EXCEPTION_SIGNAL_OPT_IN=logs`) ships in
these instrumentations, the helper delegates to it instead (as D15).

### Amended 2026-12-09 — handlers that panic or throw (task A68)

*Not reviewed yet.* In Go, otelhttp ends the SERVER span with a deferred
`span.End()`. The SDK's `End` calls `recover()`, writes an `exception` event with
`exception.message` (the panic's text: `panic(fmt.Errorf("bad %s", r.URL))`
exported the raw query) and goes on with the panic. The span stayed Unset and no
record was written: against the row **Server / framework** above and ADR-014.

**Choice, Go HTTP** (`NewHTTPHandler`). The helper's inner handler recovers, applies
the rule, and panics again with the same value:

| The handler | Span | `exception` event | Record |
|---|---|---|---|
| panics | ERROR without description; `error.type` | `exception.type` only | one, sampled or not |
| panics with `http.ErrAbortHandler` or a cancellation (D15: every leaf `context.Canceled` or gRPC `CANCELLED`) | Unset | `exception.type` only | none |
| calls `runtime.Goexit` | Unset | none | none |
| one of the last two, after it sent a 5xx | ERROR, `error.type` = the status code (A40) | as above | none |

- **`http.ErrAbortHandler` is not a failure.** net/http defines it as the silent way
  to abort a response, and `WithSpan` treats it so. The type-only event stays,
  because `httputil.ReverseProxy` also uses it when a backend breaks off. Only the
  value itself counts, as in net/http: an error that wraps it is a failure.
- **`error.type`**: a value already on the span stays; else the status code when the
  handler sent a 5xx (or 600–999); else the D15 type of the panic value. *Not* `500`
  as in Python and .NET when nothing was sent: net/http answers nothing to a panic, it
  closes the connection.
- **The record** (logger `otel-helper`, D15 "Channel"): body and `exception.message`
  = the error's text or `fmt.Sprint(value)`, `exception.type`,
  `exception.stacktrace` from the panic site, `error.type` by rule R2 (the 5xx
  status, else what `RecordFailure` gave the server span, else the type),
  `http.request.method`, `http.route` (the matched pattern), and
  `http.response.status_code` only when the handler sent a header. Never the URL. The text is the
  application's: an error that quotes the URL now has it in the log, not on the span (ADR-014).
- **The SDK's event is gone**: otelhttp gets a span whose `End` calls the SDK's
  `End`, so the SDK's `recover()` is not called by the deferred function itself and finds nothing.
  The context keeps the SDK's own span.
- The application's panic is unchanged: the same value, an outer recovery
  middleware and net/http's log work as before. A failure of the helper while it
  records is contained and reported once per process, with its type only.
- Unchanged, as otelhttp does it: no `http.server.request.duration` point and no
  route in the span name for a request whose handler panicked.

**Choice, gRPC.** Go needs no change: otelgrpc ends the span inside
`stats.Handler.HandleRPC`, not in a deferred call, so the SDK finds no panic; without
a recovery interceptor the process ends, and with one the RPC fails with the status
it returns, whose text A37 removes. Python and Node.js had a gap next to this one, and D16
already says what is right (a SERVER span with one of the six server codes is ERROR,
with the code name as `error.type`):

| Handler | Before | Now |
|---|---|---|
| Python, raises or `abort_with_status` with a server-error code | span Unset without `error.type`; record written | ERROR and `error.type` (`UNKNOWN`, or the code) |
| Node.js, throws (grpc-js answers `UNKNOWN`) | no SERVER span, no record | a SERVER span ERROR, `rpc.status_code` and `error.type` `UNKNOWN`, the type-only event, one record with the stack; grpc-js gets the same error |
| Node.js unary or client-streaming, calls back with an error without a `code` | span Unset without `error.type`; record written | ERROR and `error.type` `UNKNOWN` |

The status of the call decides, never an attribute that the application can set. One
case stays: a Node.js unary handler that calls back and then throws; its span has ended
`OK` before, and grpc-js sends `UNKNOWN` (`nodejs/HOW-TO.md` section 3).

**No gap:** Python FastAPI / ASGI and Node.js HTTP and express (A37), .NET HTTP (D-NET18,
C20) keep the type on the span and write the record. .NET gRPC writes none by
owner ruling C21 (a), and Grpc.AspNetCore catches the exception, so no text reaches the span.

**Justification.** The rule above, applied to the one server path it missed; a
failure that a span shows as a success cannot be counted.

**Trade-offs.** A panicking Go handler and a raising gRPC handler now count as errors in
span metrics. net/http still logs the panic itself, without trace ids.

**When it would be wrong.** An application uses panics as control flow across
`NewHTTPHandler` with an outer recovery that answers normally: it gets an ERROR span
and a record for each (it can recover inside the handler instead).

**Reversal action.** Go: remove the recover branch of `httpErrorTypeHandler` and the
`End` of `serverSpan` (the SDK's event comes back). Python: the status line in
`_grpc_status.py` `end()`. Node.js: the `threw` branch in `grpc-call.ts` and the
status line in `exception-detail.ts`.

**Alternatives.** Rewriting the event in a span processor: rejected, Go's SDK gives
processors a read-only span at the end. Recovering outside otelhttp:
rejected, the SDK's event is already written and the span has ended. Recording and not panicking again:
rejected, it changes the application.

### Amended 2026-12-09 — bounded failure texts and the Go panic point (task A71, parts 1 and 3)

*Implemented, review open.* Amends this section, its A37 and A68 amendments, the D16
amendment of 2026-12-08 ("The text") and the A70 amendment.

**Part 1 — one length rule for every helper failure text.** Before, only the Redis and AWS
records (A52, A53) were bounded: an application error that quoted a 1 MB URL made a 1 MB
record, in every language. Now, in Go, Python, Node.js and .NET:

| Text | Bound |
|---|---|
| The body and `exception.message` of every failure record the helper writes (D15 `WithSpan` / `RecordFailure` / `record_failure` / `recordFailure` / `Failures`, the HTTP server records of A37 and A68, the DB, Redis and AWS records of A36, A52, A53, the gRPC records) | 4096 characters |
| The status description the helper writes or passes on (Python: the URL processor passes an instrumentation's description, redacted; Go, Node.js, .NET and the rest of Python write none, unchanged) | 4096 characters |
| `exception.message` of an exception event the helper keeps (Python: the URL processor, for instrumentations outside the A37 list) | 4096 characters |
| `exception.stacktrace` of a record or of such an event | 12 KiB: Go and Python 12288 bytes of UTF-8, cut in the middle by whole lines (the A36/A52 rule, now also for D15 records in Python); .NET 12288 UTF-16 code units, the same cut (new); Node.js: a stack above 12288 characters keeps its header with the message cut by the text rule and at most 8 KiB of frames (the A52 frame bound) |

*Characters* are what the language's strings count, as A52 counts them: Go bytes of
UTF-8, Python code points, Node.js and .NET UTF-16 code units. **The rule:**

1. **Mask first.** The text gets the masking that already applies to it, and only that:
   the A52/A53 rules for Redis and AWS, Python `redact_text` (the ten A28 names) in the URL
   processor. ADR-014 keeps the application's own text unmasked; that does not change.
2. **Bound the work.** A rule that scans reads at most the first 16384 characters (Go
   bytes); the rest is not read and counts as cut. A stack that is scanned
   (Python `redact_text`; no other language masks a stack) is read as the whole lines
   within its first and its last 16384 characters: a line that a window boundary cuts is
   left out before the masking, because its piece can start inside a parameter name
   (`nature=` of `X-Amz-Signature=`) or a value that no rule recognises; the two parts are
   joined by an elided-marker line (corrected after the review, H1: the first text said the
   joining line was always removed by the middle cut, which a value that masking shrinks
   disproved).
3. **Cut after.** A text longer than 4096 keeps its first 4096 characters and ends with
   `... (cut by otel-helper)` (the A52 marker). The cut backs off so that it is never inside
   a UTF-8 sequence (Go), a surrogate pair (Node.js, .NET) or a percent escape (a `%` or
   `%X` left at the end is dropped, again until no `%` is among the last two characters:
   `%%` leaves none; review L5). A text that already is the output of the rule (it
   ends with the marker and has at most 4096 characters before it) is kept, so the rule
   gives itself back when it runs twice (the A52 texts pass a second time at the record
   channel).
4. **Where.** One choke point per language, so no record path is missed: Go
   `emitFailureRecord`; Python `emit_exception_record` and the URL processor's
   `set_status`, `record_exception` and `add_event`; Node.js `emitFailureRecord` (text)
   and `exceptionRecord` (stack); .NET `FailureLog.Write` and `DbExceptionLog.Write`. The A52
   functions keep their own rules and now cut with the same back-off (Go `ext/otelredis`
   `bound`, Python `cut_end`, Node.js `cutEnd`). Python and .NET also cut the message line
   inside the stack first, so the middle cut keeps the type line.

A cut keeps what an operator needs first (the start of the message, the innermost and
outermost frames); the marker says that the record is not the whole text.

**Part 3 — the point of a panicked Go HTTP request.** otelhttp records
`http.server.request.duration` and names the span with the route only after the handler
returned, so the A68 handler panic left no point and a span named by the method only. Now,
when the handler panics with a failure (not `http.ErrAbortHandler`, not a cancellation,
not `runtime.Goexit`: the A68 rules), `httpErrorTypeHandler` records **one** point before
the panic goes on, sampled or not, on otelhttp's own instrument (same meter scope and
version, `httpconv.NewServerRequestDuration` with otelhttp's buckets), with otelhttp's
attributes for a request (`http.request.method`, `url.scheme`, the protocol name and
version, `http.route` from the matched pattern, the Labeler's attributes) and:

- `error.type` by the rule of a failed request: what `RecordFailure` gave the server span,
  else the Labeler's, else the 5xx status the handler sent, else the D15 type of the panic
  value — the value the span gets;
- `http.response.status_code` only when the handler sent a header (net/http answers
  nothing to a panic).

The duration runs from the span's start (`otelhttp.StartTimeFromContext` when set, else the
time the helper's handler was entered). The span is named `{method} {route}` as otelhttp
names a request that returns, whenever a pattern matched — for every handler that does not
return, as otelhttp would have named it. The panic goes on with the same value;
`http.ErrAbortHandler`, a cancellation and `runtime.Goexit` keep the A68 rules and still
record no point (otelhttp records none for them either).

**Justification.** One number and one order (mask, then cut) in four languages; 4096 is
A52's, 12 KiB is the stack bound Go and Python already had (Loki's 64 KiB structured
metadata, containerd's 16 KiB line). A failed request that no metric counts is the gap A68
closed on the span. *Review L4:* the .NET stack bound is 12288 UTF-16 code units, not bytes
(up to three times that in UTF-8). Node.js and .NET look for the message only near the start
of the stack (its first 256 characters within the first 1024) and compare once, so a long
message that is not quoted costs linear work; when it is not found, the stack's first line
is cut by the text rule, so the type line stays. Node.js also bounds an
`exception.stacktrace` that an extension's `recordAttributes` adds, at the record channel,
when it is longer than 12 KiB + 4096 characters (review L6).

**Trade-offs.** A record of a longer text loses its end; an operator who needs it has the
application's own logs. The Go point is recorded by the helper, not otelhttp: a new
attribute of a later otelhttp release is missing on this one point until the helper adds it
(`TestA71PanicPointMatchesOtelhttp`: a panic after a 503 and a 503 that returns share one
data point).

**When it would be wrong.** A backend accepts records of any size and the owner wants the
whole text; an application uses panics as answers (A68).

**Reversal action.** Part 1: remove the bound at the choke points listed in rule 4. Part 3:
remove `recordPanicPoint` and the `SetName` in `recordHandlerPanic`.

**Alternatives.** The SDK's `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT` / log record limits:
rejected, they cut inside a character or an escape, after the work, and apply to every
attribute. Let otelhttp record the point (recover, return through otelhttp, panic again
outside): rejected, otelhttp would record `http.response.status_code=200` for a request that
was never answered.

**Tests.** Per language: 1 MB texts in every record path (application, DB, HTTP), the cut
at every length around 4096, a multi-byte character and a percent escape at the cut, a
second pass, a time limit; Python status descriptions and exception events; Go: one point
per panicked request with `error.type`, the route and no status, none for an abort, a
cancellation and `Goexit`, the span name, sampled and unsampled. No parity case: the fixture
has no failure-record kind and no panicking handler.

---

## D16 — Protocol span error attributes (R12; tasks A38, A40, A44, A46; A43 upstream)

Added 2026-11-17. Go, Python and Node.js; .NET keeps its own behavior
(parked backlog). Found by the demo (run `20261116t1812`) and the gateway
span metrics, which break the error rate down by `error.type`.

> *Corrected 2026-11-17 (spec review round 1, `spec-refuter`): the first
> draft had no decision format, no D1 amendments, missed `driver.ErrSkip`,
> left R12 unscoped (Redis and AWS spans fell under it), failed the trace
> gate, and had parity holes (gRPC server `UNKNOWN`, client errors without
> a code, MySQL client error numbers, `EPIPE` as a SQLSTATE, SQLite
> `db.namespace`), a Go "only if absent" it cannot implement, and silent
> fallbacks. This version replaces it.*
>
> *Corrected again 2026-11-17 (review round 2): the Go HTTP metric no longer
> depends on the span being sampled; the Go SQL getters return nothing for
> `driver.ErrSkip`; Python SQLite span names drop the file path; SQLite gets
> no Go diagnostics line; the upstream-release claim says who checked what.*
>
> *Corrected again 2026-11-17 (review round 3): a Labeler `error.type` set by
> the application wins over the helper's status code on the Go HTTP metric.*
>
> *Corrected again 2026-11-18 (review round 4): the Python SQLite drop and
> rename (rounds 2–3) cannot work, because contrib sets the namespace keys
> before the system attribute; Python SQLite is a documented residual
> instead.*
>
> *Corrected 2026-11-18 (Go implementation review: `observability`, `dev`,
> `code-review`). These points supersede the text below where they differ:*
> 1. *An explicit `WithDBNamespace` value applies to SQLite too and is used
>    as given (not validated: a SQL Server name such as `my db` is
>    legitimate); "SQLite gets no `db.namespace`" covers only the DSN step.*
> 2. *Go HTTP metric precedence: the `RecordFailure`/`WithSpan` type recorded
>    for the request's own SERVER span (a per-request holder, written only
>    when the marked span's SpanContext equals the server span's, so a failing
>    child span never counts; sampled or not), else an `error.type` already
>    on the recording server span, else an application Labeler value (the
>    helper adds nothing), else the status code. With no valid local server
>    span context (no TracerProvider, or traces disabled: the no-op tracer
>    hands back the caller's remote context) the metric gets the status
>    code (review round 2).*
> 3. *SQLSTATEs without a digit, including application-defined letter-only
>    codes, become `_OTHER`.*
> 4. *gRPC code above 16: the span gets `_OTHER`, otelgrpc's own metric gets
>    `CODE(n)` (documented difference).*
> 5. *Parity cases are deferred to the end of the batch, after Node.js: the
>    four runners reject unknown expect fields and the drivers cannot answer
>    a 5xx or a gRPC error, so the cases and the runner/driver changes land in
>    one change; A46 stays open until then. The snapshot fields are
>    `server_span_error_type` and `client_span_error_type`, not one
>    `span_error_type`.*
> 6. *Go DSN parsing hardening (secret-leak review; URL rule and keyword
>    rule revised in review round 2): `postgres://`, `postgresql://` and
>    `sqlserver://` URLs are parsed with `url.Parse` as pgx does (path, then
>    `?dbname=` / `?database=`), and a parse error makes the DSN unknown;
>    a keyword `dbname` containing `=` is rejected by the name check; a MySQL
>    candidate containing `@`, `(` or `)` is unknown; ADO/ODBC values honor
>    `{...}` (with the `}}` escape) and quotes, and an unterminated value makes
>    the DSN unknown; any name from the DSN or `PGDATABASE` containing
>    `@ : , = ( ) { }` or whitespace is unknown (no attribute, the diagnostics
>    line); pgx `database=` / `?database=` are read (`dbname` wins); a DSN
>    with `service=` skips the `PGDATABASE` fallback; the diagnostics line is
>    written once per driver name per process.*
>
> *Corrected 2026-11-18 (Python implementation review: `observability`,
> `dev`, `code-review`). These points supersede the Python text below where
> they differ:*
> 1. *contrib grpc 0.63b0–0.66b2 `GrpcInstrumentorClient.wrapper_fn` reads
>    `tracer_provider` from the `grpc.*_channel()` call, not from
>    `instrument()`, so the TracerProvider wrapper never reached sync client
>    spans. The helper sets an instance `wrapper_fn` before `instrument()`,
>    built from contrib's `client_interceptor` / `intercept_channel` and its
>    `_filter` / `_request_hook` / `_response_hook` fields, and removes it on
>    every exit path. Another layout: one warning, sync client spans carry no
>    `error.type`. A seam test pins contrib's `wrapper_fn` source. Reversal:
>    drop the override when contrib reads `instrument()`'s provider. This is
>    a second private Python coupling (Trade-offs), on the Python SDK-bump
>    checklist of the `release` skill.*
> 2. *`__cause__` is read for MySQL too (one level), as for PostgreSQL: the
>    SQLAlchemy `connect` error wraps the DBAPI error. A candidate that is an
>    `OSError` is never read (aiomysql raises `OperationalError(2013)` from
>    the socket error, whose errno would otherwise pass the MySQL range);
>    Go's type check on `MySQLError` is the equivalent.*
> 3. *Getter order: `pgcode`, then `sqlstate`, then `diag.sqlstate`; a value
>    of the wrong shape falls through to the next. Python dispatches by
>    `db.system`, Go does not; results differ only for malformed codes or a
>    system mismatch.*
> 4. *A `db.response.status_code` already on the span is kept and copied into
>    an absent `error.type` (semconv: `error.type` SHOULD match it).*
> 5. *grpc.aio: a client failure that is not an `AioRpcError` (a cancel) of a
>    unary-response call (unary-unary, stream-unary) exports no CLIENT span
>    at all (contrib `_aio_client.py` `_wrap_unary_response`); aio
>    streaming-response calls end the span on any exception and get the
>    "code 0 → `_OTHER`" rule, as sync calls do.*
>
> *Corrected 2026-11-18 (Node.js implementation review: `observability`,
> `dev`, `code-review`). These points supersede the Node.js text below where
> they differ:*
> 1. *A gRPC SERVER span still ERROR with no integer `rpc.grpc.status_code`
>    (a server-stream or bidi handler error without a code) gets `UNKNOWN`:
>    the value grpc-js sends to the peer (`serverErrorToStatus`) and what Go
>    writes. A protocol code exists on the wire, so owner decision 1
>    (`_OTHER` when there is no code) does not apply; CLIENT spans without a
>    code and codes above 16 keep `_OTHER`. The "SERVER `UNKNOWN` gap" below
>    now covers only callback-form (unary, client-streaming) handlers, whose
>    span stays Unset; the client-side gap also covers client-streaming calls
>    and is reachable only through local or interceptor errors.*
> 2. *Core `db.ts` order: the `setStatus` wrapper is installed first and
>    `recordException` is wrapped only when present (the A25 description drop
>    never fails open); the code comes from the captured exception, then the
>    pending slot (read once per `setStatus(ERROR)`), then the description
>    (Redis), else `_OTHER`. Copying a preset `db.response.status_code` into
>    an absent `error.type` (`String(value)`, as Python) is enabled for `-sql`
>    only; Redis keeps A26 and AWS is out of scope.*
> 3. *mysql2: an error with a string `syscall` is never read (Node system
>    errors), the counterpart of Python's `OSError` rule and Go's
>    `MySQLError` type check. Pool and promise-pool queries reach the code
>    through instrumentation-mysql2's `onResult` path. The pg path has no
>    runtime signal if the sanitized-message format changes (seam test and
>    the Node.js SDK-bump checklist only).*
> 4. *Upstream gap found by the tests (instrumentation-grpc 0.300): a raw
>    `client.makeClientStreamRequest(path, serialize, deserialize, callback)`
>    without a `Metadata` argument leaves its CLIENT span unended
>    (`extractMetadataOrSplice(args, 4)` puts the metadata after the
>    callback). Generated clients pass metadata and are not affected;
>    documented in the Node.js HOW-TO §3.*
>
> *Amended 2026-11-18 (batch close, A46):* the parity cases landed with the
> fields `server_span_error_type` / `client_span_error_type` and the
> `http_server` input `response_status`: `http.server_5xx_error_type`,
> `http.server_4xx_no_error_type`, `grpc.client_failed_precondition_error_type`,
> `grpc.server_internal_error_type`, `grpc.server_not_found_no_error_type`,
> `grpc.server_ok_no_error_type` (393 cases). All six pass in Go, Python,
> Node.js and .NET; the .NET runner measured what the Values table marked
> unmeasured: an HTTP 500 without an exception gives SERVER `error.type`
> `500`, gRPC SERVER `INTERNAL` gives `INTERNAL`, NOT_FOUND and
> FAILED_PRECONDITION give none, and the GrpcNetClient CLIENT span carries
> the code name. Cluster runs (k8s01, run `20261116t1812`): Go `ea25d10`,
> Python and Node.js `2eb28e6` confirmed every Values row; the Node.js live
> PostgreSQL / MySQL tests passed (55/55).*

**Owner decisions 2026-11-17** (asked with the design research of the three
languages):
1. A failed span with no protocol code gets `error.type=_OTHER`, never a
   class name, so the value is comparable across languages (the Redis and
   Node.js rule since A26).
2. A43 (Go DB-duration exemplar on the parent span) goes upstream, no
   helper workaround. Filed: XSAM/otelsql issue 669, PR 670 (2026-11-17).
3. Node.js mysql2: the helper overrides the instrumentation instance's
   private `_patchCallbackQuery`, with a seam test that fails on a bump.
4. In scope: gRPC SERVER spans too, MySQL besides PostgreSQL, and
   `github.com/felixge/httpsnoop` as a direct Go dependency (already an
   indirect one at v1.1.0 through otelhttp; MIT; not a telemetry SDK, so
   principle 1 does not apply).

### Scope

- **SQL client spans** of the helper's SQL integrations: Go `ext/otelsql`
  (XSAM), Python `[sql]` (contrib SQLAlchemy), Node.js `-sql` (pg, mysql2).
  Redis spans keep the A26 allowlist rule; AWS spans are out of scope.
- **gRPC spans** of the helper's gRPC instrumentation (Go otelgrpc stats
  handlers, Python contrib grpc, Node.js instrumentation-grpc): unary and
  server streaming are tested; client streaming and bidi are expected to
  follow the same code path and get one failing bidi call per language in
  the tests.
- **Go HTTP server spans** of `NewHTTPHandler` (A40). Python and Node.js
  server spans already carry `error.type` on 5xx (instrumentation).
- **Go `db.namespace`** (A38). Python and Node.js already write it.

### Values

| Span | Attribute | Value | .NET (measured run `20261116t1812`) |
|---|---|---|---|
| Failed SQL span, PostgreSQL | `db.response.status_code`, `error.type` | the SQLSTATE, both the same (`23505`); accepted only as `^[0-9A-Z]{5}$` with at least one digit (every PostgreSQL 17 code has one; this rejects socket codes such as `EPIPE`) | `23505` (Npgsql, demo app) |
| Failed SQL span, MySQL / MariaDB | `db.response.status_code`, `error.type` | the server error number as a decimal string (`1062`); accepted only as an integer 1–65535 outside the client range 2000–2999 (`CR_*`: connection refused 2003, server lost 2013 are client errors) | unmeasured |
| Failed SQL span, no accepted code (connection refused, a driver or client error, another database) | `error.type` | `_OTHER`; `db.response.status_code` absent | — |
| gRPC CLIENT span with status ERROR | `error.type` | the canonical name of the status code (16 error names: `CANCELLED` … `UNAUTHENTICATED`); `_OTHER` when the span failed with no code (see the per-language notes) or a code above 16 | `FAILED_PRECONDITION`, `ALREADY_EXISTS` (measured) |
| gRPC SERVER span with status ERROR | `error.type` | the same name, written only when the span is ERROR under the semconv server rule (`UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`, `DATA_LOSS`) | unmeasured |
| Go HTTP SERVER span ending in 5xx, or a code 600–999 (net/http panics outside 100–999) | `error.type` on the span and on `http.server.request.duration` | the status code as a string (`500`) | exception type name on an unhandled one (A42, measured); without an exception: unmeasured |
| Go SQL spans and metrics | `db.namespace` (and legacy `db.name` when the legacy keys are on, R10) | the database name (R12) | — |

Rules for every row:
- **Only if absent.** The helper never overwrites an `error.type` or
  `db.response.status_code` that the instrumentation or the application set
  (for example `RecordFailure` on a SERVER span, D15). Python and Node.js
  read the span's attributes; Go reads them through a type assertion to
  `sdktrace.ReadOnlySpan` and writes nothing when the span is not an SDK
  span. The Go HTTP metric gets the span's `error.type` when the span is
  recording and has one (the application's `RecordFailure` value); else an
  `error.type` the application already put in the Labeler (the helper adds
  nothing then: `Labeler.Add` only appends and the last value of a key wins);
  else the status code string (5xx, 600–999). Metrics never depend on
  sampling (an unsampled request and a
  health path whose span the D5 sampler drops still get `error.type`).
- **Errors only.** PostgreSQL warnings (class 01) and notices are not
  recorded.
- **Bounded values.** Only the shapes above reach an attribute; message text
  never does (ADR-014, the D1 "DB error status" row). Cardinality: 267
  SQLSTATEs (PostgreSQL 17 `errcodes.txt`) plus application-defined codes
  (`RAISE ... USING ERRCODE`), which the pattern allows (the A26 allowlist
  approach is not applied: the SQLSTATE space is standardized), a bounded
  MySQL integer range, 16 gRPC names, the 5xx codes.
- **`db.namespace` is the database only.** Semconv v1.43 PostgreSQL allows
  the database alone when the schema is unavailable
  (`postgresql.md:54`); a schema given at connect time (`search_path` /
  `options` in the DSN) is not used, a documented deviation from `:61`
  (documented per `:63`). SQL Server: the database only, also for a named
  instance (deviation from `sql-server.md:57`, documented). SQLite: Go writes
  none (a file path is not a namespace and may leak); Node.js `-sql` has no
  SQLite. **Python residual, documented (README gap row, task A44):** contrib
  sets `db.namespace`/`db.name` to the file path and appends it to the span
  name (`engine.py` 0.66b1 `_get_attributes_from_url`, `_operation_name`),
  and it sets them before the system attribute, one key at a time
  (`engine.py:344-356`), so the wrapper cannot tell a SQLite span when they
  arrive and the SDK cannot delete an attribute; holding the keys back until
  the system is known was judged not worth the complexity for SQLite
  (review round 4). The helper leaves them as contrib writes them.

### Mechanism per language

**Go**
- *SQL code (`go/ext/otelsql`):* `otelsql.WithSpanErrorAttributesGetter`
  (XSAM v0.44.0; runs while the span records, before `SetStatus`/`End`).
  The code is read with `errors.As` against `interface{ SQLState() string }`
  (pgx `*pgconn.PgError`, lib/pq `*pq.Error`) and, for MySQL, the
  go-sql-driver `*mysql.MySQLError` `Number` field read by reflection (no
  driver import in the module). The same code goes to the duration metric
  through `WithInstrumentErrorAttributesGetter` as
  `db.response.status_code`; the metric's `error.type` stays XSAM's Go type
  name (XSAM appends its own after the getter output, `utils.go:72`):
  documented gap, a separate upstream item, not part of A43.
- *`driver.ErrSkip`:* `Open` passes `otelsql.WithSpanOptions` with
  `DisableErrSkip: true` and `otelsql.WithDisableSkipErrMeasurement(true)`,
  so an `ErrSkip` (go-sql-driver returns it for every statement with
  arguments when `interpolateParams=false`, the default) leaves the span
  Unset with no attribute and the metric with no `error.type`. Both getters
  return nothing for `errors.Is(err, driver.ErrSkip)`: XSAM calls them
  regardless of these options (`option.go:147`, `utils.go:42, 103-106`).
- *`db.namespace` (A38):* `Open(driverName, dsn, opts ...Option)` gains a
  variadic option list (source compatible) and `WithDBNamespace(name)`.
  Resolution: the option; else the name parsed from the DSN; else, for every
  driver name mapped to `postgresql` (`pgx`, `pgx/v5`, `postgres`,
  `postgresql`), the `PGDATABASE` environment variable; else no attribute
  and one diagnostics line on the module's own stderr
  `*slog.Logger` (the AGENTS.md pattern), naming the driver only, never the
  DSN: `otelhelper: db.namespace unknown for driver <name>; pass
  otelsql.WithDBNamespace`. SQLite (`sqlite`, `sqlite3`) gets no
  `db.namespace` and no diagnostics line. Parsing uses the standard library only:
  PostgreSQL URL (`postgres://`, `postgresql://`; `?dbname=` wins) and
  keyword form (`dbname=`, quoted values with escapes); go-sql-driver
  `[user[:pass]@][net[(addr)]]/dbname[?params]` cut at the last `/` before
  the query; SQL Server `database=` / `initial catalog=` / `?database=`. A
  DSN registered with `stdlib.RegisterConnConfig` is a key, not a DSN: pass
  `WithDBNamespace`. Legacy `db.name` is written too when
  `legacyKeysEnabled()`.
- *gRPC (A46):* `GRPCClientHandler` and `GRPCServerHandler` return a
  `stats.Handler` wrapper that, on `*stats.End` with an error and before
  delegating (otelgrpc ends the span in its own `HandleRPC`), writes the
  canonical name on the recording span when absent: client for every
  non-OK code, server for the six server codes. grpc-go maps a code-less
  error to `UNKNOWN` (`status.FromError`), so Go gives `_OTHER` only for a
  code above 16. An own name table (`codes.Code.String()` is
  `FailedPrecondition`).
- *HTTP server (A40):* `NewHTTPHandler` wraps the application handler
  inside otelhttp with a writer wrapper built by `httpsnoop.Wrap`
  (`Flusher`, `Hijacker`, `ReaderFrom` preserved) that mirrors otelhttp's
  `RespWriterWrapper` exactly (status from `WriteHeader`, implicit 200 on
  `Write` and `Flush`, 1xx other than 101 ignored, `ReadFrom` not seen), so
  `error.type` and `http.response.status_code` never disagree. After the
  handler returns, a 5xx or 600–999 code is written to the span when absent
  and the metric value follows the Rules above
  (`otelhttp.LabelerFromContext`).
  A panicking handler gets nothing (unchanged).

**Python**
- *SQL code:* the `_db_status` SQL wrapper (A25) captures the exception —
  in the wrapped `set_status(ERROR)` from `sys.exc_info()[1]` when its
  `str()` equals the status description (contrib calls `set_status` from
  SQLAlchemy's `handle_error`, inside the `except`), and in a wrapped
  `record_exception` for the `connect` span — and at `end()`, when the span
  is ERROR and has no `error.type`, writes the code read by
  `sql_error_code(exc, system)`: PostgreSQL `pgcode`, `sqlstate`,
  `diag.sqlstate` on the exception, then on `__cause__` (asyncpg through
  SQLAlchemy); MySQL `args[0]` (pymysql, mysqlclient). The system comes from
  the span's `db.system.name` / `db.system`. SQLite spans keep
  contrib's `db.namespace` / `db.name` and span name (residual, see Rules).
- *gRPC:* the gRPC instrumentors get a TracerProvider wrapper (the A25
  pattern) whose spans, at `end()`, write the name of the
  `rpc.grpc.status_code` contrib writes when the span is ERROR and has no
  `error.type`. Client: a non-zero code gives the name; code 0 or absent on
  an ERROR span (a failure that is not an `RpcError`; contrib starts every
  span with code 0) gives `_OTHER`. Server: contrib sets ERROR only for the
  server codes.

**Node.js**
- *SQL code:* the core `db.ts` `wrapSpan` gains two options:
  `exceptionStatusCode(exception)` (wraps `recordException`; pg passes its
  sanitized message `... (code: <code>)` there, always before `setStatus`)
  and `pendingStatusCode()` (read once in `setStatus(ERROR)`). An accepted
  code becomes `db.response.status_code` and `error.type`, else `_OTHER`
  (unchanged). `-sql` passes `pgStatusCode` for pg and, for mysql2,
  overrides `_patchCallbackQuery` on the instance it builds so the error
  object is held in a slot read by `setStatus` (`errno` accepted as above,
  with a string `sqlState`). If the method is missing, nothing changes
  (`_OTHER`) and one WARN line goes through `report()` once per process
  (principle 8). The mysql2 streaming-query error path is not reachable and
  stays `_OTHER` (documented).
- *gRPC:* the existing `GrpcServerStatusProcessor.onEnding` (span still
  writable) also writes `error.type` from `rpc.grpc.status_code` for CLIENT
  ERROR spans and for SERVER spans still ERROR after its normalization.
  instrumentation-grpc sets no status on a unary callback error without a
  code (`clientUtils.cjs:27-31`), so those spans stay Unset (no
  `error.type`); a streaming error with an undefined code is ERROR and gets
  `_OTHER`. The name table is static: never `require('@grpc/grpc-js')`
  (A39).

### Justification
- Same failure, same `error.type` in every language: the gateway span
  metrics' error-rate breakdown is comparable (the R11/ADR-016 reason, on
  protocol spans).
- The values are the semconv v1.43 ones (`db.response.status_code` =
  SQLSTATE / MySQL error number; DB `error.type` SHOULD match it; RPC and
  HTTP `error.type` = the status code), and match what .NET emits where
  measured.
- The helper fills gaps through public hooks or narrow seams; no fork, and
  every write yields to upstream.

### Trade-offs
- Decision 1 deviates from two semconv SHOULDs in favor of a
  cross-language comparable value: DB note [3] (without a code, the
  canonical exception name) and RPC footnote [2] (a failure before any
  status: the exception type). `_OTHER` is the semconv well-known
  fallback.
- Node.js mysql2 couples to a private method (decision 3); the pg path
  couples to the text of the sanitized message. Both degrade to `_OTHER`,
  never crash, and fail a seam test on a bump (task A44 adds both to the
  Node.js SDK-bump checklist in the `release` skill).
- Python reads the active exception (`sys.exc_info`) inside contrib's
  callback, private SQLAlchemy behavior guarded by the description
  equality.
- Go's DB metric `error.type` stays the Go type name until upstream changes
  its order.

### When it would be wrong
- Upstream instrumentations start writing these attributes with other
  values (stable RPC semconv in instrumentation-grpc, otelhttp server
  `error.type`): "only if absent" keeps theirs, and the helper's mapping
  becomes dead code.
- The owner wants class names for code-less failures (decision 1
  reversed).
- The XSAM PR is not merged by the 0.3.0 rollout.

### Reversal action
When an upstream instrumentation writes these attributes itself, the
helper's write is a no-op; remove that language's wrapper in the next minor
and keep the tests as upstream regression checks. If decision 1 is
reversed, change the no-code branch in all three languages together. If a
bump removes the mysql2 `_patchCallbackQuery` seam, the seam test fails and
MySQL on Node.js falls back to `_OTHER` until a new hook is found. If the
XSAM PR (A43) is not merged by the 0.3.0 rollout, the owner decides between
a helper span-context wrapper and documenting A43 as a gap; record the date
in the A43 row.

### Alternatives
- **Class names for code-less failures** (semconv's SHOULD): rejected
  (decision 1): values differ per language.
- **Wait for upstream in every language**: rejected. Go: checked 2026-11-17
  with `go list -m -versions` and the unreleased changelogs (design
  research): otelhttp/otelgrpc v0.72.0 and XSAM v0.44.0 are the newest and
  nothing pending fixes these gaps. Python and Node.js: the pinned versions
  were read (contrib 0.63b0–0.66b2; instrumentation-pg 0.77, -mysql2 0.70,
  -grpc 0.300) and none sets these values; newer releases were not checked
  and are checked again at implementation. A43 alone goes upstream
  (decision 2).
- **Node.js mysql2 `_OTHER` only** (no private seam): rejected (decision 3).
- **A Go tracer+meter wrapper for A43**: rejected (decision 2): approximate
  under concurrency and needs a bounded map.

### Not done here
- A43 upstream (XSAM PR 670); the demo's `b.db_client` relaxation stays.
- **gRPC SERVER `UNKNOWN` gap:** in Python and Node.js, a handler that
  raises or calls back with a code-less error leaves the SERVER span Unset
  (`rpc.grpc.status_code` 0 or absent) while the peer receives `UNKNOWN`;
  Go marks it ERROR + `UNKNOWN`. Documented gap (README gap row) until a
  task maps it. *Mapped 2026-12-09 (task A68): D15, amendment of that date.* (Node.js: callback-form handlers only; server-stream and bidi
  errors get ERROR + `UNKNOWN`, see the Node.js implementation review note,
  item 1.)
- **Node.js unary CLIENT callback error without a code:** the span stays
  Unset with no `error.type` (instrumentation-grpc 0.300.0
  `clientUtils.cjs:27-31`). Same README gap row (owned by A46). (Also
  client-streaming calls, callback form; reachable only through local or
  interceptor errors, see the Node.js implementation review note, item 1.)
- A37 (gRPC and HTTP description text), A36 (DB exception event detail):
  separate tasks; the Python capture added here is reusable by A36.

### Tests
- Go: DSN parse table (URL, keyword, quoted, mysql with `/` in the
  password, sqlserver, sqlite, garbage), `WithDBNamespace` precedence,
  `PGDATABASE` for `pgx/v5` too, the unknown-namespace stderr line (name
  only) and none for `sqlite3`, legacy `db.name`; error getter table (pgx error, wrapped pgx error, a
  MySQL-shaped struct with 1062 and with 2003, a plain error → `_OTHER`); a
  fake driver returning `driver.ErrSkip` → Unset span, no `error.type` or
  `db.response.status_code` on span and metric; a real sqlite failure through `Open`; gRPC wrapper with a
  bufconn server (client FAILED_PRECONDITION / ALREADY_EXISTS, server
  INTERNAL vs NOT_FOUND, OK, an existing value kept, one failing bidi call);
  HTTP 500 / 503 / 600 / 200 / 404 / implicit 200 on `Write` and on `Flush`,
  span and metric, `Flusher` and `Hijacker` preserved, `RecordFailure` in the
  handler + 500 keeps the application's value on span and metric; an
  inbound `traceparent ...-00` request and a health path returning 503 have
  metric `error.type=503`; a handler that adds `error.type=app_value` to the
  Labeler and returns 500 gives the metric `app_value` and exactly one
  `error.type`.
- Python: `sql_error_code` table (psycopg2, psycopg 3 with `diag`, asyncpg
  through `__cause__`, pymysql 1062 and 2003, bad shapes); sqlite subprocess
  end to end (`_OTHER`, no status code, description dropped, an upstream value kept, `connect`); in-process grpcio
  server (sync unary, `.future()`, unary-stream, aio, one bidi; client
  codes, code 0 ERROR → `_OTHER`, server codes).
- Node.js: `db.ts` unit (captured code, pending slot read once, existing
  values kept, `_OTHER`, Redis unchanged); `-sql` code tables (`23505`,
  `EPIPE` → `_OTHER`, mysql 1062 and a system error) and the seam test
  (`_patchCallbackQuery` exists, the pg sanitized-message pattern matches,
  the WARN line when the seam is missing); real PostgreSQL and MySQL
  (compose): `22P02`, `42P01`, `23505`, `1062`, `1064`, the streaming
  `_OTHER`; gRPC processor on fake spans and a real grpc-js server (unary,
  server stream, one bidi; streaming error without a code → `_OTHER`).
- Parity fixture (`parity/cases.json`, snapshot field `span_error_type`):
  `http.server_5xx_error_type`, `grpc.client_failed_precondition_error_type`,
  `grpc.server_internal_error_type`, `grpc.server_not_found_no_error_type`;
  .NET `xfail:parked` where unmeasured; Go, Python and Node.js
  `xfail:A40` / `xfail:A46` until each lands.
- Demo: `testing/k8s/demo/expected.json` drops `xfail:A38`, `xfail:A40` and
  `also_xfail:A44` for Go, Python and Node.js once the next run measures the
  values; a new check that the PlaceOrder CLIENT span carries `error.type`
  in all four languages (owned by A46).

### Amendment 2026-11-30 — Go HTTP client: metric `error.type` and span name (tasks A56, A58)

*Refuted 2026-11-30 (observability + dev, two rounds; MEDIUMs fixed); code-reviewed 2026-11-30 (approve with changes, applied). Open: the combined re-soak measures AG16/AG19 (A56/A58).*
Found by the soak (`k8b-20261125`, SR10; soak accepted gaps AG16, AG19).

**Choice.**
- *A56:* `NewHTTPTransport` gives `http.client.request.duration` the
  `error.type` otelhttp writes on the CLIENT span: the status code as a
  string when the response status is 400 or more, or below 100 (otelhttp
  v0.72.0 `isErrorStatusCode`, `internal/semconv/client.go:356-358`, used by
  `ResponseTraceAttrs`, `:175-178`). A transport error keeps what otelhttp
  already records on the metric, the Go type name of the error
  (`net.OpError`; `MetricOptions` / `ErrorType`, `:281-324`). An `error.type`
  the application put in the client Labeler
  (`otelhttp.ContextWithClientLabeler`) wins on the metric on a status-code
  failure, as on the server side (rules of this decision); on a transport
  error otelhttp's Go type name wins (it appends `ErrorType(err)` after the
  Labeler attributes, `client.go:281-286`, and `attribute.NewSet` keeps the
  last value of a key). So span and metric agree unless the application sets
  `error.type` in its Labeler. The application's Labeler is copied when the
  request starts (a snapshot) and never modified: a status code never leaks
  into the next request that reuses it, and attributes the application adds
  to its own Labeler after the request starts do not reach that request's
  metric.
- *A58:* CLIENT spans are named `{method}` (semconv v1.43 HTTP client span
  name, no `url.template` known): the method upper-cased when it is one of
  the nine standard methods, else `HTTP` (the semconv rule for a method
  recorded as `_OTHER`, and the rule otelhttp applies to server span names,
  `internal/semconv/server.go:282-293`). Server span names stay otelhttp's
  `{method} {route}`.

**Mechanism (Go).** Two `http.RoundTripper` wrappers around otelhttp's
`Transport`: an inner one around the base RoundTripper adds
`error.type=<code>` to the client Labeler of the request context after the
base `RoundTrip` returns; otelhttp builds the metric attributes from that
Labeler afterwards (`transport.go:249-283`, `labeler.Get()` read after
`t.rt.RoundTrip`). An outer one, only when the incoming context already has
a client Labeler, replaces it with a per-request copy before otelhttp looks
it up (`transport.go:249`). The name uses `otelhttp.WithSpanNameFormatter`;
otelhttp's default is `"HTTP " + r.Method` (`transport.go:81-83`).
`NewHTTPTransport`'s return value is no longer an `*otelhttp.Transport`
(its declared type, `http.RoundTripper`, is unchanged); the outer wrapper
forwards `CloseIdleConnections` to the base RoundTripper when the base has
it (otelhttp v0.72.0's `Transport` has no such method).

**Other languages (unchanged; evidence; refuters' review 2026-11-30).**
| Language | Client metric `error.type` on a status | Client span name |
|---|---|---|
| Python (contrib `requests` / `httpx`, stable HTTP semconv, D12) | the status string when the client status maps to ERROR: below 100 and 400 and up, 600+ included (contrib `utils.py` `http_status_to_status_code(server_span=False)`, used by `requests` through `_set_http_status_code_attribute` with the metric labels) — the same rule as Go | `{method}`; `HTTP` for `_OTHER` |
| Node.js (`instrumentation-http` stable) | the status string for 400–599 only (`getOutgoingStableRequestMetricAttributesOnResponse` → `parseErrorType(SpanKind.CLIENT, statusCode)`, lower bound 400 for CLIENT, below 600); the client span is still ERROR for codes outside that range | `{method}`; an extension method raw (`PURGE`), an empty method `GET` |
| .NET (`System.Net.Http` runtime metrics, which the helper subscribes to: `dotnet/StaffOps.OtelHelper/MetricsSetup.cs:26,70`) | the status string for 400–599 only (dotnet/runtime `DiagnosticsHelper.TryGetErrorType`); transport failures the snake_case `HttpRequestError` name, else the exception's full type name | `{method}`; `HTTP` for `_OTHER` |

**Documented difference:** for a status below 100 or of 600 and up, Go and
Python write `error.type` (span and metric), Node.js and .NET write none on
the metric. Span names of non-standard methods: Go, Python and .NET give
`HTTP`, Node.js the raw method (and `GET` for an empty one).
Transport-error values differ per language (Go type name, Python exception
qualified name, .NET `HttpRequestError` name), as before; out of scope.

**Justification.** Semconv v1.43 makes `error.type` Conditionally Required on
`http.client.request.duration` when the request fails; the gateway span
metrics already break Go client failures down by it (409/422/500/502), so
the metric and the span disagreed. The span name follows semconv and makes
the four languages' client spans group together.

**Trade-offs.** Two thin wrappers per request (a Labeler entry on a failed
response; a request and Labeler copy only when the application uses a
client Labeler). The helper mirrors
an otelhttp rule (`isErrorStatusCode`) that a future otelhttp could change;
a test pins span = metric for each status. An application that relied on
`HTTP POST` span names (queries, dashboards) must update them; one that
type-asserted the return value to `*otelhttp.Transport` breaks. The demo's
`verify.py` accepts both names until the combined-tag Go demo image is
deployed (demo task DE24).

**When it would be wrong.** otelhttp starts writing `error.type` on the
client metric itself (then the helper's value is a duplicate key, still one
attribute, last value wins — remove the inner wrapper), or reads the Labeler
before the base RoundTrip returns (the metric loses the value; the unit test
catches it).

**Reversal action.** Drop the two wrappers and the formatter option in
`go/middleware.go` `NewHTTPTransport` (one function); the gaps rows return.

**Alternatives.** `WithMetricAttributesFn` (deprecated in v0.72.0, and it
sees only the request, not the response); a metric view (cannot derive
`error.type` from `http.response.status_code`); an upstream otelhttp change
(still worth raising; the helper cannot wait for it before the re-soak).

**Tests.** Go unit tests (`go/httpclient_test.go`): span name table
(standard methods, lower case, unknown and empty → `HTTP`); one POST per
status 200/404/409/422/500/502 through a real server — span `POST`, metric
`error.type` = span `error.type`, none below 400; a refused connection keeps
`net.OpError`; an application Labeler `error.type` wins on a 500 and stays
unmodified, and loses to `net.OpError` on a refused connection; a reused
application Labeler gives a 200 after a 500 no `error.type`; an attribute
added to the application's Labeler during the request does not reach the
metric (snapshot); `CloseIdleConnections` reaches a base that has it;
RoundTripper edges (nil response, error, status 42, 399, 400,
no Labeler); the server span name unchanged. No parity case: the fixture has
no HTTP client kind (`parity/README.md` kinds table), and adding one needs a
driver in all four languages; the combined re-soak measures both items in
all four languages over the K8a window (soak requirements "Evidence (r6.2)",
note of 2026-11-30).

### Amendment 2026-12-01 — SQL query span names (task A57)

*Refuted 2026-12-01 (observability + dev, round 1: two HIGH, five MEDIUM, LOW items; all fixed below, a 40 242-input differential run over the four languages gives 0 differences); owner rulings R1 and R2 of 2026-12-01 applied. Re-review 2026-12-01: no BLOCKING/HIGH; its MEDIUM/LOW items fixed (.NET summarizes the raw text, CTE-body rule, `UPDATE (name)`, backslash strings fail closed, trade-offs documented). Code-reviewed 2026-12-01 (approve with changes, applied: linear Python string scan, backslash rule in every dialect, Go large-text slot, shared edge vectors, differential harness under `tools/sql_summary_fuzz/`, principals' names dropped).* Found by the
soak (`k8b-20261125`, SR10; soak accepted gap AG18). Semantic conventions
v1.43 database spans: the name SHOULD be `{db.query.summary}` when a summary
is available, else `{db.operation.name} {target}`, else `{target}`, else
`{db.system.name}`; instrumentations that parse the query SHOULD generate the
summary (operations and targets in order, as written, truncated to 255
characters without cutting a part); `db.operation.name` and
`db.collection.name` SHOULD NOT be extracted from the text when the system
allows several operations or collections in one query (PostgreSQL, MySQL,
SQL Server and SQLite all do).

**Today (evidence).**
| Language | Query span name in `k8b-20261125` | Where it comes from |
|---|---|---|
| Go | `sql.conn.exec`, `sql.conn.query` | XSAM otelsql v0.44.0 `defaultSpanNameFormatter` returns the method (`config.go:165-167`, used at `utils.go:133`); the helper set no formatter |
| Python | `INSERT demo_python`, `SELECT demo_python` | contrib sqlalchemy 0.66b1 `_operation_name`: first word of the statement + database name (`engine.py:310-328`, span started at `:380-381`); the same string is written as `db.operation.name` in the new mode (`_set_db_operation`, `:350-353`) |
| Node.js | `pg.query:INSERT demo_node`, `pg.query:SELECT demo_node`, `pg.query:-- demo_node` | instrumentation-pg 0.77.0 `getQuerySpanName` (`dist/utils.cjs:26-28`; the text is set after the start, `:93-100`); the schema's leading SQL comment gives `-- demo_node`; mysql2 spans got the helper's first-word name (`statementSpanName`, removed by this change) |
| .NET | `postgresql` | Npgsql 10 names a span without a summary by `db.system.name`; `DbSpanRules` changed no name |

No language set `db.query.summary`.

**Choice.**
1. **Summary.** The helper computes `db.query.summary` from the query text
   with one light SQL parse, the same in the four languages (rule QS below),
   and sets it on the query span unless the instrumentation already set one.
2. **Name.** A query span is named by its `db.query.summary`; without one, by
   the target — `db.collection.name`, `db.stored_procedure.name`,
   `db.namespace` (not for `sqlite`: Python's value is the file path,
   D16 residual), then `server.address` with `:server.port` when known — else
   `db.system.name` (Python also reads the legacy `db.system` when it is
   absent); when none of these is known the instrumentation's name is kept.
   The helper never derives `db.operation.name` (semconv SHOULD NOT extract it
   from the text), so the `{db.operation.name} {target}` form is not
   used; *ruling R1 (2026-12-01):* Python drops contrib sqlalchemy's
   `db.operation.name` (first word + database name) on SQL spans; contrib's
   legacy `db.operation` (dup mode) is left as it writes it.
3. **Query spans** are the spans that carry a query text: Go the XSAM methods
   `sql.conn.exec`, `sql.conn.query`, `sql.stmt.exec`, `sql.stmt.query`
   (`sql.conn.prepare`, `sql.rows`, `sql.connector.connect`,
   `sql.conn.reset_session`, `sql.conn.begin_tx`, `sql.tx.*`, `sql.conn.ping`
   keep XSAM's names); Python the spans with `db.query.text` or
   `db.statement` (`connect` keeps its name); Node.js the instrumentation-pg
   spans started as `pg.query*` and every mysql2 span (`pg.connect`,
   `pg-pool.connect` keep theirs); .NET the Npgsql, MySqlConnector and SqlClient
   spans with `db.query.text` or `db.statement` (`Open` and the Redis spans
   keep theirs). A summary the instrumentation set wins: OpenTelemetry
   SqlClient 1.20.x writes its own `db.query.summary` and names the span by it
   when `OTEL_SEMCONV_STABILITY_OPT_IN` holds `database` (its CHANGELOG), so in
   that mode SQL Server spans follow SqlClient's algorithm, in the default mode
   the helper's (test `Apply_SqlClient_Summary_Per_Semconv_Mode`).
4. **Modes.** `db.query.summary` has no legacy counterpart: it is written in
   the default (`database/dup`) and the stable (`database`) mode alike, and the
   name rule is the same in every mode.
5. **Not changed here:** the duration metric (no `db.query.summary`
   dimension; Go's XSAM `db.operation.name=sql.conn.exec` on
   `db.client.operation.duration` stays — A54/A55 territory), Python contrib's
   legacy `db.operation` (its `db.operation.name` is dropped, ruling R1), and
   the Node.js demo's schema call (`nodejs/demo/backend/app.js` needs no
   change: the schema's summary is
   `SELECT CREATE TABLE orders CREATE FUNCTION orders_raise_dup CREATE TRIGGER orders_dup`).

**Rule QS — the helper's query summary** (normative; Go
`go/ext/otelsql/summary.go`, Python `staffops_otel_helper/_sql_summary.py`,
Node.js `packages/otel-helper-sql/src/internal/summary.ts`, .NET
`StaffOps.OtelHelper/Tracing/DbQuerySummary.cs`).
- *Dialect* from `db.system.name`: `postgresql`; `mysql` / `mariadb`; every
  other value (SQL Server, SQLite, `other_sql`).
- *Input.* A leading U+FEFF is dropped and only the first 65 536 characters
  (Unicode code points) are read; the rest is ignored. The parse stops as soon
  as a part does not fit the 255-character summary.
- *Lexing.* Whitespace is the ASCII set (space, `\t \n \r \v \f`) and U+00A0.
  Dropped: `--` comments to the end of the line (in MySQL only when `--` is
  followed by an ASCII whitespace character or ends the text) and `#` in MySQL;
  `/* */` comments (nesting in PostgreSQL; elsewhere the first `*/` after the
  opening ends it); `'…'` strings (`''` doubled; backslash escapes in MySQL and
  in PostgreSQL `E'…'` only, see fail closed below); MySQL `"…"` strings; PostgreSQL `$$…$$` / `$tag$…$tag$`
  strings (the tag an identifier without `$`, non-ASCII letters included).
  Kept as quoted identifiers, text as written: `"…"` (not MySQL), `` `…` ``,
  `[…]` (SQL Server, SQLite, other). Words start with an ASCII letter, `_` or
  any non-ASCII character but U+00A0 and continue with those, digits and `$`;
  numbers and PostgreSQL `$1` parameters are never names; any other character
  is one punctuation token. **Fail closed:** an unterminated comment, literal or
  quoted identifier ends the token stream there, and so does a `'…'` string
  (or a MySQL `"…"` string) that holds a backslash, in every dialect — whether
  the backslash escapes the quote depends on server settings (PostgreSQL
  `standard_conforming_strings`, MySQL `NO_BACKSLASH_ESCAPES`; in SQL Server
  and SQLite such text is not valid SQL, but the span is named before the
  server rejects it) — so nothing after it is read; the parts found before it
  are kept (`INSERT t`). `'It\'s from Paris'` never yields a `Paris` target,
  nor `'C:\' OR q = ' JOIN bob_secret'` a `bob_secret` one. PostgreSQL
  `E'…'` strings keep their backslash escapes. Keywords compare ASCII
  case-insensitively; output keeps the text as written.
- *Statements* are split on `;`. At a statement start: `CREATE`, `ALTER`,
  `DROP`, `TRUNCATE` give one operation part — the keyword and its object type
  (`CREATE TABLE`, `DROP INDEX`, `CREATE MATERIALIZED VIEW`; modifiers `OR
  REPLACE`, `TEMP[ORARY]`, `UNIQUE`, `UNLOGGED`, `GLOBAL`, `LOCAL` skipped;
  `TRUNCATE` takes `TABLE` only when written) — and the first name after
  `IF [NOT] EXISTS` / `CONCURRENTLY` / `ONLY` / `ON` as the target — none for
  `USER`, `ROLE`, `LOGIN`, `GROUP` (a principal's name can be personal data:
  `CREATE USER alice` → `CREATE USER`) — then the rest of the statement is
  skipped; `CALL`, `EXEC`, `EXECUTE` and PostgreSQL's
  `TABLE` give the keyword and the next name; the commands `BEGIN`, `START`,
  `COMMIT`, `END`, `ROLLBACK`, `SAVEPOINT`, `RELEASE`, `SET`, `SHOW`, `RESET`,
  `USE`, `EXPLAIN`, `ANALYZE`, `VACUUM`, `GRANT`, `REVOKE`, `LOCK`, `COPY`,
  `PREPARE`, `DEALLOCATE`, `DECLARE`, `FETCH`, `CLOSE`, `LISTEN`, `NOTIFY`,
  `UNLISTEN`, `DISCARD`, `COMMENT`, `REFRESH`, `CLUSTER`, `REINDEX`,
  `CHECKPOINT`, `DO` and (*ruling R2, 2026-12-01*) SQLite's `PRAGMA`, `ATTACH`,
  `DETACH` give the keyword alone (`ATTACH`'s path is a literal, never a
  target); `WITH` or a DML keyword continues, and so does a first token that is
  not a word (`(`, a number, a quoted identifier): the statement is read on;
  any other first word skips the statement (it contributes nothing).
- *DML.* `SELECT`, `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `REPLACE` at query
  level are operations at a query start — the statement start, right after
  `(`, or after `UNION` / `INTERSECT` / `EXCEPT` / `MINUS` (optionally `ALL` /
  `DISTINCT`). Anywhere else the word is **not** an operation when: it is
  `REPLACE`, or `INSERT` in MySQL, followed by `(` (the string functions); the
  previous token is one of the words `DO`, `KEY`, `FOR`, `ON`, `THEN`, `AS`,
  `SELECT`, `WHERE`, `AND`, `OR`, `BY` (`ON CONFLICT DO UPDATE`, `ON DUPLICATE
  KEY UPDATE`, `FOR [NO KEY] UPDATE`, `MERGE … THEN UPDATE`, `AS insert`, `WHERE
  replace = 1`, `ORDER BY update`) or any punctuation but `)` (`o.update`,
  `a, merge`, `x = update`); or the next token is `,` `)` `=` `;` or the word
  `FROM` / `AS` (`SELECT merge FROM`, `UPDATE t SET update = 1`).
  `INSERT`/`REPLACE` `[INTO|IGNORE|OR REPLACE|OR ROLLBACK|…]` name,
  `UPDATE [ONLY|OR IGNORE|…]` name or `(name)`, `DELETE [FROM] [ONLY]` name and
  `MERGE [INTO]` name give their target. Targets also follow `FROM` (a comma
  list, each name with an optional `[AS] alias`), `JOIN` and `USING` (one
  name); a name followed by `(` there is a table function, not a target
  (`FROM generate_series(1, 10)`, `JOIN LATERAL unnest(…)`; `USING (col)` has
  no name). A parenthesis opens a query level only when `SELECT` or `WITH`
  follows it, or `INSERT`, `UPDATE`, `DELETE` or `MERGE` when the parenthesis
  follows `AS` (a data-modifying CTE `WITH ins AS (INSERT …)` keeps its
  `INSERT`; `INSERT INTO t (update, delete)` does not); inside any other parenthesis (a
  function call, a column list, `VALUES`) nothing is taken, so `EXTRACT(YEAR
  FROM ts)` gives no target. CTE names are not targets where defined (they are
  where a `FROM` reads them).
- *Names* are an identifier or a quoted identifier, optionally qualified
  (`schema.table`, `"Sales"."Customers"`), joined by `.`; an unquoted clause
  keyword (`WHERE`, `JOIN`, `SET`, `VALUES`, `AS`, `FROM`, `TABLE`, …: the list
  in the code) is never a name.
- *Output:* the parts joined by one space; parts are added while the result
  stays within 255 Unicode code points, and the first part that does not fit
  ends the summary (Go replaces invalid UTF-8 bytes with U+FFFD). Empty: no
  summary.
- Known differences from the semconv examples: a single-quoted `'artists'` is
  a string literal in every supported dialect, so it is not a target; the
  operation is kept as written (`select`), never upper-cased, so `select
  orders` and `SELECT orders` are two names (a dashboard grouping by name may
  want to fold case).
- Not handled (documented): T-SQL batches without `;` (the first statement
  decides: `BEGIN TRAN SELECT …` gives `BEGIN`), SQL Server `#temp` tables (`#`
  is punctuation outside MySQL, so `FROM #tmp` gives no target), MySQL
  `STRAIGHT_JOIN` (not a join keyword here) and multi-table `UPDATE a, b SET …`
  (only the first table), non-reserved clause keywords used as names (`FROM
  option` gives no target), and a reserved word used as an unquoted identifier
  in a position the rules above do not cover. The 65 536-character cap can cut
  a statement inside a name, so a very large statement can end with a partial
  target.

**Mechanism per language.**
- *Go* (`go/ext/otelsql`): `otelsql.WithSpanNameFormatter` (summary, else the
  pool's fallback, computed at `Open` from `db.system.name` and the resolved
  `db.namespace`) and `otelsql.WithAttributesGetter` (`db.query.summary`; XSAM
  calls it only for a recording span, `utils.go:141-143`) for the four query
  methods. XSAM calls the formatter for every query span, sampled or not
  (`utils.go:133`, before `IsRecording`); both share a bounded LRU cache
  (512 entries, texts up to 4 096 bytes, keyed by system and text), so a
  repeated statement is parsed once; a text over 4 KiB is held in one
  more slot (the last one), so a recording span parses it once too. The
  caches (Go, Python) hold raw statement texts of up to 4 KiB (plus Go's one
  large slot) in process memory; they are never exported.
- *Python* (`[sql]`): the A25 tracer wrapper's `end()` hook
  (`_db_status._name_query_span`) reads the span's attributes, sets
  `db.query.summary` and calls `update_name` before the SDK ends the span; the
  same wrapper ignores contrib's `db.operation.name` on `set_attribute(s)`
  (ruling R1). The parse runs on the application thread, so results for texts
  up to 4 096 characters are cached (`functools.lru_cache`, 512 entries; the
  demo upsert costs about 57 µs uncached, 0.3 µs cached; a 1.4 MB bulk
  `INSERT` 25 ms with the 65 536-character cap, measured 2026-12-01 on
  python:3.13-slim, 2 CPUs). The hook reads `db.query.text` as stored: with
  `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT` set, the summary comes from the cut text.
  Only SQLAlchemy instrumented by the helper (`instrument_sql()` or the
  deprecated `SQL` flag); one instrumented elsewhere keeps contrib's names
  (already warned, A25).
- *Node.js* (`-sql`): `querySpanTracerProvider`, under the core
  `dbTracerProvider` wrapper: mysql2 spans are named at start (the text is a
  start attribute); `pg.query*` spans start with the fallback name and are
  renamed (`updateName`) when instrumentation-pg sets `db.query.text`.
  `startActiveSpan` goes through the same `startSpan` (the span made active
  with `context.with`); a failure while naming falls back to the
  instrumentation's own `startSpan` call.
- *.NET* (core `DbSpanRules`, in the sanitizing processor): `SummarizeRawText`
  writes `db.query.summary` from the **raw** text before the query sanitizer
  rewrites it (so .NET parses the same input as the other languages; the
  summary holds no literal), once per span (an `Activity` custom property),
  and `NameQuerySpan`, after the sanitizer and the semconv keys, sets
  `DisplayName`; the exporters' second pass reads the summary already written.
  A driver's own `db.query.summary` wins.

**Parity.** No `parity/cases.json` case: the fixture has no SQL kind
(`parity/README.md`, "Not expressible yet"), and one would need a database
step in four drivers. The summary and the name rule are pure functions, so
the four languages read one hand-maintained vector file instead,
`parity/sql-query-summary.json` (145 summaries, the language-neutral edge cases of the suites included — the demo's statements and
schema, the semconv examples, every lexer and parser rule above, the 255
code-point limit and the 65 536-character cap with astral characters (a
`repeat` field builds the long inputs), the refuters' findings — and 8 name
cases), in their unit tests: Go `summary_test.go`, Python `tests/test_a57_sql_span_names.py`,
Node.js `test/summary.test.cjs`, .NET `DbQuerySummaryTests`. A vector is never
deleted to make a suite green. Each language also tests the wiring against a
real database (Go and Python SQLite, Node.js and .NET PostgreSQL / MySQL).
The refuters' differential harness (random fragments over every dialect, plus
the vectors and the length limits) is committed as
`tools/sql_summary_fuzz/` (seeded `gen.py`, one runner per language, `run.sh`
runs the four in Docker, `cmp.py` compares): 60 285 inputs, 0 differences
between Go, Python, Node.js and .NET after the code-review fixes
(2026-12-01). Only language-specific inputs stay in the suites (Go invalid
UTF-8, non-string texts, typed ports).

**Demo and soak impact.**
- The demo's query spans become `INSERT orders` and `SELECT orders` in all
  four languages (the upsert's `DO UPDATE` is not an operation), plus the
  schema span above where a backend applies it through an instrumented path
  (Go `ExecContext`, Node.js `pool.query`, .NET Npgsql; Python applies it on
  the raw DBAPI cursor, no span).
- `testing/k8s/verify.py` finds database spans by `db.system.name` /
  `db.system` (`Span.is_db_client`, `is_postgres`), never by name: no check
  changes. Unit tests on the recorded fixtures keep the old names until the
  fixtures are re-recorded from the combined-tag images
  (`testing/k8s/demo/test_verify_demo.py:995` `pg.query:INSERT demo_node`,
  `:1227` and `:1776` `sql.conn.exec`, `testing/k8s/test_soakcount.py:235`
  `sql.conn.exec`, the `tempo-*-{ok,db_error}.json` fixtures); re-recording
  waits for the new demo images, as DE23/DE24 do. `dashboards/demo/` selects
  no SQL span name; `expected.json` names none.
- SR10 (`testing/k8s/soak/sr10-gaps.json`): no entry matches an old SQL query
  span name (AG18 was left out on purpose), so none is re-keyed; with the four
  languages emitting the same names the AG18 difference disappears. Still open
  and unchanged by A57: the `db.operation.name` label entries (span-metrics
  items, Python `INSERT demo_python`, `needs-row`) and the per-language
  connection / XSAM span entries (`connect`, `pg.connect`, `pg-pool.connect`,
  `sql.connector.connect`, `sql.rows`, `sql.conn.reset_session`). The schema
  span appears only at a backend start, outside the judged windows unless a
  pod restarts. With ruling R1, Python's SQL spans carry no `db.operation.name`
any more (as Go, Node.js and .NET), so the span-metrics `db_operation_name`
entries (81, 88, 95) should no longer fail for SQL spans.

**Justification.** The four languages' SQL CLIENT spans group together under
one low-cardinality name that says what ran, as semconv prescribes; the
summary is generated where no instrumentation provides one, which semconv
asks of instrumentations that parse queries. One rule and one vector file
keep the languages identical.

**Trade-offs.** A hand-written parser in four languages (about 500 lines
each) to keep in step — the vector file is the guard; a table name built at
run time (partitions such as `events_2026_12`) raises the name's cardinality,
as semconv accepts, and so does case kept as written; the parse runs on every
query span (cached for short texts), linear in at most 65 536 characters; dashboards or queries that matched the old
names (`sql.conn.exec`, `pg.query:*`, `INSERT <db>`, `postgresql`) must
change; the rule covers common SQL, so an exotic statement (vendor syntax, a
keyword used as a bare column name) can get an odd summary — still built
only from operations and identifiers, never from literals.

**When it would be wrong.** An upstream instrumentation starts writing
`db.query.summary` itself (then its value wins — the helper's parse becomes
redundant for that driver and could be dropped), semconv changes the span
name rule, or the parse is measured as a hot spot on large statements (then
lower the 65 536-character cap).

**Reversal action.** Per language, remove the naming hook: Go the two
`otelsql.With…` options in `Open`; Python the `_name_query_span` call in
`end_sql` (and `_drop_sql_operation_name`, ruling R1); Node.js `querySpans` in
`sql-instrumentation.ts`; .NET the `SummarizeRawText` and `NameQuerySpan`
calls in `DbSpanRules.Apply`. The names return to the
instrumentations' own; the AG18 gap returns.

**Alternatives.**
- `{db.operation.name} {target}` from the first word (contrib Python today):
  extracts `db.operation.name` from multi-operation text, which semconv
  advises against, and gives no summary.
- The last-resort `{db.system.name}` everywhere (.NET today): conformant but
  useless for grouping.
- Upstream changes (XSAM, contrib sqlalchemy, instrumentation-pg, Npgsql):
  worth raising, but four projects cannot land before the re-soak.
- A `sql` parity kind: needs a database in every driver; the vectors cover
  the same rules without one.

**Tests.** Shared vectors in each language (above); lexer edges; wiring:
Go `TestQuerySpanNamesFormatterAndGetter`, `TestSummaryCache`,
`TestSummaryCacheConcurrent` and `TestOpenNamesQuerySpansBySummary` (SQLite:
`CREATE TABLE orders`, `INSERT orders`, `SELECT orders`, `VACUUM`, `PRAGMA`,
VALUES → `sqlite`, `sql.rows` kept); Python end hook (summary, legacy
`db.statement`, fallback, driver summary kept, `connect` kept), the
`db.operation.name` drop (R1), the cache, and SQLAlchemy + SQLite end to end
(`tests/test_d16_error_type.py` and `tests/test_a36_db_exception.py` updated:
`insert t`, `ATTACH`); Node.js `sql.test.cjs` A57 (mysql2 at start, pg on the
late text, fallback, `startActiveSpan` forms, the naming fallback,
`pg.connect` kept) and the PostgreSQL / wire tests (names `SELECT`, `INSERT`,
`UPDATE`); .NET `NameQuerySpan` (summary, legacy statement, fallback, driver
summary, `Open` kept, idempotent), `Apply` on an Npgsql, a Redis and a
SqlClient span per semconv mode, the backslash string through `Apply`
(sanitized and raw text agree), and the Npgsql / MySqlConnector integration
tests (`SELECT`).

**Owner rulings (2026-12-01).** R1: Python drops contrib's
`db.operation.name` on SQL spans (end hook wrapper). R2: SQLite `PRAGMA`,
`ATTACH`, `DETACH` join the command list; `ATTACH`'s path is a literal, never
a target.

### Amendment 2026-12-01 — Python SQL operation duration metric (task A54)

*Implemented 2026-12-01; refuted 2026-12-01 (dev: one HIGH, observability: two MEDIUM; fixed below, "Fix round 2026-12-01"); owner rulings R1–R3 of 2026-12-01 applied; code-reviewed 2026-12-01 (approve, suggestions applied); not yet committed.* Found
by the soak (`k8b-20261125`, SR10; soak accepted gap AG14).

**Today (evidence).** contrib sqlalchemy 0.63b0–0.66b3 creates one instrument,
the pool counter `db.client.connections.usage` (`engine.py` `EngineTracer`,
`_pool_*` listeners); the Python demo backend has no `db_client_operation_duration_*`
series (`testing/k8s/demo/expected.json` python `b.db_client`
`n/a:upstream-no-db-client-duration`). The other languages record the
semconv v1.43 histogram; Go and Node.js with the advised buckets
`0.001 0.005 0.01 0.05 0.1 0.5 1 5 10` (s) (XSAM `instruments.go:50`,
instrumentation-pg `dist/instrumentation.mjs:28-40`); .NET's buckets are
unmeasured here (ten bucket series per point in the `kshut-20261126c` label
inventory, as Go and Node.js, but the bounds were not read):

| Language | Source | Attributes on the duration metric |
|---|---|---|
| Go | XSAM otelsql v0.44.0 (`instruments.go:50`, `utils.go:70-72`); the helper adds `otelsql.WithAttributes` (`go/ext/otelsql/sql.go:136-146`) and the error getter (`:239-244`) | `db.system.name`, legacy `db.system` and `db.name` (dup mode), `db.namespace`, `db.operation.name` = the XSAM method (`sql.conn.exec`, `sql.rows`, …, every method, not only queries), `error.type`, `db.response.status_code`; no `server.*` |
| Node.js | instrumentation-pg 0.77.0 `recordOperationDuration` (`dist/instrumentation.mjs:134-149`) | `db.system.name`, `db.namespace`, `server.address`, `server.port`, `db.operation.name` (the first word of the text, `parseNormalizedOperationName`), `error.type`; the helper adds legacy `db.system`; no `db.response.status_code` |
| .NET | Npgsql 10 meter | `db.system.name`, `server.address`, `server.port` (SR10 entries 123/124 list only Go as missing `server_port`; not read from source here); task A55 adds the rest |

**Choice.**
1. The `[sql]` extra records `db.client.operation.duration` (histogram, unit
   `s`, the semconv buckets as `explicit_bucket_boundaries_advisory`, scope
   `staffops_otel_helper.ext.sql`) once per cursor execution (each
   `insertmanyvalues` page), matching contrib's spans, for every
   statement whose contrib span is helper-wrapped (`instrument_sql()` or the
   deprecated `SQL` flag), **sampled or not**.
2. *Attributes* come from the connection, the same sources contrib uses for
   the span (the engine URL; without a URL host, PostgreSQL's DBAPI
   `connection.info`): `db.system.name` (the semconv value of the dialect, as
   the A36 record: `mssql` → `microsoft.sql_server`; contrib's span keeps
   `mssql`, the existing R10 gap), `db.namespace`, `server.address`,
   `server.port` (from the URL when it has a host — a URL without a port gives
   none, as contrib's span — else PostgreSQL's driver info); in the default `database/dup` mode also the legacy
   `db.system` (contrib's normalized vendor) and `db.name`, as Go. On a
   failure: `error.type` = the driver's accepted error code, else `_OTHER`,
   and `db.response.status_code` = that code — the span's rule
   (`_set_sql_error_type`, `sql_error_code`), so a sampled span and its metric
   agree, except when the application writes its own `error.type` on the span
   (not copied: the metric never reads the span).
3. *Not written:* `db.operation.name` and `db.collection.name` (semconv: not
   extracted from text that may hold several; the A57 rule; Python has no
   driver-level operation; *owner ruling R1, 2026-12-01: no language writes a
   derived `db.operation.name` on this metric — Go's XSAM method name and
   Node.js's first word are removed in the A55 batch*), `db.query.summary`
   (*owner ruling R2, 2026-12-01*; A57 item 5), `db.namespace` for SQLite (the file path —
   Go writes none; the span keeps it, D16 residual), `db.query.text`
   (opt-in in semconv).
4. *Exemplars:* the measurement is taken in the context of the statement's
   span, so with the default `trace_based` filter a sampled DB CLIENT span is
   the exemplar (Go puts it on the parent span, A43; .NET Npgsql and
   MySqlConnector on the statement's span since A60, 2026-12-02; .NET
   SqlClient on the parent span).

**Mechanism.** The helper's SQLAlchemy listeners on the `Engine` class,
installed once per process with the A36 `handle_error` listener
(`install_sql_error_listener`): `before_cursor_execute` stores
`time.perf_counter()` on the execution context; `after_cursor_execute` (success)
and the A36 `handle_error` listener (failure) record, when contrib's span of
that execution (`context._otel_span`, set by contrib in `_before_cur_exec` for
sampled and unsampled spans alike, 0.63b0–0.66b3) carries the helper's
wrapper mark (`_ARM`). The span's `end()` is not the hook: an unsampled span
carries no attributes (contrib sets them only `if span.is_recording()`), so
reading the span would make the metric depend on sampling. The gate is
order-independent: `_otel_span` exists at `after_cursor_execute` /
`handle_error` whether the class-level listener runs before or after contrib's
engine-level one. One measurement per contrib span: the context remembers
the span it measured, and records again only for a different span — SQLAlchemy
2.0's `insertmanyvalues` reuses one execution context for every page
(`base.py` `_exec_insertmany_context`, cursor events and contrib span per
page), while a fetch that fails after the statement ended (`stream_results`)
keeps the same span and adds none.
Nothing is recorded for an engine nobody instrumented, one instrumented by
other code without the wrapper (already warned, A25), a suppressed
instrumentation (contrib sets no span), after `uninstrument()`, or a failed
connect (no execution context). The histogram is created on the current
global MeterProvider (proxy before `setup_telemetry()`) and re-created if the
provider changes. Code: `python/staffops_otel_helper/_sql_metrics.py`.

**Documented differences.** Python measures statement executions only (as
Node.js and .NET), Go every `database/sql` method; `db.operation.name`: Go the
XSAM method, Node.js the first word, Python and .NET none;
`db.response.status_code`: Go and Python yes, Node.js and .NET no (SR10
entries 56/57); `server.*`: Python, Node.js and .NET yes, Go no.

**Justification.** Semconv v1.43 makes `db.client.operation.duration` the
database RED latency signal; without it the Python RED dashboards have no DB
latency and SR10 fails (AG14). Recording from SQLAlchemy's own events keeps the
measurement independent of sampling, which a span-end hook cannot.

**Trade-offs.** Three class-level listeners run for every engine in the
process, also uninstrumented ones (a cheap attribute check there); the
attribute derivation mirrors contrib's private `engine.py` logic and can drift
from the span if contrib changes it (unit tests pin both sources); the
duration is the cursor execution, from the helper's `before_cursor_execute`
to `after_cursor_execute` (contrib's span covers the same calls, microseconds
apart).

**When it would be wrong.** contrib sqlalchemy starts recording the duration
itself (then two series under two scopes: drop the helper's), or stops setting
`context._otel_span` (then nothing is recorded; the end-to-end test fails).

**Reversal action.** Remove the two `event.listen` calls for the cursor
events in `install_sql_error_listener` and the `_sql_metrics.handle_error`
call in `_sql_handle_error`; the AG14 gap returns.

**Alternatives.** The span's `end()` (sampling-dependent, above); a span
processor (`on_end` sees only sampled spans); an upstream contrib change
(worth raising; cannot land before the re-soak).

**Parity.** No `parity/cases.json` case: the fixture has no SQL kind
(`parity/README.md`, "Not expressible yet"). Python tests:
`python/tests/test_a54_sql_duration.py` — connection attributes (PostgreSQL
URL, dup and stable modes, SQL Server name, SQLite, driver info TCP / Unix
socket, bad port), the recording rules (success, accepted code, `_OTHER`, once
per execution, no `db.operation.name`, no literal, the span's context),
nothing without a helper span, listeners never raise, the provider switch, and
SQLAlchemy + SQLite end to end in three sampling modes (sampled, `always_off`,
an unsampled remote parent: same points; exemplars only when sampled), after
`uninstrument()` and under `suppress_instrumentation`.

**Fix round 2026-12-01 (refuters).** (1) HIGH: the "measured" flag on the
execution context became the measured span (above), so every
`insertmanyvalues` page records its point and a failing later page its
failure; tests `test_insertmanyvalues_one_point_per_page` (page size 1, five
rows: five points = five CLIENT spans, sums within 50 ms) and
`test_insertmanyvalues_failing_page_records_its_failure` (two OK + one
`_OTHER`). (2) An `AsyncEngine` (`sqlite+aiosqlite`) records success and
failure through the same listeners
(`test_async_engine_records_success_and_failure`; `aiosqlite>=0.20,<1` is a
`[dev]` dependency since the code review of 2026-12-01, owner approval, floor
0.20.0 in `python/ci/lower.txt`; the test also needs `greenlet`, which
SQLAlchemy 2.0.31 does not pull on Python 3.13, so it runs on the 3.10 lower
and the latest legs and skips on the 3.13 lower leg). (3) The connection attributes are cached per engine
(`WeakKeyDictionary`, not when PostgreSQL's driver info was read), the
semconv mode is read once per process, and the `handle_error` listener reads
the error code once and passes it to the span's end hook and the metric (one
`sql_error_code` call per failure). *Not done (measured 2026-12-01,
SQLAlchemy 2.0):* registering the `handle_error` listener with `insert=True`
— the `Engine` target resolves to the Dialect's class-level `handle_error`
and `insert=` leaves the order unchanged (a probe registered `app`, then
`ours` with `insert=True`, and SQLAlchemy called `app` first). Residual: an
application `handle_error` listener registered on the `Engine` class before
`instrument_sql()` that raises stops SQLAlchemy's chain
(`base.py` `_handle_dbapi_exception`: `except Exception: newraise = …; break`),
so for that statement the helper writes no failure point, no A36 record and no
span `error.type`, and contrib's own listener does not run either. A
cancellation (`asyncio.CancelledError`, `KeyboardInterrupt`) reaches the
`handle_error` chain like any exception (`_handle_dbapi_exception` dispatches
it whatever its type), so it counts as `error.type=_OTHER` with the partial
duration, as the span (unit test `test_cancellation_counts_as_other`).

**Demo and soak impact (deployment-time, demo task DE25).** After the
combined-tag Python backend image is deployed: `expected.json` python
`b.db_client` `n/a:upstream-no-db-client-duration` → `pass` (the exemplar is
the DB CLIENT span), the `05-exemplars` dashboard text "(Go, Node.js, .NET);
exemplars only in Go and .NET" goes stale (A50), SR10: AG14 disappears; the
duration metric's label sets are compared again with Python present — Python
has `db_name` (entries 121/125 pass as written), `server_address` /
`server_port` (entries 123/124: missing Go only, unchanged); with ruling R1
(the A55 batch removes `db.operation.name` from Go's and Node.js's metric)
the `db_operation_name` difference disappears instead of needing an entry.

### Amendment 2026-12-01 — Python ASGI `http receive` / `http send` spans (task A59)

*Implemented 2026-12-01; refuted 2026-12-01 (observability MEDIUM items applied); owner ruling R3 applied; code-reviewed 2026-12-01 (approve, suggestions applied); not yet committed.* Found
by the soak (`k8b-20261125`, SR10: two `needs-row` entries in
`testing/k8s/soak/sr10-gaps.json`, `POST /orders http receive` /
`POST /orders http send`, INTERNAL, missing Go, Node.js and .NET).

**Evaluation.** contrib asgi starts an INTERNAL span per ASGI `receive()`
message (`<route> http receive`) and per `send()` message (`<route> http
send`: one per response message, so two or more per request; a streaming
response one per chunk), carrying only `asgi.event.type` and, on the send
span of `http.response.start`, the status (`asgi/__init__.py`
`_get_otel_receive`, `_set_send_span`). No other language's helper emits a
span per transport message; they add span volume (three spans per request
on the demo api against one SERVER span) and no diagnostic value the SERVER
span lacks. `exclude_spans: list[Literal["receive", "send"]]` exists in
contrib asgi and fastapi from **0.63b0** (the `python/ci/lower.txt` floor;
`fastapi/__init__.py` `instrument_app` and `_instrument` → class
`_instrument_kwargs`) to 0.66b3, so both CI legs support it; no lower-leg
handling is needed. Excluding them changes nothing else: the SERVER span is
still ended by `otel_send` on the final body message, its status and
`error.type` still come from `_set_server_span` → `set_status_code` (the A37
hook, `_exception_detail.patch_asgi_status`, sees it), the HTTP server duration
is recorded on the SERVER span's path, and the response propagator still runs.

**Choice.** The helper passes `exclude_spans=["receive", "send"]` to contrib
FastAPI by default, in both helper paths: `setup_telemetry()`
(`FastAPIInstrumentor().instrument(...)`, the patched class) and
`instrument_fastapi(app)` (`instrument_app`). Opt-out: the Python-only code
option `TelemetryOptions.asgi_event_spans: bool = False` (validated, `True`
keeps contrib's spans), and `instrument_fastapi(app, asgi_event_spans=None |
bool)` (`None` = the value of the last `setup_telemetry()`, else `False`). No
environment variable: no other language has the spans, and the OpenTelemetry
specification defines none.

**Residuals.** With the send spans excluded, contrib's
`expecting_trailers` is never set (it is read only in `_set_send_span`, and
there only `if send_span.is_recording()`, asgi 0.66b1 `:889-891` — so an
**unsampled** request already had this behavior before A59), so a
response with HTTP trailers (`http.response.start` with `trailers: true`, rare
in ASGI) ends its SERVER span at the last body message rather than at the
last trailers message; `client_request_hook` / `client_response_hook` (run
only on those spans) are not called — the helper passes neither. An
application that instruments FastAPI itself with contrib keeps contrib's
default (the helper leaves an instrumented app alone).

**Justification.** One span shape per request across the four languages; the
SR10 span difference disappears instead of becoming a gaps row.

**Trade-offs.** Users who looked at receive/send timing (body upload time,
streaming chunk timing) lose it by default; `asgi_event_spans=True` brings it
back. The Python api's INTERNAL span-metric and service-graph series for these
spans disappear, and the gateway's Python span volume drops about threefold
(one SERVER span per request instead of three or more spans); the re-soak's
K-cal re-run measures the new volume. *Owner ruling R3 (2026-12-01): the
option stays code-only, no environment variable.*

**When it would be wrong.** contrib removes `exclude_spans`: the
`setup_telemetry()` path would then silently keep the spans (contrib reads its
kwargs with `.get()`, unknown keys are ignored) and `instrument_fastapi(app)`
would raise `TypeError` (`instrument_app` keyword); the latest-leg test
`test_setup_telemetry_leaves_the_asgi_message_spans_out` and the
`instrument_fastapi` tests catch both. Or the SERVER span comes to depend on
the send span.

**Reversal action.** Drop `_fastapi_kwargs` from the two call sites in
`python/staffops_otel_helper/instrumentation.py` (and the option).

**Alternatives.** A span processor dropping the spans (`on_end` cannot drop;
an exporter filter would leave children of nothing and still pay the cost);
excluding in `python/demo/api/` only (the library would still differ from the
other languages); a gaps row only (keeps the difference).

**Parity.** No parity case: the `http_server` kind snapshots no INTERNAL span
count, and the spans exist in Python only. Tests:
`python/tests/test_a59_asgi_event_spans.py` (default and option through
`setup_telemetry()`, `instrument_fastapi` with the four combinations of the
setup option and the argument, a POST with a body, a 500 and a streaming
response: SERVER spans, status, `error.type` and the duration count unchanged;
type checks).

**Demo and soak impact (deployment-time, demo task DE25).** After the
combined-tag Python api image is deployed: the two `needs-row` entries
(`POST /orders http receive` / `http send`) match nothing and can be removed;
the Python Tempo fixtures (`testing/k8s/demo/fixtures/tempo-python-*.json`)
keep the old spans until re-recorded; `verify.py` selects no span by these
names (no check changes); `testing/k8s/README.md` (row "Python framework
spans"), `python/example/README.md` and `python/example/EXAMPLES.md` describe
the old shape (A50 / examples pass). The K-cal fixed families do not include
these spans (soak requirements, combined re-soak rules).

### Amendment 2026-12-01 — .NET SQL operation duration metric (task A55)

*Implemented 2026-12-01; refuted (two rounds) and code-reviewed 2026-12-01 (approve, suggestions applied); owner ruling R4 of 2026-12-01 applied; not yet committed.* Found by
the soak (`k8b-20261125`, SR10; soak accepted gap AG15).

**Today (evidence, upstream source at the pinned versions).**

| Driver | Duration instrument | Attributes |
|---|---|---|
| Npgsql 10.0.3 | meter `Npgsql`, `db.client.operation.duration`, semconv buckets (`MetricsReporter.cs` `ShortHistogramAdvice`, `ReportCommandStop`) | a fixed `TagList` per data source: `db.system.name`, `server.address`, `server.port` (always), and the pool name, which the helper's view drops (C14a); no `db.namespace`, no `error.type` (failures go to the counter `db.client.operation.failed`, pool name only) |
| MySqlConnector 2.6.2 | none (`Core/MetricsReporter.cs`: connection-pool instruments only) | — |
| SqlClient instrumentation 1.20.2 | meter `OpenTelemetry.Instrumentation.SqlClient`, semconv buckets (`SqlTelemetryHelper.cs`) | from the command, never from the activity, sampled or not (`RecordDuration`): `db.system.name`, `db.namespace`, `server.address`, `server.port` (explicit port only), on a failure `error.type` (the exception type name) and `db.response.status_code` (the error number); also `db.query.summary` (text commands) or the stored-procedure keys |

The drivers' spans have what the metric lacks: Npgsql's activity carries
`db.namespace`, `server.address`, `server.port` (only when not 5432) and, on a
failure, `error.type` (the SQLSTATE, else the exception type name) and
`db.response.status_code` (`NpgsqlActivitySource.cs` `Enrich`,
`SetException`); MySqlConnector's the connection keys at start (legacy keys
`db.system`, `db.name`, `net.peer.name`, `net.peer.port` by default; the
stable keys with `OTEL_SEMCONV_STABILITY_OPT_IN=database`; no port when 3306)
and `error.type` / `db.response.status_code` on a failure. But both drivers
write those tags only when the activity has `IsAllDataRequested`
(`if (activity is not { IsAllDataRequested: true }) return`), and a view can
remove attributes, never add them.

**Choice.**
1. *Npgsql and MySqlConnector:* the helper records
   `db.client.operation.duration` itself, on the meter
   `StaffOps.OtelHelper.Sql` (histogram, unit `s`, the semconv buckets
   `0.001 … 10` as advice), once per command activity of the driver (Npgsql:
   an activity with `db.query.text` or `db.operation.name`, so its optional
   `CONNECT` activity is not an operation; MySqlConnector: operation name
   `Execute`, not `Open`), **sampled or not**, with the activity's duration.
   The driver's own `db.client.operation.duration` is dropped by the
   existing `DbMetricViews` view (one stream per matching view, so the drop
   lives in that view). Active for a driver only when the helper subscribes
   its meter (`AdditionalMeters`; `AddOtelHelperSql` does) and exports
   metrics; an application that subscribes the meter on its own keeps the
   driver's instrument.
2. *Attributes* from the activity's tags (the new key, else the legacy
   one): `db.system.name`, `db.namespace`, `server.address`, `server.port`
   (the driver's default — 5432, 3306 — when it omits it on TCP: not for a
   PostgreSQL Unix socket path, nor MySQL `net.transport` `unix`/`pipe`; Npgsql's
   own histogram always wrote the port, so the demo series keep their
   shape). On a failure (error status or an `error.type` tag):
   `error.type` (the driver's value, else `_OTHER`) and
   `db.response.status_code` when the driver wrote one — the span's values,
   so a sampled span and its point agree.
3. *Not written:* `db.operation.name`, `db.query.summary` (owner rulings R1,
   R2 of 2026-12-01), `db.query.text`, `db.collection.name`, and no legacy key
   (`db.system`, `db.name`): .NET metrics keep the stable keys only (task
   C14a; R10 legacy keys are a span rule here), unlike Go and Python (dup
   mode) and Node.js (`db.system`).
4. *SqlClient:* its instrument is already sampling-independent and close;
   `DbMetricViews` keeps `db.system.name`, `db.namespace`, `server.address`,
   `server.port`, `error.type`, `db.response.status_code` on it (drops
   `db.query.summary` and the stored-procedure keys). Its `error.type` stays
   the exception type name (upstream).

**Mechanism (`dotnet/StaffOps.OtelHelper/Metrics/DbOperationDuration.cs`).**
One `ActivityListener` and one meter per process, shared by every meter
provider through a reference-counted lease (`DbOperationDuration.Acquire`,
registered with `AddInstrumentation`, so the provider disposes it): the
listener records for the union of the leases' drivers, and the last lease
disposes the listener and the meter. Two containers in one process therefore
each count a command once (each provider subscribes the same meter by name).
Its `Sample` answers
`PropagationData` (never `None` unless the SDK's suppression scope is on, as
the SDK's own listener), so the driver creates an activity even when traces
are off; its `ActivityStarted` sets `IsAllDataRequested` on an activity no
listener asked all data for and marks it (custom property): the driver then
writes its tags. Such an activity stays unrecorded (`Recorded` false; the
SDK's export processors skip it, `BatchActivityExportProcessor.OnEnd`,
core 1.20.1), and the helper's sanitizing processor still sanitizes it but
writes no ADR-014 record for it, no `db.query.summary` and no rename (the
per-command parse is skipped; the sanitizing stays as the safety net), and
the debug marker skips it. The tracer provider's processors see it as a
record-only span: with `OnStart` and `OnEnd` when the meter provider is built
first (as `TelemetryHostInitializer` does, core 1.20.1, so the helper's
listener is registered first), with `OnEnd` only in the reverse order. A
root command with no parent becomes a propagation-only root whose trace id
can appear in the driver's own logs but is never exported. `ActivityStopped`
records: Npgsql at once
(its `SetException` tags before disposing); MySqlConnector at once when the
activity already failed, else after a grace of 100 ms from a 200 ms timer —
MySqlConnector 2.6 tags a command that fails while its reader starts *after*
stopping the activity (`MySqlDataReader.InitAsync` → `Dispose` → `Stop`,
then `CommandExecutor`'s catch → `SetException`), synchronously in the same
continuation in practice. The timer is created without the creator's
execution context (`ExecutionContext.SuppressFlow`) and stops when nothing is
pending; deferred and evicted points are recorded with no current activity.
Pending points are recorded when any lease is disposed, which the disposing
meter provider does before its final collection (`MeterProviderSdk.Dispose`:
instrumentations, then readers), and by `ForceFlushOtelHelper` before its
collection; an application calling `MeterProvider.ForceFlush` directly can
miss the last ~0.3 s of MySqlConnector points. Peek, dequeue and record run
under one lock; the last lease waits for a running timer callback. At most
10 000 pending activities (the oldest is recorded at once beyond that). Tags
are read with `GetTagItem` (no enumeration, safe next to an export-time
sanitizer). No recorder is created when a disabled-metric pattern
(`OTEL_HELPER_DISABLED_METRICS`) matches the instrument.

**Exemplars (A43).** *Superseded by A60 (2026-12-02): every Npgsql and
MySqlConnector point now names its command's span, deferred points included
(amendment at the end of this section); the SqlClient sentence still holds.*
The SDK takes the exemplar from `Activity.Current` at
`Record` time; a stopped activity cannot be made current
(`Activity.ValidateSetCurrent`), and the listener runs after `IsStopped` is
set. So the exemplar is the span current when the driver stops its
activity: the DB CLIENT span when the stop runs in the driver's own flow
(Npgsql failures: `TraceSetException` inside the executing method; a
MySqlConnector failure tagged before the stop, in `CommandExecutor`), the
parent span otherwise (Npgsql successes: the activity starts inside the async
`ExecuteReader`, so it is no longer current where the reader ends).
MySqlConnector's deferred points (its successes and late-tagged failures)
carry none (the timer thread has no current activity). **A43 is not closed for .NET**:
it improves for failures only; the demo's `b.db_client` cell stays
`xfail:A43` for .NET (the demo backend's successful `ExecuteReaderAsync` /
`ExecuteNonQueryAsync` points keep the parent span). SqlClient records after
its activity stopped too (`RecordDuration` after `StopActivity`, current
restored to the caller's): parent span.

**Documented differences.** `db.response.status_code`: Go, Python, .NET yes,
Node.js no; legacy keys on the metric: Go, Python (dup), Node.js
(`db.system`), .NET none; `server.*`: Python, Node.js, .NET yes, Go no;
default port: .NET fills it when the driver omits it, Python takes the port
from the engine URL only (the Python demo's URL always has one,
`python/demo/backend/backend.py` `create_engine_from_env`, so its series carry
`server_port`), Node.js writes the client's port; `error.type`: Go (R6) and
Python the code, else `_OTHER`; Node.js the code, and none when the error has
no code (no `_OTHER`); .NET Npgsql the SQLSTATE, else the exception type;
.NET MySqlConnector the error number with
`OTEL_SEMCONV_STABILITY_OPT_IN=database`, the exception type name in its
default (legacy) mode; SqlClient the exception type. Npgsql commands excluded
by `NpgsqlTracingOptions.CommandFilter` / `BatchFilter` create no activity, so
they have no point (Npgsql's own reporter counted them).

**Justification.** The three attributes are Conditionally Required in
semconv v1.43; without `db.namespace` and `error.type` the .NET DB RED panels
cannot split by database or failure. Recording from the activity reuses the
driver's own values (no connection-string parsing) and stays independent of
sampling.

**Trade-offs.** Every Npgsql and MySqlConnector command now builds a full
activity with tags, also unsampled or with traces off (the cost a sampled
command already paid; the summary parse is skipped); application processors
registered on the tracer provider see these unrecorded activities as
record-only spans (`OnStart`/`OnEnd`, `Recorded` false); MySqlConnector
points are recorded up to ~0.3 s after the command, without exemplar
(*superseded by A60, 2026-12-02: with the command's exemplar*), and,
when the process is killed without disposing the provider, the last pending
ones are lost; a MySqlConnector failure tagged more than 100 ms after its
stop (a starved thread) counts as a success; with several meter providers in
one process, each receives every recorded driver's points (one meter).

**When it would be wrong.** Npgsql or MySqlConnector start recording the
attributes on their own histogram (then drop the helper's for that driver);
a driver stops writing tags on a forced activity (then the points lose
attributes: the integration tests fail); the SDK starts exporting
unrecorded activities.

**Reversal action.** Remove the `recorded` block in
`MetricsSetup.ApplyResolved` (the recorder and the drop); the AG15 gap
returns.

**Alternatives.** A `MeterListener` re-recording Npgsql's measurements (no
`db.namespace` or `error.type` there; the pool name is a connection string);
the sanitizing processor (sampled spans only, and only with a tracer
provider); a listener answering `AllData` from `Sample` (the same effect on
the tracer processors, which see the flag either way, but no mark of what was
forced); a listener and meter per provider (counted every command once per
provider in each — the refuted first version); an upstream Npgsql change
(worth raising with A43; cannot land before the re-soak).

**Parity.** No `parity/cases.json` case: no SQL kind (`parity/README.md`,
"Not expressible yet"). Tests: `DbOperationDurationTests.cs` (attribute
derivation per driver and convention mode, default ports, failures, forced
activities, the sanitizer and the debug marker, the deferral, the timer stop
and restart, no exemplar on a deferred point after a sampled command
(*superseded by A60, 2026-12-02: now its own command's exemplar*), the
process-wide lease with two providers, `ForceFlushOtelHelper`, `always_off`
exporting no span, the views) and
`SqlDriverIntegrationTests.cs` against PostgreSQL 17 and MySQL 8.4 (points
under `StaffOps.OtelHelper.Sql`, none from Npgsql's meter, success and
failure attributes, sampled and `always_off`).

**Owner ruling R4 (2026-12-01).** MySqlConnector keeps the deferred
recording; its defects found by the refuters are fixed (below).

**Fix round 2026-12-01 (refuters).** (1) BLOCKING: two containers in one
process counted every command twice in each (a listener and a meter per
provider, the meter subscribed by name) → the process-wide lease above;
regression test `Two_Providers_In_One_Process_Count_Each_Command_Once_Each`
(1 each; after one is disposed the other counts one more). (2) HIGH: the
`System.Threading.Timer` captured the first stopping activity as its current
activity (stale exemplars on every deferred point, the activity tree kept
alive) → `SuppressFlow` and detached records; test
`A_Deferred_Point_Has_No_Exemplar_Even_After_A_Sampled_Command`. (3)
`ForceFlushOtelHelper` drains first; a disposal waits for a running timer
callback; peek/dequeue/record under one lock; a stop after the last lease
records at once; the timer stops when the queue drains. (4) The forced
activities reach the tracer processors (corrected above): the summary and
rename are skipped for them, the debug marker skips them, and the
integration test `Npgsql_Duration_Is_Recorded_When_No_Span_Is_Sampled`
asserts that an in-memory exporter gets no Npgsql span under `always_off`.
(`StaffOps.OtelHelper.Profiling` adds no span processor, so nothing to skip
there.) (5) The filter gap and (6) the parity differences above. (7) No
recorder when a disabled-metric pattern matches; the propagation-only root
documented.

**Code review 2026-12-01 (approve; suggestions applied).** *Cost of forced
spans, measured:* `SanitizingProcessor.OnEnd` on an Npgsql-like activity
with a typical query (`SELECT … JOIN … WHERE … = 42 AND … = 'open' ORDER BY
… LIMIT 10`), Release build, .NET 8 in Docker (2 CPUs), 200 000 spans after
warm-up, a Stopwatch loop: **4.80 µs per sampled span** (summary from the raw
text, sanitizing, rename) against **0.88 µs per forced span** (sanitizing
only). *Decision (safety first):* forced spans stay sanitized — 0.88 µs per
unsampled command is the safety net for a processor or exporter that ignores
`Recorded` — and skip only the summary and rename. *Loud failures (principle
8):* a point lost to an exception in the listener or the deferred drain sets
one process-wide flag (the first exception type, never its text), written as
one `otelhelper:` WARN line through the diagnostics sink at the next lease
acquisition or disposal. *Smaller fixes:* the last lease disposes the
listener inside the registry lock (a new lease cannot add a second listener
while the old one records); a deferral that races the final drain is drained
at once; the pending count is an `Interlocked` counter; MySqlConnector's
transport is read from `network.transport`, else `net.transport`; ports
outside 1–65535 are ignored in every type. *Documented:* a plain
`MeterProvider.ForceFlush()` does not record the deferred MySqlConnector
points (only `ForceFlushOtelHelper`); an application view that matches
SqlClient's duration now yields a second stream next to the helper's
allowlist view, as for Npgsql's instruments since C14a.

**Demo and soak impact (deployment-time, demo task DE26).** After the
combined-tag .NET backend image is deployed: the .NET
`db_client_operation_duration_seconds` series move from scope `Npgsql` to
`StaffOps.OtelHelper.Sql` and gain `db_namespace` and, on failures,
`error_type` / `db_response_status_code` (`server_address`, `server_port`
kept); SR10 entries 56/57 (`db_response_status_code` missing Node.js and
.NET) keep Node.js only; entries 122/126 (`.NET writes no legacy db_system`)
stay accepted; `expected.json` dotnet `b.db_client` stays `xfail:A43` (measure
whether the failure exemplars change the cell's evidence text).

*Amended 2026-12-02 (A60, owner): every point's exemplar is the command's
own span.* Measured on k8s01 (demo images `ce368ed`, .NET `0.3.0-rc.4`,
DE26): the points of successful Npgsql statements carried the parent
`demo.order.process` span as exemplar, only failures the DB CLIENT span
(`verify.py demo` dotnet `b.db_client`: 17 of 20 resolved exemplar spans not
a DB CLIENT span). Runtime citations below are at dotnet/runtime commit
`bc2f6acd3e876a7cf1fdb35750f674fa1fa8ad3f` (branch release/10.0), e.g.
`https://github.com/dotnet/runtime/blob/bc2f6acd3e876a7cf1fdb35750f674fa1fa8ad3f/src/libraries/System.Diagnostics.DiagnosticSource/src/System/Diagnostics/Activity.cs#L1409-L1418`;
OpenTelemetry at tag `core-1.20.1`; Npgsql at tag `v10.0.3`.

- *Cause.* The SDK reads only `Activity.Current` for the exemplar
  (`Metrics/Exemplar/Exemplar.cs:110-114`), and the trace-based filter reads
  its `Recorded` flag (`AggregatorStore.cs:1279`); no API passes a span
  context to `Record`. Npgsql starts the command activity inside the async
  `ExecuteReader` (`NpgsqlCommand.cs:1532`, tags at `:1533`) and stops it from
  the reader (`NpgsqlDataReader.cs:1030`) in the caller's flow, where the
  parent is current again. A stopped activity cannot be made current
  (`Activity.cs:1409-1418`), and `Stop` sets `IsStopped` before it notifies
  the listeners (`Activity.cs:855-863`).
- *Choice.* `Activity.Start` makes the activity current before it notifies
  the listeners (`Activity.cs:831-833`). The listener's `ActivityStarted`
  then builds a **minimal** execution context for every activity of a
  recorded driver: inside a clean context (no async-local value; captured
  once per process on a thread started with `Thread.UnsafeStart`, so nothing
  flows into it) it sets `Activity.Current` to the activity (allowed: not
  stopped yet) and keeps `ExecutionContext.Capture()` of that in a custom
  property. Every activity, because Npgsql writes the tags that tell a
  command only after `Start`. `ActivityStopped` removes the property and
  records inside that context (`ExecutionContext.Run`, cached delegate): the
  getter returns the stopped activity there (`Activity.cs:136-148`; only the
  setter validates), so the exemplar's trace and span id are the command's,
  and the trace-based filter follows the command's `Recorded` flag. `Run`
  restores the caller's context, and works under a suppressed flow
  (`ExecutionContext.cs:135-143`), so a command started under
  `ExecutionContext.SuppressFlow()` gets its exemplar too.
- *MySqlConnector deferred points* keep the context with the pending entry
  and are recorded inside it from the timer, on eviction and on drain: they
  now carry the command's exemplar (they had none). The timer is still
  created without the creator's context (the 2026-12-01 HIGH stays fixed),
  and is now also created when the stop runs under a suppressed flow
  (`SuppressFlow` throws there; fix round below). An eviction that throws is
  reported per entry, as in the drain.
- *Recorded flag of a forced activity (fix round).* Under an in-process
  parent, a propagation-only activity inherits the parent's flags at start
  whatever the sampling result (`ActivitySource.cs:299-300`, `:313`, `:328`;
  `Activity.cs:1294-1296`, `:1445-1450`; the flags from a context parent drop
  `Recorded`, `Activity.cs:1223-1235`). A command the sampler dropped under a
  recorded parent was therefore forced with `Recorded` true: exported by the
  tracer provider and given an exemplar (present since A55). The listener now
  clears `Recorded` when it forces an activity, as the SDK does for a span it
  drops (`TracerProviderSdk.cs:699-702`). Caveats: MySqlConnector 2.6.2 sends
  the command activity's `Activity.Id` to the server as a `traceparent` query
  attribute (`src/MySqlConnector/Core/SingleCommandPayloadCreator.cs:228-248`
  at tag 2.6.2; `docs/content/diagnostics/tracing.md:167-172`), so a forced
  activity's span id leaves the process although the span is never exported;
  since this clear it carries the flags `-00` (right for a parent-based
  sampler on the server). Npgsql injects nothing; SqlClient is not forced. An
  `Activity.Id` read before the listener's `ActivityStarted` (a
  `CurrentChanged` handler, an earlier listener) is cached with the inherited
  `-01`. A child of a forced command (none in these drivers) would inherit
  `Recorded` false.
- *Fallback.* An activity whose start the listener did not see (its driver
  was not recorded yet when it started) has no context: an immediate point
  is recorded in the caller's context as before, a deferred one with no
  current activity (no exemplar). The same holds when the clean context
  cannot be built (built lazily on first use, under a lock; a failure is
  reported once and never disables the recorder) and when the build throws
  (final round: `ActivityStarted` is wrapped in a try/catch — the
  `Activity.Current` set inside `Run` raises `CurrentChanged`, and a throwing
  subscriber must not reach the driver's `StartActivity`; the property is
  cleared and the failure reported through the loud-failure flag, whose
  warning now reads "could not be recorded, or was recorded without its
  exemplar", exception type name only). MySqlConnector activities other than
  `Execute` (`Open`) get no context (never a point); every Npgsql activity
  does (its command tags come after `Start`).
- *Unchanged:* attributes, sampling independence, the deferral and the lease.
  SqlClient's instrument is upstream's (`RecordDuration` after
  `StopActivity`): its exemplar stays the parent span (documented gap).
- *`Activity.CurrentChanged` (verified, resolves a review disagreement).*
  `ExecutionContext.Run` does not raise it: the event is raised only in
  `Activity.SetCurrent` (`Activity.cs:1260-1273`); `Activity.Current`'s
  async-local is created without a change handler (`Activity.cs:65`), and a
  context switch notifies only async-locals that have one (`AsyncLocal.cs:45`,
  `ExecutionContext.cs:355-361`). Building the minimal context sets
  `Activity.Current` once inside the clean context, so a subscriber sees one
  extra event per driver activity at its start (previous `null`, current the
  activity), none per point.
- *Trade-offs.* Per driver activity: the minimal-context build (≈ 3.4 µs per
  activity in a standalone loop, `a60-probe/minctx.log`, Docker 2 CPUs; a
  plain `Capture` is ≈ 2 ns) and one custom-property dictionary (the forced
  ones had it already); per point one `ExecutionContext.Run` (≈ 8 ns). The
  minimal context holds only the activity, so no async-local value of the
  command's flow (an HttpContext, a DI scope) is kept alive by an open or
  abandoned reader, nor by a context left on an activity that stops after
  the last lease disposed the listener (only the activity itself, which the
  activity references anyway). An application `MeterListener` on this
  instrument sees a stopped `Activity.Current` and none of the command flow's
  other async-local values while the point is recorded (culture-like
  async-locals with change handlers are notified on that switch). Under
  `always_on` an unsampled command's point names its never-exported span.
- *When it would be wrong.* The runtime validates the `Activity.Current`
  getter, stops flowing it through `ExecutionContext`, or `Run` refuses a
  context; the SDK takes the exemplar from somewhere else (then the A60
  tests fail).
- *Parity of the DB duration exemplar (after A60).*

  | Language / driver | Exemplar of `db.client.operation.duration` |
  |---|---|
  | Python | the statement span |
  | Go | the parent span (A43; upstream XSAM/otelsql PR 670) |
  | Node.js | none (no exemplar filter in `@opentelemetry/sdk-metrics` 3.0) |
  | .NET Npgsql, MySqlConnector | the command span (A60) |
  | .NET SqlClient | the parent span (upstream instrument) |

  The 2026-11-17 owner decision "no helper workaround" (owner decisions of
  2026-11-17, item 2) covers Go only; A60 is the owner's ruling of 2026-12-02
  for .NET.
- *Tests* (`DbOperationDurationTests.cs`): an Npgsql success stopped after an
  `await` returned the flow to the parent (failed before the fix: exemplar =
  parent), the in-flow and out-of-flow stops, MySqlConnector deferred points
  with their own command's exemplar, a command started and stopped under
  `SuppressFlow` (its exemplar, the timer running, no failure warning), the
  fallback for an unseen start, no context kept after the stop, the minimal
  context holding no async-local of the caller (weak reference collected
  while the activity is open), an unsampled root and an unsampled command
  under a recorded parent with no exemplar, and a tracer provider whose
  sampler drops the command under a recorded parent exporting no command
  span; final round: a throwing `CurrentChanged` handler (no exception into
  the driver, the fallback exemplar, one warning), a clean context that
  cannot be built, no context on a MySqlConnector `Open` activity.
  `SqlDriverIntegrationTests.cs`: Npgsql 10.0.3 and MySqlConnector
  2.6.2 against the real servers, a sampled parent, a success and a failure:
  every exemplar is an exported DB CLIENT span.
- *Demo.* Dotnet `b.db_client` stays `xfail:A43` until the new image is
  measured (the coordinator flips it).

### Amendment 2026-12-01 — no `db.operation.name` on the SQL duration metric (Go, Node.js; owner ruling R1)

*Implemented 2026-12-01; refuted (two rounds) and code-reviewed 2026-12-01; owner rulings R5, R6 of 2026-12-01 applied; not yet committed.* Owner
ruling R1 of 2026-12-01 (A54 amendment, item 3): no language writes a
derived `db.operation.name` on the SQL `db.client.operation.duration`.
**Owner ruling R5 (2026-12-01):** Go's metric keeps only the statement
methods (`sql.conn.query`, `sql.conn.exec`, `sql.stmt.query`,
`sql.stmt.exec`) — one point per statement, as Python, Node.js and .NET;
connect, ping, prepare, reset_session, begin_tx, commit, rollback and rows
are dropped from the metric (they stay spans). **Owner ruling R6
(2026-12-01):** Go's metric `error.type` is the `db.response.status_code`
value (SQLSTATE / MySQL error number), else `_OTHER` — the D16 span rule —
instead of XSAM's Go error type name.

**Today.** Go: XSAM otelsql v0.44.0 `recordDuration` appends
`db.operation.name` = the XSAM method (`sql.conn.query`, `sql.rows`, …) after
the getters' attributes (`utils.go:70`), so no XSAM option can remove or
override it (the getters run before; `attribute.NewSet` keeps the last
value). Node.js: instrumentation-pg 0.77.0 copies `db.operation.name` = the
first word of the text into the metric (`dist/instrumentation.mjs:141`,
`:176`); instrumentation-mysql2 records no duration.

**Choice.** Go: `ext/otelsql.Open` passes XSAM a wrapped MeterProvider
(`otelsql.WithMeterProvider`, the global one as XSAM would read it, so a pool
opened before `Setup` still follows the helper's, like the tracer wrapper):
its `db.client.operation.duration` histogram reads XSAM's method from
`db.operation.name` and records again, with the same context, only the
statement methods (R5), without `db.operation.name` (R1), and with
`error.type` = the code the helper's getter added, else `_OTHER` (R6). A call
answered with `driver.ErrSkip` records no point: the helper's metric error
getter marks it with an internal attribute the wrapper drops (database/sql's
prepared retry records the statement's `sql.stmt.*` point), so the
statement has one point. Every other instrument and attribute passes
through. Node.js:
`@staffops/otel-helper-sql`'s meter binding (core `internal/db`
`dbMeterProvider`, new option `withoutOperationName`) removes
`db.operation.name` from the measurements of `db.client.operation.duration`
of the SQL instrumentations only (Redis keeps its command name: not derived
from a text). Both keep everything else (Go: `db.system.name`, legacy keys,
`db.namespace`, `error.type`, `db.response.status_code`; Node.js:
`db.system.name`, `db.namespace`, `server.*`, `error.type`, legacy
`db.system`), the buckets, and the exemplar context.

**Why not a view.** Both SDKs make one stream per matching view, so an
attribute-filter view on that instrument would also bring it back when
`OTEL_HELPER_DISABLED_METRICS` drops it (Go's `disabledMetricsView`), and Go's
views live in core while the instrument belongs to the ext module; the
wrapper is scoped to the helper's own instrumentation, as the existing
tracer wrappers.

**Effect.** R5 also means row-iteration errors (`sql.rows`) and commit /
rollback failures no longer appear on the metric (they stay on their spans),
and a Go point covers the statement until its rows are returned, not their
reading (MySqlConnector's `Execute` activity spans the reader, Npgsql's the
command until the reader is consumed). Go's duration has one point per statement and one series per
pool (and failure attributes); its counts fall to the statement count (no
more connect / rows / reset_session points, which inflated the Go DB request
rate against the other languages); `error_type` values change from Go type
names (`*pgconn.PgError`) to codes. Node.js's series per first word
(`SELECT`, `INSERT`, …) merge.

**When it would be wrong.** The owner reverses R1, or XSAM gives the method
a different key (then the wrapper filters nothing: the unit test pins the
key).

**Reversal action.** Go: drop `otelsql.WithMeterProvider(...)` in `Open`;
Node.js: drop `withoutOperationName` in `sql-instrumentation.ts`.

**Parity.** No parity case (no SQL kind). Tests: Go
`ext/otelsql/opname_test.go` (SQLite end to end: no `db.operation.name`,
`db.system.name` and failure attributes kept, other instruments untouched,
exemplar context kept; the statement-method filter, the skip marker and the
code as `error.type`), `d16_test.go` (metric `error.type` = code / `_OTHER`;
an ErrSkip statement has one point); Node.js `test/` (pg: the measurement has no
`db.operation.name`; the Redis binding keeps it).

**Demo and soak impact (demo task DE26).** After the combined-tag Go and
Node.js backend images are deployed: `db_operation_name` disappears from
their `db_client_operation_duration_seconds` series, Go's count drops to the
statement count and its `error_type` becomes the code (dashboards that split
the DB duration by it lose that split — check `dashboards/demo/*.json` in
DE26); SR10 compares the label sets with the four languages present, and no
entry is needed for `db_operation_name`.

### Amendment 2026-12-08 — Redis and AWS exception detail in a correlated log (tasks A52, A53)

*Implemented 2026-12-08; corrected after two independent reviews (same date,
changes marked "review 1" and "review 2"); third look open; not yet committed.*
[ADR-014](../decisions/ADR-014-exception-detail-in-correlated-logs.md) and the
A36 rule apply to Redis (Go `ext/otelredis`, Python `[redis]`, Node.js
`-redis`) and to the AWS SDK (Python `[aws]`, Node.js `-aws`). This ends the
A26 and A27 residual of D1 ("DB error text in exception events", "AWS error
status").

**Choice.** A failed span keeps status ERROR without description, `error.type`
and, for Redis, `db.response.status_code`. Its `exception` event has
`exception.type` only. One ERROR record in the span's context has the text (as
body and `exception.message`), `exception.type`, `exception.stacktrace` and:

| Record | Attributes |
|---|---|
| Redis | `db.system.name=redis`, `error.type`, `db.response.status_code` (a known reply code, A26), as the SQL records |
| AWS | `error.type`, the RPC keys of the span's mode (`rpc.system`, `rpc.service`, `rpc.method`, `rpc.system.name`), `db.system.name` on DynamoDB, and with a response `http.response.status_code` and `aws.request_id` |

They are computed from the error and the attributes the call was started with,
never read from the span, so a sampled and an unsampled call write the same
record and an attribute the application sets cannot change it.

| Call | Span | Record |
|---|---|---|
| Success; a missing key (`redis.Nil`, `None`, `null`) | Unset | none |
| Server or service error, refused connection, timeout | ERROR | one |
| Retries of the client or the SDK | one span | one, after the last attempt |
| Pipeline, `MULTI` | Go, Python: one span, ERROR with the first failure. Node.js: a span per command | Go, Python: one. Node.js: one per failed command; node-redis only: one for all of them when the whole call rejects with one error (`execAsPipeline()`, a lost connection) |
| Cancelled by the application | Go, Node.js: ERROR with the event; Python `asyncio`: Unset (`use_span`) | none. A deadline or a timeout is a failure |
| What the client does on its own (below) | as before | none |
| A Redis reply that a response callback or the decoder rejects (Python) | Unset (before: ERROR) | none (the row-value ruling, `_row_values.py`); a pipeline it stops is a failure whose record has no text |
| S3 `304 Not Modified` (Python) | Unset with the event, on every contrib release (before: ERROR on the oldest) | none. Every other `3xx` error is a failure, also where contrib leaves its span Unset (review 1) |

**A rejected reply (review 1).** Only an exception that left a response callback
or the decoder is a rejected value. A reply the parser cannot read is a failure:
redis-py before 8 raises a plain `ValueError` for a corrupt length. A pipeline
that a rejected value stops before all replies are read is a failure whose record
has no text: single clients, and the sync `RedisCluster` (review 2). The asyncio
`RedisCluster` reads every reply first, so there it is no failure.

**A script that is not loaded (ruling, review 2).** node-redis `defineScript`,
redis-py `register_script` and go-redis `Script.Run` send `EVALSHA` and, after
`NOSCRIPT`, load the script or send `EVAL`. These are two commands and the first
one fails. It cannot be told safely from the application's own `EVALSHA`, so it
writes a record although the helper method returns the value: one per first use
after a server restart or a failover. It is recognised by
`db.response.status_code=NOSCRIPT`.

**Clusters (coordinator's rule, review 1).** One ERROR record if and only if the
application's call fails, with the error the application receives. A redirect or
a retry that the client follows itself (`MOVED`, `ASK`, `TRYAGAIN`, another
node) writes no record when the call then succeeds. When the redirects run out,
the error the application gets is the one record. Where upstream has a span per
node attempt, the span of a redirected attempt may stay ERROR with its type-only
event. Where there is one span for the call, its status is the final result.

| Client | Spans | How the rule is kept |
|---|---|---|
| Go `ClusterClient`, `Ring` | one per node attempt | a go-redis hook on the cluster client sees the call's result; the node spans leave their record to it. The record is in the context of the attempt that had the error. A pipeline over several nodes: one record, its first failed command |
| Python `RedisCluster` | one per call; a cluster pipeline also has one inside it for each command it sends again | contrib instruments the cluster's method. A command that redis-py's cluster client itself sends through that method (a pipeline's second try) writes no record: the pipeline reports |
| ioredis `Cluster` | one per command | the helper ends the span when the command's own promise settles (public `Cluster#sendCommand`), or the whole pipeline (public `Pipeline#sendCommand` and `#exec`). The record has the error the pipeline gives the application for that command. When no command had a span (a closed client), the first of these errors is the one record of the pipeline, and so is the error of a pipeline that rejects (review 3) |
| node-redis cluster (`@redis/client` from 5.1.1) | one per node attempt | the cluster's `_execute` (from 6.2.0: `_executeWithPolicies`) is the call; the attempts leave their record to it, also one that fails after the call settled (a command sent to every shard, review 2). The contrib starts the spans of a cluster `execAsPipeline()` and never ends them: the helper gives that method the contrib's own `exec` wrapper |

A Node.js cluster call that reaches no node (no topology, a closed client) has no
span. Its record is in the context the application made the call in (review 2),
with `db.system.name`, `error.type` and `db.response.status_code`.

The node-redis seams are private (`_execute`, `_executeWithPolicies`, the
contrib's `_modules` and `_getPatchMultiCommandsExec`). Kept by ruling (review 2):
each loss is reported once, the contrib's parts and each missing method of a
`@redis/client` release that should have it separately. The releases listed
below as residuals are not reported.

In Go, the state of a cluster call belongs to its client: another instrumented
client used inside the call writes its own record, and a panic inside a cluster
or ring call writes one and goes on with its value (review 2).

Residuals: go-redis `ClusterClient.Watch` has no hook, so there a `MOVED` or
`ASK` writes no record, also when the redirects run out, and another retried
error writes one per attempt. `@redis/client` before 5.1.1 (`redis` 4 too) keeps
its cluster loop in a private method: each redirected attempt writes a record.
Before 6.2.0, a node-redis cluster call that reaches no node writes none. The
commands of a cluster `multi()` of `redis` 4 have no span and no record: the
contrib's patch of that class throws a `TypeError` into the application there, so
the helper does not apply it (review 2). ioredis with `enableAutoPipelining`: a
Cluster call on a client that never learned its topology is rejected before any
public method the helper can see, and writes none; calls that ioredis put in one
pipeline and that reach no node (after `disconnect()`) share one record (review 3).

**What the client does on its own.** go-redis dials up to five times for each
attempt of a command, in a context that is not the caller's (20 `connect` spans
for one `GET` on a refused port, measured), and it sends `CLIENT
MAINT_NOTIFICATIONS`, `CLIENT SETINFO` and `HELLO` to a new connection and goes
on when the server does not know them (Redis 7.4 refuses the first). ioredis
does the same with `HELLO`, `CLIENT SETINFO`, `CLIENT SETNAME`, `READONLY`, an
`AUTH` the server did not need, and the `INFO` of its ready check when the user
may not run it; its Cluster client asks the next node when `CLUSTER SLOTS` or
`CLUSTER INFO` fails, and ignores a failed `ASKING`. Only commands the client
sent itself count: the same command of the application writes its record
(review 1). ioredis gives no mark for them, so the helper looks for its frames in
the stack; in a bundle they are not found and the record is written. These spans keep ERROR and the
event and write no record: a healthy application would log an error for each
client. When such a step is fatal, the command that needed the connection fails
with the same error and writes the record.

**Failures that had no failed span.** Go: a pipeline returns the error of its
first failed command, `redis.Nil` included, so a missing key hid a later
failure, and a cluster client gives the node's hook no error at all for a failed
reply; the span now fails with the first error that is not `redis.Nil`.
Node.js: ioredis rejects a command on a closed connection (or a down one with
`enableOfflineQueue: false`) before the contrib listens, so its span never
ended; the helper ends it. Go: a panic inside a call is ERROR with a record, as
`ext/otelsql`; the SDK's `End` put its text on the span.

**The text.** ADR-014 does not sanitize the text, but a Redis reply quotes
arguments, passwords included, and an AWS text can hold credentials. At most
4096 characters (Go: bytes) after these rules, which read at most 16384:

- Redis: everything after `with args beginning with:` is one `?`; a quoted part
  (from the opening quote, also of a bytes literal `b'…'`, to the last one of its
  kind) is `'?'`, except a command name (`'get' command`, `unknown command
  'FOO'`); so is what follows `Unknown option given:`, `near`, `Unknown node` and
  `node address specified:`, which the server does not quote. redis-py's pipeline
  annotation keeps the command name and at most 32 `?`. **Residual:** an argument
  in another unquoted place, and what a Lua script or a module writes itself.
- Credentials, in Redis texts too (a credentials provider fails inside the Redis
  call): access key ids, `Authorization`, `Credential`, `Signature`, secret keys,
  session and security tokens (also spelled with `_`, `-` or a space), as
  `name=value`, `name: value`, JSON, backslash- or HTML-escaped JSON and XML, the A28 query parameters and URL user info are `REDACTED`. A response
  body an SDK quotes in its error (botocore's parser errors, a JSON `SyntaxError`)
  is dropped. A request value the service quotes stays (A53: DynamoDB literals).
  **Residual:** a URL password with an unescaped `/`, which ends the authority.
- A redis-py pipeline annotation whose separator occurs twice (an argument can
  hold it) keeps the command name only: which part is the reply is not known
  (review 2).

The rules apply to the failure's own text. Python prints a linked exception
(cause, context, group member) with its type and frames, without its text: it can
come from any library, and no one rule set fits it (review 1). A Go stack has no
texts; Node.js keeps the header and the frames, without `cause` and `errors`.
The rules take linear time.
Python and Go cut the stack at 12 KiB, Node.js its frames at 8 KiB. When a rule
fails, the record says that its text could not be prepared. A failure of the
helper never reaches the call; it is one warning per process, loss and error
type, without text.

**Mechanism.** Go: `exclog.TracerProvider` under the existing tracer wrapper,
with the new options `WithMessage` and `WithRecordFilter` (additive, the frozen
contract holds), and an inner go-redis hook; `ext/otelredis` now requires the
core module, as `ext/otelsql` (decision D-b of A36). Python: the tracers report
the failure where the exception leaves `start_as_current_span`
(`_call_failure.py`); only a Bedrock response stream, which fails later, is
watched through its span. Node.js: `internal/db` `exceptionRecords` with
`cleanText`, `skipRecord`, `statusBeforeException` (instrumentation-aws-sdk sets
the status first) and `recordAttributes`; nothing is written after `end()`.
The record keys of Redis and AWS are never read from the span.

**.NET and Go AWS.** .NET has the AWS record since C14c, and its Redis
instrumentation records no error text (C14b): no change. Go `ext/otelaws`
records no `exception` event (contrib otelaws v0.73 sets the status and
`error.type` only), so there is nothing to move and no record.

**Recorded differences.** A `WATCH` conflict is a failure in Go
(`redis.TxFailedErr`) and node-redis, not in Python (contrib) or ioredis
(`null`). An ioredis pipeline on a lost connection has a failed span and a record
per command. Python `raise_on_error=False` returns the errors
and the span stays Unset. redisotel makes no span for `AUTH`, so Go writes no
record for it. node-redis 2 and 3 give no error object: no event, no stack.

**When it would be wrong.** The owner wants keys or arguments in the Redis
records, or a client's own steps logged.

**Reversal action.** Go: pass redisotel `otel.GetTracerProvider()` instead of
`recordingProvider(...)`, and drop `addCallHook`. Python: `_reports_failures` false in both tracers.
Node.js: remove `exceptionRecords` from the two bindings.

**Parity.** No parity case: the fixture has no Redis or AWS kind. Tests: Go
`ext/otelredis/a52_test.go`, `ext/otelredis/cluster_test.go`,
`internal/exclog/exclog_test.go`; Python
`tests/test_a52_redis.py`, `tests/test_a53_aws.py`; Node.js
`test/records.test.cjs` of `-redis` and `-aws`, `otel-helper/test/db.test.cjs`,
`otel-helper/test/credentials.test.cjs`.
The text vectors are the same in every language.

### Amendment 2026-12-09 — contained helper failures are loud (task A70)

*Implemented, review open.* Principle 8 ("failures must be loud") applied to the helper's own code.
Wherever a helper wrapper, rule or hook catches a failure of its own work so that the application's
call is never affected, and that failure costs telemetry (an attribute, a span name, an exception
event, a record, a redaction, a diagnostic that would have warned about lost spans), the helper writes
**one WARNING per process, site and exception type** on its diagnostics channel (Go the package's
stderr logger, Python `staffops_otel_helper.*`, Node.js the diagnostics sink, .NET the container's
`OtelHelperDiagnostics`). Found in the SM4 review: eight handlers of
`python/staffops_otel_helper/_db_status.py` contained the helper's own failures and wrote nothing, or
a DEBUG line, so a permanent failure (a changed private layout upstream) removed telemetry silently.

**Rules.**
1. **What is printed**: what is missing, and the exception type (`type(e).__name__`, Go `%T` of the
   recovered value or error, Node.js the constructor name or `typeof`, .NET `GetType().Name`) — never the
   exception's text, which may quote the call (a statement, a URL, a header).
2. **The key is the site and the type**, not the site alone: a first failure must not hide a later,
   different one at the same place. Python keys on the module and qualified name, Go on the package path
   and type name (`reflect` `PkgPath` + `Name`, pointers marked; `%T` prints only the package name, so
   `math/rand` and `math/rand/v2` would share `*rand.Rand`), Node.js on the constructor name, .NET on
   `GetType().FullName`.
3. **Bounded state**: at most 128 (site, type) pairs per process (Go core, Python, Node.js per copy of the
   helper; Go `ext/otelsql` 64), then one last line says that further contained failures are not
   reported. .NET keys go into the per-container once-set; exception types are finite there.
4. **Never into the application**: the warning path itself catches everything (a raising Python log
   filter, a throwing Node.js sink, a panicking Go hook, a throwing .NET sink).
5. **Not reported** (expected and harmless on every call, or input the application owns): a hostile
   application value (a raising `__str__`, a getter or Proxy trap, an uncomparable Go error, a typed-nil
   driver error's own method, `safeSQLState`); an optional module that is absent (`redis`, `grpc`,
   `@grpc/grpc-js` probes) — but an installed module whose private layout changed **is** reported; a
   parse fallback already reported elsewhere; a best-effort cleanup after a failure that is itself
   raised; logging and rendering fallbacks inside the logging path, which cannot log; the Python fork
   hook, which must not log in the child (design D4); shutdown races (`ObjectDisposedException`).

**Level.** WARNING everywhere, with one exception: the .NET stdout JSON logger that cannot decide
whether it is active stays off and reports at **ERROR**, because then every application log record is
lost (`otelhelper: ERROR the stdout JSON logger could not decide whether it is active and is off …`).

**Sites changed.** Python: `_diag.warn_contained` (new); `_db_status` (SQL exception event,
Redis `db.operation.name`, the redis-py reply table and `ResponseError`, the SQL record, error type,
span name and `handle_error` keys now include the type; a capture that fails because the application's
exception's `__str__` raises is not reported, rule 5); `_url_redaction` (six redaction steps and the
processor's start: on a failure the value fails closed, see the coordinator decision below); `_aws_status` span start;
`_grpc_status` status names and attribute mapping; `processors.GrpcSpanNameProcessor`;
`_call_failure.contained`, `_exception_detail`, `_sql_metrics` (type added to the key, bound). Go:
`warnContained` (new, `diag.go`) for the HTTP handler panic recording and the failure record write
(both keyed by site only before; the record-write line now carries `error_type`, not the error text);
`internal/exclog` callback panics (`WithMessage`, `WithErrorAttributes`) through the new hook
`exclog.Contained`, set by the core (an additive name, as the package's cross-module contract allows);
`ext/otelsql` `spanErrorAttributes`. Node.js: `reportContained` (new, `internal/diagnostics.ts`,
re-exported by `internal/contrib`) for the undici URL redaction, the two unpatched-module detectors,
the DB and HTTP/gRPC span patching, the logging emit and flush failures (now keyed by type, and without
the error's text: `error_type` only, except the helper's own fixed reason `the attributes cannot be
listed`), the
ioredis Cluster pipeline result (its key was unbounded) and the winston logger wrapping. .NET: the SDK
EventSource forwarder and the stdout JSON logger's activation (ERROR, see Level; when the container's
sink cannot be resolved, a disposed provider, the line goes to the fallback sink).

**Coordinator decision 2026-12-09: a failed URL redaction fails closed.** When a redaction step
fails, nothing it was meant to protect is exported; the parts that need no redaction are kept, and the
A70 warning above is still written once per site and exception type.
- `url.query` (and `http.target`'s query): the single word `REDACTED`.
- `url.full` / `http.url`: scheme, host, port and path (no userinfo, no fragment), then `?REDACTED`
  when the value had a query; `http.target`: its path, then `?REDACTED`.
- A value the fallback cannot take apart (no `scheme://`, not a string, an attribute that cannot be
  read): `REDACTED` as a whole. The fallback uses none of the redaction functions.
- Free text whose redaction failed (a status description, `exception.message`,
  `exception.stacktrace`, a string attribute of an event): `REDACTED`.
- An attribute mapping that cannot even be listed is not recorded.

Where: Python `_url_redaction` (`_closed_attribute`, `_closed_text`, `_closed_attributes`; the six span
calls and the processor's start attributes, after which the span is still patched; start attributes that cannot be read
again are each written `REDACTED`, unread); Node.js the undici
`startSpanHook` (`undiciUrlAttributes`) and the instrumentation-http start bound (`boundTracerProvider`,
`closedUrl`, `closedAttributes` in `url-query.ts`; its line now says the query "is recorded as REDACTED"
and carries `error_type`; options that cannot even be copied pass only `url.full=REDACTED`). Go has no contained redaction path (`urlredact.go` and `middleware.go` recover
nothing, so a failure is not silent), and .NET's `SanitizingProcessor` already fails closed (strips the
attributes and warns, `"sanitizer-failed"`); neither changes. The exception records of ADR-014 keep the
application's text by design and are not part of this redaction path.

**Unchanged.** The .NET `db.client.operation.duration` failure is reported at the next lease or at
shutdown, not when it happens (`Metrics/DbOperationDuration.cs`).

## D11 — Collector / platform prerequisites (reference checklist)

Owned outside this repo; each item blocks the 0.3.0 **rollout** (not the rc).

1. Tail sampling: default branch for spans **without**
   `deployment.environment.name` at the PRD rate (ADR-003).
2. Tail sampling: the `debug=true` policy SHALL be combined (`and`) with an
   environment allow-list and a `rate_limiting` sub-policy, so a debug-enabled
   PRD service cannot force 100% retention of every trace it touches (ADR-006).
3. Gateway: `loadbalancingexporter` with `routing_key: traceID`;
   `decision_wait` ≥ observed p99 trace duration (unmeasured — measure first);
   *corrected 2026-10-28 (soak S-D8): p99 trace duration alone is too short —
   spans of one trace reach the gateway spread over the SDK batch schedule
   delay (5 s default) and the agent batch timeout; use p99 duration + max
   SDK batch delay + agent batch timeout + export time + margin, and enable
   `decision_cache.sampled_cache_size` > 0 (default 0 = off)*;
   sampled-decision cache enabled for late spans (ADR-006 rationale depends on it).
4. Charts: set `OTEL_SERVICE_NAME`; `OTEL_RESOURCE_ATTRIBUTES` with
   `deployment.environment.name`. Do **not** set `service.instance.id` for
   multi-worker containers (D4); single-process pods may use the semconv K8s
   recipe.
5. Istio: mesh tracing at 100% or disabled (ADR-002).
6. VictoriaMetrics OTLP ingest promotes every resource attribute to a label:
   use `-opentelemetry.ignoreResourceAttributes` for volatile attributes
   (e.g. `process.pid`); keep `service.instance.id` (D4).
7. Collector `filterprocessor` dropping health spans as defense in depth (D5).
8. Consumers using portless gRPC URLs: add an explicit `:4317` (D1.b warning).
9. Span metrics (added 2026-11-17, A45 review): the Collector `spanmetrics`
   connector lists `error.type` as a dimension (not a default one) and sets a
   non-zero `aggregation_cardinality_limit` (default 0 = unlimited; overflow
   goes to `otel.metric.overflow="true"`). Calculate span metrics before any
   tail sampling. k8s01 has the dimension since homelab-gitops 696fb84; the
   cardinality limit is unmeasured there.
