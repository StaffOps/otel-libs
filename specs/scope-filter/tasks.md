# Disabled tracers (instrumentation-scope filter) — tasks

**Status**: r4.1 — reviewed, owner questions answered 2026-12-07 — ready for implementation. Spec:
[requirements](requirements.md), [design](design.md). Contract task A65
(owner ruling R11, [ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md)):
ships in `0.3.0`, all four languages, before the A66 final validation.
Each code task follows the AGENTS.md change loop (Docker builds, ≥ 90%
coverage, a `CHANGELOG.md` Unreleased entry in the same change); docs last.

> *Status 2026-12-10 (SFT0, SFT3):* both implemented on the work branch, review open (the change
> loop's independent validation and `code-review` have not run). See the two rows and the design
> SF-D8 note of the same date.

> *Hand-off from semconv SM14, 2026-12-09 (implemented on the work branch, review open; semconv
> design SV-D11 r13 note).* What SFT4–SFT7 can rely on for the cross-spec case (H4, X1) and for the
> protected prefix (SF-D10, SF-D11):
>
> 1. **Emitted names.** Go, Python and Node.js opt-in spans now start on tracers named
>    `StaffOps.OtelHelper.Sql`, `StaffOps.OtelHelper.Redis` or `StaffOps.OtelHelper.AWS` (version: the
>    helper package version), requested from the provider the helper received, so the global
>    provider, and the filter installed there, sees the new name. .NET is unchanged: the native
>    sources `Npgsql`, `MySqlConnector`, `OpenTelemetry.Instrumentation.SqlClient`,
>    `OpenTelemetry.Instrumentation.StackExchangeRedis`, `AWSSDK.<Service>` (semconv Q9 table), so
>    SFT7's protected-driver rule stays as written.
> 2. **Former upstream names** for the "a pattern on the former upstream SQL scope name has no
>    effect" tests: Go `github.com/XSAM/otelsql` (also `github.com/redis/go-redis/extra/redisotel`,
>    `go.opentelemetry.io/contrib/instrumentation/github.com/aws/aws-sdk-go-v2/otelaws`); Python
>    `opentelemetry.instrumentation.sqlalchemy` (raw drivers: contrib's dbapi tracer names;
>    `opentelemetry.instrumentation.redis`, `opentelemetry.instrumentation.botocore[.<service>]`);
>    Node.js `@opentelemetry/instrumentation-pg`, `-mysql2` (`-redis`, `-ioredis`, `-aws-sdk`).
>    A pattern on these still disables an application's own instrumentation of the same library,
>    outside the helper's functions, which keeps the upstream name.
> 3. **Seams for the tests.** Go: each ext module exports `ScopeName` and `Version`; the wrappers
>    are `dbTracerProvider` (`ext/otelsql/spans.go`), `sanitizingProvider` (`ext/otelredis/redis.go`),
>    `errorSanitizingProvider` (`ext/otelaws/aws.go`), each calling `otel.GetTracerProvider()` per
>    `Open` / `Instrument`. Python: `staffops_otel_helper/_scope.py` (`SQL`, `REDIS`, `AWS`,
>    `version()`, `rescoped_get_tracer`); the wrappers call the provider they were built with
>    (`trace.get_tracer_provider()` at instrument time) with the new name, which is what SFT5's
>    "SV-D11 then filter" test checks. Node.js: the core registry (`contrib.ts`) wraps the provider
>    passed to `setTracerProvider` innermost (`rescopedTracerProvider` in `db.ts`), so the
>    forwarding provider's matcher (SFT6) sees the new name; a tracer obtained before setup is the
>    contrib's own and is re-bound by `setTracerProvider`.
> 4. **Not affected:** meters and loggers (SF requirement "traces only"); the helper's default tracer
>    names (`otel-helper`, `staffops_otel_helper`, .NET service name) did not change.
> 5. *Corrected 2026-12-09 (SM14 code review), item 3:* the Python seams are `_scope.get_tracer`,
>    `_scope.get_meter` and `_scope.RescopedMeterProvider` (there is no `rescoped_get_tracer`). The Go
>    re-scoping seam is `rescopedTracerProvider` / `rescopedMeterProvider` in `go/ext/*/scope.go`,
>    innermost under `dbTracerProvider` (`ext/otelsql/sql.go:173`), `sanitizingProvider`
>    (`ext/otelredis/redis.go:158`) and `errorSanitizingProvider` (`ext/otelaws/aws.go:205`). The Node.js
>    seam is `rescopedTracerProvider` in `nodejs/packages/otel-helper/src/internal/scope.ts`, applied by
>    `contrib.ts`.

> *Amended 2026-12-07 (r4.1):* SFT1 and SFT2 are done; Q1–Q8 are answered as
> recommended, so no task changes for them. SFT4 follows A67's final rule
> ("the parent's provider unless it is a no-op one"), under which a disabled
> span needs no recognition when the provider is chosen.

> *Corrected 2026-12-07 (review round 3, r4):* SFT4 depends on contract task
> A67; SFT7 drops the registry and the `InternalsVisibleTo` entries, protects
> the drivers by `AdditionalMeters`, uses core constants for the warn-only
> names and gains the `Npgsql`-without-SQL-package and explicit-failure tests;
> SFT11 documents `SDKTracerProvider()`.

> *Corrected 2026-12-05 (review round 2, r3):* SFT3 drops the vacuous
> failure-record case and adds the Python-only configurator case; SFT4–SFT6
> gain the failure-record unit tests (marker in Go `internal/scopefilter`,
> Node.js `WeakSet`), the explicit-failure-API tests and the former
> upstream scope-name test; SFT4 drops the re-`Setup` warning, exports
> `SDKTracerProvider()`, honors `WithNewRoot()` and must not regress the
> remote-parent HTTP client span (separate contract task); SFT6 the
> delegate-slot plumbing; SFT7 the internal registry and `InternalsVisibleTo`
> entries.

> *Corrected 2026-12-04 (review round 1, r2):* the Go, Python and Node.js
> code tasks now depend on semconv task SM14 (scopes re-named to
> `StaffOps.OtelHelper.<Package>`, [`../semconv-v1.45/tasks.md`](../semconv-v1.45/tasks.md));
> SFT3 gains the span and meter readers, `subscribe` default and the
> accepted letter-case differences; SFT4 gains `Unwrap()`, the
> `redactingTracer` check and the re-setup warning; SFT5 the fresh
> non-recording span and the wrapper order; SFT7 case-insensitive matching
> and the protected opt-in sources; SFT9 the corrected lab shape.

| Task | Description | Depends on | Requirement | Status |
|---|---|---|---|---|
| SFT1 | Adversarial review of the spec set (`spec-refuter` + `observability`/`dev`): re-check every upstream line in design "Upstream facts"; write the next revision with dated correction notes | — | all | ✅ 2026-12-07: round 1 done 2026-12-04 (r2; citations corrected), rounds 2 (r3) and 3 (r4) done 2026-12-05; dispositions below; r4 reviewed 2026-12-07, confirmation finding M-3 applied (SF-D6.d). The .NET Kiota source names stay unconfirmed until SFT7, as planned |
| SFT2 | Owner decisions on design Q1–Q8; fold the answers into the next revision | SFT1 | SF1, SF6, SF10 | ✅ 2026-12-07 (all answered, r4.1) |
| SFT0 | Add the `SF` prefix to `tools/trace_matrix.py` `ID_PATTERN` and its tests, in the same change as the first code task (SFT3), with `tools/trace-allow.txt` entries for `SF` ids not yet cited, removed as tests cite them | SFT2 | SF9 | ✅ 2026-12-10 (code-review approved with changes; its three MEDIUM and the LOW items fixed and re-reviewed, no BLOCKING/HIGH/MEDIUM left; legs Go, Python 3.13 latest, Node.js 24, .NET; lower legs run in CI). Implemented on the work branch. `ID_PATTERN` gains `SF` (`tools/trace_matrix.py`), tests in the new `tools/tests/test_trace_matrix_sf.py` (fake ids SF91…, so the file cites no real requirement); `tools/trace-allow.txt` lists SF1–SF8 and SF10 (owner tasks SFT4–SFT7); SF9 is cited by the `off_*` twins and the four schema tests |
| SFT3 | Parity (design SF-D8): `scope_filter` kind in `parity/README.md` and the four validators (Go, Python, Node.js, .NET); code key `disabled_tracers` in the four adapters (Go nil vs empty); span reader (Go via `SDKTracerProvider()`) and meter reader per driver, each seam recorded; `subscribe` default `true`; `child_parent` value `not_recorded`; the cases of SF-D8 with their `off_*` twins, statuses `xfail:SFT4` (Go), `xfail:SFT5` (Python), `xfail:SFT6` (Node.js), `xfail:SFT7` (.NET); the three accepted differences (letter case twice, `skip:python-only-variable`) recorded in `parity/README.md`; the `parity-case` skill | SFT0 | SF9 | ✅ 2026-12-10 (code-review approved with changes; its three MEDIUM and the LOW items fixed and re-reviewed, no BLOCKING/HIGH/MEDIUM left; legs Go, Python 3.13 latest, Node.js 24, .NET; lower legs run in CI). Implemented on the work branch. 31 cases (21 with the code key, 9 `off_*` twins, 1 environment-only Python case; corrected 2026-12-10 after review: the first count said 19 with the key for 18, before three review cases were added); fixture 404 → 435 cases. Every case with the key is `xfail:SFT4` / `SFT5` / `SFT6` / `SFT7` (20 in Go, Node.js and .NET, 21 in Python with the configurator case; 9 pass and 2 accepted-difference skips per language, Python 1), because each adapter reports a setup error naming the task while its API is missing (design SF-D8 note of 2026-12-10, owner ruling of the same date); the `off_*` twins pass in all four. Seams in `parity/README.md`. Review fixes 2026-12-10: the `parity-case` skill updated; the three recorded skips are rows of D-JS14 and D-NET15 |
| SFT4 | Go (SF-D6.a, SF-D12): `WithDisabledTracers([]string)` / `Options.DisabledTracers`; D1 list-item rules; `scopeFilterProvider` (embedded types) with `Unwrap()` and `ForceFlush`, exported `SDKTracerProvider()`; `disabledTracer` honoring `WithNewRoot()`; `disabledSpan` in `go/internal/scopefilter` (its `TracerProvider()` returns the filter, `IsDisabled`); installed only for a non-empty list; `redactingTracer.Start` checks the matcher first, on top of the A67 fix (the parent's provider unless it is a no-op one, so a disabled parent gives the filter), whose tests stay green; `exclog` skips disabled spans; protected prefix with setup-time glob-intersection warning (SF-D11); INFO line and warnings via the package `slog` logger; type-asserting tests moved to `SDKTracerProvider()`; tests: helper HTTP client span recorded under a disabled span through `NewHTTPTransport` with and without an SDK parent, otelhttp scope listed, tracer obtained before `Setup`, remote and no parent, `WithNewRoot()`, log bridge and exemplar span ids, `exclog` around a disabled tracer writes no record (off twin writes one), `WithSpan` / `RecordFailure` with a disabled tracer write a record with the parent's ids, a pattern on the former upstream SQL scope name leaves the re-scoped SQL spans recorded, empty list installs `*sdktrace.TracerProvider` unchanged | SFT3, SM14, A67 | SF1–SF7, SF10 | ✅ 2026-12-10 (code-review: request changes, then APPROVE after the fixes; mutation runs catch each rule; owner ruling on the panic record; the whole-feature refutation stays with SFT8): implemented on the work branch, review open at the time (the change loop's independent validation and `code-review` have not run; SFT8). Legs Go 1.26 and 1.27 (`go-tests`, ext otelsql/otelredis/mysqltest) and ext/otelaws green, coverage 98.8 %; the 20 Go `scope_filter` cases flipped from `xfail:SFT4` to `pass`. Additions and corrections in design SF-D6.a note of the same date (`Shutdown` forwarded, `NewHTTPHandler` checks the filter too, `applyFailure` leaves the HTTP server metric unmarked) |
| SFT5 | Python (SF-D6.b, SF-D12): `disabled_tracers` field and validation; `HelperTracerProvider.get_tracer` returns `_DisabledTracer` (fresh `NonRecordingSpan(parent context)`, `ProxyTracer` positional arguments accepted, shared with semconv SV-D8 item 4) before the A37 wrap; own glob matcher and glob intersection (no `fnmatch`); protected prefix; test that SM14's re-scoping wrappers call the global with the re-scoped name (SV-D11 then filter); `OTEL_PYTHON_TRACER_CONFIGURATOR` warning (silent with traces off); INFO line and warnings on `staffops_otel_helper` loggers, the foreign-global warning names the option; tests on the lower SDK leg (1.42) and the latest: module-level `ProxyTracer` obtained before setup, `start_as_current_span` / `use_span` / `set_span_in_context` children, non-recording (remote) parent not patched by the DB / gRPC wrappers, `httpx` client span parent, log record ids, `httpx` / gRPC contrib scope listed writes no A37 record (off twin writes one), the explicit failure API with a disabled tracer writes a record with the parent's ids, former upstream SQL scope name has no effect | SFT3, SM14 | SF1–SF7, SF10 | ✅ 2026-12-10 (code-review approved with changes, then all fixes confirmed by mutation; owner ruling on the server record; the whole-feature refutation stays with SFT8): implemented on the work branch, review open at the time (the change loop's independent validation and `code-review` have not run). The 21 Python `xfail:SFT5` statuses of the `scope_filter` cases are `pass` (latest leg 1.46.1 / 0.67b1 on Python 3.13, lower leg 1.42.0 / 0.63b0 on Python 3.10); unit tests in `python/tests/test_sft5_scope_filter.py`. The checklist item "`httpx` / gRPC contrib scope listed writes no A37 record (off twin writes one)" is replaced by the owner ruling of 2026-12-10 (SFT5 review; design SF-D6.b note of 2026-12-10, item 3): Python keeps the whole A37 SERVER failure record when the scope is disabled (an escaping exception, a 500 with a recorded exception, a gRPC server-error code); httpx writes no record in either run. Review approved with changes the same day; fixes M1, L2–L5 applied (design SF-D6.b note item 4). *Note 2026-12-10 (SFT4 review):* `tools/trace_matrix.py` now shows SF1–SF7 and SF10 as covered by the Go tests alone (their allow-list entries are gone); this language's coverage of them is tracked by its `xfail:SFT<n>` parity statuses, which must flip to `pass`, and by the unit tests this row lists. Also check the handler-panic exception of design SF-D12 (owner ruling of the same date). |
| SFT6 | Node.js (SF-D6.c, SF-D12): `disabledTracers` option and validation; `setMatcher()` beside `setDelegate()` in `forwardTo` (undo restores the matcher; `getDelegate()` unchanged for `releaseDelegate`; reset clears both); `{delegate, matcher}` state object as the `Derived` key; disabled tracer (`NOOP_TRACER` behavior) marking its spans in a `WeakSet` that `detailTracer` / `applyExceptionDetail` skip; protected prefix and glob intersection; diagnostics-sink lines, foreign-global warning; check that Kiota preview.114 creates no meter or OTel logger; tests incl. tracer obtained before setup, re-setup with another list and the same delegate, failed setup restores the previous matcher, undici/http client span parent, `@opentelemetry/instrumentation-undici` listed writes no A37 record (off twin writes one), the explicit failure API with a disabled tracer writes a record with the parent's ids, former upstream SQL scope name has no effect | SFT4, SFT5, SM14 | SF1–SF7, SF10 | ✅ 2026-12-10 (code-review approved with suggestions, all fixes re-reviewed and confirmed by mutation (K13, K16); the 22.15.0 leg after the fixes runs in CI): implemented on the work branch, review open at the time ( the whole-feature refutation stays with SFT8). Legs Node.js 24 and 22.15.0 (`node-tests`) green, core coverage 99.03 % lines on Node 24; the 20 Node.js `xfail:SFT6` statuses of the `scope_filter` cases are `pass`; unit tests in `nodejs/packages/otel-helper/test/scope-filter.test.cjs`, each rule caught by a mutation run. Departures and clarifications in design SF-D6.c note of the same date: no `WeakSet` marker (Node's A37 client rule writes no record, and the server records are kept by the owner principle of SF-D12, which a marker would remove), so the checklist item "`@opentelemetry/instrumentation-undici` listed writes no A37 record (off twin writes one)" is replaced by "undici writes none in either run" plus server-record tests (express, http, gRPC, a throwing `node:http` listener); the reset path does not clear the matcher (it discards the forwarders). Kiota preview.114 creates no meter and no OTel logger (note item 7); it has a third tracer name, `@microsoft/kiota-authentication-azure`. *Note 2026-12-10 (SFT4 review):* `tools/trace_matrix.py` now shows SF1–SF7 and SF10 as covered by the Go tests alone (their allow-list entries are gone); this language's coverage of them is tracked by its `xfail:SFT<n>` parity statuses, which must flip to `pass`, and by the unit tests this row lists. Also check the handler-panic exception of design SF-D12 (owner ruling of the same date). |
| SFT7 | .NET (SF-D6.d, SF-D12): `DisabledTracers` option (`List<string>?`) and validator; `OrdinalIgnoreCase` matcher and glob intersection (the ASCII-folding exception recorded in the contract D1 row by SFT10); filtered `AddSource` list (service name, exact and identical-wildcard application items); protected drivers = `DbMetricViews.Drivers` present in the resolved `AdditionalMeters`; protected names re-subscribed when an identical wildcard item is dropped; no registry, no new `InternalsVisibleTo`; warn-only for intersecting non-identical wildcard items, instrumentation-package sources (exact names at 1.20.1 listed), upstream-subscribed opt-in sources (SqlClient, Redis, AWS, from the core constants) and case-only matches of helper-added names; confirm the Kiota source names in code and that Kiota creates no meter; tests: `HttpClient` activity parent with a subscribed-then-disabled Kiota-named source, root and remote parents, pattern `Npgsql` with the SQL package keeps the source recorded and warns, metrics on and off; without the SQL package, `Npgsql` listed by the application as source and meter is kept and warned, and as source only is disabled (`StartActivity` returns null, `Activity.Current` unchanged); wildcard item `*` with pattern `*` keeps a protected driver; `WithSpan` / `WithSpanAsync` on a disabled source write the record with the parent's ids and leave the parent unmarked; `RecordFailure(e, null)` and `RecordFailure(e)` there mark the parent ERROR and write one record; the .NET source warnings do not contain the SF-D8 `star_only` substrings | SFT6 | SF1–SF8, SF10 | ✅ *Closed 2026-12-10:* first executed in CI run 48592804159: everything passed except the HttpClient parent test, whose expected traceparent hard-coded flags `01` while .NET 10 sends `03` (sampled + W3C random trace id); the test now uses the CLIENT activity's flags and asserts the sampled bit. The remote mutation list in the report stays for SFT8.  2026-12-10: implemented on the work branch, **not yet executed** (owner ruling of 2026-12-10: no local containers; the full suite runs first in GitHub CI after the commit, fix forward). `TelemetryOptions.DisabledTracers`, validator, `Tracing/DisabledTracers.cs` (matcher, intersection, plan, diagnostics), `TracerSetup` uses the plan; unit tests in `dotnet/StaffOps.OtelHelper.Tests/DisabledTracersTests.cs`; the 20 .NET `xfail:SFT7` statuses are `pass` (no `xfail:SFT*` left in the fixture); SF8 removed from `tools/trace-allow.txt`. Kiota 2.2.0 source names confirmed in code, no meter; server failure record unchanged (the server source is warn-only): design SF-D6.d and SF-D12 notes of 2026-12-10. The row's "exact names at 1.20.1" (corrected 2026-12-10: 1.21.0, design SF-D6.d note item 5). Review (read-only, 2026-12-10): approved with suggestions, all applied the same day (SDK wildcard-regex clause in SF-D6.d note item 2, multi-character case tests, the restored-prefix sentence, the meter off twin, direct parity mapping). Review, mutation runs and the MySqlConnector 3.0.0 leg are still open. *Note 2026-12-10 (SFT4 review):* `tools/trace_matrix.py` now shows SF1–SF7 and SF10 as covered by the Go tests alone (their allow-list entries are gone); this language's coverage of them is tracked by its `xfail:SFT<n>` parity statuses, which must flip to `pass`, and by the unit tests this row lists. Also check the handler-panic exception of design SF-D12 (owner ruling of the same date). |
| SFT8 | Independent validation of SFT4–SFT7: `observability` agent (spec, SF3 parent semantics, no orphan in Tempo) and `dev` agent (reproduce, idioms) try to refute; then `code-review` on the diff | SFT7 | all | ☐ |
| SFT9 | k8s01 validation (`dev-otel-libs`): the acceptance shape of requirements per language with real Kiota clients at the locked versions (Go's Kiota `http.Client` on `otelhelper.NewHTTPTransport`; .NET keeps the Kiota sources in `AdditionalActivitySources` in both runs): (1) option off, a Kiota-scope span exported, and in Go and Node.js the HTTP client span's parent is a Kiota span; (2) option on, none exported for a request with a body; (3) the HTTP client span's parent is the caller's active span and the server span is its child via `traceparent` (Python: regression check, holds with the option off); (4) optional log-record span id; observability reviewer scores per language; report in this spec | SFT8 | acceptance checklist | ☐ |
| SFT10 | Contract bookkeeping: contract design D1 row "Disabled tracers" (option, grammar, .NET case rule and its ASCII-folding exception, no env var, the Python `OTEL_PYTHON_TRACER_CONFIGURATOR` warning, protected prefix, per-language limits); A65 status; root README "Known emitted-telemetry gaps" rows for the limitations of design "Known limitations"; CHANGELOG migration note on former upstream scope names | SFT9 | SF1–SF10 | ☐ |
| SFT11 | Docs (last, inside the A50 pass): root README options table, `CONSUMING.md`, per-language README / HOW-TO (a Kiota example; Go `SDKTracerProvider()`; .NET `RecordFailure` under a disabled source) / TESTS, Node.js core package README, MkDocs library page and `docs/site/reference/`, `specs/README.md` reading-order entry | SFT10 | acceptance checklist | ☐ |

Effort (dev review, 2026-12-04): about 11–12 developer-days for SFT3–SFT7;
an estimate, not a measurement.

## Review round 1 dispositions (2026-12-04)

| Finding | Disposition | Where in r2 |
|---|---|---|
| H1 .NET `on_*` cases pass with no implementation | Applied: `subscribe` default `true`, `off_*` twin per `on_*` case | design SF-D8 |
| H2 protection protects nothing today; test-3 justification wrong; `otel-helper` | Applied: sentence dropped, code tasks depend on SM14 (SF-D10), `otel-helper` folded into Q7 (recommend unprotected) | requirements correction 1, SF10; design SF-D10, SF-D11, Q7 |
| H3 Go pre-`Setup` tracers bind once | Applied: limitation row, warning on re-`Setup` with another list, unit test | requirements SF7; design SF-D6.a, Known limitations; SFT4 |
| M1 Go `redactingTracer` bypass | Applied: matcher checked first in `redactingTracer.Start`, test | design SF-D6.a; SFT4 |
| M2 .NET subscription case-insensitive | Applied: .NET matches case-insensitively, case-only mismatch warned, parity accepted difference | requirements SF2, SF7; design SF-D4, SF-D6.d, SF-D8 |
| M3 .NET broad wildcards only warned | Applied: warn only when glob intersection is non-empty; `*` reach documented | design SF-D4, SF-D6.d |
| M4 blank items; Go variadic; "same shape" | Applied: blanks ignored (D1 rule), Go slice, .NET `List<string>?` like `HealthPaths`, claim fixed | requirements SF1, SF5; design SF-D2 |
| M5 `OTEL_PYTHON_TRACER_CONFIGURATOR` and instrumentation-selection variables | Applied: upstream-facts row, Python warns once; selection variables listed in SF-D3 alternatives and out of scope (the helper honors neither today) | requirements SF6, Out of scope; design SF-D3 |
| M6 failure records differ | Applied: no record from a disabled tracer, filter before wrappers, parity case | requirements SF4; design SF-D12, SF-D8 `on_error_no_record` |
| M7 parity snapshot underspecified | Applied: evaluation order with `other`, injection point, anchoring, `/`, explicit context, meter, fixed substrings, `["*"]` pinned | design SF-D8, SF-D9 |
| M8 lab test | Applied: Python regression note, off-run Kiota-parent check in Go/Node.js, .NET sources kept, Go transport, "child of", optional log check | requirements acceptance checklist; SFT9 |
| LOW SF3 in .NET | Applied: `null`, `Activity.Current` unchanged | requirements SF3 |
| LOW Node.js exemplar | Applied: Node.js excluded from the exemplar clause | requirements SF3 |
| LOW traces-off behavior | Applied: accepted, silent; `resolve` case | requirements SF4; design SF-D8 |
| LOW Python re-setup wording | Applied: traces stay off after re-setup | design SF-D6.b, Known limitations |
| LOW static protected-prefix check | Applied: setup-time glob intersection | design SF-D9, SF-D11 |
| LOW citation nits (CFG lines, `go.mod:11`, order, "a few days", Kiota .NET names) | Applied: CFG ranges split, `go.mod:11` added, SF-D10 before SF-D11, period unmeasured, .NET names marked unconfirmed | design header, facts table |
| Node.js Kiota preview.114 checkable now | Applied: names verified in the locked tarballs | design KTS; requirements Context |
| F-H1 Go parity harness type-asserts the global | Applied: `Unwrap()` and `ForceFlush` now (Q6, recommended, owner to confirm) | design SF-D6.a, Q6; SFT4 |
| F-H2 .NET DB listener and opt-in sources | Applied: opt-in sources protected (kept, warned), declared to the core | requirements SF8, SF10; design SF-D6.d |
| F-M1 `otel-helper` default scope | Applied: Q7 with recommendation | design SF-D11, Q7 |
| F-M2 (= H1) | Applied with H1 | — |
| F-M3 SM14 dependency | Applied | SF-D10; SFT4–SFT6 |
| F-M4 Python `NoOpTracer` returns the parent object | Applied: fresh `NonRecordingSpan` helper tracer | design SF-D6.b; SFT5 |
| F-M5 Go warning timing | Applied: setup-time check for all languages | design SF-D9 |
| F-L1 .NET `DisabledMetrics` is a string | Applied: rationale fixed | design SF-D2 |
| F-L2 Python prefix | Applied: assertions on the substring after the prefix | design SF-D8 |
| F-L3 Node.js cache key | Applied | design SF-D6.c |
| F-L4 Go set-once (= H3) | Applied with H3 | — |
| X2 share the non-recording helper with SV-D8 | Applied | design SF-D6.b |
| X3 Python order: re-scope then filter | Applied, with a test | design SF-D6.b; SFT5 |
| Effort estimate | Recorded as an estimate | above |

No finding was rejected.

## Review round 2 dispositions (2026-12-05)

| Finding | Disposition | Where in r3 |
|---|---|---|
| HIGH-1 "filter before every record-writing wrapper" false in Node.js and Go; parity case vacuous | Applied: SF4 / SF-D12 rewritten per language (Python decides before A37; Node.js `WeakSet` marker skipped by the A37 detail wrapper; Go `internal/scopefilter` marker checked by `exclog`; .NET no activity); parity case removed, replaced by unit tests on real record paths with off twins | requirements SF4; design SF-D12, SF-D8; SFT4–SFT6 |
| MEDIUM-1 Go `WithSpan` / `RecordFailure` always write a record | Applied: SF4 scoped to instrumentation wrappers; explicit failure APIs keep writing a record correlated to the parent, unit test per language | requirements SF4; design SF-D12; SFT4–SFT6 |
| MEDIUM-2 Go re-`Setup` warning undetectable; limitation row misleading | Applied: warning dropped (reason recorded), limitation reworded as pre-existing binding to the first provider | requirements SF7; design SF-D6.a, Known limitations |
| MEDIUM-3 semconv hands over the former-upstream-name case | Applied: unit test in SFT4–SFT6, requirement in SF10, Known-limitations row, CHANGELOG note; the optional warning declined (Q8, list drift) | requirements SF10; design Known limitations, Q8 |
| MEDIUM-4 .NET declaration mechanism missing | Applied: internal `ProtectedActivitySources` registry, `InternalsVisibleTo` for `.Sql`, `.Redis`, `.AWS` (Profiling precedent); upstream-subscribed opt-in sources warn-only; `Npgsql` test | requirements SF8; design SF-D6.d; SFT7 |
| MEDIUM-5 Node.js matcher through the delegate slot | Applied: `setMatcher()` beside `setDelegate()`, undo and reset, `getDelegate()` unchanged, state object as cache key | design SF-D6.c; SFT6 |
| MEDIUM-6 Go `Unwrap()` on an unexported type | Applied: exported `SDKTracerProvider()`, `Unwrap()` kept for the documented interface assertion; Q6 updated | design SF-D6.a, Q6 |
| MEDIUM-7 implementability notes | Applied: embedded types (Go), positional arguments (Python), glob intersection (.NET, SF-D4); SF-D12 per HIGH-1 | design SF-D6.a, SF-D6.b |
| LOW-1 `star_only` undefined child; protected warning | Applied: `not_recorded` value, both warning counts pinned | design SF-D8 |
| LOW-2 Go `WithNewRoot()` | Applied: honored (empty context, as Node.js `root: true`), test | requirements SF3; design SF-D6.a; SFT4 |
| LOW-3 .NET case-only warning reach; non-ASCII folding | Applied: reach stated, exception to ASCII-only folding recorded | requirements SF5; design SF-D6.d; SFT10 |
| LOW-4 Python configurator warning | Applied: `resolve` case (other languages `skip:python-only-variable`), D1 row in SFT10, silent with traces off | requirements SF6; design SF-D8; SFT10 |
| LOW-5 `setup.ts` path | Applied: full path cited | design |
| LOW-6 Go remote-parent HTTP client span drop (existing bug) | Out of this spec, as instructed: a separate contract task (coordinator); SFT4 must not regress it and recognizes the disabled span in the same function | design SF-D6.a "Must not regress"; SFT4 |

No finding was rejected.

## Promotion triggers (deferred work)

- **Environment variable** (design SF-D3 reversal): a consumer needs to
  disable a scope per environment or without a release.
- **Meters / loggers** (SF-D7 reversal): a consumer needs a whole meter scope
  dropped.
- **SDK configurators** (SF-D6 reversals): the Go, Node.js or .NET SDK ships a
  tracer configurator, or Python makes its configurator public → switch that
  language's mechanism, keep the behavior and the fixture.

## Review round 3 dispositions (2026-12-07)

Findings of 2026-12-05 on r3 (no BLOCKING or HIGH).

| Finding | Disposition | Where in r4 |
|---|---|---|
| M-A .NET protection follows the wrong set; warn-only names have no source; internal API across packages | Applied, simpler than proposed: a driver is protected when its meter is in `AdditionalMeters`, which covers every case where the recorder is leased and the SQL package with metrics off. Warn-only names are constants the core already has. Registry and `InternalsVisibleTo` entries dropped, so there is no cross-package internal API for the `>=` floor to break. `Npgsql` tests without the SQL package added | requirements SF7, SF8, SF10; design SF-D6.d, SF-D11; SFT7 |
| M-B .NET `RecordFailure` marks the parent under a disabled source | Applied as a recorded difference; the fallback is kept (null is the documented default argument). `WithSpan` is not affected (`ActivitySourceExtensions.cs:228-243`) | requirements SF4; design SF-D12, Known limitations; SFT7 |
| LOW `SDKTracerProvider()` in SF-D8 | Applied, also in SF-D6.a and SFT11 | design SF-D6.a, SF-D8 |
| LOW cite A67, order SFT4 after it | Applied | design SF-D6.a; SFT4 |
| LOW own substrings for the .NET source warnings | Applied: three new substrings | requirements SF7; design SF-D8; SFT7 |

No finding was rejected.
