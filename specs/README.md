# Specs

Planning artefacts for `otel-libs`. Conventions and principles live in
[`../AGENTS.md`](../AGENTS.md); what shipped lives in
[`../CHANGELOG.md`](../CHANGELOG.md).

## Reading order

1. [`config-contract-v0.3/`](config-contract-v0.3/) — **active**. Cross-language
   config contract, parity harness, Go/Python fixes (Phase A), Node.js (B),
   .NET (C). [requirements](config-contract-v0.3/requirements.md) ·
   [design](config-contract-v0.3/design.md) · [tasks](config-contract-v0.3/tasks.md)
2. [`soak-simulation/`](soak-simulation/) — **active**, draft r6.2 "lean
   soak" (2026-11-23, not yet reviewed). Soak of
   the 0.3 branch for D10. *(Amended 2026-11-19, owner: the Docker Compose
   phase is dropped; Phase K on `k8s01` — demo apps in four languages, k6, a
   dedicated Collector copy — is the only phase and the D10 evidence, with
   owner-signed accepted gaps.)* *(Amended 2026-11-23, owner: lean scope —
   counts are bounds on the fixed span families; accepted gaps AG1–AG12.)*
3. [`nodejs-otel-helper/`](nodejs-otel-helper/) — **active**. Phase B: Node.js
   helper at parity on the 0.3 contract.
   [`dotnet-otel-helper/`](dotnet-otel-helper/) — **active** (reviewed r3, 2026-11-04). Phase C:
   .NET helper at parity on the 0.3 contract; C0 (`net10.0` only) last.
4. [`demo-environment/`](demo-environment/) — **draft r3.1** (2026-11-16; r1, r2,
   r3 reviewed — DE0, DE0c, DE0d; owner rulings DE0b; r3.1 spot check DE0e open). Four-language demo on `k8s01` (worker → api → gRPC
   backend, shared PostgreSQL and Redis queue) validating log/trace
   correlation, exemplars, custom metrics and ADR-014 error routes.
   [requirements](demo-environment/requirements.md) ·
   [design](demo-environment/design.md) · [tasks](demo-environment/tasks.md)
5. [`repo-tooling/`](repo-tooling/) — **active**. Hooks, spec lint,
   traceability, local verify, skills.
6. [`mongodb-instrumentation/`](mongodb-instrumentation/) — **r4.6**,
   reviewed, owner questions answered 2026-12-07 — ready for implementation. Task A61 (was A47):
   opt-in MongoDB instrumentation in all four languages, shipping in `0.3.0`
   ([ADR-018](decisions/ADR-018-0.3.0-scope-expansion.md); *amended 2026-12-04: no longer .NET parked or code after `0.3.0` final*).
   [requirements](mongodb-instrumentation/requirements.md) ·
   [design](mongodb-instrumentation/design.md) · [tasks](mongodb-instrumentation/tasks.md)
   [`messaging-instrumentation/`](messaging-instrumentation/) — **r4.2**, reviewed, owner questions answered 2026-12-07; packages implemented
   (MX0–MX15 done, the `k8s01` probe runs of 2026-12-14 scored 9.0; release plumbing MX16, 2026-12-16). Tasks A62/A63: opt-in
   Kafka and RabbitMQ, helper-owned spans in all four languages (Go `ext/otelkafka`, `ext/otelrabbitmq`; Python extras
   `[kafka]`, `[rabbitmq]`; npm `@staffops/otel-helper-kafka`, `-rabbitmq`; NuGet `StaffOps.OtelHelper.Kafka`, `.RabbitMQ`),
   with a demo leg before A66 (MQ-D25, review findings applied, to confirm at MX18; MX17–MX21 open).
   [requirements](messaging-instrumentation/requirements.md) ·
   [design](messaging-instrumentation/design.md) · [tasks](messaging-instrumentation/tasks.md)
   [`semconv-v1.45/`](semconv-v1.45/) — **r5.1** (r4.2 reviewed, owner questions answered 2026-12-07; Go part implemented, its review open). Task A64: semconv v1.43 → v1.45 for SQL/Redis/AWS and core keys,
   all of Go contrib to v0.73.0, the .NET OpenTelemetry 1.21 bump, Go A43 fix, Python DB-API drivers, MySQL on `k8s01`.
   [requirements](semconv-v1.45/requirements.md) ·
   [design](semconv-v1.45/design.md) · [tasks](semconv-v1.45/tasks.md)
   [`scope-filter/`](scope-filter/) — **r4.1**, reviewed, owner questions answered 2026-12-07 — ready for implementation. Task A65: `disabled_tracers` option (instrumentation scopes ignored, parent kept).
   [requirements](scope-filter/requirements.md) ·
   [design](scope-filter/design.md) · [tasks](scope-filter/tasks.md)
7. [`decisions/`](decisions/) — decision records (index below).
8. Shipped (historical, older user-story format; superseded wherever
   `config-contract-v0.3` differs — e.g. health paths D5, gRPC API ADR-005):
   [`metrics-exporter-contract/`](metrics-exporter-contract/) (0.1.0),
   [`go-otel-helper/`](go-otel-helper/) (0.1.0).

## Decision records

| ADR | Decision | Status |
|-----|----------|--------|
| [001](decisions/ADR-001-defer-otlp-env-to-sdk.md) | Defer OTLP exporter env handling to the SDK | Accepted |
| [002](decisions/ADR-002-parentbased-sampler.md) | Default sampler `parentbased_always_on` everywhere | Accepted |
| [003](decisions/ADR-003-environment-unset-not-local.md) | Missing environment/service name never fall back to `LOCAL`/`my-service` | Accepted |
| [004](decisions/ADR-004-phased-rollout-go-python-first.md) | Roll out Go + Python first, then Node.js, then .NET | Accepted |
| [005](decisions/ADR-005-go-1-26-floor-grpc-stats-handlers.md) | Go floor 1.26 and gRPC stats-handler API | Accepted |
| [006](decisions/ADR-006-debug-span-attribute.md) | Debug marker is the existing span attribute `debug=true`, not tracestate | Accepted |
| [007](decisions/ADR-007-keep-prometheus-in-core.md) | Keep Prometheus `/metrics` in core | Accepted |
| [008](decisions/ADR-008-shared-parity-fixture.md) | Enforce parity with a shared JSON fixture | Accepted |
| [009](decisions/ADR-009-dotnet-retarget-net10-only.md) | Retarget .NET to `net10.0` only, last step of Phase C; the 0.2.x line dual-targets (amended 2026-10-28 and 2026-11-04) | Accepted |
| [010](decisions/ADR-010-go-module-path-matches-repo.md) | Go module path matches the repository name | Accepted |
| [011](decisions/ADR-011-owner-prefixed-package-names.md) | Owner-prefixed package names in every language | Accepted |
| [012](decisions/ADR-012-node-helper-owns-env-resolution.md) | Node.js helper composes the SDK and owns env resolution (amends ADR-001) | Accepted |
| [013](decisions/ADR-013-dotnet-helper-owns-env-resolution.md) | .NET helper owns env resolution and builds its exporters with explicit values (amends ADR-001) | Accepted |
| [014](decisions/ADR-014-exception-detail-in-correlated-logs.md) | Exception detail goes to a correlated log; spans carry only the exception type | Accepted |
| [015](decisions/ADR-015-dotnet-profiles-push-to-pyroscope.md) | .NET continuous profiles push directly to Pyroscope (second exception to "everything via Collector") | Accepted |
| [016](decisions/ADR-016-application-span-failure-status.md) | Application spans: Error on a failure, Unset on success, never Ok — one rule in every language | Accepted |
| [017](decisions/ADR-017-ship-new-opt-ins-in-the-next-minor.md) | A new opt-in package ships in the next minor of its own language line; Go `ext` modules keep their own tags | Accepted |
| [018](decisions/ADR-018-0.3.0-scope-expansion.md) | Expand the 0.3.0 scope: MongoDB, Kafka, RabbitMQ, semconv v1.45, the scope-ignore option, A43 Go and A51–A53 ship in 0.3.0 in all four languages; full combined re-soak with K8a at 30 h (amends ADR-017 and design D10, 2026-12-04) | Accepted |

## Format

- Feature specs: `<feature>/requirements.md` (WHEN … THEN … SHALL, acceptance
  checklist, out of scope), `design.md` (each decision: choice, justification,
  trade-offs, when it would be wrong, **reversal action**, alternatives),
  `tasks.md` (status table, dependencies, promotion triggers for deferred work).
  Reference sections (tables, fixture formats, checklists) inside `design.md`
  are exempt from the decision format; decisions inside them are not.
- Decision records: `decisions/ADR-NNN-<imperative-title>.md` — context with
  checkable evidence (file:line, quoted errors, measured values), decision,
  rationale, consequences, when wrong, alternatives.
- No invented numbers: write `unmeasured` when a figure wasn't measured.
- Every spec set gets an independent adversarial review before commit. An
  owner decision recorded without a completed review says so explicitly
  (e.g. ADR-007).
- Corrections are recorded in the document (dated note saying what was wrong),
  never applied silently.
