#!/usr/bin/env bash
# The MongoDB probe on Kubernetes (specs/mongodb-instrumentation MT7 and MT9e, design MG-D8):
# per leg, one MongoDB replica set (mongo 8.0.40 by digest, data on emptyDir, enableTestCommands)
# and one probe Job per language, in the test namespace only. Two legs, run one after the other so
# that at most two pods exist at a time (the replica set's pod and one probe pod):
#   rs1  a single-member replica set (one pod, one mongod)
#   rs3  a three-member replica set (one pod, three mongod containers on 27017, 27018, 27019)
# Each member is named after the pod's DNS name in a headless Service
# (m.probe-mongo-<leg>:<port>), so the members find themselves without hairpin traffic and the
# probes reach them by the same names. No authentication: a test-only database that lives for one
# leg, deleted by `down`. Each Job runs the calls of the MT7 row (find, retried find, cursor
# batches, failpoint error, duplicate-key insert and bulk, a transaction, an abort, an idle change
# stream, a cancelled find, a maxTimeMS timeout, a sensitive command; Python also a
# server-selection failure) in database otelmongo_probe and exports through the node-local OTel
# agent; testing/k8s/verify.py mongo --run <id> checks the backends.
#
# Usage: testing/k8s/mongo/probe.sh <action>
#   render       print every manifest of LEGS (offline)
#   legs         for each leg of LEGS in turn: up, run, down (down also on failure or interrupt)
#   up           (one leg) the replica set's Deployment and headless Service; waits for the pod,
#                initiates the replica set and waits for a primary (and, rs3, two secondaries)
#   run          (one leg) the probe Jobs of LANGS, one at a time; each is waited for, its log is
#                printed when it fails, and it is deleted once finished unless KEEP_JOBS=1
#   down         (one leg) the probe Jobs and the replica set of the leg
#   delete-jobs  every probe Job (both legs)
#   delete       every probe Job, Deployment and Service of both legs
# Env: KUBE_CONTEXT (k8s01), NAMESPACE (dev-otel-libs), REGISTRY
#      (harbor.staffops.space/development), TAG (short HEAD sha, as build-mongoprobe.sh),
#      RUN (run id, default UTC timestamp; use the same id for both legs), LEGS ("rs1 rs3"),
#      LANGS ("go python node dotnet"), WAIT_TIMEOUT (seconds per Job, 300),
#      ROLLOUT_TIMEOUT (seconds, 300), KEEP_JOBS (0)
# Services: mongo-probe-<lang>-<leg>; resource otel_libs.run=<run>, otel_libs.leg=<leg>.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
action=${1:-}
ctx=${KUBE_CONTEXT:-k8s01}
ns=${NAMESPACE:-dev-otel-libs}
registry=${REGISTRY:-harbor.staffops.space/development}
tag=${TAG:-$(git -C "$here" rev-parse --short HEAD 2>/dev/null || echo unknown)}
run=${RUN:-$(date -u +%Y%m%dt%H%M%S)}
all_legs="rs1 rs3"
all_langs="go python node dotnet"
legs=${LEGS:-$all_legs}
langs=${LANGS:-$all_langs}
wait_timeout=${WAIT_TIMEOUT:-300}
rollout_timeout=${ROLLOUT_TIMEOUT:-300}
keep_jobs=${KEEP_JOBS:-0}
agent=http://otel-agent-collector.opentelemetry.svc.cluster.local:4317

# Docker Hub, pinned by multi-arch index digest (read 2026-12-11 from registry-1.docker.io,
# manifest of docker.io/library/mongo:8.0.40, the image of .github/actions/mongo).
mongo_image=docker.io/library/mongo:8.0.40@sha256:a41c17abd625b1417858c7c316906cf295f219a8d2fa19340b96be04b3233908
database=otelmongo_probe
# The member host: pod hostname "m" in the headless Service probe-mongo-<leg>.
member_host=m
idle_seconds=10
max_await_ms=1000

# ── validation (before anything is rendered or applied)
for l in $legs; do
  case " $all_legs " in *" $l "*) ;; *) echo "probe: unknown leg '$l' ($all_legs)" >&2; exit 2 ;; esac
done
for l in $langs; do
  case " $all_langs " in *" $l "*) ;; *) echo "probe: unknown language '$l' ($all_langs)" >&2; exit 2 ;; esac
done
[ -n "${legs// /}" ] || { echo "probe: LEGS is empty" >&2; exit 2; }
[ -n "${langs// /}" ] || { echo "probe: LANGS is empty" >&2; exit 2; }
[[ "$run" =~ ^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$ ]] ||
  { echo "probe: RUN '$run' must be 1-32 characters of [a-z0-9-], alphanumeric at both ends" >&2; exit 2; }
if ! [[ "$tag" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]] || [ "$tag" = latest ]; then
  echo "probe: TAG '$tag' is not a valid image tag (or is latest)" >&2; exit 2
fi
for n in "$wait_timeout" "$rollout_timeout"; do
  [[ "$n" =~ ^[1-9][0-9]*$ ]] || { echo "probe: WAIT_TIMEOUT and ROLLOUT_TIMEOUT must be positive whole numbers" >&2; exit 2; }
done
case "$keep_jobs" in 0|1) ;; *) echo "probe: KEEP_JOBS must be 0 or 1" >&2; exit 2 ;; esac

# leg <name>: sets rs_name, db_name, ports (one per member), uri.
leg() {
  rs_name=$1
  db_name=probe-mongo-$1
  case "$1" in
    rs1) ports="27017" ;;
    rs3) ports="27017 27018 27019" ;;
  esac
  local hosts="" p
  for p in $ports; do hosts+="${hosts:+,}$member_host.$db_name:$p"; done
  uri="mongodb://$hosts/?replicaSet=$rs_name"
}

# lang <name>: sets uid, cpu_m, mem_mi, lim_mi.
lang() {
  case "$1" in
    go) uid=65534 cpu_m=10 mem_mi=32 lim_mi=128 ;;
    python) uid=65532 cpu_m=25 mem_mi=96 lim_mi=256 ;;
    node) uid=1000 cpu_m=25 mem_mi=128 lim_mi=384 ;;
    dotnet) uid=1654 cpu_m=25 mem_mi=128 lim_mi=384 ;;
  esac
}

labels() { # <indent> <name> <component> [leg]
  sed "s/^/$1/" <<YAML
app.kubernetes.io/name: $2
app.kubernetes.io/part-of: otel-libs
app.kubernetes.io/component: $3
YAML
  [ -z "${4:-}" ] || printf '%sotel-libs/leg: %s\n' "$1" "$4"
}

render_db() { # <leg>
  leg "$1"
  local i=0 p
  cat <<YAML
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: $db_name
  namespace: $ns
  labels:
$(labels '    ' "$db_name" mongo-probe "$1")
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: $db_name
  template:
    metadata:
      labels:
$(labels '        ' "$db_name" mongo-probe "$1")
    spec:
      # The members are $member_host.$db_name:<port>: the pod's own DNS name in the headless
      # Service below, so each mongod finds itself in the replica-set configuration.
      hostname: $member_host
      subdomain: $db_name
      automountServiceAccountToken: false
      enableServiceLinks: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      terminationGracePeriodSeconds: 20
      containers:
YAML
  for p in $ports; do
    cat <<YAML
        - name: mongod-$i
          image: $mongo_image
          imagePullPolicy: IfNotPresent
          # mongod itself, not the image's entrypoint (no chown, no init scripts): a fresh dbpath on
          # emptyDir, failpoints on (failCommand needs enableTestCommands), a 256 MiB cache.
          command: ["mongod"]
          args:
            - --replSet=$rs_name
            - --port=$p
            - --bind_ip_all
            - --dbpath=/data/db
            - --nounixsocket
            - --wiredTigerCacheSizeGB=0.25
            - --setParameter=enableTestCommands=1
            - --setParameter=diagnosticDataCollectionEnabled=false
          ports:
            - name: mongo-$i
              containerPort: $p
          startupProbe:
            tcpSocket: {port: $p}
            periodSeconds: 2
            failureThreshold: 90
          readinessProbe:
            tcpSocket: {port: $p}
            periodSeconds: 10
          livenessProbe:
            tcpSocket: {port: $p}
            periodSeconds: 20
          resources:
            requests: {cpu: 25m, memory: 192Mi}
            limits: {memory: 512Mi}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - {name: data-$i, mountPath: /data/db}
            - {name: tmp, mountPath: /tmp}
YAML
    i=$((i + 1))
  done
  printf '      volumes:\n        - name: tmp\n          emptyDir: {sizeLimit: 64Mi}\n'
  i=0
  for p in $ports; do
    printf '        - name: data-%s\n          emptyDir: {sizeLimit: 2Gi}\n' "$i"
    i=$((i + 1))
  done
  cat <<YAML
---
apiVersion: v1
kind: Service
metadata:
  name: $db_name
  namespace: $ns
  labels:
$(labels '    ' "$db_name" mongo-probe "$1")
spec:
  # Headless: $member_host.$db_name resolves to the pod; published before the pod is Ready, so the
  # replica set can be initiated while the readiness probe still runs.
  clusterIP: None
  publishNotReadyAddresses: true
  selector:
    app.kubernetes.io/name: $db_name
  ports:
YAML
  i=0
  for p in $ports; do
    printf '    - name: mongo-%s\n      port: %s\n      targetPort: %s\n      appProtocol: tcp\n' "$i" "$p" "$p"
    i=$((i + 1))
  done
}

render_job() { # <lang> <leg>
  lang "$1"
  leg "$2"
  local name="mongoprobe-$1-$2-$run"
  cat <<YAML
---
apiVersion: batch/v1
kind: Job
metadata:
  name: $name
  namespace: $ns
  labels:
$(labels '    ' "mongoprobe-$1" mongo-probe-job "$2")
    otel-libs/variant: $1-$2
    otel-libs/run: "$run"
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 300
  ttlSecondsAfterFinished: 86400
  template:
    metadata:
      labels:
$(labels '        ' "mongoprobe-$1" mongo-probe-job "$2")
        otel-libs/variant: $1-$2
        otel-libs/run: "$run"
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      enableServiceLinks: false
      securityContext:
        runAsNonRoot: true
        runAsUser: $uid
        runAsGroup: $uid
        fsGroup: $uid
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: probe
          image: $registry/otel-libs-mongoprobe-$1:$tag
          imagePullPolicy: Always
          env:
            - {name: OTEL_SERVICE_NAME, value: mongo-probe-$1-$2}
            - {name: OTEL_RESOURCE_ATTRIBUTES, value: "deployment.environment.name=dev,otel_libs.run=$run,otel_libs.leg=$2"}
            - {name: OTEL_EXPORTER_OTLP_ENDPOINT, value: $agent}
            - {name: OTEL_EXPORTER_OTLP_PROTOCOL, value: grpc}
            - {name: OTEL_METRIC_EXPORT_INTERVAL, value: "1000"}
            - {name: MONGO_URI, value: "$uri"}
            - {name: MONGO_DATABASE, value: $database}
            - {name: PROBE_LANG, value: $1}
            - {name: PROBE_IDLE_SECONDS, value: "$idle_seconds"}
            - {name: PROBE_MAX_AWAIT_MS, value: "$max_await_ms"}
          resources:
            requests: {cpu: ${cpu_m}m, memory: ${mem_mi}Mi}
            limits: {memory: ${lim_mi}Mi}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - {name: tmp, mountPath: /tmp}
      volumes:
        - name: tmp
          emptyDir: {}
YAML
}

kc() { kubectl --context "$ctx" -n "$ns" "$@"; }

one_leg() {
  [ "$(wc -w <<<"$legs" | tr -d ' ')" = 1 ] ||
    { echo "probe: '$action' takes one leg (LEGS=rs1 or LEGS=rs3); 'legs' runs both in turn" >&2; exit 2; }
}

# mongosh in the first member's container; HOME=/tmp because the root file system is read-only.
msh() { # <leg> <js>
  leg "$1"
  kc exec "deployment/$db_name" -c mongod-0 -- env HOME=/tmp mongosh --quiet --port 27017 --eval "$2"
}

up() { # <leg>; returns non-zero on failure (a caller in an `if` runs without set -e)
  local l=$1 other members="" i=0 p js out deadline want_secondaries
  for other in $all_legs; do
    [ "$other" != "$l" ] || continue
    if kc get deployment "probe-mongo-$other" -o name >/dev/null 2>&1; then
      echo "probe: probe-mongo-$other exists; run 'LEGS=$other $0 down' first (one replica set at a time)" >&2
      return 1
    fi
  done
  render_db "$l" | kc apply -f - || return 1
  leg "$l"
  kc rollout status "deployment/$db_name" --timeout="${rollout_timeout}s" || return 1
  for p in $ports; do
    members+="${members:+, }{_id: $i, host: \"$member_host.$db_name:$p\", priority: $([ "$i" = 0 ] && echo 2 || echo 1)}"
    i=$((i + 1))
  done
  js="let r; try { r = rs.status().ok } catch (e) { r = rs.initiate({_id: \"$rs_name\", members: [$members]}).ok }; r"
  # The pod's DNS record may lag the pod: initiate is retried until it answers ok.
  deadline=$(( SECONDS + rollout_timeout ))
  until out=$(msh "$l" "$js" 2>&1) && [ "$(tail -n 1 <<<"$out")" = 1 ]; do
    if [ "$SECONDS" -ge "$deadline" ]; then echo "probe: rs.initiate of $rs_name did not succeed: $(tail -n 3 <<<"$out")" >&2; return 1; fi
    sleep 3
  done
  want_secondaries=$(( $(wc -w <<<"$ports") - 1 ))
  js="const s = rs.status(); (s.members.some(m => m.stateStr == 'PRIMARY') && s.members.filter(m => m.stateStr == 'SECONDARY').length == $want_secondaries) ? 'ready' : 'waiting'"
  until out=$(msh "$l" "$js" 2>/dev/null) && [ "$(tail -n 1 <<<"$out")" = ready ]; do
    if [ "$SECONDS" -ge "$deadline" ]; then echo "probe: $rs_name has no primary and $want_secondaries secondaries yet" >&2; return 1; fi
    sleep 3
  done
  echo "probe: $rs_name ready ($(wc -w <<<"$ports" | tr -d ' ') member(s)), uri $uri"
}

# wait_job <name>: 0 when the Job succeeded.
wait_job() {
  local deadline out
  deadline=$(( SECONDS + wait_timeout ))
  while :; do
    out=$(kc get job "$1" -o jsonpath='{.status.succeeded},{.status.failed}' 2>/dev/null || echo ",")
    if [ "${out%%,*}" = 1 ]; then echo "probe: $1 succeeded"; return 0; fi
    if [ -n "${out#*,}" ] && [ "${out#*,}" != 0 ]; then echo "probe: $1 failed" >&2; return 1; fi
    if [ "$SECONDS" -ge "$deadline" ]; then echo "probe: timeout waiting for $1" >&2; return 1; fi
    sleep 5
  done
}

run_jobs() { # <leg>
  local l=$1 rc=0 g name
  leg "$l"
  kc rollout status "deployment/$db_name" --timeout=30s >/dev/null ||
    { echo "probe: $db_name is not ready; run 'LEGS=$l $0 up' first" >&2; return 1; }
  # One Job at a time: the failCommand failpoints are per server (filtered by appName), and the
  # owner's pod budget is two to three pods.
  for g in $langs; do
    name="mongoprobe-$g-$l-$run"
    if ! render_job "$g" "$l" | kc apply -f -; then
      rc=1
      continue
    fi
    if ! wait_job "$name"; then
      rc=1
      echo "── log of $name" >&2
      kc logs "job/$name" --tail=80 >&2 || true
    fi
    if [ "$keep_jobs" = 0 ]; then kc delete job "$name" --ignore-not-found --wait=true >/dev/null; fi
  done
  return "$rc"
}

down() { # <leg>
  kc delete job -l "app.kubernetes.io/component=mongo-probe-job,otel-libs/leg=$1" --ignore-not-found
  kc delete deployment,service -l "app.kubernetes.io/component=mongo-probe,otel-libs/leg=$1" --ignore-not-found --wait=true
}

all_legs_run() {
  local l rc=0 current=""
  trap '[ -z "$current" ] || down "$current"; exit 130' INT TERM HUP
  for l in $legs; do
    current=$l
    if up "$l"; then
      run_jobs "$l" || rc=1
    else
      rc=1
    fi
    down "$l"
    current=""
  done
  trap - INT TERM HUP
  echo "probe: run=$run tag=$tag legs=$legs; in >= 3 min (settle 2 min + service-graph flush 60 s) check with:"
  echo "  python3 -I testing/k8s/verify.py mongo --run $run"
  return "$rc"
}

case "$action" in
  render)
    for l in $legs; do
      render_db "$l"
      for g in $langs; do render_job "$g" "$l"; done
    done
    ;;
  legs) all_legs_run ;;
  up) one_leg; up "$legs" ;;
  run) one_leg; run_jobs "$legs" ;;
  down) one_leg; down "$legs" ;;
  delete-jobs)
    kc delete job -l app.kubernetes.io/component=mongo-probe-job --ignore-not-found ;;
  delete)
    kc delete job -l app.kubernetes.io/component=mongo-probe-job --ignore-not-found
    kc delete deployment,service -l app.kubernetes.io/component=mongo-probe --ignore-not-found ;;
  *) echo "usage: $0 render|legs|up|run|down|delete-jobs|delete" >&2; exit 2 ;;
esac
