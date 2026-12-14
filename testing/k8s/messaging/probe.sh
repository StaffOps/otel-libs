#!/usr/bin/env bash
# The messaging probe on Kubernetes (specs/messaging-instrumentation MX15, design MQ-D22): one
# single-node Kafka (KRaft, apache/kafka 4.4.0 by digest) and one RabbitMQ (4.4.1-alpine by digest)
# in the test namespace, both on emptyDir, and one probe Job per leg, run one at a time. A leg is
# one pod, so at most three pods exist at a time (the two brokers and one probe pod):
#   <lang>-<system>  four containers of one language image: producer, producer-off (sampler
#                    always_off), consumer, linkonly; services mq-<lang>-<system>-<role>
#   ring-<system>    four containers, one per language (go starts on ring.0; dotnet 0->1, python
#                    1->2, node 2->3, go consumes ring.3); services mq-<lang>-<system>-ring
# The probe contract (roles, env, steps, message cases, counts, sync files, span names) is
# testing/k8s/messaging/CONTRACT.md; verify.py messaging --run <id> (testing/k8s/messagingprobe.py)
# checks the backends.
#
# Kafka is reached through the Service probe-kafka-bootstrap:9092, while the broker advertises
# broker.probe-kafka.<ns>.svc.cluster.local:9092 (the pod's name in the headless Service
# probe-kafka): server.address must be the bootstrap name (MQ-D6, MQ-D22). Auto topic creation is
# off; `up` creates the run's topics (one partition; <prefix>.big with max.message.bytes=1024).
# RabbitMQ runs with the throwaway user parity-secret-user and vhost parity-secret-vhost (the MQ18
# sentinel prefix); the password is generated into the Secret probe-rabbitmq by `up` and never
# printed. After the RabbitMQ legs `run` saves `rabbitmqctl list_queues name messages_ready` of the
# vhost to $OUT_DIR/<run>-rabbitmq-queues.json for the gauge check (--queues-file).
#
# Usage: testing/k8s/messaging/probe.sh <action>
#   render       print every manifest (brokers and the Jobs of LEGS; offline; the Secret is not
#                rendered: `up` creates it)
#   all          up, run, down (down also on failure or interrupt)
#   up           the Secret, both brokers and their Services; waits for both, then creates the
#                Kafka topics of RUN for LANGS and the ring
#   run          the Jobs of LEGS, one at a time; each is waited for, its logs are printed when it
#                fails, and it is deleted once finished unless KEEP_JOBS=1; then the queue snapshot
#   queues       the RabbitMQ queue snapshot only (written to $OUT_DIR/<run>-rabbitmq-queues.json)
#   down         every probe Job, both brokers, their Services and the Secret
#   delete-jobs  every probe Job
# Env: KUBE_CONTEXT (k8s01), NAMESPACE (dev-otel-libs), REGISTRY
#      (harbor.staffops.space/development), TAG (short HEAD sha, as build-messagingprobe.sh),
#      RUN (run id, default UTC timestamp; the same id for up, run and verify), LEGS (default: the
#      four Kafka legs, ring-kafka, the four RabbitMQ legs, ring-rabbitmq), LANGS (topics of `up`;
#      default the four), WAIT_TIMEOUT (seconds per Job, 480), ROLLOUT_TIMEOUT (seconds, 300),
#      KEEP_JOBS (0), DELAY_S (40: the delayed message's handler sleep, longer than the gateway's
#      tail-sampling decision_wait 30 s plus the service-graph store TTL 2 s), RING_MESSAGES (2),
#      OUT_DIR (${TMPDIR:-/tmp}/otel-libs-mx15)
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
action=${1:-}
ctx=${KUBE_CONTEXT:-k8s01}
ns=${NAMESPACE:-dev-otel-libs}
registry=${REGISTRY:-harbor.staffops.space/development}
tag=${TAG:-$(git -C "$here" rev-parse --short HEAD 2>/dev/null || echo unknown)}
run=${RUN:-$(date -u +%Y%m%dt%H%M%S)}
all_langs="go python node dotnet"
all_systems="kafka rabbitmq"
all_legs="go-kafka python-kafka node-kafka dotnet-kafka ring-kafka go-rabbitmq python-rabbitmq node-rabbitmq dotnet-rabbitmq ring-rabbitmq"
legs=${LEGS:-$all_legs}
langs=${LANGS:-$all_langs}
wait_timeout=${WAIT_TIMEOUT:-480}
rollout_timeout=${ROLLOUT_TIMEOUT:-300}
keep_jobs=${KEEP_JOBS:-0}
delay_s=${DELAY_S:-40}
ring_messages=${RING_MESSAGES:-2}
out_dir=${OUT_DIR:-${TMPDIR:-/tmp}/otel-libs-mx15}
agent=http://otel-agent-collector.opentelemetry.svc.cluster.local:4317

# Docker Hub, pinned by multi-arch index digest (read 2026-12-14 from registry-1.docker.io; the
# tags of the CI broker service containers, .github/workflows/ci.yml).
kafka_image=docker.io/apache/kafka:4.4.0@sha256:833b867a9585a141da455dc2b57431c65cbccb27f11c91f694444cca9f777e0f
rabbitmq_image=docker.io/library/rabbitmq:4.4.1-alpine@sha256:b88d9adc356e6b754d0e22610752aec36b9f79f472ed3bdc6b99fc7e898dca1b
kafka_bootstrap=probe-kafka-bootstrap:9092
rabbitmq_user=parity-secret-user
rabbitmq_vhost=parity-secret-vhost
secret=probe-rabbitmq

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
for n in "$wait_timeout" "$rollout_timeout" "$delay_s" "$ring_messages"; do
  [[ "$n" =~ ^[1-9][0-9]*$ ]] ||
    { echo "probe: WAIT_TIMEOUT, ROLLOUT_TIMEOUT, DELAY_S and RING_MESSAGES must be positive whole numbers" >&2; exit 2; }
done
[ "$delay_s" -le 120 ] || { echo "probe: DELAY_S must be at most 120" >&2; exit 2; }
[ "$ring_messages" -le 10 ] || { echo "probe: RING_MESSAGES must be at most 10" >&2; exit 2; }
case "$keep_jobs" in 0|1) ;; *) echo "probe: KEEP_JOBS must be 0 or 1" >&2; exit 2 ;; esac

# lang <name>: sets uid, cpu_m, mem_mi, lim_mi (per container).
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

pod_security() { # <indent> <uid> <gid>
  sed "s/^/$1/" <<YAML
securityContext:
  runAsNonRoot: true
  runAsUser: $2
  runAsGroup: $3
  fsGroup: $3
  seccompProfile:
    type: RuntimeDefault
YAML
}

render_brokers() {
  cat <<YAML
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: probe-kafka
  namespace: $ns
  labels:
$(labels '    ' probe-kafka mq-probe-broker)
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: probe-kafka
  template:
    metadata:
      labels:
$(labels '        ' probe-kafka mq-probe-broker)
    spec:
      # The broker advertises its own name in the headless Service probe-kafka
      # (broker.probe-kafka.$ns.svc.cluster.local); clients bootstrap through the other Service,
      # $kafka_bootstrap, so the two names differ (MQ-D22).
      hostname: broker
      subdomain: probe-kafka
      automountServiceAccountToken: false
      enableServiceLinks: false
$(pod_security '      ' 1000 1000)
      terminationGracePeriodSeconds: 20
      containers:
        - name: kafka
          image: $kafka_image
          imagePullPolicy: IfNotPresent
          env:
            # The single-node KRaft settings of the CI service container (.github/workflows/ci.yml).
            - {name: KAFKA_NODE_ID, value: "1"}
            - {name: KAFKA_PROCESS_ROLES, value: "broker,controller"}
            - {name: KAFKA_LISTENERS, value: "PLAINTEXT://:9092,CONTROLLER://:9093"}
            - {name: KAFKA_ADVERTISED_LISTENERS, value: "PLAINTEXT://broker.probe-kafka.$ns.svc.cluster.local:9092"}
            - {name: KAFKA_CONTROLLER_LISTENER_NAMES, value: CONTROLLER}
            - {name: KAFKA_LISTENER_SECURITY_PROTOCOL_MAP, value: "CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT"}
            - {name: KAFKA_CONTROLLER_QUORUM_VOTERS, value: "1@localhost:9093"}
            - {name: KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR, value: "1"}
            - {name: KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR, value: "1"}
            - {name: KAFKA_TRANSACTION_STATE_LOG_MIN_ISR, value: "1"}
            - {name: KAFKA_SHARE_COORDINATOR_STATE_TOPIC_REPLICATION_FACTOR, value: "1"}
            - {name: KAFKA_SHARE_COORDINATOR_STATE_TOPIC_MIN_ISR, value: "1"}
            - {name: KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS, value: "0"}
            - {name: KAFKA_AUTO_CREATE_TOPICS_ENABLE, value: "false"}
            - {name: KAFKA_LOG_DIRS, value: /var/lib/kafka/data}
            - {name: KAFKA_LOG_RETENTION_HOURS, value: "6"}
            # An explicit small heap (the image default is 1 GiB).
            - {name: KAFKA_HEAP_OPTS, value: "-Xmx384m -Xms384m"}
          ports:
            - name: kafka
              containerPort: 9092
          startupProbe:
            tcpSocket: {port: 9092}
            periodSeconds: 3
            failureThreshold: 60
          readinessProbe:
            tcpSocket: {port: 9092}
            periodSeconds: 10
          livenessProbe:
            tcpSocket: {port: 9092}
            periodSeconds: 20
          resources:
            requests: {cpu: 100m, memory: 640Mi}
            limits: {memory: 1Gi}
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - {name: data, mountPath: /var/lib/kafka/data}
            - {name: config, mountPath: /mnt/shared/config}
            - {name: tmp, mountPath: /tmp}
      volumes:
        - name: data
          emptyDir: {sizeLimit: 1Gi}
        - name: config
          emptyDir: {sizeLimit: 16Mi}
        - name: tmp
          emptyDir: {sizeLimit: 64Mi}
---
apiVersion: v1
kind: Service
metadata:
  name: probe-kafka
  namespace: $ns
  labels:
$(labels '    ' probe-kafka mq-probe-broker)
spec:
  # Headless: broker.probe-kafka resolves to the pod (the advertised listener); published before
  # the pod is Ready, so the topic creation of \`up\` can start as soon as the port answers.
  clusterIP: None
  publishNotReadyAddresses: true
  selector:
    app.kubernetes.io/name: probe-kafka
  ports:
    - {name: kafka, port: 9092, targetPort: 9092, appProtocol: tcp}
---
apiVersion: v1
kind: Service
metadata:
  name: probe-kafka-bootstrap
  namespace: $ns
  labels:
$(labels '    ' probe-kafka mq-probe-broker)
spec:
  selector:
    app.kubernetes.io/name: probe-kafka
  ports:
    - {name: kafka, port: 9092, targetPort: 9092, appProtocol: tcp}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: probe-rabbitmq
  namespace: $ns
  labels:
$(labels '    ' probe-rabbitmq mq-probe-broker)
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: probe-rabbitmq
  template:
    metadata:
      labels:
$(labels '        ' probe-rabbitmq mq-probe-broker)
    spec:
      automountServiceAccountToken: false
      enableServiceLinks: false
      # The image's rabbitmq user (uid 100, gid 101 in the 4.4 alpine Dockerfile).
$(pod_security '      ' 100 101)
      terminationGracePeriodSeconds: 20
      containers:
        - name: rabbitmq
          image: $rabbitmq_image
          imagePullPolicy: IfNotPresent
          env:
            # Throwaway user and vhost; the parity-secret prefix is the MQ18 sentinel.
            - {name: RABBITMQ_DEFAULT_USER, value: $rabbitmq_user}
            - {name: RABBITMQ_DEFAULT_VHOST, value: $rabbitmq_vhost}
            - name: RABBITMQ_DEFAULT_PASS
              valueFrom:
                secretKeyRef: {name: $secret, key: password}
          ports:
            - name: amqp
              containerPort: 5672
          startupProbe:
            tcpSocket: {port: 5672}
            periodSeconds: 3
            failureThreshold: 60
          readinessProbe:
            exec:
              command: ["rabbitmq-diagnostics", "-q", "ping"]
            periodSeconds: 10
            timeoutSeconds: 10
          livenessProbe:
            tcpSocket: {port: 5672}
            periodSeconds: 20
          resources:
            requests: {cpu: 50m, memory: 192Mi}
            limits: {memory: 512Mi}
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - {name: data, mountPath: /var/lib/rabbitmq}
            - {name: tmp, mountPath: /tmp}
      volumes:
        - name: data
          emptyDir: {sizeLimit: 512Mi}
        - name: tmp
          emptyDir: {sizeLimit: 64Mi}
---
apiVersion: v1
kind: Service
metadata:
  name: probe-rabbitmq
  namespace: $ns
  labels:
$(labels '    ' probe-rabbitmq mq-probe-broker)
spec:
  selector:
    app.kubernetes.io/name: probe-rabbitmq
  ports:
    - {name: amqp, port: 5672, targetPort: 5672, appProtocol: amqp}
YAML
}

# container <indent> <name> <lang> <system> <role> <variant> [extra env lines...]
container() {
  local ind=$1 name=$2 g=$3 sys=$4 role=$5 variant=$6
  shift 6
  lang "$g"
  local svc="mq-$g-$sys-$role" cmd=""
  [ "$g" != go ] || cmd="command: [\"/usr/local/bin/${sys}probe\"]"
  {
    cat <<YAML
- name: $name
  image: $registry/otel-libs-mqprobe-$g:$tag
  imagePullPolicy: Always
YAML
    [ -z "$cmd" ] || printf '  %s\n' "$cmd"
    cat <<YAML
  env:
    - {name: OTEL_SERVICE_NAME, value: $svc}
    - {name: OTEL_RESOURCE_ATTRIBUTES, value: "deployment.environment.name=dev,otel_libs.run=$run,otel_libs.leg=$variant,otel_libs.role=$role"}
    - {name: OTEL_EXPORTER_OTLP_ENDPOINT, value: $agent}
    - {name: OTEL_EXPORTER_OTLP_PROTOCOL, value: grpc}
    - {name: OTEL_METRIC_EXPORT_INTERVAL, value: "1000"}
    - {name: OTEL_BSP_SCHEDULE_DELAY, value: "1000"}
YAML
    [ "$role" != producer-off ] || printf '    - {name: OTEL_TRACES_SAMPLER, value: always_off}\n'
    cat <<YAML
    - {name: PROBE_LANG, value: $g}
    - {name: PROBE_SYSTEM, value: $sys}
    - {name: PROBE_ROLE, value: $role}
    - {name: PROBE_RUN, value: "$run"}
    - {name: PROBE_DELAY_S, value: "$delay_s"}
    - {name: PROBE_TIMEOUT_S, value: "360"}
    - {name: PROBE_LINGER_S, value: "6"}
    - {name: PROBE_SYNC_DIR, value: /sync}
YAML
    local line
    for line in "$@"; do printf '    - %s\n' "$line"; done
    if [ "$sys" = kafka ]; then
      printf '    - {name: KAFKA_BOOTSTRAP, value: "%s"}\n' "$kafka_bootstrap"
    else
      cat <<YAML
    - {name: RABBITMQ_HOST, value: probe-rabbitmq}
    - {name: RABBITMQ_PORT, value: "5672"}
    - {name: RABBITMQ_USER, value: $rabbitmq_user}
    - {name: RABBITMQ_VHOST, value: $rabbitmq_vhost}
    - name: RABBITMQ_PASSWORD
      valueFrom:
        secretKeyRef: {name: $secret, key: password}
YAML
    fi
    cat <<YAML
  resources:
    requests: {cpu: ${cpu_m}m, memory: ${mem_mi}Mi}
    limits: {memory: ${lim_mi}Mi}
  securityContext:
    runAsNonRoot: true
    runAsUser: $uid
    runAsGroup: $uid
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities:
      drop: ["ALL"]
  volumeMounts:
    - {name: tmp-$name, mountPath: /tmp}
    - {name: sync, mountPath: /sync}
YAML
  } | sed "s/^/$ind/"
}

render_job() { # <variant>
  local variant=$1 sys=${1#*-} first=${1%%-*} name="mqprobe-$1-$run" c names="" g role
  cat <<YAML
---
apiVersion: batch/v1
kind: Job
metadata:
  name: $name
  namespace: $ns
  labels:
$(labels '    ' "mqprobe-$variant" mq-probe-job "$variant")
    otel-libs/run: "$run"
spec:
  backoffLimit: 0
  activeDeadlineSeconds: $(( wait_timeout + 60 ))
  ttlSecondsAfterFinished: 86400
  template:
    metadata:
      labels:
$(labels '        ' "mqprobe-$variant" mq-probe-job "$variant")
        otel-libs/run: "$run"
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      enableServiceLinks: false
      securityContext:
        # Each container sets its own user; fsGroup 65534 makes the shared /sync writable for all.
        runAsNonRoot: true
        fsGroup: 65534
        seccompProfile:
          type: RuntimeDefault
      containers:
YAML
  if [ "$first" = ring ]; then
    local in out start
    for g in go dotnet python node; do
      case "$g" in
        go) in=3 out="" start=0 ;;
        dotnet) in=0 out=1 start="" ;;
        python) in=1 out=2 start="" ;;
        node) in=2 out=3 start="" ;;
      esac
      container '        ' "$g" "$g" "$sys" ring "$variant" \
        "{name: PROBE_RING_PREFIX, value: \"mq.$run.ring\"}" \
        "{name: PROBE_RING_IN, value: \"$in\"}" \
        "{name: PROBE_RING_OUT, value: \"$out\"}" \
        "{name: PROBE_RING_START, value: \"$start\"}" \
        "{name: PROBE_RING_MESSAGES, value: \"$ring_messages\"}" \
        "{name: PROBE_RING_PEERS, value: \"$([ "$g" = go ] && echo 'dotnet python node')\"}" \
        "{name: KAFKA_GROUP, value: \"mq.$run.ring.$g\"}"
      names+=" $g"
    done
  else
    g=$first
    for role in consumer linkonly producer producer-off; do
      container '        ' "$role" "$g" "$sys" "$role" "$variant" \
        "{name: PROBE_PREFIX, value: \"mq.$run.$g\"}" \
        "{name: KAFKA_GROUP, value: \"mq.$run.$g.$role\"}"
      names+=" $role"
    done
  fi
  printf '      volumes:\n        - name: sync\n          emptyDir: {sizeLimit: 1Mi}\n'
  for c in $names; do
    printf '        - name: tmp-%s\n          emptyDir: {sizeLimit: 64Mi}\n' "$c"
  done
}

kc() { kubectl --context "$ctx" -n "$ns" "$@"; }

# Topics of the run: per language main, linkonly, big (max.message.bytes=1024); the ring 0..3.
topic_specs() {
  local g i
  for g in $langs; do
    printf 'mq.%s.%s.main -\n' "$run" "$g"
    printf 'mq.%s.%s.linkonly -\n' "$run" "$g"
    printf 'mq.%s.%s.big max.message.bytes=1024\n' "$run" "$g"
  done
  for i in 0 1 2 3; do printf 'mq.%s.ring.%s -\n' "$run" "$i"; done
}

create_topics() {
  local script deadline
  # One exec, one JVM per topic; --if-not-exists makes a re-run of `up` harmless.
  # The tool JVM gets a small heap of its own (the container's KAFKA_HEAP_OPTS is the broker's).
  script='set -e; export KAFKA_HEAP_OPTS=-Xmx128m; while read -r t c; do
    if [ "$c" = - ]; then extra=""; else extra="--config $c"; fi
    /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --create --if-not-exists \
      --topic "$t" --partitions 1 --replication-factor 1 $extra >/dev/null
    echo "topic $t"
  done'
  deadline=$(( SECONDS + rollout_timeout ))
  until topic_specs | kc exec -i deployment/probe-kafka -c kafka -- sh -c "$script"; do
    if [ "$SECONDS" -ge "$deadline" ]; then echo "probe: could not create the Kafka topics" >&2; return 1; fi
    echo "probe: Kafka not ready for topics yet; retrying" >&2
    sleep 5
  done
}

ensure_secret() {
  if kc get secret "$secret" -o name >/dev/null 2>&1; then return 0; fi
  local pw
  # A throwaway password with the sentinel prefix; never printed.
  pw="parity-secret-$(LC_ALL=C tr -dc 'a-f0-9' </dev/urandom | head -c 24)"
  kc create secret generic "$secret" --from-literal=password="$pw" >/dev/null
  kc label secret "$secret" app.kubernetes.io/part-of=otel-libs app.kubernetes.io/component=mq-probe-broker >/dev/null
  echo "probe: secret $secret created"
}

up() {
  ensure_secret || return 1
  render_brokers | kc apply -f - || return 1
  kc rollout status deployment/probe-kafka --timeout="${rollout_timeout}s" || return 1
  kc rollout status deployment/probe-rabbitmq --timeout="${rollout_timeout}s" || return 1
  create_topics || return 1
  echo "probe: brokers ready; Kafka bootstrap $kafka_bootstrap, RabbitMQ probe-rabbitmq:5672 vhost $rabbitmq_vhost"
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

queues() {
  local file="$out_dir/$run-rabbitmq-queues.json"
  mkdir -p "$out_dir"
  # Names and ready counts only (no message contents).
  kc exec deployment/probe-rabbitmq -c rabbitmq -- \
    rabbitmqctl list_queues -q -p "$rabbitmq_vhost" name messages_ready --formatter json >"$file.tmp" || return 1
  mv "$file.tmp" "$file"
  echo "probe: queue snapshot $file"
}

run_jobs() {
  local rc=0 v name rabbit=0
  kc rollout status deployment/probe-kafka --timeout=30s >/dev/null &&
    kc rollout status deployment/probe-rabbitmq --timeout=30s >/dev/null ||
    { echo "probe: the brokers are not ready; run '$0 up' first" >&2; return 1; }
  # One Job at a time: the owner's pod budget is two to three pods (two brokers + one probe pod).
  for v in $legs; do
    name="mqprobe-$v-$run"
    case "$v" in *-rabbitmq) rabbit=1 ;; esac
    if ! render_job "$v" | kc apply -f -; then
      rc=1
      continue
    fi
    if ! wait_job "$name"; then
      rc=1
      echo "── logs of $name" >&2
      kc logs "job/$name" --all-containers --prefix --tail=60 >&2 || true
    fi
    if [ "$keep_jobs" = 0 ]; then kc delete job "$name" --ignore-not-found --wait=true >/dev/null; fi
  done
  if [ "$rabbit" = 1 ]; then queues || rc=1; fi
  echo "probe: run=$run tag=$tag legs=$legs; in >= 3 min (settle 2 min + service-graph flush 60 s) check with:"
  echo "  python3 -I testing/k8s/verify.py messaging --run $run$([ "$rabbit" = 1 ] && echo " --queues-file $out_dir/$run-rabbitmq-queues.json")"
  return "$rc"
}

down() {
  kc delete job -l app.kubernetes.io/component=mq-probe-job --ignore-not-found
  kc delete deployment,service -l app.kubernetes.io/component=mq-probe-broker --ignore-not-found --wait=true
  kc delete secret "$secret" --ignore-not-found
}

all() {
  local rc=0
  trap 'down; exit 130' INT TERM HUP
  if up; then run_jobs || rc=1; else rc=1; fi
  down
  trap - INT TERM HUP
  return "$rc"
}

case "$action" in
  render)
    render_brokers
    for v in $legs; do render_job "$v"; done
    ;;
  all) all ;;
  up) up ;;
  run) run_jobs ;;
  queues) queues ;;
  down) down ;;
  delete-jobs) kc delete job -l app.kubernetes.io/component=mq-probe-job --ignore-not-found ;;
  *) echo "usage: $0 render|all|up|run|queues|down|delete-jobs" >&2; exit 2 ;;
esac
