#!/usr/bin/env bash
# The MySQL probe on Kubernetes (specs/semconv-v1.45 SM11, design SV-D9): one
# MySQL 8.4.11 (by digest, data on emptyDir, file-mounted Secrets) and one probe
# Job per client, in the test namespace only. Each Job runs five statements
# (CREATE TABLE, parameterized INSERT and SELECT, duplicate-key INSERT 1062,
# parameterized syntax error 1064) and exports through the node-local OTel
# agent; testing/k8s/verify.py mysql --run <id> checks the backends.
#
# Usage: testing/k8s/mysql/probe.sh <action>
#   render          print every manifest, <generated> in place of the secret values (offline)
#   apply-db        create the Secret (only when absent: generated passwords, never printed),
#                   the MySQL Deployment and Service; wait for the rollout
#   run             the probe Jobs of VARIANTS, at most MAX_PARALLEL at a time; each wave is
#                   waited for; exit 1 when a Job did not succeed (its log is printed: the
#                   probes print no secret, no DSN and no driver text)
#   delete          the probe Jobs, the MySQL Deployment, Service and Secret
#   delete-jobs     the probe Jobs only (MySQL stays for a rerun)
# Env: KUBE_CONTEXT (k8s01), NAMESPACE (dev-otel-libs), REGISTRY
#      (harbor.staffops.space/development), TAG (short HEAD sha, as build-mysqlprobe.sh),
#      RUN (run id, default UTC timestamp), VARIANTS (default: all seven below),
#      MAX_PARALLEL (2), WAIT_TIMEOUT (seconds per wave, 300), ROLLOUT_TIMEOUT (seconds, 300)
# Variants (service mysql-probe-<variant>): go, python-pymysql, python-mysqlclient,
#   python-sqlalchemy, node, dotnet-mc26 (MySqlConnector 2.6.2), dotnet-mc30 (3.0.0).
set -euo pipefail
set +x # never trace: secret values pass through shell variables

here="$(cd "$(dirname "$0")" && pwd)"
action=${1:-}
ctx=${KUBE_CONTEXT:-k8s01}
ns=${NAMESPACE:-dev-otel-libs}
registry=${REGISTRY:-harbor.staffops.space/development}
tag=${TAG:-$(git -C "$here" rev-parse --short HEAD 2>/dev/null || echo unknown)}
run=${RUN:-$(date -u +%Y%m%dt%H%M%S)}
all_variants="go python-pymysql python-mysqlclient python-sqlalchemy node dotnet-mc26 dotnet-mc30"
variants=${VARIANTS:-$all_variants}
max_parallel=${MAX_PARALLEL:-2}
wait_timeout=${WAIT_TIMEOUT:-300}
rollout_timeout=${ROLLOUT_TIMEOUT:-300}
agent=http://otel-agent-collector.opentelemetry.svc.cluster.local:4317

# Docker Hub, pinned by multi-arch index digest (read 2026-12-10 with
# `docker buildx imagetools inspect docker.io/library/mysql:8.4.11`).
mysql_image=docker.io/library/mysql:8.4.11@sha256:0f51e63e537a1f176423fa03ef559aabe6fa4372a53160a44bc7e75da7d15364
db_name=probe-mysql
# A Service port other than MySQL's default, so server.port must be on every span and point.
db_port=3307
database=probe
db_user=probe

# ── validation (before anything is rendered or applied)
for v in $variants; do
  case " $all_variants " in *" $v "*) ;; *) echo "probe: unknown variant '$v' ($all_variants)" >&2; exit 2 ;; esac
done
[ -n "${variants// /}" ] || { echo "probe: VARIANTS is empty" >&2; exit 2; }
[[ "$run" =~ ^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$ ]] ||
  { echo "probe: RUN '$run' must be 1-32 characters of [a-z0-9-], alphanumeric at both ends" >&2; exit 2; }
if ! [[ "$tag" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]] || [ "$tag" = latest ]; then
  echo "probe: TAG '$tag' is not a valid image tag (or is latest)" >&2; exit 2
fi
for n in "$max_parallel" "$wait_timeout" "$rollout_timeout"; do
  [[ "$n" =~ ^[1-9][0-9]*$ ]] || { echo "probe: MAX_PARALLEL, WAIT_TIMEOUT and ROLLOUT_TIMEOUT must be positive whole numbers" >&2; exit 2; }
done
[ "$max_parallel" -le 3 ] || { echo "probe: MAX_PARALLEL above 3 (cluster rule: at most 2-3 new pods at a time)" >&2; exit 2; }

# variant <name>: sets image_target, uid, probe_variant, cpu_m, mem_mi, lim_mi.
variant() {
  probe_variant=$1
  case "$1" in
    go) image_target=go uid=65534 cpu_m=10 mem_mi=32 lim_mi=128 ;;
    python-pymysql|python-mysqlclient|python-sqlalchemy)
      image_target=python uid=65532 cpu_m=25 mem_mi=96 lim_mi=256 probe_variant=${1#python-} ;;
    node) image_target=node uid=1000 cpu_m=25 mem_mi=96 lim_mi=256 ;;
    dotnet-mc26) image_target=dotnet26 uid=1654 cpu_m=25 mem_mi=128 lim_mi=384 ;;
    dotnet-mc30) image_target=dotnet30 uid=1654 cpu_m=25 mem_mi=128 lim_mi=384 ;;
  esac
}

labels() { # <indent> <name> <component>
  sed "s/^/$1/" <<YAML
app.kubernetes.io/name: $2
app.kubernetes.io/part-of: otel-libs
app.kubernetes.io/component: $3
YAML
}

# ── Secret: printf only (no heredoc), so no secret byte goes to a temp file.
render_secret() { # <root password> <probe password>
  printf -- '---\napiVersion: v1\nkind: Secret\nmetadata:\n  name: %s-auth\n  namespace: %s\n  labels:\n' "$db_name" "$ns"
  labels '    ' "$db_name-auth" mysql-probe
  printf 'type: Opaque\nstringData:\n'
  printf '  root: "%s"\n' "$1"
  printf '  password: "%s"\n' "$2"
}

render_db() {
  cat <<YAML
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: $db_name
  namespace: $ns
  labels:
$(labels '    ' "$db_name" mysql-probe)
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
$(labels '        ' "$db_name" mysql-probe)
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      terminationGracePeriodSeconds: 30
      containers:
        - name: mysql
          image: $mysql_image
          imagePullPolicy: IfNotPresent
          # Small footprint: no performance_schema, no binary log, no X protocol, a 32 MiB buffer pool.
          args:
            - mysqld
            - --innodb-buffer-pool-size=32M
            - --innodb-redo-log-capacity=8M
            - --performance-schema=OFF
            - --skip-log-bin
            - --mysqlx=OFF
            - --max-connections=20
            - --skip-name-resolve
          ports:
            - name: mysql
              containerPort: 3306
          env:
            # Passwords are files, never env values.
            - {name: MYSQL_ROOT_PASSWORD_FILE, value: /run/secrets/mysql/root}
            - {name: MYSQL_DATABASE, value: $database}
            - {name: MYSQL_USER, value: $db_user}
            - {name: MYSQL_PASSWORD_FILE, value: /run/secrets/mysql/password}
            - {name: MYSQL_INITDB_SKIP_TZINFO, value: "1"}
          # mysqladmin ping exits 0 whenever the server answers on TCP (also "access denied"):
          # during initialization the entrypoint's temporary server has no TCP listener.
          startupProbe:
            exec:
              command: ["mysqladmin", "ping", "-h", "127.0.0.1", "--protocol=TCP", "--silent"]
            periodSeconds: 5
            failureThreshold: 60
          readinessProbe:
            exec:
              command: ["mysqladmin", "ping", "-h", "127.0.0.1", "--protocol=TCP", "--silent"]
            periodSeconds: 10
          livenessProbe:
            tcpSocket: {port: 3306}
            periodSeconds: 20
          resources:
            requests: {cpu: 50m, memory: 192Mi}
            limits: {memory: 512Mi}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - {name: data, mountPath: /var/lib/mysql}
            - {name: run, mountPath: /var/run/mysqld}
            - {name: tmp, mountPath: /tmp}
            - {name: auth, mountPath: /run/secrets/mysql, readOnly: true}
      volumes:
        - name: data
          emptyDir: {sizeLimit: 1Gi}
        - name: run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
        - name: auth
          secret:
            secretName: $db_name-auth
            defaultMode: 0440
---
apiVersion: v1
kind: Service
metadata:
  name: $db_name
  namespace: $ns
  labels:
$(labels '    ' "$db_name" mysql-probe)
spec:
  selector:
    app.kubernetes.io/name: $db_name
  ports:
    - name: mysql
      port: $db_port
      targetPort: 3306
      appProtocol: tcp
YAML
}

render_job() { # <variant>
  variant "$1"
  cat <<YAML
---
apiVersion: batch/v1
kind: Job
metadata:
  name: mysqlprobe-$1-$run
  namespace: $ns
  labels:
$(labels '    ' "mysqlprobe-$1" mysql-probe-job)
    otel-libs/variant: $1
    otel-libs/run: "$run"
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 300
  ttlSecondsAfterFinished: 86400
  template:
    metadata:
      labels:
$(labels '        ' "mysqlprobe-$1" mysql-probe-job)
        otel-libs/variant: $1
        otel-libs/run: "$run"
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: $uid
        runAsGroup: $uid
        fsGroup: $uid
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: probe
          image: $registry/otel-libs-mysqlprobe-$image_target:$tag
          imagePullPolicy: Always
          env:
            - {name: OTEL_SERVICE_NAME, value: mysql-probe-$1}
            - {name: OTEL_RESOURCE_ATTRIBUTES, value: "deployment.environment.name=dev,otel_libs.run=$run"}
            - {name: OTEL_EXPORTER_OTLP_ENDPOINT, value: $agent}
            - {name: OTEL_EXPORTER_OTLP_PROTOCOL, value: grpc}
            - {name: OTEL_METRIC_EXPORT_INTERVAL, value: "1000"}
            - {name: MYSQL_HOST, value: $db_name}
            - {name: MYSQL_PORT, value: "$db_port"}
            - {name: MYSQL_DATABASE, value: $database}
            - {name: MYSQL_USER, value: $db_user}
            - {name: MYSQL_PASSWORD_FILE, value: /run/secrets/mysql/password}
            - {name: PROBE_VARIANT, value: $probe_variant}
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
            - {name: auth, mountPath: /run/secrets/mysql, readOnly: true}
      volumes:
        - name: tmp
          emptyDir: {}
        - name: auth
          secret:
            secretName: $db_name-auth
            defaultMode: 0440
            items:
              - {key: password, path: password}
YAML
}

kc() { kubectl --context "$ctx" -n "$ns" "$@"; }

apply_db() {
  if kc get secret "$db_name-auth" -o name >/dev/null 2>&1; then
    echo "probe: Secret $db_name-auth exists; kept"
  else
    local root_pw probe_pw
    root_pw=$(openssl rand -hex 24)
    probe_pw=$(openssl rand -hex 24)
    render_secret "$root_pw" "$probe_pw" | kc create -f - >/dev/null
    unset root_pw probe_pw
    echo "probe: Secret $db_name-auth created (values not printed)"
  fi
  render_db | kc apply -f -
  kc rollout status "deployment/$db_name" --timeout="${rollout_timeout}s"
}

# wait_wave <variants>: 0 when every Job of the wave succeeded.
wait_wave() {
  local want deadline out ok failed v
  want=$(wc -w <<<"$1" | tr -d ' ')
  deadline=$(( SECONDS + wait_timeout ))
  while :; do
    ok=0 failed=""
    for v in $1; do
      out=$(kc get job "mysqlprobe-$v-$run" -o jsonpath='{.status.succeeded},{.status.failed}' 2>/dev/null || echo ",")
      if [ "${out%%,*}" = 1 ]; then ok=$((ok + 1)); fi
      if [ -n "${out#*,}" ] && [ "${out#*,}" != 0 ]; then failed="$failed $v"; fi
    done
    if [ -n "$failed" ]; then echo "probe: failed:$failed" >&2; return 1; fi
    [ "$ok" -lt "$want" ] || { echo "probe: wave succeeded:$(tr '\n' ' ' <<<"$1")"; return 0; }
    if [ "$SECONDS" -ge "$deadline" ]; then echo "probe: timeout, $ok/$want Jobs of the wave succeeded" >&2; return 1; fi
    sleep 5
  done
}

run_jobs() {
  kc rollout status "deployment/$db_name" --timeout=30s >/dev/null ||
    { echo "probe: MySQL is not ready; run apply-db first" >&2; exit 1; }
  local wave="" n=0 rc=0 v
  flush_wave() {
    [ -n "$wave" ] || return 0
    local manifests="" w
    for w in $wave; do manifests+=$(render_job "$w")$'\n'; done
    kc apply -f - <<<"$manifests"
    if ! wait_wave "$wave"; then
      rc=1
      for w in $wave; do
        echo "── log of mysqlprobe-$w-$run" >&2
        kc logs "job/mysqlprobe-$w-$run" --tail=50 >&2 || true
      done
    fi
    wave="" n=0
  }
  for v in $variants; do
    wave="$wave $v" n=$((n + 1))
    [ "$n" -lt "$max_parallel" ] || flush_wave
  done
  flush_wave
  echo "probe: run=$run tag=$tag; in >= 3 min (settle 2 min + service-graph flush 60 s) check with: python3 -I testing/k8s/verify.py mysql --run $run"
  return "$rc"
}

case "$action" in
  render)
    render_secret '<generated>' '<generated>'
    render_db
    for v in $variants; do render_job "$v"; done
    ;;
  apply-db) apply_db ;;
  run) run_jobs ;;
  delete-jobs)
    kc delete job -l app.kubernetes.io/component=mysql-probe-job --ignore-not-found ;;
  delete)
    kc delete job -l app.kubernetes.io/component=mysql-probe-job --ignore-not-found
    kc delete deployment,service,secret -l app.kubernetes.io/component=mysql-probe --ignore-not-found ;;
  *) echo "usage: $0 render|apply-db|run|delete-jobs|delete" >&2; exit 2 ;;
esac
