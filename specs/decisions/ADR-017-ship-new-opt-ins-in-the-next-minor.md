# ADR-017: Ship a new opt-in package in the next minor of its own language line; Go `ext` modules keep their own tags

**Status**: Accepted (owner, 2026-11-30; was Proposed) | **Date**: 2026-11-30 (r3) | **Deciders**: repo owner (rulings 2026-11-30, recorded under Owner rulings). Written for task A47 ([`../mongodb-instrumentation/`](../mongodb-instrumentation/design.md) MG-D1). Adversarial review rounds 1 and 2 done 2026-11-30 (`spec-refuter`, `observability`, task MT1): corrections below; no blocking or high finding left.

> *Corrected 2026-11-30 (review round 1, r2):* (1) r1 said option (d)
> needs "no change to `ci.yml` or the release skill" beyond a package name:
> false — the Go `ext` lists are hard-coded in `ci.yml` and
> `testing/verify.sh`, Go `ext` modules have no coverage gate, MongoDB tests
> need a service, and a `go/ext/*` tag triggers no workflow (see
> Consequences). (2) r1 said Go needs no core release because `0.3.0`
> carries `internal/exclog`: that surface records only a Go `error`
> (`go/internal/exclog/exclog.go:73-136`), and a MongoDB write error arrives
> in a succeeded reply without one — either the ext synthesizes an error or
> the core gains an additive API (a newer core tag). (3) r1's Go numbering
> contradicted itself and the existing practice (ext tags have mirrored the
> core version exactly). (4) "A published version's files cannot change" is
> repo policy, not a platform fact (GitHub Release assets can be replaced).
> (5) The file was renamed to an imperative title (was
> `ADR-017-opt-in-package-versioning.md`). (6) The reversal action now names
> the one-way steps.
>
> *Amended 2026-11-30 (owner rulings):* Proposed → Accepted with the four
> answers under Owner rulings; Consequences point to task MT10 for the
> `go/**` trigger.
>
> *Corrected 2026-11-30 (review round 2):* Consequences missed the Python
> latest-leg install change and the coverage gate on legs without the extra.
>
> *Amended 2026-12-04 (owner, ADR-018):* the 0.3.0 scope grows
> ([ADR-018](ADR-018-0.3.0-scope-expansion.md), rulings R1, R2, R6): MongoDB
> ships in `0.3.0` in **all four languages** (.NET unparked), and two new
> opt-ins, **Kafka** and **RabbitMQ**, ship in `0.3.0` in all four languages.
> Option (d) and owner rulings 1 and 3 stand; ruling 2 and ruling 4's
> `.github/` line change (dated notes under Owner rulings), and the
> Consequences' "none before `0.3.0` final" no longer holds for MongoDB,
> Kafka and RabbitMQ (dated note there). Kafka and RabbitMQ follow the same
> release mechanics as MongoDB: one Go `ext` module per package (first tag
> cut with the core `0.3.0`, mirrored numbering), Python extras of the one
> distribution, npm packages in lockstep with the core set, .NET packages in
> the `dotnet/vX` set. Package names are fixed by
> `specs/messaging-instrumentation/` and
> [`../mongodb-instrumentation/`](../mongodb-instrumentation/design.md).
> Not yet reviewed (ADR-018 status).

## Context

Owner question, 2026-11-30, on task A47: *why would an opt-in sub-library
need a new version of the helper?* The answer differs per language because
the ecosystems package opt-ins differently (tree checked 2026-11-30):

| Language | How opt-ins ship | Coupling to the core | Release mechanics |
|---|---|---|---|
| Go | Separate modules `go/ext/{otelaws,otelredis,otelsql}`, own `go.mod`, tag `go/ext/<m>/vX` (`.claude/skills/release/SKILL.md:15`) | `otelaws`, `otelredis` do not require the core module; `otelsql` requires it for `internal/exclog` (`go/ext/otelsql/go.mod`, replace `=> ../..`; compatibility step `ci.yml:89-110`, otelsql only) | The module proxy reads the tag. CI triggers only on `v*`, `dotnet/v*`, `nodejs/v*` (`ci.yml:8`); a `go/*` tag runs nothing, and the Go parity gate runs only on the joint `v*` tag (`ci.yml:30-36`) |
| Python | Extras of the **one** distribution `staffops-otel-helper` (`python/pyproject.toml:35-39`); code in `staffops_otel_helper/ext/*.py` using private core modules (`_db_status.py`, `_failure.py`) | Same wheel: a new extra changes the distribution's metadata | `v*` tag → `publish-python-release` checks the tag against `pyproject.toml` and uploads one wheel + sdist to the GitHub Release (`ci.yml:936-975`); not on PyPI. Repo policy: a released version is never rebuilt |
| Node.js | Separate npm packages `@staffops/otel-helper-{sql,redis,aws,pino,winston}` | Exact core peer pin (`nodejs/ci/version.mjs:3-7`); imports of core `internal/*` (e.g. `otel-helper-aws/src/internal/aws-instrumentation.ts:14-15`) | `nodejs/vX` → the six packages at one version (`nodejs/README.md:14`); `version.mjs check` and `verify-sums` require exactly six tarballs |
| .NET | Separate NuGet packages `StaffOps.OtelHelper.{AWS,Redis,Sql,Profiling}` | `ProjectReference` to the core; `Profiling` uses core internals (`StaffOps.OtelHelper.csproj:18`) | `dotnet/vX` → exactly five packages at the tag version (`ci.yml` `publish-dotnet-release`) |

For MongoDB:

- **Go**: a new module `go/ext/otelmongo` with its own tag. It needs a core
  release only if it uses the core's correlated-record path and that path
  must grow (correction 2 above: write errors carry no Go `error`). Whether
  synthesizing an error inside the ext is acceptable is a MongoDB design
  question (MG-D5); if not, the core tag comes first, as for `otelsql`.
- **Python**: a new extra is part of the core wheel, so it ships in a new
  `staffops-otel-helper` version (repo policy: a released version is never
  rebuilt).
- **Node.js**: npm would accept a new package name at an existing version,
  but the repo rule (one version, exact peer, exactly-N tarballs) and the use
  of core `internal/*` make it ship with a new version of the whole set.
- **.NET**: parked for MongoDB (A47); the same lockstep reasoning applies.

Versions already diverge per language (ADR-004).

## Options

### (a) Current scheme, unwritten

New opt-in = new version of that language line; Go ext tagged on its own.
Install UX simplest (`pip install "staffops-otel-helper[mongo]"`; one npm
version). Python matched-pair bounds (`python/pyproject.toml:12-15`, design
D9.a) stay in one file. Parity unaffected. Cost: a user who never uses
MongoDB sees a new core version without a core change.

### (b) Independent versions per opt-in package (Node.js, .NET)

Each opt-in versions and tags on its own. Needs a **public, frozen**
extension surface (today: `@staffops/otel-helper/internal/*`, no promise),
new tag families and publish jobs, a rewritten `version.mjs`, per-package
CHANGELOG sections; the parity fixture runs the workspace, so a published
combination may never have been tested together.

### (c) Python opt-ins as separate distributions

`staffops-otel-helper-mongo` plus a compatibility extra. Worse install UX
while Python ships only on GitHub Releases (a second wheel URL); duplicated
matched-pair bounds that must move with the core's (the D9.a failure the
bounds prevent); the extra still lives in the core metadata, so adding it
still needs one core release; private core modules become a
cross-distribution API; a second build and tag family in `ci.yml`.

### (d) Hybrid — per ecosystem, the coupling that exists

- **Go**: independent module tags (existing practice). The **version number
  mirrors the core version it is released with** (existing practice:
  `go/ext/otelsql/v0.3.0-rc.2` with `go/v0.3.0-rc.2`). A new module is
  first tagged together with a core release and takes its number; it does
  not ship between core versions under a number the core has not used
  (owner ruling 3, 2026-11-30; independent numbering from `v0.1.0` was the
  rejected alternative).
- **Python**: extras (a); adding `[mongo]` is a **minor** release of
  `staffops-otel-helper`.
- **Node.js / .NET**: lockstep (a); the new package joins the set in the next
  minor of that language line.
- Reopen (b) when the extension surface is public and frozen; reopen (c)
  when Python is published to PyPI and opt-in-only fixes force core releases
  more than once a quarter.

## Decision

**(d) Hybrid.** Answer to the owner: only Go can ship MongoDB without a new
version of something else, because Go opt-ins are separate modules — but
Go needs a core tag first if the correlated-record API must grow, and under
the existing mirrored numbering its first tag is cut with a core release
(owner ruling 3 keeps the mirrored numbering). In
Python the extra is part of the core wheel; in Node.js (and .NET) the
opt-ins share the core's internal surface and ship as one set. There, a new
opt-in is a **minor** release of that language line only: no cross-language
bump, no contract change (ADR-004).

## Rationale

1. It follows the coupling that exists; (b) and (c) need a public extension
   API first.
2. Python matched-pair bounds stay in one place.
3. SemVer: a new feature is a minor.

## Consequences

Real changes when MongoDB ships (none before `0.3.0` final):

> *Amended 2026-12-04 (owner, ADR-018):* "none before `0.3.0` final" no
> longer holds: MongoDB, Kafka and RabbitMQ all ship in `0.3.0`, so every
> change below lands **before** `0.3.0` final, once per new package — three
> Go ext modules in the hard-coded `ci.yml` and `testing/verify.sh` loops,
> the Go ext coverage gate and core-compatibility step where a module
> requires the core, service containers for MongoDB, Kafka and RabbitMQ
> (the `PARITY_REQUIRE_*` switches per the feature specs), three Python
> extras (each out of `all` if its contrib floor sits above the lower
> leg's pins, as for `[mongo]`), the Node.js set from six to nine packages
> (`ci/version.mjs`, `verify-sums`, `check-pack.mjs`, the publish lists),
> the .NET set from five to eight packages (`publish-dotnet-release`), and
> the release skill's tag table and package lists. The `go/**` trigger
> (MT10) is in the same scope. Exact package counts follow the names the
> specs fix.

- **`ci.yml`**: add `ext/otelmongo` to the hard-coded Go ext loops (build/vet/
  test `ci.yml:83`, govulncheck `:115`); a coverage gate for Go ext modules
  (none today, `:77-88`; MG7 needs 90 %); the core-compatibility step
  (today otelsql only, `:89-110`) for `otelmongo` if it requires the core; a
  MongoDB service container for the Go, Python (latest leg) and Node.js jobs;
  `PARITY_REQUIRE_MONGO` (design MG-D8); `-mongo` in the Node.js publish
  lists.
- **Go-only release**: a `go/ext/otelmongo/v*` tag triggers no workflow
  today (`ci.yml:8`). Owner ruling 4: add `go/**` tags to the CI trigger with
  a release gate (Go and Go-ext tests, ext coverage gate, core-compatibility
  step for the tagged module, `PARITY_RELEASE` for the Go statuses) — task
  MT10 of the MongoDB spec.
- **`testing/verify.sh`**: add the module to the `go-ext` step list (`:85`).
- **Release skill**: tag table row (`SKILL.md:15`), the Go-ext order rule
  (core tag first when required), the Node.js package list.
- **Node.js tooling**: `ci/version.mjs` package list and `verify-sums` count
  (six → seven), `check-pack.mjs` README.
- **Python**: `[mongo]` stays **out of `all`** (`ci.yml:266` installs
  `.[dev,all]` on every leg, and the lower leg pins
  `opentelemetry-instrumentation==0.63b0`, `python/ci/lower.txt:8`, below the
  extra's floor). The **latest leg** installs `.[dev,all,mongo]` (pymongo
  added to its test dependencies); because every leg runs
  `--cov-fail-under=90` with no omit (`ci.yml:269-275`), the lower legs omit
  `ext/mongo.py` from coverage, or the gate is measured on the latest leg
  only (MongoDB design owner question Q10).
- **Docs**: `CONSUMING.md` and the root README matrix per language when it
  ships; CHANGELOG entry per language release.

## When this would be wrong

- MongoDB fixes are needed faster than the core cadence: reopen (b)/(c).
- Python moves to PyPI.
- The core's internal surface becomes stable and documented.

**Reversal action:** (d) → (a) needs nothing (it is (a) plus written Go
practice). (d) → (b)/(c): spec a public extension surface, add tag families
and publish jobs, update `version.mjs` and the release skill, supersede this
ADR. **One-way steps** that no reversal undoes: a published Go module tag
(the proxy keeps it; only `retract` in a later version), a claimed npm name
(`@staffops/otel-helper-mongo`, and a published npm version cannot be
reused), a GitHub Release published to consumers.

## Alternatives considered

Options (a)–(c). (a) unwritten leaves the Go numbering and "minor of that line
only" implicit; (b) and (c) were rejected for their prerequisites.

## Owner rulings (2026-11-30)

1. **Option (d), hybrid: accepted.**
2. **Python**: a new opt-in ships as a **minor** release (`0.4.0` for
   `[mongo]`); a patch was the rejected alternative.
   *Amended 2026-12-04 (owner, ADR-018 R1, R2):* `[mongo]`, and the new
   Kafka and RabbitMQ extras, ship in **`0.3.0`** (itself a minor over the
   released `0.2.x` lines), not `0.4.0`. The minor rule stands for opt-ins
   added after `0.3.0`.
3. **Go**: ext modules **mirror the core version** (existing practice; a new
   module's first tag is cut with a core release); independent SemVer from
   `v0.1.0` was rejected.
4. **Go-only tags**: add `go/**` tags to the CI trigger **with a release
   gate**, instead of a manual `verify.sh --release` rule (MongoDB spec task
   MT10; `.github/` unchanged until then).
   *Amended 2026-12-04 (owner, ADR-018):* MT10 and the other `.github/`
   changes listed under Consequences land **before `0.3.0` final**, with
   tasks A61–A63 of the config contract (MongoDB, Kafka, RabbitMQ), because
   their Go ext modules are first tagged with the core `0.3.0`.

The adversarial review (rounds 1, 2 and the r3 spot check, 2026-11-30) was
completed before the rulings.
