# Disabled tracers (instrumentation-scope filter) — design

**Status**: r4.1 — reviewed, owner questions answered 2026-12-07 — ready for implementation. Review rounds 1
(2026-12-04), 2 and 3 (2026-12-05) done; dispositions in [tasks.md](tasks.md). Requirements:
[requirements.md](requirements.md). Contract task A65; owner ruling R11
([ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md)).

> *Amended 2026-12-07 (r4.1; owner answers; A67's final rule):* Q1–Q8 are
> answered, all as recommended. SF-D6.a described A67 with its first rule
> ("the global provider unless the parent is an SDK span"). The rule is now
> "the parent's provider unless the parent has no real provider (a no-op
> one)", so a disabled span needs no special case when the provider is
> chosen: its provider is the filter, not a no-op one.

> *Corrected 2026-12-07 (review round 3, r4). What r3 got wrong:*
> 1. *.NET protected the SQL drivers through a registry that the SQL package
>    fills. The propagation-only activities come from the DB duration
>    recorder, which is driven by `AdditionalMeters`, so an application that
>    lists the `Npgsql` meter without the SQL package was not protected.
>    Protection now follows `AdditionalMeters`; the registry and the three
>    `InternalsVisibleTo` entries are dropped, and the warn-only names are
>    core constants (SF-D6.d).*
> 2. *SF-D12 said the explicit failure APIs behave the same everywhere. In
>    .NET a disabled source returns no activity, so `RecordFailure` falls
>    back to `Activity.Current` and marks the **parent** ERROR (SF-D12, Known
>    limitations).*
> 3. *The harness reads the Go SDK provider through `SDKTracerProvider()`, not
>    `Unwrap()` (SF-D6.a, SF-D8, as SFT3 already said); the remote-parent
>    defect is contract task A67 and lands before SFT4; the .NET source
>    warnings have their own substrings (SF-D8).*

> *Corrected 2026-12-05 (review round 2, r3). What r2 got wrong:*
> 1. *SF-D12 claimed the filter runs before every record-writing wrapper.
>    False in Node.js (the A37 detail provider wraps the forwarder from
>    outside and wraps `NOOP_TRACER`'s spans) and in Go (`exclog` wraps the
>    global from outside, and cannot import the root package). SF-D12 now
>    marks disabled spans (Go `internal/scopefilter`, a Node.js `WeakSet`)
>    and the wrappers skip marked spans; the parity case `on_error_no_record`
>    passed vacuously in all four languages and is replaced by unit tests on
>    real record paths.*
> 2. *Explicit failure APIs (Go `WithSpan` / `RecordFailure`, ADR-016) always
>    write a record; SF-D12 now leaves them alone.*
> 3. *The Go re-`Setup` warning was not implementable; dropped (SF-D6.a).*
> 4. *.NET's "opt-in packages declare their source names to the core" had no
>    mechanism; an internal registry and `InternalsVisibleTo` entries now do
>    it, and upstream-subscribed opt-in sources are warn-only (SF-D6.d).*
> 5. *Node.js matcher plumbing through the delegate slot, the Go `Unwrap()`
>    on an unexported type, `trace.WithNewRoot()`, the `star_only` snapshot,
>    .NET's non-ASCII case folding, and the Python configurator warning's
>    traces-off case were unspecified or wrong.*
> 6. *Citations: the Node.js `setup.ts` path is
>    `nodejs/packages/otel-helper/src/internal/setup.ts`.*

> *Corrected 2026-12-04 (review round 1, r2). What r1 got wrong:*
> 1. *SF-D11 protected no scope that exists today and justified itself with
>    the lab's test 3, whose HTTP client span is never under a helper scope.
>    Protection now waits on semconv SM14 (SF-D10), covers the .NET opt-in
>    package sources, and the default tracer name `otel-helper` is Q7.*
> 2. *.NET: the SDK subscribes sources case-insensitively; the DB duration
>    listener keeps `Npgsql` / `MySqlConnector` activities alive even when the
>    helper does not `AddSource` them (SF-D6.d); wildcard warnings now need a
>    possible common name.*
> 3. *Go: tracers obtained before the first `Setup` bind once; the helper's
>    `redactingTracer` bypasses the filter under an SDK parent; the parity
>    harness type-asserts the global (SF-D6.a: `Unwrap()` now, Q6).*
> 4. *Python: `NoOpTracer` returns a non-recording parent span itself, and the
>    helper's contrib wrappers patch methods on the span they receive, so they
>    would patch the parent's span object; r1's re-setup wording was wrong
>    (after `shutdown_telemetry()` traces stay off) (SF-D6.b).*
> 5. *Blank items are ignored by the contract list rule (SF-D2); failure
>    records were unspecified (SF-D12); the parity snapshot was ambiguous
>    and the .NET `on_*` cases would pass with no implementation (SF-D8).*
> 6. *Citations: `go/go.mod` otelhttp is line 11; "a few days" was an invented
>    figure (now unmeasured).*

Upstream facts were read on 2026-12-04 at the version in each abbreviation;
the re-review re-checks them.

- **SPEC** = `open-telemetry/opentelemetry-specification@7394f2119f3b`, `specification/trace/`
- **CFG** = `open-telemetry/opentelemetry-configuration@b68eacd17a82`, `schema/tracer_provider.yaml`
- **GOAPI** = `go.opentelemetry.io/otel/trace@v1.47.0`; **GOGLOBAL** = `go.opentelemetry.io/otel@v1.47.0/internal/global/`;
  **GOSDK** = `go.opentelemetry.io/otel/sdk@v1.47.0/trace`; **OTELHTTP** = `go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp@v0.72.0`
  (the helper's pins, `go/go.mod:11,13,26,29`)
- **PYAPI** = `opentelemetry-api` 1.45.2 (installed wheel) and tag `v1.42.0` (the helper's floor, `python/pyproject.toml:16-17`);
  **PYSDK** = `opentelemetry-sdk`, same versions
- **JSAPI** = `@opentelemetry/api` 1.10.0 (`nodejs/packages/otel-helper/package.json:144`); **JSSDK** = `@opentelemetry/sdk-trace` 3.0.0
- **NETSDK** = `open-telemetry/opentelemetry-dotnet` tag `core-1.20.1`, `src/OpenTelemetry/Trace/TracerProviderSdk.cs`
  (the helper's pin, `dotnet/StaffOps.OtelHelper/StaffOps.OtelHelper.csproj:22`)
- **KGO** = `kiota-http-go` v1.7.0, `kiota-abstractions-go` v1.12.2 (the lab's lock);
  **KPY** = `microsoft-kiota-http` / `microsoft-kiota-abstractions` 1.18.0 wheels;
  **KTS** = `microsoft/kiota-typescript@4c62ebbab3c1` (main) **and** the locked `1.0.0-preview.114` tarballs
  (`dist/es/src/observabilityOptions.js:16`, `requestInformation.js:296`: same names);
  **KNET** = `Microsoft.Kiota.Abstractions` / `Microsoft.Kiota.Http.HttpClientLibrary` 2.2.0 (string literals of the assemblies only: the source names are **unconfirmed** until SFT7 reads the code)

## Upstream facts (reference)

| Item | Fact | Source |
|---|---|---|
| Standard concept | A `TracerConfig` has one parameter, `enabled` (default `true`); a disabled `Tracer` MUST behave as the No-op Tracer; status Development | SPEC/sdk.md:200-218 |
| Configurator | A `TracerConfigurator` computes the config per `InstrumentationScope`; the provider applies it to tracers obtained before and after a change | SPEC/sdk.md:104-108,112-125,127-150 |
| No-op tracer | MUST return a non-recording span with the `SpanContext` of the parent context; an already non-recording parent SHOULD be returned directly; no parent → an empty non-recording span | SPEC/api.md:909-921 |
| Declarative config | `tracer_provider.tracer_configurator/development.tracers[]` = `{name, config: {enabled}}`; `name` matches exactly or as a case-sensitive wildcard, `?` one character, `*` any run including none | CFG:24-25,563-578 (configurator), 579-596 (matcher, `name` 584-591), 597-606 (`enabled` 603) |
| Env var | The SDK environment-variable spec defines none for tracer configuration (searched `tracer_config`, `TRACER_CONFIG`, `DISABLED_TRACER`: no match) | SPEC/../configuration/sdk-environment-variables.md |
| Python SDK variable | `OTEL_PYTHON_TRACER_CONFIGURATOR` names a configurator for the SDK's auto-configuration; a provider built in code (as the helper's) does not read it | PYSDK 1.45.2 `sdk/environment_variables/__init__.py:820-829` |
| Go no-op | `noop.Tracer.Start` returns a span with the parent's `SpanContext` (the parent itself if non-recording) in a child context | GOAPI/noop/noop.go:54-73 |
| Go no-op span provider | `noop.Span.TracerProvider()` returns the no-op `TracerProvider` | GOAPI/noop/noop.go:112 |
| Go provider from parent | The helper's `redactingTracer.Start` takes `parent.TracerProvider()` when the request context holds a valid span; otelhttp does the same without `WithTracerProvider` | `go/urlredact.go:94-111`, `go/middleware.go:66-77`; OTELHTTP/transport.go:233-239 |
| Go SDK span provider | An SDK span's `TracerProvider()` is the SDK provider object itself | GOSDK/span.go:789-791,903 |
| Go global delegation | The global's delegate is set **once** (`delegateTraceOnce`); tracers obtained before the first `SetTracerProvider` resolve `provider.Tracer(name, opts...)` of that first provider and keep it | GOGLOBAL/state.go:92-96; trace.go:59-74,138-140 |
| Go type assertions in tests | The parity harness and two tests assert the global is `*sdktrace.TracerProvider` | `go/parity_test.go:866-871`, `go/lifecycle_test.go:120`, `go/config_contract_test.go:1068` |
| Go exception records | The helper's `exclog` span wrapper writes the record before its `IsRecording` check | `go/internal/exclog/exclog.go:135-148` |
| Go failure APIs | `WithSpan` and `RecordFailure` always emit a failure record through `applyFailure` | `go/failure.go:66-107,108-127,158-163` |
| Go `exclog` placement | The opt-in wrappers wrap the global from outside (`exclog.TracerProvider(otel.GetTracerProvider(), …)`); the root package imports `internal/exclog`, so `exclog` cannot import the root | `go/ext/otelsql/sql.go:154`; `go/exclog.go:10` |
| Go new root | `noop.Tracer.Start` ignores `trace.WithNewRoot()` | GOAPI/noop/noop.go:54-73 |
| Go SDK configurator | None in GOSDK (no `Configurator`/`TracerConfig` symbol in `sdk/trace`) | GOSDK grep |
| Python no-op | `NoOpTracer.start_span` returns the current span **object** if it is a `NonRecordingSpan`, else `NonRecordingSpan(parent_span_context)`; `INVALID_SPAN` only when the parent's context is not a `SpanContext` | PYAPI 1.45.2 `trace/__init__.py:461-473`; v1.42.0 `:463-477` |
| Python span patching | The helper's contrib tracer wrappers replace methods on the span instance they receive | `python/staffops_otel_helper/_db_status.py:484-504`, `_grpc_status.py:76-90` |
| Python proxy | `ProxyTracer._tracer` resolves `_TRACER_PROVIDER.get_tracer(name, version, schema_url, attributes)` on first use after the global is set, else uses its own `NoOpTracer` | PYAPI 1.45.2 `trace/__init__.py:404-441`; `ProxyTracerProvider` `:244-262` |
| Python SDK configurator | Private, experimental: `_TracerConfig(is_enabled)`, `TracerProvider(_tracer_configurator=…)`, `_set_tracer_configurator`; a disabled SDK tracer returns `NonRecordingSpan(parent_span_context)` | PYSDK 1.45.2 `sdk/trace/__init__.py:1058,1155-1156,1223-1246,1263,1302-1311`; v1.42.0 `:1099,1202,1271` |
| Python re-setup | After `shutdown_telemetry()`, a new setup leaves traces and metrics off (set-once globals) | `python/staffops_otel_helper/setup.py:59-62,432-438` |
| Node.js no-op | `NoopTracer.startSpan` → `NonRecordingSpan(parent)` for a valid parent, empty for `root: true` or none; `startActiveSpan` activates it | JSAPI `dist/trace/NoopTracer.mjs:11-36` |
| Node.js helper no-op | The helper's `NOOP_TRACER` has the same behavior; its forwarding provider is the API global and caches one `ForwardingTracer` per scope key, its delegate tracer derived from the current delegate | `nodejs/packages/otel-helper/src/internal/forwarding.ts:98-112,115-169` (cache `:144-156`); `nodejs/packages/otel-helper/src/internal/setup.ts:974-984` |
| Node.js A37 wrapper | `exceptionDetailTracerProvider(tracerProvider, name)` wraps whatever the forwarder's `getTracer` returns (also `NOOP_TRACER`) for http, undici, express and grpc; `applyExceptionDetail` writes the record | `nodejs/packages/otel-helper/src/internal/instrumentation.ts:569-573`; `exception-detail.ts:118,283-288` |
| Node.js delegate slot | `forwardTo` swaps a delegate with an undo for failed setups; `releaseDelegate` compares `getDelegate()` by identity; reset clears delegates | `nodejs/packages/otel-helper/src/internal/setup.ts:690-695,1261-1263,1370-1374` |
| Node.js SDK configurator | None in JSSDK 3.0.0 (no `tracerConfigurator` symbol) | JSSDK grep |
| Default tracer name | The helper's `GetTracer` / `get_tracer` / `getTracer` with no name use `otel-helper` | `go/otelhelper.go:292`, `python/staffops_otel_helper/__init__.py:39`, `nodejs/packages/otel-helper/src/internal/api.ts:19` |
| Sampler Drop keeps no parent | A dropped span is a non-recording span with a **new** span id; a child parents to that unexported id | GOSDK/tracer.go:101-131; PYSDK 1.45.2 `:1189,1198,1219`; JSSDK `dist/Tracer.mjs:48,70-82` |
| .NET Drop | `Drop` → `PropagationData` (an unrecorded `Activity` with its own span id becomes current) when the parent is a root or remote, `None` (no activity) for a local parent | NETSDK:601-606,645-652 |
| .NET subscription case | Source names and wildcard prefixes are matched with `OrdinalIgnoreCase` | NETSDK:412-466 |
| .NET DB listener | The helper's DB duration `ActivityListener` listens to the driver sources itself and asks `PropagationData` for them, independently of `AddSource` | `dotnet/StaffOps.OtelHelper/Metrics/DbOperationDuration.cs:139-147,237-238` |
| .NET recorded drivers | Metrics setup leases the recorder for the `DbMetricViews.Drivers` (`Npgsql`, `MySqlConnector`) found in `AdditionalMeters`, whoever listed them, unless the helper exports no metrics or a disabled-metric pattern drops the instrument | `dotnet/StaffOps.OtelHelper/MetricsSetup.cs:361-363,390-395`; `Metrics/DbMetricViews.cs:27` |
| .NET upstream source names | The core already holds the names as constants: `OpenTelemetry.Instrumentation.SqlClient`, `OpenTelemetry.Instrumentation.StackExchangeRedis`, prefix `AWSSDK.` | `dotnet/StaffOps.OtelHelper/Tracing/DbSpanRules.cs:56,61`; `Tracing/AwsSpanRules.cs:39` |
| .NET failure APIs | `RecordFailure(e, activity)` marks `activity ?? Activity.Current`; `WithSpan` / `WithSpanAsync` pass their own activity with no fallback, so a null one marks nothing and only the record is written | `dotnet/StaffOps.OtelHelper/Failures.cs:43-47,54-75`; `ActivitySourceExtensions.cs:228-243` |
| .NET SQL driver sources | The SQL package adds `Npgsql` and `MySqlConnector` to `AdditionalActivitySources` **and** `AdditionalMeters` in a `PostConfigure` | `dotnet/StaffOps.OtelHelper.Sql/OtelSqlExtensions.cs:46-62` |
| .NET configurator | None in NETSDK 1.20.1 (only sampler configurators) | NETSDK:77-93 |
| Kiota Go | Every span start calls `otel.GetTracerProvider().Tracer(name)`; the adapter's request span and handler spans are passed on as `ctx`; `SetContentFromParsable` starts a span and drops its context | KGO `nethttp_request_adapter.go:144,359`, `pipeline.go:49`, `observability_options.go:17`; `request_information.go:414,421` |
| Kiota Python | Module-level `trace.get_tracer(name, VERSION)`; the request span is started with no context and children get `set_span_in_context(parent)` explicitly; no `use_span`/`attach` in `kiota_http`; abstractions uses `start_as_current_span` around serialization only | KPY `kiota_http/httpx_request_adapter.py:61,161,165-167`, `middleware/middleware.py:91`, `observability_options.py:46-48`; `kiota_abstractions/request_information.py:35-36,172` |
| Kiota Node.js | `trace.getTracer(name).startActiveSpan(…)` at each step | KTS `packages/http/fetch/src/observabilityOptions.ts:32-33`, `fetchRequestAdapter.ts:167,434`; `packages/abstractions/src/requestInformation.ts:134,144` |
| Kiota .NET | String literals `Microsoft.Kiota.Abstractions` and `Microsoft.Kiota.Http.HttpClientLibrary` in the assemblies (unconfirmed as source names) | KNET |
| Helper .NET sources | `AddSource(serviceName)` and each `AdditionalActivitySources` item; instrumentation packages registered by the helper; opt-in packages register their own sources | `dotnet/StaffOps.OtelHelper/TracerSetup.cs:24-26,156-160`; `Resolution/TelemetryResolver.cs:97`; `dotnet/StaffOps.OtelHelper.Sql/OtelSqlExtensions.cs:41-42`, `dotnet/StaffOps.OtelHelper.Redis/OtelRedisExtensions.cs:47,78`, `dotnet/StaffOps.OtelHelper.AWS/OtelAwsExtensions.cs:36` |
| Python helper provider | `HelperTracerProvider` (an SDK `TracerProvider` subclass) already overrides `get_tracer` by scope name (A37) | `python/staffops_otel_helper/_exception_detail.py:419-431`; `tracing.py:191` |

## SF-D1 — Semantics: a disabled tracer, not a dropped span

**Choice.** A matching tracer behaves as the specification's disabled
`Tracer` (`TracerConfig.enabled = false`): a no-op that returns a
non-recording span carrying the parent's `SpanContext` (SPEC/sdk.md:212-213,
api.md:914-920). Nothing is created that a child could point to.

**Justification.** It is the only shape that keeps the tree intact: the child
of the library's span parents to the library's parent, because the library's
"span" *is* the parent's context. It is also the standard concept, so a
future move to the SDK's own configurator (when Go, Node.js and .NET ship one,
and Python makes it public) changes the mechanism, not the behavior.

**Trade-offs.** The library loses everything it would have put on its span
(attributes, events, status); a failure it records only on its span is
invisible (SF-D12). In the Kiota case the helper's HTTP client span carries
the request's status and `error.type`, so nothing the lab reads is lost.

**When it would be wrong.** If an application needs the library's timing
(for example serialization cost) in traces: then it should not list the
scope.

**Reversal action.** Remove the option from the four languages (a breaking
removal of a public option: deprecate for one minor, warn, then remove), and
point users to the Collector `filter` processor with its orphan caveat.

**Alternatives.** (a) Collector `filter`/tail drop: orphans the HTTP client
span (Deferred row). (b) Span processor dropping at end or export: the child
already references the dropped span id: orphans. (c) Sampler returning Drop:
every SDK gives the dropped span a new span id (Upstream facts "Sampler Drop
keeps no parent"), so children orphan, and under `parentbased_*` the children
inherit "not sampled" and are dropped too. (d) Re-parenting children in a
processor: parent ids are read-only after start in every SDK.

## SF-D2 — Option name and shape

**Choice.** `disabled_tracers` in each language's naming style: Go
`WithDisabledTracers(patterns []string)` and `Options.DisabledTracers
[]string` (a slice like `WithDisabledMetrics`, `go/options.go:212`, so an
explicit empty list is expressible; nil = not set), Python
`TelemetryOptions.disabled_tracers: list[str] | None`, Node.js
`disabledTracers?: readonly string[]`, .NET
`TelemetryOptions.DisabledTracers: List<string>?` (the shape of
`HealthPaths`; .NET's `DisabledMetrics` is a comma string and is not the
model). Parity code key `disabled_tracers`. Items follow the D1 list-item
rules (trimmed, blanks ignored, `config-contract-v0.3/design.md:158`;
Node.js `resolve.ts:228`).

**Justification.** "Disabled tracer" is the specification's term for exactly
this behavior (SPEC/sdk.md:212), and it sits beside the existing
`disabled_signals` / `disabled_metrics` options (a list of names or
patterns, code wins). In every language a tracer's name is the
instrumentation scope name; in .NET the `ActivitySource` plays the tracer's
role, which the .NET docs say once.

**Trade-offs.** The owner's ruling calls it the "instrumentation-scope ignore
option" (R11); `disabled_tracers` does not repeat that wording. "Tracer"
reads oddly in .NET.

**When it would be wrong.** If meters and loggers are later filtered by the
same list (SF-D7 reversal): then a scope-neutral name fits better.

**Reversal action.** Before `0.3.0` final: rename in the four languages and
the fixture (no release has shipped it). After: add the new name, keep the old
one as a deprecated alias warned once, remove at 1.0.

**Alternatives.** `ignored_instrumentation_scopes` (R11 wording; longer, and
"ignored" suggests export-time dropping); `disabled_instrumentation_scopes`
(scope-neutral); `excluded_tracers`. The owner accepted `disabled_tracers`
(Q1, 2026-12-07).

## SF-D3 — No environment variable in 0.3.0

**Choice.** Code option only. No `OTEL_HELPER_*` variable. Python warns once
when `OTEL_PYTHON_TRACER_CONFIGURATOR` is set, because the helper's provider
does not read it (Upstream facts "Python SDK variable").

**Justification.** OTel defines the concept only in the declarative
configuration file (CFG `tracer_configurator/development`), which the helper
does not support (A19); no SDK environment variable exists, so principle 6
would allow an `OTEL_HELPER_*` variable, but nothing requires one. The scopes
come from the application's dependencies and change with their versions:
the code that imports the library is the place that knows them. Adding a
variable later is additive; removing one is breaking. A variable costs a D1
row, a parser per language, a `resolve` snapshot field and parity cases. The
Python warning keeps "failures loud" for a user who sets the SDK's own knob
and expects it to work under the helper.

**Trade-offs.** An operator cannot disable a noisy scope without a rebuild.

**When it would be wrong.** If a deployment needs to switch scopes off per
environment or without a release (a request from a consumer, or a case where
a library's spans were noisy only under load).

**Reversal action.** Add `OTEL_HELPER_DISABLED_TRACERS` (comma list, the D1
list-item rules of `OTEL_HELPER_DISABLED_METRICS`, code > env), a contract D1
row, a `resolve` snapshot field `disabled_tracers`, env parity cases; mark it
for removal when the helper reads `OTEL_CONFIG_FILE` (whose
`tracer_configurator` would then win per D1 precedence).

**Alternatives.** The variable now: rejected by the owner (Q2, 2026-12-07);
reading only
`tracer_configurator` from `OTEL_CONFIG_FILE` (rejected: the file is
unsupported as a whole, A19); honoring `OTEL_PYTHON_TRACER_CONFIGURATOR`
(Python only, loads arbitrary code by entry point, no parity); the
instrumentation-selection variables `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS`
and `OTEL_NODE_ENABLED_INSTRUMENTATIONS` / `_DISABLED_` (they select
instrumentations to install, not tracers of libraries that self-instrument
like Kiota; the helper honors neither today, grep 2026-12-04 — out of scope).

## SF-D4 — Matching: the contract glob, on the name only

**Choice.** The glob grammar of contract design D1 row "Disabled-metric
patterns": `*` any run (`.` and `/` included), `?` one character,
everything else literal, anchored at both ends; matched against the tracer
name only. Case-sensitive in Go, Python and Node.js; **case-insensitive
(ordinal) in .NET**, where the SDK subscribes sources case-insensitively
(NETSDK:412-466), so a case-sensitive pattern would leave a differently
cased source subscribed. Each language reuses its existing matcher (Go
`globMatch`, Node.js's own matcher; Python a small matcher on the
case-preserved name, not `fnmatch`, which reads `[...]`; .NET a matcher with
an ignore-case flag). Each language also gets a **glob-intersection** test
(do two patterns match at least one common name: a dynamic program over the
two patterns), used for the setup-time protected-prefix warning (SF7, SF-D11)
and the .NET wildcard-source warning (SF-D6.d).

**Justification.** It is the declarative configuration's tracer matcher
(exact or `?`/`*` wildcard, case-sensitive, CFG:584-591) and the repo already
documents and tests it. Kiota needs a prefix in .NET (`Microsoft.Kiota.*`)
and two names elsewhere; a glob covers both. .NET's case rule follows what
the SDK actually subscribes; a mismatch is warned (SF7).

**Trade-offs.** No regex, no negation. `*` also crosses `/`, so
`github.com/microsoft/*` disables every scope under that path. .NET differs
in case handling from the other three (documented, and pinned by a parity
case).

**When it would be wrong.** If a consumer needs to exclude one name from a
pattern (negation) or match on version.

**Reversal action.** Add a negation prefix (`!`) evaluated after positive
patterns, in all four matchers and the fixture; version matching would need a
`name@version` syntax and a new decision.

**Alternatives.** Exact names only (forces listing every Kiota source in
.NET); prefix-only (diverges from the declarative config and from
`disabled_metrics`); regex (dialect differences across four languages);
case-sensitive .NET (leaves differently cased sources subscribed).

## SF-D5 — Default list: empty

**Choice.** No scope is disabled unless the application lists it.

**Justification.** Kiota's spans are valid telemetry for other users;
silently hiding a library's spans contradicts "failures must be loud" and
would surprise anyone debugging Kiota itself. The lab sets the list in its
shared service template once.

**Trade-offs.** Every Kiota consumer must know to set it; the docs carry a
Kiota example per language.

**When it would be wrong.** If most consumers of the helper use Kiota and all
of them set the same list (unmeasured today).

**Reversal action.** Ship a documented default list (the Kiota names / the
.NET prefix), make an explicit empty list mean "none" (as
`disabled_metrics=[]` does), and add a CHANGELOG migration line.

**Alternatives.** Kiota by default: rejected by the owner (Q3, 2026-12-07).

## SF-D6 — Mechanism per language

Each language disables tracers where the global tracer provider hands them
out, so the decision is made per tracer name and applies to tracers obtained
before setup through the API's own delegation (Go: only for the first
`Setup`, SF-D6.a). With no usable item nothing below is installed (SF1).
**Reversal action** for the common choice (decide at the global provider):
per language, see SF-D6.a–d; the fallback everywhere is a per-language
unit-tested wrapper around the SDK provider object only.

### SF-D6.a — Go: a filtering provider and a helper span type

**Choice.** When the list is non-empty, `Setup` installs
`otel.SetTracerProvider(f)` with `f = &scopeFilterProvider{sdk: tp, …}`
instead of `tp` (`go/otelhelper.go:248-253`). `f.Tracer(name, opts…)` returns
`tp.Tracer` for an enabled name and a `disabledTracer` otherwise.
`disabledTracer.Start` reads `trace.SpanFromContext(ctx)` and returns
`trace.ContextWithSpan(ctx, s)` with `s` a helper `disabledSpan{sc, f}`
whose methods are no-ops, `SpanContext()` returns the parent's (empty
without a valid parent) and `TracerProvider()` returns `f`. The wrapper
exposes `Unwrap() *sdktrace.TracerProvider` and forwards `ForceFlush` (not
`Shutdown`, which the pipeline owns through `tp.Shutdown`); the parity
harness and the tests that type-assert the global use `SDKTracerProvider()`
(below). The
helper's `redactingTracer.Start` (`go/urlredact.go:106-111`) checks the
installed matcher **before** taking a provider from the parent span, so a
listed otelhttp scope is disabled with or without an SDK parent.
`disabledTracer.Start` honors `trace.WithNewRoot()` (an empty span context,
as Node.js `root: true`), which `noop.Tracer` ignores. The types embed
`embedded.TracerProvider`, `embedded.Tracer` and `embedded.Span`. The
disabled span type lives in a new `go/internal/scopefilter` package
(`IsDisabled(trace.Span) bool`) so `internal/exclog` can recognize it
(SF-D12). For applications the root package exports
`SDKTracerProvider() (*sdktrace.TracerProvider, bool)`, returning the
installed SDK provider whether or not it is wrapped; the wrapper's
`Unwrap()` stays available through the documented assertion
`interface{ Unwrap() *sdktrace.TracerProvider }`. No warning on a later
`Setup`: the tracers the global handed out before the first `Setup` are
private to the API (GOGLOBAL/state.go:92-96, trace.go:59-74), so the helper
cannot tell whether any exist.

*Order with A67 (2026-12-07; r3 cited an unnamed contract task):*
`redactingTracer.Start` already drops the helper's HTTP client span when the
context holds only a **remote** parent (the remote span's `TracerProvider()`
is the no-op provider, GOAPI/noop.go:85-104, nonrecording.go:9-16). That
defect is contract task A67
([`../config-contract-v0.3/tasks.md`](../config-contract-v0.3/tasks.md)),
whose fix uses the parent's provider unless the parent has no real provider
(a no-op one), and the global provider then. *(Corrected 2026-12-07, r4.1:
r4 quoted A67's first rule, "unless the parent is an SDK span".)* A
`disabledSpan` reports the filter `f`, which is not a no-op provider, so A67's
rule already takes `f` from it and the helper's client span is recorded. A67
lands first, with its own reproduction and CHANGELOG entry; SFT4 then adds
only the matcher check to the same function, tests the disabled parent and
keeps A67's tests green.

**Justification.** `noop.Tracer` keeps the parent context
(GOAPI/noop/noop.go:54-73), but its span reports the no-op provider
(`noop.go:112`); the helper's HTTP client transport and otelhttp take the
provider from the parent span (`go/urlredact.go:107-110`,
OTELHTTP/transport.go:233-239), so under a Kiota span the helper's own client
span would be silently lost. The helper span type returns `f` instead, so
the client span is recorded with the caller's span as parent. Kiota obtains
its tracer at each span start (KGO), so the set-once delegation does not
affect it. `SDKTracerProvider()` replaces the three type assertions of the tests
(Upstream facts) and gives applications an escape hatch.

**Trade-offs.** (1) `otel.GetTracerProvider().(*sdktrace.TracerProvider)` in
application code fails while the option is set (`SDKTracerProvider()`
documented instead). (2) A library that takes its tracer from an SDK parent span's
`TracerProvider()` gets the unwrapped SDK provider (GOSDK/span.go:789-791)
and bypasses the filter, except the helper's own transport (checked above);
Kiota does not (every KGO site uses `otel.GetTracerProvider()`). (3) Tracers
obtained before the first `Setup` stay bound to the first `Setup`'s provider
(pre-existing behavior, GOGLOBAL/state.go:92-96): they keep its list and
export nothing after its `Shutdown`. All three go into the Go README.

**When it would be wrong.** If an application must type-assert the global to
the SDK provider, or a library to disable resolves its tracer from the parent
span.

**Reversal action.** When the Go SDK ships a tracer configurator, configure
`tp` with it and install `tp` directly (removes limitations 1 and 2); keep
`SDKTracerProvider()` (it then returns the global directly) and `Unwrap()`
as deprecated for one minor.

**Alternatives.** `noop.Tracer` (loses the helper's client span, above);
returning `ctx` unchanged with a wrapper span (Kiota's later
`SpanFromContext(ctx).SetAttributes` would write on the caller's span); a
test-only hook instead of an exported accessor (keeps the API smaller, no
escape hatch for applications); only the `Unwrap()` method on the unexported
type (r2; applications would need an anonymous-interface assertion to reach
it).

> *Clarified and corrected 2026-12-10 (SFT4, implementing this decision):*
> 1. *Corrected 2026-12-10:* the wrapper forwards `Shutdown` too, not only `ForceFlush`. r4 said "not
>    `Shutdown`, which the pipeline owns". The pipeline still calls `tp.Shutdown`; forwarding keeps
>    an application's `interface{ Shutdown(context.Context) error }` assertion on the global
>    working as it does on the unwrapped SDK provider (the SDK's `Shutdown` is idempotent,
>    `sdk/trace/provider.go:355-363` at v1.48.0), so the option does not silently skip a shutdown.
> 2. *Clarified:* the matcher check is in `serverTracer.Start` (`NewHTTPHandler`) as well as in
>    `redactingTracer.Start`: both may take the provider from the request context, which can be an
>    SDK one, so a listed otelhttp scope would otherwise survive under an SDK parent. The check reads
>    the filter the last successful `Setup` installed (`installedFilter`), set or cleared on every
>    install (traces off and `OTEL_SDK_DISABLED` clear it).
> 3. *Clarified (SF-D12):* "the parent span is not marked" also covers the HTTP server metric:
>    `applyFailure` given a disabled span writes only the record and skips `SetStatus`,
>    `error.type` and `noteServerFailure`, whose `error.type` would otherwise be set when the
>    disabled span carries the server span's context.
> 4. *Observed:* after A67 the helper's client span survives under a disabled span even if that
>    span reported a no-op provider (`parentProvider` falls back to the global provider, which is
>    the filter); the filter-reporting provider is still implemented and tested
>    (`TestDisabledSpanKeepsParent`), and a mutation run confirmed only that test notices its loss.
> 5. The matcher keeps no per-name cache (Kiota asks for a tracer at each span start; a cache keyed
>    by library-chosen names would grow without bound); the INFO line and warnings are written on
>    every successful `Setup`, after everything is built.
> 6. *Departure 4, owner ruling 2026-12-10 (SFT4 review):* with otelhttp's scope listed, a
>    panicking handler under `NewHTTPHandler` still writes its one ADR-014 record
>    (`recordHandlerPanic`, `go/httppanic.go:49-102`), in the disabled server span's context (the
>    inbound parent's ids, all zero without one). It is the only trace of the panic, and "failures
>    must be loud" wins over SF4's "no record for a disabled span"; recorded as a dated exception
>    in SF-D12 and tested by `TestDisabledServerSpanPanicKeepsRecord`. With that scope listed the
>    server metric's `error.type` falls back to the status code (a `RecordFailure` value on the
>    disabled server span is not kept, item 3), as with traces off; a panic with no status sent
>    keeps the panic's type (`TestDisabledServerSpanMetricErrorType`).
> 7. Review fixes of the same date: the matcher precomputes the pattern runes and matches an ASCII
>    name without allocating, and the filter hands out one disabled tracer built at construction
>    (`TestTracerMatcherASCIINoAlloc`); `SDKTracerProvider()` reads the current global (documented
>    exactly in the Go README); `NewHTTPTransport` / `NewHTTPHandler` keep the last `Setup`'s list
>    when the application replaces the global without a new `Setup` (documented).

### SF-D6.b — Python: override `get_tracer` in `HelperTracerProvider`

**Choice.** `HelperTracerProvider.get_tracer` checks the name first and
returns a helper `_DisabledTracer` for a disabled name, before the A37
wrapping (`_exception_detail.py:427-431`). Its `start_span` always builds a
**new** `NonRecordingSpan(get_current_span(context).get_span_context())`
(an invalid context stays invalid); `start_as_current_span` activates that
span. Both accept the positional and keyword arguments of the API's
`Tracer.start_span` / `start_as_current_span`, because `ProxyTracer`
forwards `*args, **kwargs` as given (PYAPI 1.45.2 `:435-441`). The same small helper serves semconv design SV-D8 item 4 ("a
non-recording span that keeps the parent context"): one module, two users.
Order with semconv SV-D11: the opt-in packages' wrapping providers re-scope
to `StaffOps.OtelHelper.<Package>` **outside** and then call the global
provider's `get_tracer` with the re-scoped name, so the filter sees the
helper's name and protection (SF-D11) applies; a test pins this order.

**Justification.** Not the API `NoOpTracer`: for a non-recording parent it
returns that very span object (PYAPI 1.45.2 `:461-463`), and the helper's
contrib tracer wrappers patch methods on the span they receive
(`_db_status.py:484-504`, `_grpc_status.py:76-90`), so they would patch the
parent's span. A fresh span carries the same `SpanContext`, so SF3 holds. The
global stays the helper's SDK provider: the identity check of
`setup.py:452-460`, `add_span_processor` and `force_flush` keep working. A
`ProxyTracer` obtained by a module-level `get_tracer` before setup resolves
through `_TRACER_PROVIDER.get_tracer(...)` on first use (PYAPI `:421-433`).

**Trade-offs.** After `shutdown_telemetry()` a new setup leaves traces off
(`setup.py:432-438`), so the list of the first setup is the only one that
ever applies. The option has no effect when another TracerProvider was
already the global (SF7 warning).

**When it would be wrong.** If a library passes an explicit
`tracer_provider` that is not the global.

**Reversal action.** When the SDK's tracer configurator becomes public, pass
it at construction and drop the override (keep the fresh-span helper for
SV-D8).

**Alternatives.** The API `NoOpTracer` (r1; patching hazard above); the SDK's
private `_tracer_configurator` (an underscore API in an experimental area);
a wrapper provider as the global (breaks the identity check and the SDK
methods applications call on the global).

> *Clarified and corrected 2026-12-10 (SFT5, implementing this decision):*
> 1. *Clarified:* the matcher, the glob intersection, the INFO line and the warnings live in
>    `python/staffops_otel_helper/_scope_filter.py`; the fresh span is `_spans.parent_context_span(context)`
>    (the helper SV-D8 item 4 can share). One stateless `DisabledTracer` instance serves every disabled name;
>    the matcher keeps no per-name state (as Go, SF-D6.a note item 5). `HelperTracerProvider` takes the matcher
>    at construction (`disabled_tracers=`), so it is fixed before the provider can become the global.
> 2. *Clarified:* a context whose span reports something other than a `SpanContext` gives an invalid span
>    context (the SDK raises `TypeError` there); `start_as_current_span` uses the API's own
>    `_agnosticcontextmanager`, so `@tracer.start_as_current_span(...)` on an `async def` keeps the disabled
>    span current while the coroutine runs.
> 3. *Departure, applying the owner ruling of the same date (SF-D6.a note departure 4, SF-D12 exception):*
>    Python has no helper-owned HTTP handler; its server failure record is the A37 server rule
>    (`_exception_detail.apply`, FastAPI / ASGI and gRPC SERVER spans). Python's A37 client rule writes no
>    record at all, so the only record a disabled scope could lose is that server record, the only trace of
>    the failure once the span is gone. A disabled name whose A37 rule is `http` or `grpc` therefore gets a
>    disabled tracer whose SERVER spans keep the A37 server rule (`_ServerRuleDisabledTracer`): one record per
>    failed call, in the disabled span's context (the inbound parent's ids, invalid without one); its other
>    kinds are plain disabled spans. "Decides before the A37 wrap" (above, SF-D12) still holds for the client
>    scopes. Consequence for the SFT5 checklist: "`httpx` / gRPC contrib scope listed writes no A37 record (off
>    twin writes one)" cannot hold as written. httpx writes none in both runs (client rule), and a listed gRPC
>    (or FastAPI / ASGI) scope keeps its server record by the ruling; the tests assert exactly that.
>    *Owner ruling, 2026-12-10 (SFT5 review):* Python keeps the whole A37 SERVER failure record when the
>    scope is disabled: an escaping exception, a 500 with a recorded exception, and a gRPC server-error code.
>    The record's ids are the inbound parent's, so it hangs off the caller's span (possibly another service's).
> 4. *Review fixes of the same date:* a `None` or other falsy tracer name is matched as `""`, as the SDK
>    exports it under scope `""`, so `*` disables it; the `OTEL_PYTHON_TRACER_CONFIGURATOR` warning is written
>    only when the setup built a TracerProvider (after `_build_signals`); the D13 "traces and metrics stay
>    off" warning of a re-setup after shutdown names the option when a usable pattern is lost.

### SF-D6.c — Node.js: decide in the forwarding provider

**Choice.** The helper's `ForwardingTracerProvider` (the API global,
`forwarding.ts:115-142`) gets a matcher beside its delegate:
`getDelegate()` keeps returning the provider (so `releaseDelegate`'s identity
check holds), a new `setMatcher()` is called next to `setDelegate()` in
`forwardTo`, whose undo restores the previous matcher on a failed setup, and
the reset path clears both (`setup.ts:690-695,1261-1263,1370-1374`). Each
change replaces an internal state object `{delegate, matcher}`;
`ForwardingTracer.current()` derives its tracer from that object (the
`Derived` cache key, `forwarding.ts:144-156`), returning a disabled tracer
for a match. The disabled tracer behaves as `NOOP_TRACER`
(`forwarding.ts:98-112`) and adds every span it returns to a module-level
`WeakSet` that the A37 detail wrapper consults (SF-D12). A re-setup swaps
the state object, so tracers obtained earlier follow the new list.

**Justification.** The forwarder already is where every tracer comes from
(owned global, `nodejs/packages/otel-helper/src/internal/setup.ts:974`) and where re-setup rebinding happens (design
D-JS10); `NOOP_TRACER` keeps a valid parent and builds a new span
(`trace.wrapSpanContext`), matching JSAPI `NoopTracer.mjs:11-36`. Kiota calls
`trace.getTracer(name)` at each step (KTS), so the API proxy reaches the
forwarder.

**Trade-offs.** With a foreign global provider (no `replaceGlobals`) the
option has no effect (SF7 warning). Instrumentations handed the forwarder
directly (`nodejs/packages/otel-helper/src/internal/setup.ts:1001`) are filtered too, which is the intent.

**When it would be wrong.** If an application uses the SDK provider object
directly instead of the API global.

**Reversal action.** Move the check into a thin wrapper around the built SDK
provider, or switch to the SDK's configurator when JSSDK ships one.

**Alternatives.** Keying the cache on the delegate only (r1; a re-setup with
a new list and the same delegate object would keep the old decision);
returning a `{delegate, matcher}` pair from `getDelegate()` (r2 reading;
breaks `releaseDelegate`'s identity check).

> *Clarified and corrected 2026-12-10 (SFT6, implementing this decision):*
> 1. *Clarified:* the matcher, the glob intersection, the INFO line and the warnings live in
>    `nodejs/packages/otel-helper/src/internal/scope-filter.ts`; the forwarder keeps one frozen `TraceState`
>    `{delegate, matcher}` replaced by `setDelegate` / `setMatcher` (`forwarding.ts:129-161`), and
>    `ForwardingTracer.current()` derives its tracer from that object (`forwarding.ts:193-197`), so a new
>    matcher with the same delegate re-derives. `setup.ts` `forwardMatcher` (`:696`) restores the previous
>    matcher on a failed setup, next to `forwardTo`'s delegate undo. *Corrected 2026-12-10:* the reset path does **not**
>    clear the matcher: it clears the delegate and discards the forwarders (`setup.ts:1388`), so tracers
>    obtained before a reset are no-ops whatever matcher they keep; a matcher clear there was unobservable
>    (mutation run M5 survived) and was dropped.
> 2. *Departure (no `WeakSet` marker), applying the owner principle of 2026-12-10 (SF-D12 notes):* Node's A37
>    client rule writes no record: undici's role is `never` (`exception-detail.ts:56`) and an http / grpc
>    CLIENT span that does not record is left alone (`ownSpan(span, false)` returns `undefined`,
>    `spans.ts:72-74`). The server rule already writes its record for a span that does not record, in that
>    span's context (`exception-detail.ts:138`, the unsampled-server path): under a disabled server scope that
>    is the disabled span's context, the inbound parent's ids. A marker that the wrappers skip would remove
>    exactly the server record the owner keeps, and would change nothing for client spans, so it is not built.
>    One record per failed call, in both runs: express, http and gRPC server tests in
>    `test/scope-filter.test.cjs`. Consequence for the SFT6 checklist: "`@opentelemetry/instrumentation-undici`
>    listed writes no A37 record (off twin writes one)" cannot hold as written (undici writes none in either
>    run, as Python's httpx); the test asserts that, plus the server-record tests.
> 3. *Clarified:* the disabled tracer is its own `DISABLED_TRACER` (`scope-filter.ts:169`), not `NOOP_TRACER`:
>    it reads `root` truthily, as the SDK tracer and the API's `NoopTracer` do (`NOOP_TRACER` needs
>    `root === true`, `forwarding.ts:101`), and takes the API's `startActiveSpan` argument forms. It returns a
>    new span object every time, never the parent span.
> 4. *Clarified:* `undefined` or `null` tracer names match as `""` (Python's L2 review fix); other non-strings
>    never match. The matcher reuses `globMatch` of `disabledMetrics` (`metrics-endpoint.ts:197`: code
>    points, one backtrack point, at most `|pattern| × |name|` steps); the decision is computed once per
>    forwarding tracer and state object, and the forwarder's tracer cache is keyed by scope as before.
> 5. *Clarified, re-setup:* a setup after `shutdown()` installs its own list, and tracers obtained earlier
>    follow it; the INFO line and warnings are written after the last install step (`setup.ts:1061-1065`),
>    once per successful setup, so a failed setup reports no list. Python applies only the first setup's list
>    (traces stay off after a re-setup, SF-D6.b); Go's tracers obtained before the first `Setup` keep the first
>    provider (Known limitations).
> 6. *Clarified:* with a foreign global TracerProvider the setup writes `disabledTracers has no effect: the
>    global TracerProvider is not the helper's` (with a `replaceGlobals` hint unless it was set) and no INFO
>    line; into another API version's registry, or in an inactive copy, only the existing warnings.
> 7. *Checked (task item "Kiota preview.114 creates no meter or OTel logger"):* the eight
>    `@microsoft/kiota-*@1.0.0-preview.114` tarballs from npm (abstractions, http-fetchlibrary, the four
>    serialization packages, bundle, authentication-azure; sha256 of abstractions `18ea310e5914c27e…`,
>    http-fetchlibrary `252005d329983fd9…`) import only `trace` (12 files) and `SpanStatusCode, trace` (1 file)
>    from `@opentelemetry/api`; no `getMeter`, `metrics`, `getLogger` or logs API anywhere in `dist/es`. Tracer
>    names: `@microsoft/kiota-abstractions` (`requestInformation.js:296`), `@microsoft/kiota-http-fetchlibrary`
>    (`observabilityOptions.js:16`), and a third the requirements table does not list,
>    `@microsoft/kiota-authentication-azure` (its `observabilityOptions.js:9`); the serialization packages import
>    no OpenTelemetry package. Each depends on `@opentelemetry/api ^1.10.0`.

### SF-D6.d — .NET: never subscribe the matching sources

**Choice.** Matching is case-insensitive (SF-D4). The option removes matching
names from what the helper passes to `AddSource` (`TracerSetup.cs:167-170`; cite corrected 2026-12-10, SFT7, was `:156-160`):
the service name, each exact `AdditionalActivitySources` item the
application added, and an application wildcard item identical to a pattern.

*Protected drivers* (kept, one warning per pattern): each
`DbMetricViews.Drivers` name (`Npgsql`, `MySqlConnector`) that is in the
resolved `AdditionalMeters`, whoever put it there. That is the condition
under which metrics setup can lease the DB duration recorder
(`MetricsSetup.cs:361-363`), whose listener creates propagation-only
activities with their own span ids even when the source is not subscribed.
The SQL package always adds both meters, so its drivers are always
protected, also with metrics off. A driver source the application lists
without its meter is an ordinary item and can be disabled. When an
application wildcard identical to a pattern is dropped, the helper subscribes
the protected names it covered instead (the protected drivers by name, and
`StaffOps.OtelHelper.*`).

*Warn-only* (the helper never adds these sources itself, so it cannot remove
them): the sources of the instrumentation packages the core registers
(`TracerSetup.cs:24-26`; SFT7 lists the exact names) and the sources an
opt-in package subscribes on the provider builder: SqlClient,
StackExchange.Redis and `AWSSDK.*`, from the constants the core already has
(Upstream facts ".NET upstream source names"). A package that later
subscribes another upstream source on the builder adds its constant in its
own task. *Clarified 2026-12-07 (confirmation review M-3):* for
`MongoDB.Driver` that is MongoDB task MT9a. Its source stays subscribed on the
builder, so a pattern cannot remove it: it needs the warning, not the
protection above, although the duration recorder also listens to it. The
recorder is leased for it through the meter `StaffOps.OtelHelper.Mongo` in
`AdditionalMeters`, by a mapping outside `DbMetricViews.Drivers` (MongoDB
design MG-D7 item 7), so the protected set does not change. The core cannot tell
whether an opt-in package is installed, so the text is conditional ("a source
subscribed by an instrumentation package is not removed").

No registry and no new `InternalsVisibleTo` entry: an opt-in package and the
core meet only through the public `TelemetryOptions` lists. The packages
reference the core with a minimum version (`>=`), so an internal API between
them could break when a newer core is resolved with an older package; this
design has none.

Case folding uses `OrdinalIgnoreCase` to match the SDK exactly, which
also folds non-ASCII letters: a recorded exception to the contract's
ASCII-only folding (contract design D1 row "ASCII case folding"). The
case-only warning can fire only for names the helper itself passes to
`AddSource`. A
non-identical application wildcard item is kept and warned only when it and
a pattern can match a common name (glob intersection, SF-D4). No sampler, no
processor. With `*`, the .NET reach is the service-name source and the
application's exact items; the rest is warned and kept (documented).

**Justification.** An unsubscribed `ActivitySource` returns `null` from
`StartActivity`: `Activity.Current` stays the caller's activity, so the
`HttpClient` activity parents to it, which is SF3. The helper never
subscribes to `Microsoft.Kiota.*` today, so the default trace is already
right; the option protects against a broad `AdditionalActivitySources`
entry and gives the four languages the same API. A sampler is unsafe:
`Drop` with a root or remote parent yields `PropagationData`, an unrecorded
activity with its own span id that becomes current (NETSDK:645-652); the
`HttpClient` child then parents to it and, under `parentbased_*`, is itself
not recorded. Protecting the recorded drivers is the .NET form of SF10.

**Trade-offs.** Sources subscribed by a wildcard the helper cannot subtract,
or by the application's own builder calls, stay subscribed; the helper warns
for the first and documents the second. .NET matches case-insensitively
where the others do not.

**When it would be wrong.** If consumers commonly subscribe with broad
wildcards (`Microsoft.*`) and still want Kiota out, or if the recorder gets a
second trigger besides `AdditionalMeters` (the protection condition must then
follow it).

**Reversal action.** Add a sampler filter for matching sources that returns
`Drop` only when the parent is local (where the SDK yields `None`,
NETSDK:651-652) and warns once when a matching source starts a root or
remote-parent activity; document the caveat. For the protection condition:
replace the `AdditionalMeters` test with the recorder's new trigger and update
the SFT7 tests.

**Alternatives.** Sampler or processor filter (above); expanding wildcards
against the sources loaded at build time (sources created later are missed);
letting the recorded drivers be disabled
(breaks SF3 for them); an internal registry filled by the opt-in packages
(r3: misses a driver meter the application lists itself, and adds an internal
API across packages with a `>=` floor); protecting the drivers only while the
recorder is leased (the same pattern would then change meaning with the
metrics exporter or a disabled-metric pattern).

> *Clarified and corrected 2026-12-10 (SFT7, implementing this decision):*
> 1. *Clarified:* the matcher, the glob intersection, the plan and the diagnostics live in
>    `dotnet/StaffOps.OtelHelper/Tracing/DisabledTracers.cs`; `TracerSetup.ApplyResolved` passes `plan.Sources` to
>    `AddSource`. With no usable item the plan is the old list unchanged (service name, then each item). The plan is
>    computed once per provider build; nothing is kept per source name.
> 2. *Clarified, characters:* `?` is one code point (a surrogate pair is one character, a lone surrogate its own),
>    as in Go, Python and Node.js; the SDK's own wildcard regex reads one UTF-16 unit, which differs only for a
>    `?` against a non-BMP character in an application wildcard item (warned or dropped by text, not by match).
>    Letter case: two characters are equal when `OrdinalIgnoreCase` says so (ASCII letters folded directly).
>    *Clarified 2026-12-10 (SFT7 review), what the SDK does with the list, read at `core-1.21.0` (the pin,
>    `StaffOps.OtelHelper.csproj:22`):* `TracerProviderSdk.CreateFilterPredicate` (`TracerProviderSdk.cs:466-556`)
>    sorts the subscribed names into three groups. Exact names go to a set compared with `OrdinalIgnoreCase`
>    (`:481,496,524,898,903`), **also when wildcards are present** (a mixed list ORs the groups, `CompositePredicate`,
>    `:541-556,883-892`). A single `prefix*` item is `StartsWith(prefix, OrdinalIgnoreCase)` (`:531-535,906-910`). Two
>    or more `prefix*` items (`:500-511`; for example the helper's restored `StaffOps.OtelHelper.*` together with the
>    AWS package's `AWSSDK.*`) and every item with `?` or an inner `*` are matched by **one regex** built with
>    `RegexOptions.IgnoreCase | RegexOptions.CultureInvariant` (`WildcardHelper.cs:63-81`, conversion `:90-126`), whose
>    case equivalences can differ from `OrdinalIgnoreCase` for some non-ASCII letters, and whose `.` (from `?` and
>    `*`) matches one UTF-16 unit and no line feed. A lone `*` matches everything (`:473-476`). So the helper's own
>    decision (which exact names to leave out) uses the SDK's exact-name rule; only which names a **kept** wildcard
>    item subscribes may differ, and that the helper warns about (glob intersection) without computing it.
> 3. *Clarified, letter-case warning:* written for a name the helper passes to `AddSource` (service name, exact
>    item, identical wildcard item) that it drops only because case is ignored, i.e. no pattern matches it
>    case-sensitively; keyed per source name.
> 4. *Clarified, identical wildcard items:* an item whose literal prefix (before its first `*` or `?`) starts with
>    `StaffOps.OtelHelper.` is kept whole (everything it matches is protected); otherwise the dropped item gives
>    back the protected drivers it matches (by name) and `StaffOps.OtelHelper.*` when it can match a helper name.
>    *Clarified 2026-12-10 (SFT7 review):* the whole `StaffOps.OtelHelper.*` prefix is restored, including helper
>    names the dropped item did not match (`StaffOps.Otel*` dropped gives back every `StaffOps.OtelHelper.` name).
> 5. *Corrected 2026-12-10:* the core's instrumentation packages are pinned at 1.21.0 (AspNetCore, Http) and
>    1.21.0-beta.1 (GrpcNetClient), not 1.20.1. Their sources, read in `opentelemetry-dotnet-contrib` at those tags
>    (net10.0 paths): `Microsoft.AspNetCore` (or the host's DI `ActivitySource` name, by default the same),
>    `Microsoft.AspNetCore.SignalR.Server` (.NET 9+), `Microsoft.AspNetCore.Components` and
>    `Microsoft.AspNetCore.Components.Server.Circuits` (.NET 10), `System.Net.Http`, and
>    `OpenTelemetry.Instrumentation.GrpcNetClient` (its assembly name; the legacy operation `Grpc.Net.Client.GrpcOut`
>    is not a source name). With the core constants `OpenTelemetry.Instrumentation.SqlClient`,
>    `OpenTelemetry.Instrumentation.StackExchangeRedis` and `AWSSDK.*` they form the warn-only list, one warning
>    per pattern naming every source it can match.
> 6. *Confirmed (task item "Kiota source names"; requirements Context table and Upstream facts row "Kiota .NET"):*
>    `microsoft/kiota-dotnet` tag `v2.2.0` (commit `a5b687bcaeb7`), `VersionPrefix` 2.2.0: the sources are
>    `Microsoft.Kiota.Http.HttpClientLibrary` (`src/http/httpClient/ObservabilityOptions.cs:19,23`, the namespace of
>    `ObservabilityOptions`; used by `HttpClientRequestAdapter.cs:88` and every middleware handler through
>    `ActivitySourceRegistry`), `Microsoft.Kiota.Abstractions` (`src/abstractions/RequestInformation.cs:365`,
>    `authentication/ApiKeyAuthenticationProvider.cs:43`) and `Microsoft.Kiota.Authentication.Azure`
>    (`src/authentication/azure/ObservabilityOptions.cs:13,17`, `AzureIdentityAccessTokenProvider.cs:50`). The
>    serialization packages start no activity. No meter: no `System.Diagnostics.Metrics`, `IMeterFactory` or
>    `new Meter(` anywhere under `src/` (grep, exit 1). `TracerInstrumentationName` is not virtual, so the names are
>    fixed. `Microsoft.Kiota.*` covers all three.
> 7. *Clarified, diagnostics:* written when traces and the SDK are on, also under `OTEL_TRACES_EXPORTER=none` (as Go
>    and Python, which keep an SDK provider there), once per diagnostics sink; every warning starts with
>    `tracer pattern`, and the .NET source warnings carry only their own SF-D8 substrings.

## SF-D7 — Traces only

**Choice.** Meters and loggers are not filtered by the list.

**Justification.** The problem is span-tree pollution; metrics and log
records have no parent relationship to break. KGO and KPY create no meter
and no OTel logger (grep for `otel.Meter`, `GetMeterProvider`, `otel/log`,
`get_meter`, `_logs`: no match; SFT6/SFT7 check KTS and KNET). Instruments
can already be dropped by name with `disabled_metrics`. The specification's
meter and logger configurators exist (SPEC/../metrics/sdk.md:184-203) but are
Development, like the tracer one. A parity case pins that a disabled scope's
meter still exports.

**Trade-offs.** A library whose metrics are unwanted needs its instrument
names in `disabled_metrics`, not its scope name.

**When it would be wrong.** If a consumer needs to drop a whole meter scope
(many instrument names, changing between versions).

**Reversal action.** Add `disabled_meters` (Go a `Drop` view on
`inst.Scope.Name`, Python a view per meter name, Node.js the existing dropping
wrapper keyed on scope, .NET do not `AddMeter`), with its own parity cases;
revisit SF-D2's name at that point.

**Alternatives.** One list for all three signals: rejected by the owner (Q5,
2026-12-07: traces only).

## SF-D8 — Parity: a new `scope_filter` kind

**Choice.** A new fixture kind; no existing kind starts spans from a named
tracer and reports parent links. Code key `disabled_tracers` (all four
adapters map it; Go nil vs empty as for `disabled_metrics`).

`input` (all optional):

| Key | Values (default) | Meaning |
|---|---|---|
| `scope` | string (`parity.lib`) | the tracer name the "library" uses |
| `obtain` | `before_setup` \| `after_setup` (`after_setup`) | when the library tracer is obtained |
| `parent` | `local` \| `remote` \| `none` (`local`) | `local` = span `parity-parent` from tracer `parity.app`; `remote` = a sampled remote context with the fixed ids of the `logging` kind; `none` = empty context |
| `explicit_context` | boolean (`false`) | the library span is started with the parent context passed explicitly while the current context is empty |
| `subscribe` | boolean (`true`) | .NET adds `scope` to `AdditionalActivitySources` before applying the option (so `on_*` cases test the filter, not the absence of a subscription); the other drivers ignore it |
| `library_meter` | boolean (`false`) | the library also adds 1 to counter `parity.lib.calls` from a meter named `scope` |

Does, in order: obtain the library tracer if `before_setup`; set up; obtain
it if `after_setup`; create the parent; start `parity-library` from the
library tracer and make it current; **inject** `traceparent` into a carrier
(inside the library context, before the child); start `parity-child` from
`parity.app` under the library context and end it; end the library span
(and the parent); flush; read finished spans through a test exporter (Go
via `SDKTracerProvider()`, the other drivers through the seam their `sampler` driver
uses; SFT3 records each seam).

Snapshot fields:

| Field | Value |
|---|---|
| `span_names` | sorted names of finished, recorded spans |
| `child_parent` | `not_recorded` when `parity-child` is not recorded; else what its parent span id equals, tested in this order: the recorded `parity-library` span's id → `library`; `parity-parent`'s id → `parent`; the remote parent's id → `remote`; invalid/none → `root`; anything else → `other` |
| `injected_parent` | the same test, in the same order, on the injected `traceparent`'s parent id (`root` when nothing was injected) |
| `metric_names` | sorted instrument names collected from the library's meter (only with `library_meter`) |

Fixed substrings for assertions (SF7, SF-D9): INFO `disabled tracers:`;
star-only warning `disables every tracer`; protected warning `helper scope
stays enabled`; .NET wildcard warning `not subtracted from wildcard source`;
.NET protected-driver warning `database driver source is kept`; .NET
warn-only sources `subscribed by an instrumentation package is not removed`;
.NET letter-case warning `matches only when letter case is ignored`;
Python `OTEL_PYTHON_TRACER_CONFIGURATOR is not honored`. Each language's
prefix (`otelhelper:`, `[OtelHelper]`) comes before the substring; cases
match the substring only.

Cases (status `xfail:SFT4`…`SFT7` per language until its task lands). Every
`on_*` case has an `off_*` twin with the same input and no option:

| Case | Code / input | Expect |
|---|---|---|
| `off_library_span_recorded` | — | `span_names` = child, library, parent; `child_parent` = `library`; `injected_parent` = `library` |
| `on_exact_name` | `["parity.lib"]` | `span_names` = child, parent; `child_parent` = `injected_parent` = `parent` |
| `on_glob_star` / `off_glob_star` | `["lib.*"]`, `scope: lib.parity` (cannot match `parity.app`) | no library span; `child_parent` = `parent` |
| `on_glob_star_crosses_slash` / `off_…` | `["a*c"]`, `scope: a/b.c` | no library span |
| `on_glob_question_mark` / `off_…` | `["parity.li?"]` | no library span |
| `anchored_prefix_kept` | `["parity.li"]` | library span recorded |
| `anchored_suffix_kept` | `["arity.lib"]` | library span recorded |
| `case_mismatch` | `["Parity.Lib"]` | Go, Python, Node.js: library span recorded; .NET: no library span (case-insensitive, SF-D4) — expressed as two cases with `skip:dotnet-case-insensitive` / `skip:case-sensitive-languages` statuses, recorded in `parity/README.md` as accepted differences |
| `on_tracer_obtained_before_setup` / `off_…` | `["parity.lib"]`, `obtain: before_setup` | no library span; `child_parent` = `parent` |
| `on_remote_parent` / `off_…` | `["parity.lib"]`, `parent: remote` | `child_parent` = `injected_parent` = `remote` |
| `on_no_parent` / `off_…` | `["parity.lib"]`, `parent: none` | `span_names` = child; `child_parent` = `root` |
| `on_explicit_context` / `off_…` | `["parity.lib"]`, `explicit_context: true` | `child_parent` = `parent` |
| `on_meter_unaffected` | `["parity.lib"]`, `library_meter: true` | `metric_names` contains `parity.lib.calls` |
| `blank_items_ignored` | `["", "  ", "parity.lib"]` | no library span; no `error` |
| `info_line` | `["parity.lib"]` | `helper_log` contains `disabled tracers:` |
| `star_only` | `["*"]` | `span_names` = `[]`; `child_parent` = `not_recorded`; `injected_parent` = `root`; `warning_count` 1 for `disables every tracer` **and** 1 for `helper scope stays enabled` (`*` intersects `StaffOps.OtelHelper.*`); the .NET source warnings use their own substrings, so they never change these two counts; they are allowed |
| `helper_scope_protected` | `["StaffOps.OtelHelper.*"]`, `scope: StaffOps.OtelHelper.Parity` | library span recorded; `warning_count` 1 for `helper scope stays enabled` |
| `python_tracer_configurator_warned` (kind `resolve`) | none; env `OTEL_PYTHON_TRACER_CONFIGURATOR=x` | Python: `warning_count` 1 for `OTEL_PYTHON_TRACER_CONFIGURATOR is not honored`; Go, Node.js, .NET `skip:python-only-variable` (accepted difference in `parity/README.md`) |
| `traces_disabled_silent` (kind `resolve`) | `["parity.lib"]`, env `OTEL_HELPER_DISABLED_SIGNALS=traces` | no `error`; `helper_log` `not_contains` `disabled tracers:` |

Case ids carry the `scope_filter.` prefix in the fixture.

> *Clarified 2026-12-10 (SFT3, implementing this decision):*
> 1. **Until SFT4–SFT7 (owner ruling, 2026-12-10, SFT3 review).** No language has the option yet. Rather than an adapter
>    error (which would force `skip` statuses and hide the cases), each adapter maps
>    `disabled_tracers` and, while its language's API is missing, reports a setup
>    `error` naming the task (Node.js: the helper's own unknown-option error). Every
>    case with the key is therefore a strict `xfail:SFT<n>` behavior mismatch, the
>    negative controls (`anchored_*`, `case_mismatch_kept`) included; Python and .NET
>    forward the key by member lookup as soon as it exists, Go's SFT4 replaces a stub.
> 2. **Twins.** `on_meter_unaffected` has its `off_meter_unaffected` twin (the rule
>    above); `on_exact_name`'s twin is `off_library_span_recorded`. `on_meter_unaffected`
>    also asserts the spans, so an ignored option cannot pass it.
> 3. **`case_mismatch`** is the two cases `case_mismatch_kept` (.NET
>    `skip:dotnet-case-insensitive`) and `case_mismatch_disabled_dotnet` (Go, Python,
>    Node.js `skip:case-sensitive-languages`).
> 4. **`parent`** in the evaluation order is tested only when `parity-parent`'s span
>    context is valid (under `["*"]` it is not), so an invalid id always reads `root`.
> 5. **Context.** Go context is always explicit, so `explicit_context` changes nothing
>    there; .NET has no ambient remote context, so a `remote` parent is passed explicitly.
> 6. *Review fixes, 2026-12-10:* cases `empty_list_no_effect` (`[]`), `blank_only_no_effect`
>    (`["", "  "]`) and `traces_disabled_star_silent` (`["*"]` with traces off) added;
>    `case_mismatch_disabled_dotnet` also asserts the .NET letter-case warning once.
> 7. **Go span reader.** `SDKTracerProvider()` does not exist before SFT4: the driver
>    uses a stub, `paritySDKTracerProvider()`, that type-asserts the global; SFT4 replaces
>    its body. Seams of the four drivers: `parity/README.md`.

**Justification.** The fixture is the parity contract (ADR-008); the lab's
three-part test maps onto `off_*`, `on_*` and `injected_parent`. Defaulting
`subscribe` to `true` makes the .NET `on_*` cases fail without the
implementation (finding H1). The evaluation order removes the ambiguity of a
disabled library span sharing the parent's span id.

Failure records (SF-D12) are not in the fixture: in the fixture's scopes no
language has a record path (Python's A37 rule covers only contrib scopes,
Node.js's only the http/undici/express/grpc instrumentation names, Go's
records come from `exclog` and the failure APIs, .NET's sanitizer only from
DB and AWS spans), so such a case would pass without any implementation;
per-language unit tests on the real record paths cover them (SFT4–SFT6).

**Trade-offs.** A span reader and a meter reader per driver, four validators
to extend, and three accepted-difference statuses (letter case twice, the
Python-only variable).

**When it would be wrong.** If one language cannot read finished spans
in-process without changing the helper's public API.

**Reversal action.** Move the span assertions to per-language unit tests and
keep only `resolve`-kind fixture cases (validation, INFO line, warnings).

**Alternatives.** Extending `sampler` with a library span (mixes two
contracts); `export` with span bodies from the fake receiver (the receiver
records request metadata only, `parity/README.md`).

## SF-D9 — Diagnostics

**Choice.** One INFO line per setup when the list is non-empty and traces
are on (`disabled tracers: <patterns>`), through each language's helper
diagnostics channel (AGENTS.md "Helper diagnostics"); the warnings of SF7,
evaluated **at setup** (protected-prefix and .NET wildcard checks use the
glob intersection of SF-D4), once per setup (per diagnostics sink in .NET).
The fixed substrings are those of SF-D8.

**Justification.** A missing span is otherwise silent; the INFO line answers
"why is this span not exported" from the service's own startup output.
Setup-time checks fire even when the protected tracer is never obtained.
Patterns come from code and are not secrets.

**Trade-offs.** One more startup line; the intersection check is a small
extra function per language.

**When it would be wrong.** If startup output is size-constrained (no such
consumer known).

**Reversal action.** Drop the INFO line; keep the warnings.

**Alternatives.** No line (silent hiding); a line per disabled tracer at first
use (noisy, and the names come from libraries); first-resolution warnings
only (r1; miss names never obtained).

## SF-D10 — Rollout inside 0.3.0

**Choice.** One change set per language on the work branch, Go and Python
first, then Node.js, then .NET (ADR-004 order), each flipping its fixture
statuses from `xfail:SFT<n>`; all four before the A66 final validation. The
Go, Python and Node.js code tasks depend on semconv task SM14 (re-scoping
the opt-ins to `StaffOps.OtelHelper.<Package>`), so protection (SF-D11)
covers real scopes when it lands; the messaging and MongoDB packages adopt
the same convention in their own specs.

**Justification.** R11 puts all four in `0.3.0`; ADR-004 keeps the order and
the `xfail` tracking. Before SM14 the protected prefix matches nothing.

**Trade-offs.** The fixture carries `xfail` statuses for a period (length
unmeasured); the code tasks cannot start before SM14.

**When it would be wrong.** If the A66 soak starts before .NET lands, or SM14
slips past the window.

**Reversal action.** Land SFT4–SFT6 before SM14 with protection tested on a
synthetic `StaffOps.OtelHelper.*` scope only, or ship the languages that are
done and move the rest to the Deferred table with a promotion trigger (owner
decision, since R11 says all four).

**Alternatives.** One four-language change (a larger review).

## SF-D11 — The helper's own scopes cannot be disabled

**Choice.** A tracer whose name starts with `StaffOps.OtelHelper.` (the
owner's convention, ADR-018 R9, applied by SM14; case-sensitive except in
.NET, SF-D4) is never disabled, whatever the patterns; in .NET the recorded
database driver sources are protected too, and sources that packages subscribe
on the builder are out of reach (SF-D6.d).
Each pattern that can match a protected name (glob intersection with
`StaffOps.OtelHelper.*`) is warned at setup, naming the pattern. A `*`-only
pattern therefore disables every tracer except the protected ones (and warns).
The helper's default tracer name `otel-helper` (Upstream facts "Default
tracer name") is **not** protected in r2: it is the scope of application
spans created through the helper's convenience getter, so it is the
application's telemetry (owner, Q7, 2026-12-07: it stays unprotected).

**Justification.** The helper's opt-in packages own span shapes the contract
depends on (messaging consumer/producer spans, DB CLIENT spans for service
graphs, ADR-014/016 error routes); a broad pattern (`StaffOps.*`, `*`) would
otherwise remove them silently. The option exists to remove third-party
noise; turning a helper package off is done by not enabling that package.

**Trade-offs.** One rule that the glob grammar does not show; a consumer who
wants a helper package's spans gone must remove the package (or use the
Collector). Upstream instrumentations the core installs under their own
scope names (otelhttp, otelgrpc, contrib HTTP/gRPC, undici, `System.Net.Http`)
are **not** protected: listing them disables them in Go, Python and Node.js
and is warned-and-kept in .NET (SF-D6.d); the docs say so.

**When it would be wrong.** If a consumer has a real need to silence one
helper package while keeping it installed (for example its spans duplicate an
upstream's).

**Reversal action.** Drop the protection (the setup warning becomes the INFO
line only), or replace it with an explicit opt-out per package; record the
change in CHANGELOG as a behavior change.

**Alternatives.** Fail setup on such a pattern (too strict for `*` and
`StaffOps.*`, which are valid for third-party scopes too); warn but disable
(silent loss stays one log line away); protect the upstream instrumentation
scopes the core installs and `otel-helper` too (rejected: owner, Q7,
2026-12-07).

## SF-D12 — Instrumentation wrappers write no failure record for a disabled tracer

**Choice.** The helper's instrumentation wrappers write no ADR-014 record
for a span of a disabled tracer; the application's explicit failure APIs
still do. Per language:

- **Python:** `HelperTracerProvider.get_tracer` decides before the A37 wrap,
  so the A37 detail tracer is never built for a disabled scope. The opt-in
  wrappers that wrap the global from outside receive `_DisabledTracer`; after
  SM14 their own scopes are protected, so they only meet it in unit tests.
- **Node.js:** the disabled tracer adds each span it returns to a
  module-level `WeakSet`; `detailTracer` / `applyExceptionDetail` return a
  marked span unwrapped and write nothing
  (`exception-detail.ts:118,283-288`). Needed because
  `exceptionDetailTracerProvider` wraps the forwarder from outside
  (`instrumentation.ts:569-573`), so listing `@opentelemetry/instrumentation-undici`
  (or http, express, grpc) would otherwise write A37 records under the
  parent's ids.
- **Go:** the disabled span type lives in `go/internal/scopefilter`;
  `internal/exclog` checks `scopefilter.IsDisabled(span)` and skips the record
  (it cannot import the root package, `go/exclog.go:10`). Reachable only in
  unit tests, or if SM14's re-scoping were reverted, because `exclog` wraps
  only opt-in scopes, which SM14 protects.
- **.NET:** no activity exists, so nothing to skip.
- **Explicit failure APIs:** Go `WithSpan` / `RecordFailure`
  (`go/failure.go:66-127,158-163`) and each language's equivalent keep
  writing their record when handed a span of a disabled tracer; the record
  carries the parent's trace and span ids (the disabled span's context). In
  Go, Python and Node.js the parent span itself is not marked.
- **.NET explicit failure APIs (accepted difference):** a disabled source
  returns no activity. `WithSpan` / `WithSpanAsync` mark nothing and write the
  record in the current context (the parent's ids), as the other languages
  do. `Failures.RecordFailure(e, activity)` with that null activity, or
  `RecordFailure(e)`, uses `Activity.Current` and sets ERROR and `error.type`
  on the **parent** (`Failures.cs:43-47`), besides writing the record. The
  fallback stays: null is the documented default argument, and the API cannot
  tell "disabled source" from "argument omitted". An application that does
  not want the parent marked uses `WithSpan`, or guards the
  call with `if (activity is not null)`, which also drops the record.

> *Exception, owner ruling 2026-12-10 (SFT4 review), Go:* the record of a panicking HTTP handler
> under a disabled server span (otelhttp's scope listed) is still written, once, in that span's
> context (the inbound parent's ids, zero without one): it is the only trace of the panic, so
> "failures must be loud" applies (SF-D6.a note of 2026-12-10, departure 4). SFT5–SFT7 check
> whether their languages have the same path and follow the same ruling.
>
> *Python, owner ruling 2026-12-10 (SFT5 review):* the equivalent path is the A37 server record (FastAPI /
> ASGI, gRPC); the whole SERVER failure record (an escaping exception, a 500 with a recorded exception, a gRPC
> server-error code) is kept under a disabled server scope (SF-D6.b note of 2026-12-10, item 3).
>
> *Node.js, applying the same principle 2026-12-10 (SFT6):* Node's server-record paths are the A37 server rule
> on instrumentation-http and instrumentation-grpc SERVER spans and on every instrumentation-express span, and
> the A68 handler-throws path on gRPC and `node:http`. Each already writes its record for a span that does not
> record (the unsampled path), so a disabled server scope keeps one record per failed call, in the disabled
> span's context; no marker is built (SF-D6.c note of 2026-12-10, item 2). The client rule writes none either way.
>
> *Limitation recorded 2026-12-10 (SFT6 review, L1), health paths:* the health filter drops the server span of a
> health request (Node.js `HealthCheckSampler`), and a span started under a dropped span is dropped with it
> (parent-based sampling). With the http or gRPC server scope listed there is no server span: a span the handler
> starts becomes a root, or a child of the inbound parent, and is recorded (Node.js test
> `scope-filter.test.cjs`, "health paths"). Documented in the Node.js README and HOW-TO. Go has the same pattern
> with otelhttp's scope listed (`NewHTTPHandler`'s server span is the one the health rule drops); SFT8 must
> check Go and .NET.
>
> *.NET, checked 2026-12-10 (SFT7; owner rulings of 2026-12-10):* .NET's server failure record is `ServerFailures`
> (ASP.NET Core, task C20): it needs the request's activity (`ServerFailures.cs` `OnStop`: no activity, no record),
> and a gRPC handler exception writes no helper record at all (D-NET18). A disabled source would give no activity,
> but the server source cannot be disabled by this option: `Microsoft.AspNetCore` is subscribed on the provider
> builder by `OpenTelemetry.Instrumentation.AspNetCore` 1.21.0, outside the helper's `AddSource` list, so a pattern
> on it (or `*`) is warn-only (SF-D6.d note of the same date). The server span stays and a failed request writes
> exactly one record, unchanged; test `DisabledTracersTests.A_Pattern_On_The_Server_Source_Keeps_The_Server_Span_And_One_Record`
> (patterns `Microsoft.AspNetCore` and `*`, the source also listed in `AdditionalActivitySources`). No owner question
> arises. For the same reason the health-path limitation above cannot occur in .NET (the server span the health
> filter drops always exists); SFT8 still checks Go.

**Justification.** An instrumentation record exists to carry detail its span
keeps out (ADR-014); with the span gone, the parent's own instrumentation
(the HTTP client span, the application's span) already reports the failure.
An explicit failure call is the application stating a failure: dropping it
because some tracer was disabled would hide an application decision, which
"failures must be loud" forbids.

**Trade-offs.** A failure that only the disabled library saw leaves no record.
Two small marker mechanisms (Go package, Node.js `WeakSet`). .NET's
`RecordFailure` marks the parent.

**When it would be wrong.** If a disabled library swallows errors the
application never sees, or if .NET applications commonly call `RecordFailure`
for failures they handle inside a disabled source's span.

**Reversal action.** Remove the marker checks so the wrappers write their
record correlated to the parent span ids, and flip the unit tests' expected
results in SFT4–SFT6. For .NET, add an overload that takes the activity
without the `Activity.Current` fallback and document it for this case.

**Alternatives.** A parity case (vacuous, SF-D8); asking the forwarder
`isDisabled(name)` in Node.js's `exceptionDetailTracerProvider` at
`getTracer` time (the answer can change at re-setup, while the wrapped tracer
is kept); suppressing explicit failure records too (hides application
decisions); removing the .NET fallback (changes `RecordFailure(e)` for every
application, with or without the option).

## Known limitations (reference)

| Language | Limitation | Where documented |
|---|---|---|
| Go | Type assertion of the global to `*sdktrace.TracerProvider` fails while the option is set; use `otelhelper.SDKTracerProvider()` | Go README, HOW-TO |
| Go | A library taking its tracer from an SDK parent span's `TracerProvider()` bypasses the filter (the helper's own transport does not) | Go README |
| Go | Tracers obtained before the first `Setup` stay bound to the first `Setup`'s provider (pre-existing): they keep its list and export nothing after its `Shutdown` | Go README |
| Python | Only the first setup's list ever applies (traces stay off after a re-setup) | Python README |
| Python, Node.js | No effect when another provider owns the global (warned) | README per language |
| .NET | Case-insensitive matching; non-identical wildcard `AdditionalActivitySources` items and the application's own `AddSource` calls are not subtracted; sources of instrumentation packages, and the database drivers whose meter is in `AdditionalMeters`, are kept (warned) | .NET README |
| .NET | Under a disabled source, `Failures.RecordFailure` marks the parent activity ERROR (`Activity.Current` fallback); the other languages leave the parent unmarked. `WithSpan` does not mark it | .NET README, HOW-TO |
| .NET | The DB duration recorder is process-wide: a second container that records a driver keeps creating its propagation-only activities even if this container disabled that source | .NET README |
| All | Traces only; meters and loggers unaffected; instrumentation wrappers write no failure record for a disabled tracer, explicit failure APIs still do | root README options table |
| Go, Python, Node.js | After SM14, a pattern on an opt-in package's former upstream scope name has no effect on that package | root README options table, CHANGELOG migration note |
| All | `StaffOps.OtelHelper.*` scopes are never disabled (warned); upstream instrumentation scopes and `otel-helper` are not protected | root README options table, per-language README |

## Owner questions — all answered 2026-12-07

Q1, Q2, Q3 and Q5 were accepted by the owner; Q4, Q6, Q7 and Q8 are the
recommendation, adopted by the owner.

- **Q1** *Decided 2026-12-07 (owner):* the option is `disabled_tracers` (SF-D2;
  spec term, beside `disabled_metrics`).
- **Q2** *Decided 2026-12-07 (owner):* no environment variable in 0.3.0
  (SF-D3); added on the first consumer request (additive).
- **Q3** *Decided 2026-12-07 (owner):* the default is empty (SF-D5).
- **Q4** *Recommendation adopted by the owner, 2026-12-07:* .NET non-identical
  wildcard sources are warned only in 0.3.0; the local-parent-only sampler
  filter stays SF-D6.d's reversal.
- **Q5** *Decided 2026-12-07 (owner):* traces only (SF-D7).
- **Q6** *Recommendation adopted by the owner, 2026-12-07* (SF-D6.a): Go
  exports `otelhelper.SDKTracerProvider() (*sdktrace.TracerProvider, bool)` as
  the documented way to the SDK provider, keeps `Unwrap()` on the wrapper for
  the interface assertion and forwards `ForceFlush`.
- **Q7** *Recommendation adopted by the owner, 2026-12-07:* protection covers
  only `StaffOps.OtelHelper.*` and the .NET recorded database drivers
  (SF-D11, SF-D6.d). `otel-helper` stays unprotected because it names application
  spans (an application that lists it means it); the `*`-only warning covers
  accidents. Upstream scopes stay unprotected because the list would drift
  with upstream renames.
- **Q8** *Recommendation adopted by the owner, 2026-12-07:* no warning when a
  pattern names an opt-in package's former upstream scope name (pre-SM14,
  requirements SF10); a CHANGELOG migration note and a Known-limitations row instead, since a
  per-language list of former names would drift.
