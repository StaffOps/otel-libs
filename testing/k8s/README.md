# Kubernetes test tooling (`testing/k8s/`)

Runs the helpers on a real cluster and checks what reached the backends. The
Compose e2e (`testing/e2e/`) proves the wire format against a Collector on one
machine; this directory adds what only Kubernetes shows: the node-local OTel
agent, `k8sattributes` enrichment, pod identity and the service graph (built by
the gateway Collector's `service_graph` connector). It also carries the soak
Phase K on `k8s01` ([`specs/soak-simulation/`](../../specs/soak-simulation/);
[below](#soak-phase-k)), whose results are in
[`specs/soak-simulation/reports/`](../../specs/soak-simulation/reports/README.md).

| File | What it does |
|---|---|
| `build-images.sh` | Builds and pushes the four smoke images (`otel-libs-smoke-<lang>`) |
| `build-examples.sh` | Builds and pushes the twelve example images (`otel-libs-example-<lang>-<app>`) |
| `smoke-jobs.sh` | One Job per language x {grpc, http}; `apply [--verify]`, `delete`, `render` |
| `examples/examples.sh` | The example apps as Deployments; `apply`, `delete`, `render` |
| `build-demo.sh` | Builds and pushes the twelve demo images (`otel-libs-demo-<lang>-<app>`, tag from `demo/demo-tag.sh`); `MIN_FREE_GB` disk guard, exit 4 when the registry refuses authentication (specs/demo-environment DE4) |
| `demo/demo.sh` | The demo environment: shared PostgreSQL + Redis and the worker/api/backend apps per language; `apply [--lang <lang> \| --all]` (K-D2 pre-flight + FailedScheduling watch), `scale --lang <lang> <n> \| --all <n>` (demo apps only), `delete --lang <lang> \| --all`, `render`; env overrides through `DEMO_ENV_FILE` ([below](#demo-env-overrides-and-scale-de13)) (DE2, DE4, DE13) |
| `build-fakeotlp.sh` | Builds and pushes the test-only OTLP receiver `otel-libs-fakeotlp` from `testing/fakeotlp` of HEAD (tag: newest commit that touched it), the soak's hung (`--hang`) and redirect (`/parity-redirect-c/`) sinks; prints the digest to record; `PUSH=0` builds into the builder cache only; same `MIN_FREE_GB` guard and exit codes as `build-demo.sh` (specs/soak-simulation K-hang) |
| `verify.py` | Read-only checks in Tempo, Loki and Prometheus; `smoke --run <id>`, `examples`, `demo --run <id>` (demo checks a–g against `demo/expected.json`, `--dry-run` = pre-flight only; specs/demo-environment DE-D11); `mysql --run <id>` (the MySQL probe cells against `mysql/expected.json`, `mysqlprobe.py`; specs/semconv-v1.45 SM11); `mongo --run <id>` (the MongoDB probe cells against `mongo/expected.json`, `mongoprobe.py`; specs/mongodb-instrumentation MT7, MT9e); `messaging --run <id>` (the Kafka/RabbitMQ probe cells against `messaging/expected.json`, `messagingprobe.py`; specs/messaging-instrumentation MX15); the soak modes `platform --run <id>` (K1, `soakplatform.py`) and `soak <passive\|gate\|count\|shut\|identity\|labels\|cal\|extras\|report> --run <id>` (K-count, `soakcount.py`; `extras`, the K8b service-graph, canary, SR9 orphan, SR10 and severity checks, `soakextras.py`; `identity` and `labels`, K3 and K5, `soakident.py`; [below](#soak-phase-k)) |
| `build-mysqlprobe.sh` | Builds and pushes the five MySQL probe images (`otel-libs-mysqlprobe-{go,python,node,dotnet26,dotnet30}`, tag = short HEAD sha); one at a time, `MIN_FREE_GB` (5) guard measured with `DF_IMAGE` (`postgres:17.11-alpine`, never pulled), exit 4 when the registry refuses authentication (specs/semconv-v1.45 SM11) |
| `mysql/probe.sh` | The MySQL probe: MySQL 8.4.11 by digest on emptyDir and one Job per variant; `render`, `apply-db`, `run` (waves of `MAX_PARALLEL` ≤ 3, default 2), `delete-jobs`, `delete` ([below](#mysql-probe-sm11)) |
| `build-mongoprobe.sh` | Builds and pushes the four MongoDB probe images (`otel-libs-mongoprobe-{go,python,node,dotnet}`, tag = short HEAD sha); one at a time, same `MIN_FREE_GB` (5) guard and exit codes as `build-mysqlprobe.sh` (specs/mongodb-instrumentation MT7, MT9e) |
| `mongo/probe.sh` | The MongoDB probe: per leg (`rs1` one member, `rs3` three members in one pod) a replica set of mongo 8.0.40 by digest on emptyDir and one Job per language, one at a time; `render`, `legs`, `up`, `run`, `down`, `delete-jobs`, `delete` ([below](#mongodb-probe-mt7)) |
| `build-messagingprobe.sh` | Builds and pushes the four messaging probe images (`otel-libs-mqprobe-{go,python,node,dotnet}`, tag = short HEAD sha; the Go image holds `kafkaprobe` and `rabbitmqprobe`); one at a time, same `MIN_FREE_GB` (5) guard and exit codes as `build-mongoprobe.sh` (specs/messaging-instrumentation MX15) |
| `messaging/probe.sh` | The Kafka and RabbitMQ probe: one single-node Kafka (KRaft) and one RabbitMQ by digest on emptyDir, and one Job (one pod, four containers) per leg, one at a time; `render`, `all`, `up`, `run`, `queues`, `down`, `delete-jobs` ([below](#messaging-probe-mx15)) |
| `soak/` | The soak run loop `soak.py` (modes `run`, `cal`, `shut`, the trap, `cleanup`), its guards and k6 script generator ([`soak/README.md`](soak/README.md)) |
| `images/<lang>.Dockerfile` | Smoke images; `images/python-smoke.py` is the Python smoke program |

## Prerequisites

- A kube context (default `k8s01`) that can read the test namespace and use the
  service proxy of the backends: `kubectl get --raw
  /api/v1/namespaces/monitoring/services/<svc>:<port>/proxy/...`.
- The test namespace (default `dev-otel-libs`). Nothing here creates it.
- An OTel agent reachable at
  `otel-agent-collector.opentelemetry.svc.cluster.local:4317` (gRPC) and `:4318`
  (HTTP), with `k8sattributes` and pipelines to Tempo, Loki and Prometheus.
- Backends in namespace `monitoring`: `tempo:3200`, `loki:3100`,
  `kps-prometheus:9090`. The service-graph series
  (`traces_service_graph_request_total`, labels `client`, `server`, `failed`,
  `connection_type`, `client_k8s_cluster_name`) come from the gateway
  Collector's `service_graph` connector, written to Prometheus; Tempo runs no
  `metrics_generator`. `verify.py` takes
  `BACKENDS_NAMESPACE`, `TEMPO`, `LOKI` and `PROMETHEUS` to point elsewhere.
- Docker with a buildx builder (default name `multiarch`:
  `docker buildx create --name multiarch`) and a login to the registry for the
  push: `docker login harbor.staffops.space`. The cluster pulls anonymously, so
  the registry project must allow anonymous pull; no pull secret is used.
- `python3` on the host only to run `verify.py` (standard library; it shells out
  to `kubectl`). Everything else runs in Docker.

## Build the images

Both build scripts export the **committed HEAD** with `git archive`: uncommitted
work never lands in an image. Commit first, or the image shows the previous
commit. The one exception is `testing/k8s/images/` itself, which
`build-images.sh` copies from the working tree.

```bash
testing/k8s/build-images.sh              # go python node dotnet
testing/k8s/build-images.sh python       # one language
testing/k8s/build-examples.sh            # all twelve example apps
testing/k8s/build-examples.sh go python/api
testing/k8s/build-fakeotlp.sh            # the soak's hung/redirect sink; prints the digest
PUSH=0 testing/k8s/build-fakeotlp.sh     # build check only, nothing pushed
```

Images are `linux/amd64` only (the test node), tagged with the short HEAD sha
and `latest`: `harbor.staffops.space/development/otel-libs-smoke-<lang>` and
`.../otel-libs-example-<lang>-<app>`. `TAG`, `REGISTRY` and `BUILDER` override
the defaults. `build-examples.sh` stops when the local Docker daemon has less
than `MIN_FREE_GB` (3) free: the .NET and Node.js builds are large. The probe
measures the local daemon's disk, not a remote or `docker-container` buildx
builder's storage.

`smoke-jobs.sh` and `examples.sh` default `TAG` to the short HEAD sha too, so
they run the images built from the current commit; after a new commit, build
again or pass `TAG=latest` (or an older sha). Both print the tag they applied.

## Smoke Jobs

Each Job runs one smoke program once: span `e2e-smoke-span`, counter
`e2e.smoke.runs`, WARN log `e2e-smoke-log` inside the span. Service
`e2e-<lang>-k8s-<combo>`, configured only with standard OTel variables
(`OTEL_EXPORTER_OTLP_ENDPOINT`, `_PROTOCOL`, `OTEL_SERVICE_NAME`,
`OTEL_RESOURCE_ATTRIBUTES` with `otel_libs.run=<run>`,
`OTEL_METRIC_EXPORT_INTERVAL=1000`).

```bash
RUN=r2 testing/k8s/smoke-jobs.sh apply              # 8 Jobs, prints run=r2
RUN=r2 testing/k8s/smoke-jobs.sh apply --verify     # also waits and verifies (or VERIFY=1)
LANGS="go python" RUN=r3 testing/k8s/smoke-jobs.sh apply
testing/k8s/smoke-jobs.sh render                    # print the manifests only
testing/k8s/smoke-jobs.sh delete                    # every e2e-smoke Job
```

`--verify` polls the run's Jobs every 5 s until all succeeded, one failed
(it stops there) or `WAIT_TIMEOUT` seconds (300) passed, sleeps `VERIFY_DELAY`
(30 s) for ingestion, runs `verify.py smoke --run $RUN` over the last hour and
exits non-zero when a Job did not succeed or a check failed. `LANGS` and `RUN`
(lowercase letters, digits, `-`) are validated before anything is applied.
Without it `apply` behaves as before. Jobs clean themselves up 24 h after they
finish (`ttlSecondsAfterFinished`).

Every smoke program exits 1 when its telemetry did not leave. The Python SDK
reports a refused or unreachable export only in its log —
`shutdown_telemetry()` and the providers' `force_flush()` still succeed
(measured, grpc and http/protobuf, against a closed port) — so
`python-smoke.py` counts ERROR records on the `opentelemetry.exporter.otlp`
loggers and exits 1 when there is one. Retries of transient errors log at
WARNING and do not count. Measured 2026-11-15: exit 0 against a Collector,
exit 1 against `http://127.0.0.1:9` for both protocols. This detection is
verified by hand, not in CI: `testing/k8s/images/check-python-refused.sh`
builds the image locally (or runs `IMAGE=...`) and asserts exit 1 against a
closed port for both protocols. It depends on the SDK's exporter logger names;
if upstream renames them, a refused export exits 0 again. The image in the
registry on 2026-11-15 predates this check: rebuild it (`build-images.sh
python`) to get it.

## Example apps

```bash
testing/k8s/examples/examples.sh apply                    # compact layout, all four languages
LANGS="go python" testing/k8s/examples/examples.sh apply  # a subset
LAYOUT=split testing/k8s/examples/examples.sh apply       # one pod per app
testing/k8s/examples/examples.sh render
LANGS=dotnet testing/k8s/examples/examples.sh delete      # by the otel-libs/lang label
```

Wiring comes from the examples' own code: Python, Node.js and .NET run
`process --HTTP--> api --gRPC--> backend`, the process driving traffic. Go runs
`api --HTTP--> backend` and a standalone process; the Go process has no client,
so a `curl` container calls `go-api` every 15 s (`/health` included, which must
produce no span).

### The pod limit and the compact layout

The test node runs at its 110-pod limit with about two pods free, so twelve app
pods do not fit. `LAYOUT=compact` (the default) puts each language's apps in one
Deployment as containers of one pod, wired over `127.0.0.1`: five pods
(`go-stack`, `go-process` — it listens on `:8080` like `go-api` — `python-stack`,
`node-stack`, `dotnet-stack`). Even five may not fit next to the smoke Jobs.
Rotate languages: delete one, apply the next.

```bash
LANGS="go python" testing/k8s/examples/examples.sh delete
LANGS="node dotnet" testing/k8s/examples/examples.sh apply
```

`verify.py examples` checks current traffic only (the last `--fresh` minutes),
so run it for the languages deployed right now, once per rotation:
`--langs node,dotnet`, then `--langs go,python` after rotating. A language that
is not running fails.

## Demo env overrides and scale (DE13)

The soak reuses the demo as its workload
([`specs/demo-environment/design.md`](../../specs/demo-environment/design.md)
DE-D7, amendments 2026-11-19 and 2026-11-23). `demo.sh apply` and `render`
read an optional env file, `DEMO_ENV_FILE`:

```text
# <lang>/<app> NAME=VALUE — `*` for either part; comment and blank lines skipped
*/* OTEL_EXPORTER_OTLP_ENDPOINT=http://soak-otlp.dev-otel-libs.svc.cluster.local:4317
*/worker DEMO_INTERVAL_SECONDS=10800
*/* DEMO_RESTART_NONCE=20261123t1200
python/api OTEL_EXPORTER_OTLP_HEADERS=x-canary=<token>
```

```bash
DEMO_ENV_FILE=testing/k8s/soak/runs/<run>/demo.env testing/k8s/demo/demo.sh render   # *_HEADERS shown as <set>
DEMO_ENV_FILE=testing/k8s/soak/runs/<run>/demo.env testing/k8s/demo/demo.sh apply --all
testing/k8s/demo/demo.sh scale --lang go 0     # the go worker, api and backend to 0 replicas
testing/k8s/demo/demo.sh scale --all 1         # every language in LANGS back to 1
```

| Rule | Behavior |
|---|---|
| Replace or add | A line replaces the value of a variable the app already sets, in the same position, or adds a new variable after the defaults. Two lines that set one name for the same app (wildcards included) are an error, so the `env` list never holds a name twice |
| Allow-list | Names `OTEL_*` and `DEMO_*` only. Denied: `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` (the identity the soak checks read), `DEMO_PG_*`, `DEMO_REDIS_*` and `DEMO_*_PASSWORD_FILE` (the DE-D13 credential wiring) |
| Values | Any text without `"`, `\` or a control character (an empty value is allowed: OTel treats it as unset) |
| Errors | A malformed, denied or duplicate line, an unknown language or app, or a missing file exits 2 with the line number and the name, never the value, before any `kubectl` or `docker` call |
| Masking | `render` prints every `*_HEADERS` value as `<set>`; `apply` sends the real value |
| Forced roll | `DEMO_RESTART_NONCE` is an allowed name the apps ignore: a new value changes the pod template, so `apply` rolls the Deployments (`Recreate`) |
| No file | Without `DEMO_ENV_FILE` (or with an empty or comment-only file) the manifests are byte-identical to the hook-less ones (`demo/fixtures/render-default.yaml`) |
| Other commands | `delete` and `scale` ignore `DEMO_ENV_FILE` |
| Restore | `DEMO_RESTORE=1` (with `apply --lang/--all` or `scale` only) puts already-running apps back without the hook's values and skips the K-D2 capacity pre-flight (the apps already hold their requests); it refuses `DEMO_ENV_FILE` and refuses when any app Deployment of those languages is not applied; `apply` also refuses a target that runs another image tag than `TAG` or has replicas 0, and `scale` refuses an `n` above the current replicas of every target (a scale-up runs the normal pre-flight); the rollout and the FailedScheduling watch still run. Used by the soak trap (`testing/k8s/soak/`) |

`scale --lang <lang> <n>` or `scale --all <n>` (LANGS) sets the replicas of the
demo app Deployments (selector `otel-libs/lang in (...)`, so PostgreSQL and
Redis are never scaled), with `n` from 0 to 999. It refuses when one of the
apps is not applied. For `n` > 0 it runs the K-D2 pre-flight on `n` times the
apps' requests (running app pods are counted again: conservative), then the
rollout and FailedScheduling watch of `apply`; for `n` = 0 it runs no
pre-flight and waits for the pods to go. A later `apply` sets the replicas
back to 1: the apps are applied with `--force-conflicts`, because `kubectl
scale` leaves `.spec.replicas` owned by the `kubectl` field manager and a
plain server-side apply would fail with a conflict. The demo's own checks
(`verify.py demo`) assume the default 5 s worker interval: a run with
overrides is not a DE-D11 run.

## Verify

```bash
python3 -I testing/k8s/verify.py smoke --run r2
python3 -I testing/k8s/verify.py --langs node,dotnet examples
python3 -I testing/k8s/verify.py --langs go,python --fresh 15 examples
python3 -I testing/k8s/verify.py demo --run "$RUN" --dry-run          # pre-flight only
python3 -I testing/k8s/verify.py demo --run "$RUN" --window 15m --settle 2m
python3 -I testing/k8s/verify.py platform --run "$RUN" \
  --fakeotlp-image harbor.staffops.space/development/otel-libs-fakeotlp:<tag>@sha256:<digest>
```

After a soak run's trap restores the demo, every demo pod is new: the
end-of-window `verify.py demo` (default `--window 15m --settle 2m`) cannot run
before restore end + 60 s startup grace + 15 min + 2 min (DE-D11). The trap
prints that time (`trap: end-of-window verify.py demo: not before <ISO time>
(DE-D11 startup grace)`) and does not run the check
([`soak/README.md`](soak/README.md#the-trap-exit-int-term-hup)).

`platform` (specs/soak-simulation K1, r6.2; code in `soakplatform.py`) is the
soak's platform snapshot and entry gate, read-only apart from one `kubectl
exec` per demo container that reads `/proc/1/comm` and `/proc/1/cmdline`
(`--skip-exec` drops it). It prints one PASS / FAIL / NA line per item: the
Collector CRs and `soak-agent` ConfigMap, Prometheus `spec.otlp` and PVC,
roll-list pods, node, namespace labels, Tempo and Loki limits, the K8a runtime
metric names, the copy's `exported_instance` label, the Tempo selectors, PID 1
per demo container, the mesh and platform guard (a)–(h) and the sentinels over
`--lookback` (30m). INFO lines give the `--baseline` (24h) read of every
sentinel and guard counter — when each was last noisy, and from when a clean
24 h baseline (counters clean, no roll-list container start) is readable —
and the node reading from `--floor-window` (1h): a minimum below the initial
K-D13 floors (2 GiB, 15 %, 10 %) is a FAIL, and the floors stay the initial
ones until K-cal measures the run's footprint (rule in K-D13, dated
2026-11-23). The PVC item notes that the 20Gi capacity differs from the 60Gi
request: tracked, not an outage risk (local-path does not enforce PVC
capacity; the TSDB lives on the node root fs, bounded by `retentionSize`).
Raw reads reach `BORN_GRACE` + one scrape before their window, so a counter
series with no sample before the window's start was born in it and counts.
Guard (a) tolerates pods in transition (deleting, a container not running
yet, a container start or Ready transition, or a Running exit, within 60 s;
a pod of the previous read that is gone), which may not be in ztunnel's
scraped count yet; a series born in a window that has a sample in the hour
before its start only had a scrape gap and is reset-unknown (an error item),
not an increase; guard (g) skips Terminating pods and judges the
run's languages; a roll-list container that is not running fails (d,e). Guard (h) and the copy's
sentinels without a success sibling are NA until the apps export to the copy;
`--expect-copy` makes them required. Every shared-job query carries
`cluster="k8s01"`. Files go to `testing/k8s/soak/runs/<run>/` (git-ignored):
`snapshot.json` (read by later soak tasks), `baseline.json`,
`edges-report-only.json` and `crs/` (credentials stripped; a file the secret
scan flags is not written). Exit `0` every item PASS or NA, `1` any FAIL,
`2` usage errors.

`demo` (specs/demo-environment DE-D11) checks the window `[now − settle − W,
now − settle]` against `testing/k8s/demo/expected.json` and prints one line per
language × cell plus a matrix. Exit codes: `0` every cell PASS, XFAIL (all
problems match the cell's `reason` list) or NA; `1` any FAIL, XPASS,
UNEXPECTED or BLOCKED (exemplar storage absent, or the window starts less than
60 s after the youngest app pod start); `2` usage errors (`--settle` under
120 s, a bad `expected.json`). `--dry-run` exits `1` only when the pre-flight
is BLOCKED. Service-graph edges carry no run label: check e scopes them by
service name only.
The cells (a–g), the pre-flight lines and how to read XFAIL / NA are listed
in [`demo/README.md`](../../demo/README.md#check-a-run-verifypy-demo). Details
of the checks that are easy to misread (DE11, 2026-11-27): `b.db_client` wants
the exemplar on the DB CLIENT span itself (`db.system.name`, or the legacy
`db.system`), so Go and .NET
are `xfail:A43` (their exemplar sits on the parent span); `d.http` on
`unhandled` counts the ERROR records on the api SERVER span and the framework
spans below it (Python and Node.js 1, Go 0, .NET 1, the Kestrel record);
`c` fails without a finite `le` bucket; a server-side sentinel search of check
g that returns exactly its limit (1000) is printed as capped — not a problem
by itself, since each of those traces already holds a hit; every listed root
trace is scanned (there is no poll-root sample: the workers never trace the
XREADGROUP poll). The pre-flight BLOCKs when a demo Deployment sets
`OTEL_METRICS_EXEMPLAR_FILTER` (it reads env names only; `envFrom` sources are
named, not read). The service-graph INFO lines print the connector's dropped
spans — `0 (series absent, gateway job up)` when the counter does not exist —
and the gateway-wide expired-edge share
(`otelcol_connector_servicegraph_expired_edges` / `_total_edges` over W).
The tally line counts the pre-flight BLOCKED lines next to the cells
(`verify demo: …; pre-flight BLOCKED 1; FAIL`). A backend request that fails in
transport (the API server unreachable, a reset connection, a TLS handshake or
i/o timeout, kubectl's 60 s timeout) is tried up to three times, 1 s and 3 s
apart; an HTTP error answer (`Error from server …`) is never retried. In a hard
API-server outage a run therefore takes up to about three times longer to fail.

Options before the mode: `--context` (`KUBE_CONTEXT`, `k8s01`), `--namespace`
(`NAMESPACE`, `dev-otel-libs`), `--since` (smoke look-back window, `6h`),
`--fresh` (examples: minutes of current traffic, `10`), `--langs`.
Every query goes through the API server's service proxy: read-only, no
port-forward. One `PASS`/`FAIL` line per check, a summary, exit 1 on any FAIL.

`smoke --run <id>`, per service `e2e-<lang>-k8s-<combo>` (four checks):

| Check | Passes when |
|---|---|
| trace | Tempo has a trace of that run rooted at `e2e-smoke-span` |
| k8s resource | its resource has `k8s.namespace.name` = the namespace and a `k8s.pod.name` |
| log | Loki has the `e2e-smoke-log` line of that run, on the same trace_id (Tempo drops leading zeros from trace ids, the comparison ignores them) |
| metric | Prometheus has `e2e_smoke_runs_total` for the service from that run's pod (`smoke-<lang>-<combo>-<run>-*`; `otel_libs.run` is not a metric label) |

`examples`, per language, over the last `--fresh` minutes:

| Check | Passes when |
|---|---|
| edge process -> api, api -> backend | `increase(traces_service_graph_request_total{failed="false"}[<fresh>m]) > 0` for the edge, instant query (Go: api -> backend only) |
| log -> trace | one sampled log line of the language's examples, newer than `--fresh`, has a trace_id Tempo resolves |

Lines whose trace flags have the sampled bit clear are skipped: they carry the
trace_id of a span that was never recorded (see below).

## MySQL probe (SM11)

[specs/semconv-v1.45](../../specs/semconv-v1.45/) design SV-D9: one MySQL and one short Job per
client, outside the demo (its PostgreSQL stays the soak baseline). Every probe runs five statements
under a root span `mysql.probe`, one `mysql.probe.step` span (`probe.step`) each: `create`, a
parameterized `insert` and `select`, `duplicate` (1062) and `syntax` (a parameterized 1064). Variants
(service `mysql-probe-<variant>`): `go` (go-sql-driver/mysql through `ext/otelsql`, no
`interpolateParams`), `python-pymysql`, `python-mysqlclient`, `python-sqlalchemy` (over PyMySQL,
`pool_pre_ping=True`), `node` (mysql2, `execute`), `dotnet-mc26` and `dotnet-mc30` (MySqlConnector 2.6.2
and 3.0.0). The images are built from the committed HEAD.

```bash
testing/k8s/build-mysqlprobe.sh                 # go python node dotnet26 dotnet30, one at a time
testing/k8s/build-mysqlprobe.sh go python       # a subset
testing/k8s/mysql/probe.sh render               # manifests, <generated> for the secret values
testing/k8s/mysql/probe.sh apply-db             # Secret (only when absent), MySQL, Service; waits
RUN=sm11a testing/k8s/mysql/probe.sh run        # the Jobs, two at a time; exit 1 when one failed
python3 -I testing/k8s/verify.py mysql --run sm11a   # >= 3 min after the run ends (see below)
testing/k8s/mysql/probe.sh delete-jobs          # keep MySQL for a rerun
testing/k8s/mysql/probe.sh delete               # Jobs, MySQL, Service and Secret
```

MySQL runs as uid 999 with a read-only root file system, `performance_schema`, the binary log and the
X protocol off and a 32 MiB buffer pool (requests 50m / 192Mi). The passwords are generated with
`openssl rand -hex 24` into the Secret `probe-mysql-auth` and mounted as files; nothing prints them.
The Service listens on 3307 (not MySQL's default) so `server.port` must be on every span. Each Job
requests at most 25m / 128Mi.

`verify.py mysql` cells per variant: `span` (attributes, name = `db.query.summary`, scope
`StaffOps.OtelHelper.Sql`, .NET `MySqlConnector`), `per_call` (one DB CLIENT span per statement, none
outside the steps), `failure` (ERROR, empty description, `error.type` and `db.response.status_code` =
1062 / 1064, type-only exception event), `record` (one correlated Loki ERROR record per failure),
`histogram` (one point per statement, no `db_operation_name`), `exemplar` (resolves to a DB CLIENT span;
Node.js n/a) and `edge` (a `connection_type="database"` service-graph edge). Start it at least 3 minutes after the last Job finished: the
window ends `--settle` (2 min) before now and the service-graph connector flushes every 60 s, so an
earlier start missed the newest variants' edges (run `sm11a`, 2026-12-10). Since then the histogram,
exemplar and edge cells of a variant use a window ending at least 150 s after its newest root span, and are
BLOCKED ("verified too early") when that is still in the future. `span` also checks that `server.port` is an
OTLP int. Tempo is read through the
soak's guard: sequential, at most 10 reads per minute. Options: `--variants`, `--window` (30m),
`--settle` (2m), `--expected`, `--min-interval` (6 s).

## MongoDB probe (MT7)

[specs/mongodb-instrumentation](../../specs/mongodb-instrumentation/) design MG-D8, tasks MT7 and
MT9e: the four MongoDB packages (`go/ext/otelmongo`, the Python `[mongo]` extra,
`@staffops/otel-helper-mongo`, `StaffOps.OtelHelper.Mongo`) against a real replica set on k8s01,
outside the demo. Two legs, one after the other:

| Leg | Replica set | Connection string of the probes |
|---|---|---|
| `rs1` | one member, one pod | `mongodb://m.probe-mongo-rs1:27017/?replicaSet=rs1` |
| `rs3` | three members, **one pod** with three `mongod` containers (27017, 27018, 27019) | `mongodb://m.probe-mongo-rs3:27017,m.probe-mongo-rs3:27018,m.probe-mongo-rs3:27019/?replicaSet=rs3` |

Each member is `m.probe-mongo-<leg>:<port>`, the pod's own name in a headless Service
(`hostname: m`, `subdomain`, `publishNotReadyAddresses`), so every `mongod` finds itself in the
replica-set configuration without hairpin traffic. `mongod` runs directly (not the image's
entrypoint) as uid 999 with a read-only root file system, `--setParameter enableTestCommands=1`
(for the `failCommand` failpoints), a 256 MiB cache and its data on emptyDir (requests 25m / 192Mi
per member). There is **no authentication**: a test-only database that lives for one leg and holds
nothing but probe documents. `up` initiates the replica set with `mongosh` in the first container
(`kubectl exec`) and waits for a primary (and, on `rs3`, two secondaries).

**Pods.** At most **two** exist at a time: the leg's replica-set pod (one pod also on `rs3`) and one
probe Job pod. The Jobs run one at a time (the failpoints are per server) and each finished Job is
deleted (`KEEP_JOBS=1` keeps them; their log is printed when one fails); `legs` takes down a leg
before it brings up the next, and `up` refuses while the other leg's replica set exists.

Every probe (service `mongo-probe-<lang>-<leg>`, appName the same, database `otelmongo_probe`,
collection `items_<lang>`) makes one trace: root `mongo.probe`, a `mongo.probe.step` span
(`probe.step`) per step and a `mongo.probe.control` span (`probe.control`) per failpoint command,
which runs on `admin` through the same instrumented client. Steps, in order: `seed` (deleteMany,
insertMany of 5), `find` (one batch), `cursor` (batch size 2: find and two getMore), `retry_find`
(failpoint code 6 once, the retry succeeds), `failpoint_error` (code 2), `duplicate_insert` and
`duplicate_bulk` (11000; an ordered `[insert, update, insert]` bulk), `transaction` (insert, update,
commit), `abort`, `change_stream` (idle `PROBE_IDLE_SECONDS`, 10, with `maxAwaitTimeMS` 1000),
`cancelled_find` (a blocked find cancelled after 200 ms), `timeout` (`$where` with `sleep()` under
`maxTimeMS` 300: code 50 in every language; Go sends it through `RunCommand`, so its span is
`find otelmongo_probe` without a collection) and `sensitive` (`createUser` with a failpoint, code 2); Python also `selection` (a client for
an absent replica-set name: a server-selection failure). The Go probe is the test-only module
`go/ext/otelmongo/mongotest` (never tagged); the .NET probe takes `MongoDB.Driver` 3.14.1.

```bash
testing/k8s/build-mongoprobe.sh                  # go python node dotnet, one at a time
testing/k8s/mongo/probe.sh render                # manifests of both legs (offline)
RUN=mt7a testing/k8s/mongo/probe.sh legs         # rs1: up, four Jobs, down; then rs3 the same
python3 -I testing/k8s/verify.py mongo --run mt7a   # >= 3 min after the last Job (see below)
# One leg by hand:
LEGS=rs1 testing/k8s/mongo/probe.sh up
RUN=mt7a LEGS=rs1 LANGS="go python" testing/k8s/mongo/probe.sh run
LEGS=rs1 testing/k8s/mongo/probe.sh down
testing/k8s/mongo/probe.sh delete                # every probe Job, Deployment and Service
```

`verify.py mongo` first reads the gateway connector's `database_name_attributes` from the
`opentelemetry/otel-gateway` OpenTelemetryCollector (printed; absent or unreadable: the
connector's default, `db.name` then `db.namespace`, said so). Cells per variant `<lang>-<leg>`:
`span` (keys, scope `StaffOps.OtelHelper.Mongo` or .NET `MongoDB.Driver`, name, namespace `admin`
for commit, abort and the failpoint commands, configured `server.address`, no query text, cursor
id), `per_call` (each step's `db.operation.name` list, one `configureFailPoint` per control,
nothing outside), `attempt` (one attempt event, on the retried find), `failure` (codes,
empty descriptions, the failed bulk's batch size 3, type-only exception events; Unset for the
retried and cancelled finds and the abort), `record` (one Loki ERROR record per failed span through
`db_system_name != ""`, none elsewhere, the sensitive record without text), `loki_tempo` (a
sampled record resolves to its span in Tempo), `histogram` (one point per CLIENT span by
`error_type` and `db_namespace`), `exemplar` (resolves to the operation span; Node.js n/a) and
`edge` (`traces_service_graph_request_total{client=<service>, connection_type="database"}` rises
by exactly one per CLIENT span on node `otelmongo_probe`, `admin` for the admin calls). INFO lines
report what MT7 records instead of judging: the idle change stream's `getMore` count, the .NET
transaction pseudo spans next to the gateway-wide expired-edge increase, the node of Python's
server-selection span, and the database nodes of both legs. As for the MySQL probe, the metric
cells use a window ending 150 s after the probe's root span ends and are BLOCKED before that;
Tempo is read through the soak's guard (sequential, at most 10 reads per minute). Options:
`--variants`, `--window` (60m: it must hold both legs), `--settle` (2m), `--expected`,
`--min-interval` (6 s).

## Messaging probe (MX15)

[specs/messaging-instrumentation](../../specs/messaging-instrumentation/) design MQ-D22, task MX15:
the Kafka and RabbitMQ packages of the four languages (`go/ext/otelkafka`, `go/ext/otelrabbitmq`,
the Python `[kafka]` and `[rabbitmq]` extras, `@staffops/otel-helper-kafka` and `-rabbitmq`,
`StaffOps.OtelHelper.Kafka` and `.RabbitMQ`) against real brokers on k8s01, outside the demo.

**Brokers** (`up`, kept for the whole run, removed by `down`):

| Broker | Image (by digest) | Reached as | Notes |
|---|---|---|---|
| Kafka | `apache/kafka:4.4.0`, single node, KRaft | `probe-kafka-bootstrap:9092` | advertises `broker.probe-kafka.<ns>.svc.cluster.local:9092` (headless Service `probe-kafka`), a different name, so `server.address` must be the bootstrap name (MQ-D6); heap 384 MiB; auto topic creation off: `up` creates the run's topics (one partition; `<prefix>.big` with `max.message.bytes=1024`); uid 1000 |
| RabbitMQ | `rabbitmq:4.4.1-alpine` | `probe-rabbitmq:5672` | user `parity-secret-user`, vhost `parity-secret-vhost`, password generated into the Secret `probe-rabbitmq` by `up` (never printed): the MQ18 sentinels; uid 100 |

**Legs.** One Job (one pod) per leg, one at a time, so at most **three** pods exist: the two brokers
and one probe pod. Each finished Job is deleted (`KEEP_JOBS=1` keeps it; the logs of every container
are printed when it fails).

| Leg | Containers (service `mq-<lang>-<system>-<role>`) |
|---|---|
| `<lang>-<system>` (8) | `producer`, `producer-off` (`OTEL_TRACES_SAMPLER=always_off`), `consumer`, `linkonly`, all the language's image |
| `ring-<system>` (2) | one per language, role `ring`: Go starts on `mq.<run>.ring.0`, .NET relays 0 -> 1, Python 1 -> 2, Node.js 2 -> 3, Go consumes 3 (`RING_MESSAGES` messages, 2) |

The containers of a pod coordinate through files in a shared emptyDir (`/sync`): the producers wait
for the consumers' ready files. The producer makes one trace (root `mq.probe`, a `mq.probe.step`
span per step, the helper's send spans under them, the consumer's process spans under the sends).
Kafka steps: `send` (3), `fail`, `acks0` (a second producer with acks 0), `linkonly` (2, to the
link-only consumer), `broker_error` (4 KiB to `<prefix>.big`: MESSAGE_TOO_LARGE), `delayed` (the
handler sleeps `DELAY_S`, 40, longer than the gateway's tail-sampling wait plus the service-graph
store TTL). RabbitMQ steps, publisher confirms on: `send` (3), `fail`, `nack` (a deliberate nack
inside the span), `rpc` (a reply over the default exchange to the producer's server-named queue),
`linkonly` (2), `broker_error` (an undeclared exchange: not-found), `closed_channel` (channel-error),
`delayed`. `producer-off` sends one `unsampled` message. Handler failures carry `error.type`
ProbeHandlerError / ProbeUnsampledError; the RabbitMQ consumer dead-letters `fail`, `nack` and
`unsampled` into `<prefix>.dlq` and registers the queue-depth gauge for that DLQ and a missing
queue. Every message carries the sentinel header `x-probe-secret`, a sentinel payload and (Kafka) a
sentinel key. After the RabbitMQ legs `run` saves `rabbitmqctl list_queues name messages_ready` of
the vhost to `$OUT_DIR/<run>-rabbitmq-queues.json` (`OUT_DIR` default `${TMPDIR:-/tmp}/otel-libs-mx15`).
The full contract is [`messaging/CONTRACT.md`](messaging/CONTRACT.md), which the programs under `messaging/<lang>/` implement;
the Go probes are the test-only modules `go/ext/otelkafka/kafkatest` and
`go/ext/otelrabbitmq/rabbitmqtest` (never tagged).

```bash
testing/k8s/build-messagingprobe.sh                 # go python node dotnet, one at a time (commit first)
testing/k8s/messaging/probe.sh render               # brokers and the ten Jobs (offline)
RUN=mx15a testing/k8s/messaging/probe.sh all        # up, the ten legs, the queue snapshot, down
python3 -I testing/k8s/verify.py messaging --run mx15a \
  --queues-file "${TMPDIR:-/tmp}/otel-libs-mx15/mx15a-rabbitmq-queues.json"   # >= 3 min after the last Job
# By hand (brokers stay up between legs):
RUN=mx15a testing/k8s/messaging/probe.sh up
RUN=mx15a LEGS="go-kafka ring-kafka" testing/k8s/messaging/probe.sh run
testing/k8s/messaging/probe.sh down                 # Jobs, brokers, Services and the Secret
```

`verify.py messaging` first records the gateway's service-graph store, span-metrics dimensions,
tail-sampling and batch settings (from the `opentelemetry/otel-gateway` OpenTelemetryCollector) and
the Prometheus exemplar flag. Tempo runs no metrics-generator here, so the edges are the gateway
connector's, which correlates a CONSUMER span by its links (MQ-D8): link-only consumption gives one
edge per message too. Cells per variant (n/a where a cell does not apply, `messagingprobe.NA_TEXT`):
`send`, `process`, `linkonly`, `delayed`, `server` (the bootstrap / connection host on every span
and series, never the advertised listener), `acks0` (no offset; Node.js n/a), `rpc` (`publish
amq.default`, reply `process` with `amq.gen-...` and anonymous), `closed_channel`, `record` (Loki by
`messaging_system_name` + `error_type`: exactly one ProbeHandlerError record at the failing span,
no other messaging record in the window), `unsampled` (one ProbeUnsampledError record, sampled flag
off, its trace absent from Tempo, no producer-off trace), `metrics` (counts per role and
`error_type`, the 14 bucket bounds, bounded labels, RabbitMQ templates), `exemplar` (resolve to the
send / process span; Node.js n/a), `edge` (+1 per timely message per pair, the delayed message
expired, the failed counter), `span_metrics` (series and STATUS_CODE_ERROR on the failing names;
dimensions recorded), `gauge` (the DLQ's last value 3 = `messages_ready`, the vhost attribute, no
point for the missing queue; BLOCKED without `--queues-file`), `sentinel` (no `parity-secret` in
Tempo, Loki or Prometheus except the gauge's vhost attribute), `ring_trace` and `ring_edge`. The
metric cells use a window ending 150 s after the producer's root span plus the delay and linger,
and are BLOCKED before that. Options: `--variants`, `--window` (90m), `--settle` (2m), `--delay`
(40), `--ring-messages` (2), `--queues-file`, `--expected`, `--min-interval` (6 s).

## Soak (Phase K)

The soak ([`specs/soak-simulation/`](../../specs/soak-simulation/) r6.2)
runs the demo apps of the four languages through the agent-only Collector copy
`soak-agent` in `dev-otel-libs`. Two tools, both from the operator's laptop (or another host, below):
`soak/soak.py` writes only objects labelled `otel-libs/soak-run=<run>` (and
re-applies the demo through its hook); `verify.py soak` only reads. Raw output
goes to `testing/k8s/soak/runs/<run>/` (git-ignored); the soaked commit gets a
local tag `soak/<run>`.

| Mode (`soak/soak.py`) | Task | Does |
|---|---|---|
| `run --window passive --duration <s> --hook` | K8a | Passive window: guard read every 60 s (mesh and platform guard, FD `exec` sweep), no load |
| `run --window loaded --rate <n> --worker-interval <s> --hook` | K8b | Loaded window: a k6 Job at `--rate` req/s per language, then a guarded quiesce, then the trap; writes `count-window.json` and `workers.json` |
| `cal` | K-cal | Calibration: two k6 repeats of N requests per cell with quiesced boundaries, then rate steps; writes `kcal-input.json` |
| `shut --rate <n> --worker-interval <s> --kcal <soak-cal.json>` | K-shut + K3 + K5 | One k6 Job (`phase=pre` / `post`); each api pod deleted by name at the boundary + δ; writes the inputs of `soak shut`, `identity`, `labels` |
| `preflight`, `cleanup`, `render`, `dry-run` | K-loop | Read-only checks before a run; the trap's steps after a cut-off laptop; one object offline; the trap proven on a fake `kubectl` |

**Running the loop from another host (2026-12-04, owner).** A passive window
is invalidated by a single blind guard read, so a laptop that sleeps or
changes network loses the run (`k8a-20261203`, `k8a-20261203b`). K8a
`k8a-20261204c` ran from a VPS with a Tailscale route to k8s01. What that
needs:
- a kubeconfig whose context is named `k8s01`, passed as `KUBECONFIG=…` on
  every command (a host with its own cluster has a different default
  context);
- a ServiceAccount with: `view` cluster-wide; `get` and `list` on `nodes`
  (`demo/preflight.py`, `soakplatform.py`); `get` on `services/proxy` in
  `monitoring`, `opentelemetry` and `dev-otel-libs`; `edit` in
  `dev-otel-libs`; `get` and `patch` on the namespace `dev-otel-libs`. The
  guard also reads `opentelemetrycollectors.opentelemetry.io` and Prometheus
  CRs, which `view` covers only where those CRDs aggregate to it. This list
  is proven for K8a only (`cal`, loaded and `shut` windows were not run
  from another host);
- the repo at a clean commit, and `python3 -I` 3.12+, `kubectl`, `git`,
  `openssl` and `docker` (used by the hook's `demo.sh`);
- the verdict reads (`verify.py soak passive|extras|report`, `verify.py
  demo`) run on the same host, because the report's secret scan needs the
  run's canary, which never leaves it; copy the report back and check its
  sha256.
The access used for `k8a-20261204c` was temporary (label
`otel-libs/temporary=soak-access`), to be removed by the argocd session once
the K11 evidence is committed.

Every mode runs the pre-flight and the entry gate before any write, and the
trap (EXIT / INT / TERM / HUP) deletes the run's soak-run objects only and
restores the demo. With `go` in `--langs`, a worker interval above 3600 s is
refused (the Go demo's cap, demo task DE16). Options and window rules:
[`soak/README.md`](soak/README.md).

| Action (`verify.py soak <action> --run <id>`) | Reads | Writes (`runs/<id>/`) |
|---|---|---|
| `gate` | span metrics per demo job, runtime-metric coverage over `--lookback` | `soak-gate.json` |
| `passive --start <epoch> --warmup <d> --judged <d>` (`--report-only rss,working_set --ruling "<owner ruling>"`: those slope rules' FAIL reads `REPORT-ONLY (FAIL)`, the container verdicts ignore them, the ruling is recorded; never `restarts`, nor a several-pods FAIL) | S-D5 rules per container (memory, threads, goroutines, .NET thread pool, FDs from `guard.jsonl`, restarts) | `soak-passive.json` |
| `count --t1 --t2 --k6-log --workers … --kcal <soak-cal.json>` (the `count_args` of `count-window.json`) | copy `otel_libs_soak_fixed_spans_total` per service against the K-cal bounds; gateway `span_metrics` cross-check; drain | `soak-count.json` |
| `cal --input kcal-input.json` | k per cell, integral and equal over two repeats; rate cap vs drain | `soak-cal.json` |
| `extras --count-window … --kcal …` (`--tempo-rate` at most 10/min; `--rejudge <soak-extras.json>`: the saved SR10 items against the current allowlist, offline, a saved result-level UNMEASURED kept; `--only parity --t1 … --t2 …`: SR10 alone, no k6 log or `--kcal`, no trace fetched, written to `soak-extras-parity.json` and reported as `extras-parity`; `--tempo-metrics-chunk`: TraceQL metrics sub-window, default 3600 s) | api → backend failed share, secret canary, SR9 orphans, SR10 parity against `soak/sr10-gaps.json`, per-severity Loki counts; Tempo reads rate- and memory-guarded | `soak-extras.json` |
| `shut --input shut-input.json` | old process's count by `service_instance_id`, exit within grace | `soak-shut.json` |
| `identity --input identity-input.json` | K3: a new `service.instance.id` per pod, the same in Prometheus, the copy, Loki and Tempo | `soak-identity.json` |
| `labels --input identity-input.json` | K5: `job`, `instance`, promoted resource labels; series counts before and after each roll | `soak-labels.json` |
| `report [--tag <t>]` | every `soak-<action>.json` of the run; `state.json` (commit, demo tag, digests, context); `snapshot.json`; the tag's commit (`git rev-parse`); the live demo Deployments and pods (`kubectl get`) when no digest is recorded | `specs/soak-simulation/reports/<run>.md`, refused on a secret-scan hit (the run's canary, the fakeotlp redirect token) |

`--output <path>` writes `passive`, `gate`, `count`, `shut` or `cal` to a new
file (mode 0600, never overwriting), for a re-derivation next to the recorded
one. Durations take one unit (`630m`, not `10h30m`). `report` writes as
"Commit" the commit of the run's tag (or of `state.json`), HEAD only as
"generated at"; when the tag's commit and the `state.json` commit differ, the
note says whether they differ outside the image and library inputs only
(`demo-tag.sh`'s pathspecs plus the demo manifests and scripts, not the demo
tests or fixtures) or warns, naming up to 5 files; a dirty or unknown tree state recorded in
`state.json` is noted whether or not the tag resolves; the report is written
atomically. Image digests from `snapshot.json`, else from the live demo
Deployments when their tag equals the run's, else "not recorded". Results and
verdicts per language: [`specs/soak-simulation/reports/README.md`](../../specs/soak-simulation/reports/README.md).

## Measured results (2026-11-15)

Cluster `k8s01`, namespace `dev-otel-libs`, images built from this branch.

- **Smoke**: 8/8 Jobs completed (Go, Python, Node.js, .NET x grpc,
  http/protobuf). The manual check before `verify.py` existed found trace, log
  on the same trace_id and metric for all 8 services (24/24); `verify.py smoke
  --run r1`, which adds the k8s-resource check, passed 32/32.
- **Examples**: the window-based first version of `verify.py examples` passed
  11/11 (each language while or after it ran) — Go api -> backend; Python,
  Node.js and .NET process -> api and api -> backend; for every language a log
  line whose trace resolves in Tempo. The current-traffic version, with Node.js
  and .NET deployed: `--langs node,dotnet` 6/6 (81 and 81 requests on the Node.js
  edges, 39 and 64 on the .NET edges, in 10 minutes); Go and Python, rotated
  out, fail as expected.
- **k8s enrichment**: all 8 smoke resources had `k8s.namespace.name` and
  `k8s.pod.name` (`verify.py`); the resources inspected by hand (one smoke
  trace, one trace per example language, all eleven example services) also had
  `k8s.pod.uid`, `k8s.node.name`, `k8s.cluster.name` and `service.namespace`,
  added by the agent. The apps set only `service.name` and
  `deployment.environment.name` (AGENTS.md principle 4).

Differences found (behavior of the examples or the platform, not checks that
failed):

| Finding | Detail |
|---|---|
| Go examples have no gRPC hop | `go-api` calls `go-backend` over HTTP; the Go process has no client, so `curl` drives `go-api` |
| Go api/backend send no OTel logs | They log with the standard library; only `example-go-process` had log lines with a trace_id in Loki |
| Go client span name `HTTP <method>` | e.g. `HTTP GET`; the other languages name client spans by the method alone (`GET`, `POST`). *Fixed in code 2026-11-30 (contract task A58); deployed Go images built before it still emit `HTTP POST` (demo DE24).* |
| Python framework spans | The ASGI instrumentation adds `POST /notify http receive` / `http send` internal spans under each server span |
| Node.js framework spans | instrumentation-express adds `request handler - /notify` under each server span |
| Python `/health` access log carries a trace_id | uvicorn's access line for a probe has the trace_id of the filtered health span, trace flags `2` (not sampled): the trace is not in Tempo by design |
| .NET backend -> `unknown` node | `dotnet-backend` calls `httpbin.org` (external enrichment); the service graph shows the edge to `unknown` (`connection_type="virtual_node"`) |
| `k8s.container.name` missing in the compact layout | Pods with three app containers get no `k8s.container.name` (the single-container smoke pods get `smoke`) |
| `service.version` comes from the platform | Smoke resources got `service.version=latest`, the image tag, added by the agent; the helpers do not set it. The multi-container example pods got none |

## Clean up

```bash
testing/k8s/smoke-jobs.sh delete
testing/k8s/examples/examples.sh delete   # all languages; LANGS=... for a subset
testing/k8s/messaging/probe.sh down       # messaging probe Jobs, brokers and their Secret
```

Both delete only objects in the test namespace labelled with their component
(`app.kubernetes.io/component=e2e-smoke`, or `=example` plus the
`otel-libs/lang` label). Images stay in the registry.
