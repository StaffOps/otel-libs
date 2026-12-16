#!/usr/bin/env bash
# Local mirror of the CI checks (specs/repo-tooling RT6). Docker only, one
# step at a time, one summary at the end.
#
#   testing/verify.sh                 # every step
#   testing/verify.sh --quick         # skip e2e, dotnet-scrape and the extra Python legs
#   testing/verify.sh --only <step>   # one step (repeatable)
#   testing/verify.sh --release       # also run the parity release gate (PARITY_RELEASE=1)
#                                     # in EVERY step run: scope with --only (e.g. --release --only node)
#   testing/verify.sh --list          # step names
#
# Steps: go, go-ext, py-3.10-lower, py-3.13-lower, py-3.13-latest, node, dotnet, e2e,
# dotnet-scrape, mkdocs, spec-lint, trace, index, tools-tests, demo-tests, demo-go, demo-node, demo-python, demo-dotnet. `node` runs the Node.js
# workspace, parity runner included, on node:${NODE_VERSION:-24}-slim (CI
# covers 22.15.0/22/24/26). `dotnet` runs the .NET suite with the parity runner
# and the coverage gate on sdk:10.0 (net10.0 only since task C0).
#
# Disk safety: this script never prunes, never runs `compose down -v` and never
# removes volumes or images. At exit it stops only the compose services it
# started itself (fakeotlp-go, fakeotlp-py, fakeotlp-dotnet, fakeotlp-node, collector: the ones
# not running when it began). The e2e step is testing/e2e/smoke.sh, which
# applies the same rule to the Collector; dotnet-scrape removes only the
# network and container it created.
set -uo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
compose=(docker compose -f "$root/testing/docker-compose.yml")
# Same mkdocs-material version as .github/workflows/docs.yml (the deployed site).
MKDOCS_IMAGE="squidfunk/mkdocs-material:9.5.39"
TOOLS_IMAGE="python:3.12-slim"

ALL_STEPS=(go go-ext py-3.10-lower py-3.13-lower py-3.13-latest node dotnet e2e dotnet-scrape mkdocs spec-lint trace index tools-tests demo-tests demo-go demo-node demo-python demo-dotnet)
QUICK_SKIP=" e2e dotnet-scrape py-3.10-lower py-3.13-lower "

usage() { sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//'; }

quick=0
only=()
while [ $# -gt 0 ]; do
  case "$1" in
    --quick) quick=1 ;;
    # The go, py-* , node and dotnet steps then fail while a parity case is still
    # xfail or skipped pending a task (CI does the same on release tags).
    --release) export PARITY_RELEASE=1 ;;
    --only)
      [ $# -ge 2 ] || { echo "--only needs a step name" >&2; exit 2; }
      only+=("$2"); shift ;;
    --list) printf '%s\n' "${ALL_STEPS[@]}"; exit 0 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

for s in ${only[@]+"${only[@]}"}; do
  case " ${ALL_STEPS[*]} " in *" $s "*) ;; *) echo "unknown step: $s (see --list)" >&2; exit 2 ;; esac
done

# ── service bookkeeping: stop only what this run started ─────────────────
# The collector is under the e2e profile; `ps` lists it only with --profile.
running_services() {
  "${compose[@]}" --profile e2e ps --status running --services 2>/dev/null \
    | grep -E '^(fakeotlp-go|fakeotlp-py|fakeotlp-dotnet|fakeotlp-node|collector)$' || true
}
preexisting=" $(running_services | tr '\n' ' ') "
cleanup() {
  local started=()
  for svc in $(running_services); do
    case "$preexisting" in *" $svc "*) ;; *) started+=("$svc") ;; esac
  done
  if [ ${#started[@]} -gt 0 ]; then
    echo "verify: stopping ${started[*]} (started by this run)"
    "${compose[@]}" --profile e2e stop "${started[@]}" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# ── steps ────────────────────────────────────────────────────────────────
step_go() { "${compose[@]}" run --rm go-tests; }

step_go_ext() {
  # Same module list as the CI go-test job (ext + demo build/vet/test, custom-signals example build/vet).
  "${compose[@]}" run --rm go-tests sh -ec '
    # ext/otelmongo: its MongoDB tests and mongo_command parity cases skip without
    # PARITY_MONGO_URI (the CI job starts a replica set, .github/actions/mongo).
    # ext/otelkafka: its broker tests and kafka_message parity cases skip without
    # PARITY_KAFKA_BOOTSTRAP (the CI job has a Kafka service container, MX5).
    # ext/otelrabbitmq: its broker tests and amqp_message parity cases skip without
    # PARITY_RABBITMQ_URI (the CI job has a RabbitMQ service container, MX6).
    # ext/otelmongo/mongotest, ext/otelkafka/kafkatest, ext/otelrabbitmq/rabbitmqtest: test-only
    # modules (the k8s01 probes, MT7 / MX15), never released; CI builds them in the same loop.
    for d in ext/otelaws ext/otelkafka ext/otelmongo ext/otelrabbitmq ext/otelredis ext/otelsql ext/otelsql/mysqltest ext/otelmongo/mongotest ext/otelkafka/kafkatest ext/otelrabbitmq/rabbitmqtest demo; do
      echo "== $d"; (cd "$d" && go build ./... && go vet ./... && go test -count=1 ./...)
    done
    for d in example/go-custom-signals ../testing/e2e/go-smoke; do
      echo "== $d"; (cd "$d" && go build -o /dev/null ./... && go vet ./...)
    done'
}

step_python() { PY_VERSION="$1" PY_DEPS="$2" "${compose[@]}" run --rm python-tests; }

step_node() {
  [ -n "${NODE_TESTS_OFFLINE:-}" ] && echo "WARNING: NODE_TESTS_OFFLINE is set: the api-range install test is skipped (CI always runs it)" >&2
  # Rebuild the receiver image first: a stale otel-libs/fakeotlp:local lacks the
  # fakeotlp / fakeotlp-tls SANs the Node legs dial (design D-JS14). A running
  # fakeotlp-node keeps its old container; restart it to pick the new image up.
  "${compose[@]}" build fakeotlp-node || return 1
  "${compose[@]}" run --rm node-tests || return 1
  # The e2e Node smoke program is outside the workspace (not linted there).
  docker run --rm -v "$root/testing/e2e/node-smoke:/smoke:ro" "node:${NODE_VERSION:-24}-slim" \
    node --check /smoke/smoke.cjs
}

step_dotnet() {
  # A stale otel-libs/fakeotlp:local would keep old receiver behavior.
  "${compose[@]}" build fakeotlp-dotnet || return 1
  "${compose[@]}" run --rm dotnet-tests
}

# Every language (.NET included, task C17); the scrape row is skipped here: the
# dotnet-scrape step runs that script on its own.
step_e2e() { SMOKE_DOTNET_SCRAPE=0 "$root/testing/e2e/smoke.sh"; }

# .NET Prometheus fallback scraped from another container (design D-NET11).
step_dotnet_scrape() { "$root/testing/e2e/dotnet-prom-scrape.sh"; }

step_mkdocs() {
  # Read-only mount; the site is written inside the container only.
  docker run --rm -v "$root:/docs:ro" -w /docs "$MKDOCS_IMAGE" build --strict --site-dir /tmp/site
}

tools_run() {
  docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$root:/repo:ro" -w /repo "$TOOLS_IMAGE" "$@"
}

step_tools_tests() {
  # The hook tests need jq and git, which the slim image lacks: install them in
  # this throwaway container, and REQUIRE_HOOK_TESTS=1 turns a skip into a failure.
  docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -e REQUIRE_HOOK_TESTS=1 -e DEBIAN_FRONTEND=noninteractive \
    -v "$root:/repo:ro" -w /repo "$TOOLS_IMAGE" sh -ec '
      apt-get update -qq >/dev/null
      apt-get install -y -qq --no-install-recommends jq git >/dev/null
      git config --global --add safe.directory /repo
      python -m unittest discover -s tools/tests'
}

# specs/demo-environment DE2, DE5: the SCRAM verifier and K-D2 pre-flight helpers of
# testing/k8s/demo and `verify.py demo` against recorded fixtures (stdlib unittest,
# no cluster access).
# specs/soak-simulation K-loop, K-cal-d, K-D21: the soak loop, trap, calibration
# driver and k6 script generator against fakes (stdlib unittest, no cluster access).
step_demo_tests() {
  tools_run python -m unittest discover -s testing/k8s/demo -p 'test_*.py' &&
  tools_run python -m unittest discover -s testing/k8s/soak -p 'test_*.py'
}

# specs/demo-environment DE1: committed Go stubs match a regeneration; go/demo
# module tidy, builds and vets (same command as the CI job demo-go-stubs); DE17
# (a): unit tests with the 90 % coverage gate (gen, demotest and main.go excluded).
step_demo_go() { "$root/go/demo/gen.sh" check && "$root/go/demo/cover.sh"; }

# specs/demo-environment DE3c: unit tests (coverage gate 90 %) and syntax check of
# the Node.js demo apps, on a copy (npm ci writes node_modules; the checkout stays
# read-only). The copy keeps the layout lib/assets.js expects (../../../demo).
step_demo_node() {
  docker run --rm -v "$root:/repo:ro" "node:${DEMO_NODE_VERSION:-22}-slim" sh -ec '
    mkdir -p /w/nodejs
    cp -r /repo/demo /w/demo
    tar -C /repo/nodejs --exclude=node_modules -cf - demo | tar -C /w/nodejs -xf -
    cd /w/nodejs/demo
    npm ci --ignore-scripts --no-audit --no-fund --loglevel=error
    npm test
    for f in */main.js */app.js */service.js; do node --check "$f"; done'
}

# specs/demo-environment DE3b: unit tests (coverage gate 90 %) of the Python demo
# apps on the images' python:3.11-slim digest, from the hashed lock plus the local helper.
step_demo_python() { "$root/python/demo/run-tests.sh"; }

# specs/demo-environment DE3d: build and unit tests (line coverage gate 90 %) of
# the .NET demo apps on sdk:10.0, on a copy made inside the container (the
# checkout is mounted read-only; no bin/ or obj/ is written into it).
step_demo_dotnet() {
  docker run --rm -v "$root:/repo:ro" mcr.microsoft.com/dotnet/sdk:10.0@sha256:fe0fd4e93bd2fbb47c883b7a6369e5c8d3db8bf01cdc5981f6ee35fbdf3ff4fb /repo/dotnet/demo/test.sh
}

run_step() {
  case "$1" in
    go) step_go ;;
    go-ext) step_go_ext ;;
    py-3.10-lower) step_python 3.10 lower ;;
    py-3.13-lower) step_python 3.13 lower ;;
    py-3.13-latest) step_python 3.13 latest ;;
    node) step_node ;;
    dotnet) step_dotnet ;;
    e2e) step_e2e ;;
    dotnet-scrape) step_dotnet_scrape ;;
    mkdocs) step_mkdocs ;;
    spec-lint) tools_run python tools/spec_lint.py ;;
    trace) tools_run python tools/trace_matrix.py --check ;;
    index) tools_run python tools/regen_index.py --check ;;
    tools-tests) step_tools_tests ;;
    demo-tests) step_demo_tests ;;
    demo-go) step_demo_go ;;
    demo-node) step_demo_node ;;
    demo-python) step_demo_python ;;
    demo-dotnet) step_demo_dotnet ;;
  esac
}

selected=()
if [ ${#only[@]} -gt 0 ]; then
  selected=("${only[@]}")
else
  for s in "${ALL_STEPS[@]}"; do
    if [ "$quick" = 1 ] && [[ "$QUICK_SKIP" == *" $s "* ]]; then continue; fi
    selected+=("$s")
  done
fi

results=()
failed=0
for s in "${selected[@]}"; do
  echo
  echo "════ verify: $s ════"
  start=$SECONDS
  if run_step "$s"; then r=PASS; else r=FAIL; failed=$((failed + 1)); fi
  results+=("$(printf '%-15s %-4s %5ss' "$s" "$r" "$((SECONDS - start))")")
done
if [ "$quick" = 1 ] && [ ${#only[@]} -eq 0 ]; then
  for s in $QUICK_SKIP; do results+=("$(printf '%-15s %-4s' "$s" "SKIP (--quick)")"); done
fi

echo
echo "════ verify summary ════"
printf '%-15s %-4s %6s\n' STEP RESULT TIME
printf '%s\n' "${results[@]}"
echo "$(( ${#selected[@]} - failed ))/${#selected[@]} step(s) passed"
[ "$failed" -eq 0 ]
