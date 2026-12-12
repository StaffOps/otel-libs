# Disabled tracers (instrumentation-scope filter) — requirements

**Status**: r4.1 — reviewed, owner questions answered 2026-12-07 — ready for implementation. Review round 1 (task SFT1:
spec reviewer + dev reviewer) done 2026-12-04, rounds 2 (dev reviewer) and 3
done 2026-12-05; r2, r3 and r4 answer every finding (disposition tables in
[tasks.md](tasks.md)). Origin: owner ruling R11 of 2026-12-04
([ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md)), contract task
A65, which promotes the Deferred row "Ignore configured instrumentation
scopes" of [`../config-contract-v0.3/tasks.md`](../config-contract-v0.3/tasks.md)
(commit `a3f8120`). Ships in `0.3.0`, all four languages. Design:
[design.md](design.md). Tasks: [tasks.md](tasks.md).

> *Amended 2026-12-07 (r4.1, owner answers):* Q1–Q8 are answered, all as
> recommended (design "Owner questions"); no requirement changed.

> *Corrected 2026-12-07 (review round 3, r4). What r3 got wrong:*
> 1. *SF8 and SF10 tied the .NET driver protection to what the SQL package
>    registers. It now follows `AdditionalMeters`, which is what makes the
>    helper's DB duration recorder create activities; the internal registry
>    is dropped.*
> 2. *SF4 promised the same explicit-failure behavior everywhere; .NET's
>    `RecordFailure` marks the parent activity under a disabled source.*

> *Corrected 2026-12-05 (review round 2, r3). What r2 got wrong:*
> 1. *SF4 said the filter runs before every record-writing wrapper. In
>    Node.js the A37 detail wrapper sits outside the forwarder and wraps the
>    no-op span too; in Go `exclog` wraps the global from outside. SF4 is now
>    per language (a marker on disabled spans that the wrappers skip), and
>    the vacuous parity case became per-language unit tests on real record
>    paths.*
> 2. *Explicit application failure APIs (Go `WithSpan` / `RecordFailure` and
>    their equivalents) always write their record; SF4 now scopes the rule to
>    instrumentation wrappers.*
> 3. *Go: the re-`Setup` warning could not be implemented (the global's
>    pre-setup tracers are private); dropped from SF7, the limitation is
>    reworded in the design.*
> 4. *Go `trace.WithNewRoot()` was unspecified: a disabled tracer now honors
>    it (SF3).*
> 5. *The Python `OTEL_PYTHON_TRACER_CONFIGURATOR` warning is silent with
>    traces off, like the others (SF6).*

> *Corrected 2026-12-04 (review round 1, r2). What r1 got wrong:*
> 1. *SF10 protected nothing yet: the helper's opt-in packages still create
>    spans under upstream scope names until semconv task SM14 re-scopes them
>    to `StaffOps.OtelHelper.<Package>`, and r1's claim that protection keeps
>    the lab's test 3 working was wrong (the HTTP client span's scope is
>    otelhttp / httpx / undici / `System.Net.Http`, never a helper scope).
>    The code tasks now depend on SM14; the helper's default tracer name
>    `otel-helper` is an owner question (Q7).*
> 2. *.NET: protection now also covers the sources the opt-in packages
>    register (SF8, SF10); disabling `Npgsql` / `MySqlConnector` in
>    `AddSource` would still leave propagation-only activities from the
>    helper's DB duration listener, which breaks SF3.*
> 3. *.NET source subscription is case-insensitive; r1 matched case-sensitively
>    there (SF8).*
> 4. *Blank items: the contract list rule ignores them; r1 failed setup on
>    them (SF5).*
> 5. *Go: tracers obtained before the first `Setup` bind once, so a later
>    `Setup` with another list does not reach them (SF7 warning, design
>    limitation row).*
> 6. *Failure records (ADR-014) under a disabled tracer were unspecified and
>    differed between Go and Python (SF4).*
> 7. *The lab acceptance shape: Python's test 3 holds with the option off;
>    the server span is a child of (not a link to) the client span.*

> *Findings of 2026-12-04 that differ from the Deferred row (r1, kept):*
> 1. *Python's API `NoOpTracer` does **not** return `INVALID_SPAN` for a valid
>    parent: from API 1.42.0 to 1.45.2 (the helper's range) it returns a
>    `NonRecordingSpan` carrying the parent's `SpanContext` (for a
>    non-recording parent, that very span object). `INVALID_SPAN` is returned
>    only when the current span's context is not a `SpanContext`.*
> 2. *Go's no-op tracer keeps the parent context, but its span reports the
>    no-op `TracerProvider`; the helper's HTTP client transport takes the
>    provider from the parent span, so a plain `noop.Tracer` would **drop the
>    helper's own HTTP client span**. Go needs a helper span type (design
>    SF-D6.a).*
> 3. *Python's Kiota HTTP spans are never made current (the adapter passes
>    contexts explicitly), so with the option off the helper's `httpx` span
>    is already a child of the caller in Python; only the abstractions span
>    around body serialization is current, and no HTTP call runs inside it.*
> 4. *The standard concept is spelled `enabled: false` in the current
>    specification and configuration schema (`TracerConfig.enabled`), not
>    `disabled`.*

## Context

Some libraries create spans through the **global** tracer provider with no
per-client switch. The internal lab's Kiota-generated HTTP clients are the
case at hand: their runtimes start a span per request, per middleware handler
and per (de)serialization step. In Go and Node.js those spans become the
active span, so the helper's HTTP client span becomes their child; the extra
layers hide gaps in the helper's own instrumentation and add spans nobody
reads. Dropping them at the Collector (or in a span processor, or with a
sampler) leaves the helper's HTTP client span pointing at a parent that is
never exported, so the trace tree breaks (design SF-D1).

Scopes reported by the lab (locked versions):

| Language | Scope names | How the tracer is obtained |
|---|---|---|
| Go | `github.com/microsoft/kiota-http-go` (v1.7.0), `github.com/microsoft/kiota-abstractions-go` (v1.12.2) | `otel.GetTracerProvider().Tracer(name)` at each span start |
| Python | `com.microsoft.com:microsoft-kiota-http-httpx`, `microsoft-python-kiota-abstractions` (1.18.0) | module-level `trace.get_tracer(name, VERSION)`: a `ProxyTracer` when imported before setup |
| Node.js | `@microsoft/kiota-http-fetchlibrary`, `@microsoft/kiota-abstractions` (1.0.0-preview.114, names checked in the locked tarballs) | `trace.getTracer(name)` at each span start, `startActiveSpan` |
| .NET | `ActivitySource` names `Microsoft.Kiota.*` (2.2.0 packages; exact names unconfirmed, task SFT7) | silent unless a listener subscribes to the source |

The helper's .NET line never subscribes to `Microsoft.Kiota.*` today: it
adds only the service name and `AdditionalActivitySources`
(`dotnet/StaffOps.OtelHelper/TracerSetup.cs:156-160`) plus the
instrumentation packages it registers (`TracerSetup.cs:24-26`); no wildcard
source is added by the helper (grep of `AddSource` in
`dotnet/StaffOps.OtelHelper*`, 2026-12-04).

Requirement ids use the prefix `SF`; task SFT0 makes `tools/trace_matrix.py`
check them.

## Requirements

### SF1 — Code option, empty by default

- Each language SHALL expose a setup option holding a list of tracer-name
  patterns: Go `WithDisabledTracers(patterns []string)` /
  `Options.DisabledTracers` (a slice, as `WithDisabledMetrics`: nil = not
  set), Python `TelemetryOptions.disabled_tracers`, Node.js
  `disabledTracers`, .NET `TelemetryOptions.DisabledTracers`
  (`List<string>?`, as `HealthPaths`) (design SF-D2).
- WHEN the option is not set or holds no usable item THEN the helper SHALL
  behave exactly as without this feature: the same provider objects installed
  as the globals, the same `AddSource` list, no new diagnostic line.
- The helper SHALL NOT ship a default list (no Kiota scope is disabled unless
  the application lists it; design SF-D5).

### SF2 — Matching

- A pattern SHALL match a tracer's **name** (the instrumentation scope name;
  .NET: the `ActivitySource` name) with the contract glob grammar of the
  "Disabled-metric patterns" row of contract design D1: `*` any run of
  characters (`.` and `/` included), `?` exactly one character, every other
  character literal, anchored at both ends. Matching SHALL be case-sensitive
  in Go, Python and Node.js; in .NET it SHALL be case-insensitive (ordinal),
  because the SDK subscribes sources case-insensitively (design SF-D4).
- The tracer's version, schema URL and scope attributes SHALL NOT take part
  in matching. A tracer SHALL be disabled when at least one pattern matches
  its name and the name is not protected (SF10).

### SF3 — A disabled tracer keeps the parent context

- Go, Python, Node.js: WHEN code starts a span from a disabled tracer,
  whether the tracer was obtained before or after setup, THEN no span SHALL
  be recorded or exported for it, and the span returned SHALL be
  non-recording and carry the `SpanContext` of the parent context (the
  explicit context passed in, else the current one); with no valid parent
  span context it SHALL carry an invalid one. A request for a new root
  (Node.js `root: true`, Go `trace.WithNewRoot()`) SHALL also yield an
  invalid span context. The returned span SHALL be a new object, never the parent span
  itself (design SF-D6.b).
- .NET: `StartActivity` on a disabled source SHALL return `null` and leave
  `Activity.Current` unchanged.
- WHEN that span is made the active span (Go: the returned context; Python:
  `start_as_current_span`, `use_span` or `set_span_in_context`; Node.js:
  `startActiveSpan` or `context.with`) THEN:
  - a span started under it from an enabled tracer SHALL have the original
    parent as its parent, local or remote;
  - a `traceparent` injected under it SHALL carry the original parent's span
    id and trace flags;
  - log records SHALL carry the original parent's trace and span ids, and so
    SHALL metric exemplars in Go, Python and .NET (Node.js records none,
    `skip:no-upstream-node-exemplar-filter`).
- Calls on the returned span (end, attributes, events, status, exception
  recording) SHALL change nothing, in particular not the parent span.
- Go: the returned span's `TracerProvider()` SHALL return a provider that
  applies the same patterns and otherwise yields the helper's SDK tracers,
  so instrumentation that takes its provider from the parent span (the
  helper's HTTP client transport) still records its span (design SF-D6.a).

### SF4 — Everything else unchanged

- Spans of tracers whose name matches no pattern, including the helper's own
  HTTP, gRPC and opt-in instrumentations, SHALL be recorded, sampled and
  exported as without the option. Health-path filtering, the debug marker,
  sampling, propagators and the export pipeline SHALL be unchanged.
- The option SHALL apply to traces only: meters and loggers whose scope name
  matches a pattern SHALL be unaffected (design SF-D7).
- The helper's **instrumentation wrappers** SHALL write no ADR-014
  exception-detail record for a span of a disabled tracer (design SF-D12):
  Python by deciding before the A37 wrap; Node.js and Go by marking the
  disabled span so the wrappers that wrap the global from outside (Node.js
  A37 detail wrapper, Go `exclog`) skip it; .NET creates no activity.
- The application's **explicit failure APIs** (Go `WithSpan` /
  `RecordFailure` and each language's equivalent, ADR-016) SHALL still write
  their record when given a span of a disabled tracer, correlated to the
  parent's trace and span ids. Go, Python, Node.js, and .NET `WithSpan` /
  `WithSpanAsync` SHALL NOT mark the parent span; .NET
  `Failures.RecordFailure` marks `Activity.Current`, the parent, because a
  disabled source yields no activity (accepted difference, design SF-D12).
- WHEN traces are disabled (`OTEL_HELPER_DISABLED_SIGNALS` / code disabled
  signals) or the SDK is (`OTEL_SDK_DISABLED=true`) THEN the option SHALL be
  accepted and validated, and SHALL write no INFO line and no SF7 warning.

> *Amended 2026-12-10 (r4.2, SFT6 review; owner rulings of 2026-12-10):* the third bullet's "no ADR-014
> record for a span of a disabled tracer" does **not** cover the server failure record. A disabled server
> scope keeps it, written once per failed call in the disabled span's context (the inbound parent's ids, invalid
> without one), because with the span gone it is the only trace of the failure: Go, the handler-panic record of
> `NewHTTPHandler` (design SF-D6.a note item 6); Python, the A37 SERVER record (FastAPI / ASGI, gRPC: an
> escaping exception, a 500 with a recorded exception, a gRPC server-error code; SF-D6.b note item 3); Node.js,
> the A37 server rule (instrumentation-http and -grpc SERVER spans, every instrumentation-express span) and the
> A68 path (a gRPC handler or `node:http` listener that throws). The marker named for Node.js ("marking the
> disabled span so the wrappers ... skip it") is not used: Node's A37 client rule already writes no record for a
> span that does not record, and its server rule must keep writing one, so a marker the wrappers skip would only
> remove the record the rulings keep (design SF-D6.c note of 2026-12-10, item 2). Context table, Node.js row: the
> preview.114 tarballs carry a third tracer name, `@microsoft/kiota-authentication-azure` (design SF-D6.c note,
> item 7).
>
> *Amended 2026-12-10 (r4.2, SFT7):* .NET joins the language list of the note above with nothing to keep: its server
> failure record (`ServerFailures`, ASP.NET Core) needs the server activity, and the option cannot remove the
> `Microsoft.AspNetCore` source, which the instrumentation package subscribes on the builder (warn-only, SF8), so a
> failed request keeps its server span and exactly one record (design SF-D12 note of 2026-12-10, .NET). Context table,
> .NET row: the Kiota 2.2.0 source names are confirmed in code, `Microsoft.Kiota.Http.HttpClientLibrary`,
> `Microsoft.Kiota.Abstractions` and `Microsoft.Kiota.Authentication.Azure`, and Kiota creates no meter (design SF-D6.d
> note of 2026-12-10, item 6).

### SF5 — Validation (contract R8: code values fail fast)

- Go, Python and Node.js: a value that is not a list of strings SHALL fail
  setup with an error naming the option; .NET: a null item SHALL fail host
  start through the `TelemetryOptionsValidator` path.
- .NET matching folds case with `OrdinalIgnoreCase`, as the SDK's source
  subscription does; this departs from the contract's ASCII-only case
  folding (contract design D1 row "ASCII case folding") on purpose.
- Items SHALL follow the contract list-item rules of D1 row "Disabled-metric
  patterns": trimmed with the contract trim set, blank items ignored;
  duplicates SHALL be collapsed.

### SF6 — No environment variable

- The helper SHALL NOT read any environment variable for this option
  (design SF-D3). `OTEL_CONFIG_FILE` / `OTEL_EXPERIMENTAL_CONFIG_FILE` stay
  unsupported, warned as today (A19); their `tracer_configurator` is not read.
- Python: WHEN `OTEL_PYTHON_TRACER_CONFIGURATOR` is set THEN the helper SHALL
  warn once per process that it is not honored (variable name only; design
  SF-D3), except with traces or the SDK disabled (SF4).

### SF7 — Diagnostics

- WHEN the option holds at least one pattern and traces are on THEN setup
  SHALL write one INFO line through the language's helper diagnostics
  channel listing the patterns (they come from code and are not secrets).
- The helper SHALL warn once per setup (once per diagnostics sink in .NET),
  at setup time, WHEN the option cannot take effect as configured:
  - a pattern made only of `*` characters (it disables every tracer except
    the protected ones of SF10);
  - a pattern that can match a protected name (SF10), checked at setup by
    glob intersection with the protected prefix;
  - Python: another TracerProvider is already the global (the existing
    "traces pipeline is not active" warning names the option too);
  - Node.js: the helper does not own the global tracer provider (a foreign
    provider without `replaceGlobals`);
  - .NET: an `AdditionalActivitySources` wildcard item that is not identical
    to a pattern but can match a common name with one (glob intersection),
    a pattern that can match a source of an
    instrumentation package the core or an opt-in package registers, a
    pattern that can match a protected database driver source (SF8), or a match that differs only in letter case from the
    case-sensitive reading (design SF-D6.d).
- Warning and INFO texts SHALL contain the fixed substrings of design
  SF-D8, so the fixture can assert them in every language; the .NET source
  warnings SHALL NOT contain the substrings of the `*`-only and
  protected-prefix warnings.

### SF8 — .NET: never subscribe

- WHEN a .NET pattern matches the service-name source or an exact
  `AdditionalActivitySources` item added by the application THEN the helper
  SHALL NOT call `AddSource` for it. An application wildcard item textually
  identical to a pattern (case-insensitive) SHALL also be dropped.
- WHEN `AdditionalMeters` contains `Npgsql` or `MySqlConnector`, listed by
  the SQL package or by the application, THEN that driver's source SHALL be
  protected: kept if it is subscribed, and a matching pattern warned (SF7)
  (design SF-D6.d). A driver source listed without its meter is an ordinary
  item.
- WHEN an application wildcard item is dropped THEN the protected names it
  covered SHALL stay subscribed.
- Sources an opt-in package subscribes on the provider builder (SqlClient,
  Redis, AWS) are outside the helper's list: a matching pattern SHALL only
  warn.
- The helper SHALL NOT filter .NET activities with a sampler or processor
  (design SF-D6.d).

### SF9 — Parity

- The shared fixture SHALL carry the cases of design SF-D8 (new kind
  `scope_filter`, code key `disabled_tracers`), run by the Go, Python,
  Node.js and .NET suites; a language that lags marks its cases
  `xfail:<task>` until its task lands.

### SF10 — The helper's own scopes stay enabled

- WHEN a pattern matches a tracer name starting with `StaffOps.OtelHelper.`
  (the helper's package scope convention, ADR-018 R9, applied by semconv
  task SM14) THEN the tracer SHALL stay enabled, and the helper SHALL warn at
  setup (SF7) (design SF-D11).
- After SM14, a pattern on an opt-in package's former upstream scope name
  (for example the SQL wrapper's upstream name) SHALL NOT disable that
  package's spans, which now carry the helper's name.
- .NET: the database driver sources of SF8 SHALL be protected the same way;
  sources subscribed on the provider builder are kept because the option
  cannot reach them (SF8).

## Acceptance checklist

- [ ] Parity cases of design SF-D8 pass in all four languages.
- [ ] Lab acceptance shape on k8s01 (`dev-otel-libs`), per language, with the
      real Kiota runtimes at the locked versions; Go's Kiota `http.Client`
      uses `otelhelper.NewHTTPTransport` (task SFT9):
      1. option off: at least one Kiota-scope span is exported; in Go and
         Node.js the helper's HTTP client span's parent **is** a Kiota span
         (the case the option fixes); .NET with the Kiota sources listed in
         `AdditionalActivitySources`;
      2. option on (Kiota scope patterns): no Kiota-scope span is exported
         for a request **with a body** (exercises the abstractions
         serialization span); .NET keeps the Kiota sources in
         `AdditionalActivitySources` for this run;
      3. the helper's HTTP client span's parent is the caller's active span,
         and the server span is a child of the client span through
         `traceparent`. Python passes this with the option off too (finding
         3): recorded as a regression check, not as evidence of the option;
      4. optional: a log record written inside a Kiota call carries the
         caller's span id.
- [ ] Unit coverage ≥ 90% per language holds.
- [ ] Docs (task SFT11, inside the A50 pass): root README options table,
      `CONSUMING.md`, per-language README / HOW-TO / TESTS, MkDocs library
      page, the known limitations of design "Known limitations".

## Out of scope

- An environment variable (SF6; reversal in design SF-D3).
- Reading the declarative configuration file's `tracer_configurator`, and
  the instrumentation-selection variables (`OTEL_PYTHON_DISABLED_INSTRUMENTATIONS`,
  `OTEL_NODE_ENABLED_INSTRUMENTATIONS` / `_DISABLED_`), which the helper does
  not honor today (separate decision).
- Meters and loggers (SF4; reversal in design SF-D7).
- Changing a tracer's state after setup (the spec's configurator update
  rule): the list is fixed per setup.
- Tracers an application builds on its own provider object (not the
  helper's), and .NET sources the application subscribes on its own
  `TracerProviderBuilder` outside the helper's `AddSource` list.
- Filtering by tracer version or schema URL.
