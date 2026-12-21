#!/usr/bin/env bash
# Demo environment on the test cluster (specs/demo-environment). Task DE2:
# the shared backing services — one PostgreSQL and one Redis for every
# language (DE-D4), credentials generated once and never printed (DE-D13),
# requests from the Budget table (DE-D12). Task DE4: the demo apps — per
# language a worker, an api and a backend Deployment (+ Service for api and
# backend), one container per pod (DE-D2 split layout).
#
#   demo-postgres  postgres:17.11-alpine by digest, data on emptyDir; one
#                  database and one role demo_<lang> per language, each role
#                  allowed to connect to its own database only. Roles are
#                  created from SCRAM-SHA-256 verifiers (scram.py, password on
#                  stdin) by an initdb script held in a Secret, so the server
#                  never sees a role's plaintext; the script runs with
#                  log_min_error_statement=panic.
#   demo-redis     redis:7.4.12-alpine by digest; redis.conf (requirepass)
#                  from a Secret; probes read the password from the mounted
#                  file into REDISCLI_AUTH, never `-a`. No persistence. No
#                  password is a container env value (PostgreSQL reads
#                  POSTGRES_PASSWORD_FILE).
#   demo-kafka     apache/kafka:4.4.0 by digest (task MX18, messaging MQ-D25
#                  item 9): single-node KRaft, one plaintext listener
#                  advertised as demo-kafka:9092 (inside the namespace, no
#                  credentials), heap -Xmx384m -Xms384m, no automatic topic
#                  creation (the apps declare their topics, MQ-D25 item 2),
#                  short retention by time and size, data on emptyDir.
#   demo-rabbitmq  rabbitmq:4.4.1-alpine by digest: user and password in a
#                  rabbitmq.conf from the Secret demo-rabbitmq-auth, mounted
#                  as a file (mode 0440, DE-D13); readiness
#                  `rabbitmq-diagnostics -q ping`, liveness a TCP check;
#                  neither probe uses the password. Data on emptyDir.
#   demo-mongo     mongo:8.0.40 by digest (MongoDB MG-D10): mongod run
#                  directly as a single-member replica set "demo" whose member
#                  is demo-mongo:27017, behind a headless Service that
#                  publishes not-ready addresses; a second container rs-init
#                  initiates the set (idempotent, 120 s cap, then exits
#                  non-zero) and then sleeps; readiness: writable primary.
#                  WiredTiger cache 0.25 GB, no credentials, data on emptyDir.
#   demo-<lang>-worker|api|backend
#                  images from testing/k8s/build-demo.sh; OTLP/gRPC to the
#                  node-local agent, service name demo-<lang>-<app>, resource
#                  deployment.environment.name=dev,otel_libs.run=<run>, 10 s
#                  metric interval (DE-D2). The worker and the api mount the
#                  `password` key of demo-redis-auth, the backend its key
#                  demo_<lang> of demo-postgres-auth, as files (mode 0440,
#                  group = fsGroup) read through DEMO_*_PASSWORD_FILE: no
#                  password is a container env value (DE-D13 r3.3). Probes:
#                  api GET /health, backend grpc.health.v1 (startup and
#                  readiness; liveness is a TCP check, so a backing-service
#                  blip makes a pod unready, not restarted).
#
# Usage: testing/k8s/demo/demo.sh apply [--lang <lang> | --all]
#                                 | scale --lang <lang> <n> | scale --all <n>
#                                 | delete --lang <lang> | delete --all | render
#   apply   (no option) the backing services only. K-D2 pre-flight, then
#           creates the Secrets (stringData through `kubectl create -f -`;
#           never client-side apply, which stores the plaintext in the
#           last-applied annotation, never --from-literal) and server-side
#           applies the Deployments and Services; after the rollout it checks
#           the init (no PostgreSQL restart, the four roles exist). If the
#           five backing services (demo-postgres, demo-redis, demo-kafka,
#           demo-rabbitmq, demo-mongo) already run, of one run and with their
#           Secrets, it creates nothing, re-checks the init and prints their
#           run id: passwords live for the backing services' lifetime
#           (apply -> delete --all), and language rotation windows reuse them
#           (DE-D13). Any other state (some of the five, or a Secret missing)
#           is a partial state: it says so and creates nothing. An explicit
#           RUN that differs from the running services' run is an error.
#   apply --lang <lang>  the backing services as above (reused when running),
#           then the apps of one language, with the backing services' run
#           id. K-D2 pre-flight on the apps' requests (already running app
#           pods of the language are counted again: conservative).
#   apply --all  ONE K-D2 pre-flight, before anything is created, for the
#           apps of every language in LANGS plus the five backing services
#           when this call creates them (reused ones already hold their
#           requests on the node). When it does not fit, nothing is applied
#           and it says "does not fit; ask the owner (MQ-D25 item 9)":
#           languages are not rotated for the combined window (soak K-D2
#           correction 2026-12-16). Then as apply --lang, for every language.
#           During the rollout and DEMO_WATCH_SECONDS after it, the K-D2
#           FailedScheduling watch (schedwatch.py) runs; on a hit the apps of
#           this apply are scaled to 0 and apply fails; when every look-up
#           was blind (schedwatch exit 2) apply fails too, with the apps left
#           up, and a partly blind watch is a warning with the counts. The
#           apps are applied with --force-conflicts: after `scale`, the
#           `kubectl` field manager owns .spec.replicas, and a plain
#           server-side apply of replicas 1 would fail with a conflict.
#   scale --lang <lang> <n> | --all <n>  sets the replicas of the demo app
#           Deployments of one language (or of every language in LANGS) to n
#           (0-999); the backing services are never scaled. For n > 0, the
#           K-D2 pre-flight on n times the apps' requests (running app pods
#           counted again: conservative), then the rollout and the
#           FailedScheduling watch as for apply; for n = 0 no pre-flight, and
#           it waits for the pods to go. Refuses when the apps are not applied.
#   delete --lang <lang>  deletes that language's demo apps (label
#           otel-libs/lang), waits for their pods to go, and keeps the
#           backing services.
#   delete --all  deletes everything labelled app.kubernetes.io/component=demo,
#           Secrets included. `delete` without an option refuses.
#   render  prints the manifests (Secrets, backing services, the apps of LANGS)
#           with <generated> in place of every secret value; works offline (no
#           kubectl, openssl or python3 call).
# Env:   KUBE_CONTEXT (k8s01), NAMESPACE (dev-otel-libs) — another target is
#        refused unless DEMO_ALLOW_OTHER_TARGET=1;
#        RUN (run id, default UTC yyyymmddthhmm; label otel-libs/run);
#        LANGS (apps of apply --all and render; default "go python node dotnet");
#        REGISTRY (harbor.staffops.space/development), TAG (default: demo-tag.sh,
#        the newest commit that touched an image input, as build-demo.sh tags;
#        no `latest` fallback, and `latest` is refused). With the default tag,
#        apply --lang/--all first checks read-only that every image exists
#        (`docker buildx imagetools inspect`); an explicit TAG skips the check;
#        DEMO_WATCH_SECONDS (FailedScheduling watch after the rollout, 60);
#        DEMO_ENV_FILE (apply and render: env overrides for the apps, task
#        DE13, design DE-D7 amendments 2026-11-19 and 2026-11-23). One
#        `<lang>/<app> NAME=VALUE` per line, `*` for either part, `#` comment
#        and blank lines skipped. A line replaces the value of a variable the
#        app already sets (same position) or adds a new one after them; two
#        lines setting one name for the same app are an error. Names: OTEL_*
#        and DEMO_* only; denied: OTEL_SERVICE_NAME, OTEL_RESOURCE_ATTRIBUTES,
#        DEMO_PG_*, DEMO_REDIS_*, DEMO_KAFKA_*, DEMO_RABBITMQ_*, DEMO_MONGO_*
#        and DEMO_*_PASSWORD_FILE. Values: no `"`, `\`
#        or control character. Any bad line fails before a write, without
#        printing its value. `render` shows every *_HEADERS value as <set>.
#        DEMO_RESTART_NONCE=<value> is an allowed name the apps ignore: a new
#        value changes the pod template, so apply rolls the Deployment.
#        Without the file the manifests are byte-identical to the hook-less ones.
#        DEMO_RESTORE=1 (apply --lang/--all and scale only; the soak trap,
#        testing/k8s/soak): puts already-running apps back without the hook's
#        values, so the K-D2 capacity pre-flight is skipped (the apps already
#        hold their requests: a restore only removes env or returns to the
#        recorded replica count). Refused with DEMO_ENV_FILE, and refused when
#        any Deployment of those languages is not applied. In restore mode
#        `apply` also refuses when a target runs another image tag than TAG or
#        has replicas 0 (apply would set 1: a scale-up), and `scale` refuses
#        an n above the current replicas of every target (a scale-up runs the
#        normal pre-flight, without DEMO_RESTORE). The rollout and the
#        FailedScheduling watch still run.
set -euo pipefail
set +x # never trace: secret values pass through shell variables

here="$(cd "$(dirname "$0")" && pwd)"
action=${1:-apply}
ctx=${KUBE_CONTEXT:-k8s01}
ns=${NAMESPACE:-dev-otel-libs}
run=${RUN:-$(date -u +%Y%m%dt%H%M)}
run_explicit=${RUN:+yes}

# Docker Hub, pinned by multi-arch index digest (ruling DE-O4; read 2026-11-16).
pg_image=docker.io/library/postgres:17.11-alpine@sha256:e5d2edd28b1f8d40a0a6c0c9cdc545b19b56a0d5d88f94bc11a97d970d4700d0
redis_image=docker.io/library/redis:7.4.12-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe
# The MX15 and MT7 images, pinned by multi-arch index digest (read 2026-12-14 and
# 2026-12-11 from registry-1.docker.io; testing/k8s/messaging/probe.sh,
# testing/k8s/mongo/probe.sh).
kafka_image=docker.io/apache/kafka:4.4.0@sha256:833b867a9585a141da455dc2b57431c65cbccb27f11c91f694444cca9f777e0f
rabbitmq_image=docker.io/library/rabbitmq:4.4.1-alpine@sha256:b88d9adc356e6b754d0e22610752aec36b9f79f472ed3bdc6b99fc7e898dca1b
mongo_image=docker.io/library/mongo:8.0.40@sha256:a41c17abd625b1417858c7c316906cf295f219a8d2fa19340b96be04b3233908
rabbitmq_user=demo
mongo_replset=demo

# The database is shared: every language's role exists whatever LANGS the
# apps later run with (DE-D12 rotation keeps PostgreSQL and Redis up).
langs="go python node dotnet"
selector="app.kubernetes.io/part-of=otel-libs,app.kubernetes.io/component=demo"

# Budget table (design DE-D12, calibrated by DE7 on 2026-11-17), defined
# once: the manifests and the pre-flight both read these.
pg_cpu_m=20 pg_memory_mi=64 pg_limit_mi=256
redis_cpu_m=25 redis_memory_mi=32 redis_limit_mi=128
# Messaging MQ-D25 item 9 and MongoDB MG-D10 (r4.3): the starting values that
# ran in MX15 and MT7, per container; MX18 measures them under the demo load
# and the demo design's Budget table records the result (dated).
kafka_cpu_m=100 kafka_memory_mi=640 kafka_limit_mi=1024
rabbitmq_cpu_m=50 rabbitmq_memory_mi=192 rabbitmq_limit_mi=512
mongo_cpu_m=25 mongo_memory_mi=192 mongo_limit_mi=512
mongo_init_cpu_m=5 mongo_init_memory_mi=32 mongo_init_limit_mi=384 # rs-init container (mongosh is a Node.js process: 128 Mi was OOMKilled on k8s01, mx18a)
run_cpu="$((pg_cpu_m + redis_cpu_m + kafka_cpu_m + rabbitmq_cpu_m + mongo_cpu_m + mongo_init_cpu_m))m"
run_memory="$((pg_memory_mi + redis_memory_mi + kafka_memory_mi + rabbitmq_memory_mi + mongo_memory_mi + mongo_init_memory_mi))Mi"
run_pods=5
backing_services="demo-postgres demo-redis demo-kafka demo-rabbitmq demo-mongo"
backing_secrets="demo-postgres-auth demo-postgres-initdb demo-redis-auth demo-rabbitmq-auth"

# ── Apps (task DE4).
app_langs=${LANGS:-go python node dotnet}
registry=${REGISTRY:-harbor.staffops.space/development}
tag=${TAG:-}
tag_explicit=${TAG:+yes}
backing_created=""
watch_seconds=${DEMO_WATCH_SECONDS:-60}
agent=http://otel-agent-collector.opentelemetry.svc.cluster.local:4317
apps="worker api backend"
http_port=8080 grpc_port=50051

for lang in $app_langs; do
  case "$lang" in
    go|python|node|dotnet) ;;
    *) echo "demo: unknown language '$lang' in LANGS (go python node dotnet)" >&2; exit 2 ;;
  esac
done
[ -n "${app_langs// /}" ] || { echo "demo: LANGS is empty" >&2; exit 2; }
[[ "$watch_seconds" =~ ^[0-9]+$ ]] || { echo "demo: DEMO_WATCH_SECONDS must be a whole number" >&2; exit 2; }

# resolve_tag: the image tag, validated; derived lazily so that commands which
# render no app (delete, apply of the backing services) need no git checkout.
resolve_tag() {
  if [ -z "$tag" ]; then
    tag=$("$here/demo-tag.sh") || exit 2
  fi
  if ! [[ "$tag" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]] || [ "$tag" = latest ]; then
    echo "demo: TAG '$tag' is not a valid image tag (or is latest)" >&2
    exit 2
  fi
}
[ -z "$tag_explicit" ] || resolve_tag

# app_budget <lang>: per app pod, from the Budget table (DE-D12); sets
# app_cpu_m, app_memory_mi, app_limit_mi.
app_budget() {
  case "$1" in
    go)     app_cpu_m=5  app_memory_mi=32  app_limit_mi=64 ;;
    python) app_cpu_m=15 app_memory_mi=96  app_limit_mi=192 ;;
    node)   app_cpu_m=10 app_memory_mi=64  app_limit_mi=192 ;;
    dotnet) app_cpu_m=20 app_memory_mi=128 app_limit_mi=256 ;;
  esac
}

# app_user <lang>: the image's non-root user (Dockerfile USER), used as
# runAsUser, runAsGroup and fsGroup so the 0440 password files are readable.
app_user() {
  case "$1" in
    go)     echo 65534 ;; # USER 65534:65534
    python) echo 65532 ;; # USER 65532:65532
    node)   echo 1000 ;;  # USER node (node:*-slim, 1000:1000)
    dotnet) echo 1654 ;;  # USER $APP_UID (aspnet:10.0, 1654:1654)
  esac
}

# apps_requests <langs>: "<cpu>m <memory>Mi <pods>" summed over the apps.
apps_requests() {
  local lang cpu=0 mem=0 pods=0
  for lang in $1; do
    app_budget "$lang"
    cpu=$((cpu + 3 * app_cpu_m)) mem=$((mem + 3 * app_memory_mi)) pods=$((pods + 3))
  done
  echo "${cpu}m ${mem}Mi $pods"
}

if ! [[ "$run" =~ ^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$ ]]; then
  echo "demo: RUN must be 1-32 characters of [a-z0-9-], alphanumeric at both ends" >&2
  exit 2
fi

labels() { # <indent> <name>
  sed "s/^/$1/" <<YAML
app.kubernetes.io/name: $2
app.kubernetes.io/part-of: otel-libs
app.kubernetes.io/component: demo
otel-libs/run: "$run"
YAML
}

hardening() {
  cat <<YAML
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
YAML
}

# pod_security <uid> <gid>
pod_security() {
  cat <<YAML
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: $1
        runAsGroup: $2
        fsGroup: $2
        seccompProfile:
          type: RuntimeDefault
YAML
}

# ── Secrets: printf only (no heredoc), so no secret byte goes to a temp file.
# Values come from the variables set by generate_credentials or render.

secret_header() { # <name>
  printf -- '---\napiVersion: v1\nkind: Secret\nmetadata:\n  name: %s\n  namespace: %s\n  labels:\n' "$1" "$ns"
  labels '    ' "$1"
  printf 'type: Opaque\nstringData:\n'
}

render_secrets() {
  local lang var
  secret_header demo-postgres-auth
  printf '  POSTGRES_PASSWORD: "%s"\n' "$pg_super_pw"
  for lang in $langs; do
    var="pw_$lang"
    printf '  demo_%s: "%s"\n' "$lang" "${!var}"
  done

  secret_header demo-postgres-initdb
  printf '  10-roles.sql: |\n'
  printf '    -- Generated by testing/k8s/demo/demo.sh for run %s (DE-D13).\n' "$run"
  printf '    -- log_min_error_statement=panic: a failing statement is not echoed to\n'
  printf '    -- the server log (psql may still print the failing line, a verifier,\n'
  printf '    -- never a password, to the container log: DE-D13).\n'
  printf '    SET log_min_error_statement = panic;\n'
  for lang in $langs; do
    var="verifier_$lang"
    printf "    CREATE ROLE demo_%s LOGIN PASSWORD '%s';\n" "$lang" "${!var}"
    printf '    CREATE DATABASE demo_%s OWNER demo_%s;\n' "$lang" "$lang"
    printf '    REVOKE CONNECT, TEMPORARY ON DATABASE demo_%s FROM PUBLIC;\n' "$lang"
    printf '    GRANT CONNECT ON DATABASE demo_%s TO demo_%s;\n' "$lang" "$lang"
  done
  printf '    -- Each role reaches its own database only.\n'
  printf '    REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;\n'
  printf '    REVOKE CONNECT ON DATABASE template1 FROM PUBLIC;\n'
  printf '    RESET log_min_error_statement;\n'

  secret_header demo-redis-auth
  printf '  password: "%s"\n' "$redis_pw"
  printf '  redis.conf: |\n'
  printf '    bind * -::*\n    port 6379\n    protected-mode yes\n'
  printf '    requirepass %s\n' "$redis_pw"
  printf '    save ""\n    appendonly no\n    dir /data\n'
  printf '    maxmemory 64mb\n    maxmemory-policy noeviction\n'

  # RabbitMQ (MQ-D25 item 9): the image has no _PASS_FILE variable since 3.9,
  # so the user and password come from a conf.d file of this Secret; the
  # `password` key is for the apps (MX19), read through DEMO_RABBITMQ_PASSWORD_FILE.
  secret_header demo-rabbitmq-auth
  printf '  password: "%s"\n' "$rabbitmq_pw"
  printf '  rabbitmq.conf: |\n'
  printf '    default_user = %s\n' "$rabbitmq_user"
  printf '    default_pass = %s\n' "$rabbitmq_pw"
  printf '    default_vhost = /\n'
}

# ── Workloads (no secret values; plain heredocs are fine).

render_postgres() {
  cat <<YAML
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo-postgres
  namespace: $ns
  labels:
$(labels '    ' demo-postgres)
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: demo-postgres
  template:
    metadata:
      labels:
$(labels '        ' demo-postgres)
    spec:
$(pod_security 70 70)
      terminationGracePeriodSeconds: 30
      containers:
        - name: postgres
          image: $pg_image
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
          env:
            # The superuser password is a file, not an env value (DE-D13 r3.3).
            - name: POSTGRES_PASSWORD_FILE
              value: /run/secrets/postgres/POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          startupProbe:
            exec:
              command: ["pg_isready", "-q", "-h", "127.0.0.1", "-p", "5432", "-U", "postgres", "-d", "postgres"]
            periodSeconds: 5
            failureThreshold: 60
          readinessProbe:
            exec:
              command: ["pg_isready", "-q", "-h", "127.0.0.1", "-p", "5432", "-U", "postgres", "-d", "postgres"]
            periodSeconds: 10
          livenessProbe:
            tcpSocket: {port: 5432}
            periodSeconds: 20
          resources:
            requests: {cpu: ${pg_cpu_m}m, memory: ${pg_memory_mi}Mi}
            limits: {memory: ${pg_limit_mi}Mi}
$(hardening)
          volumeMounts:
            - {name: data, mountPath: /var/lib/postgresql/data}
            - {name: run, mountPath: /var/run/postgresql}
            - {name: tmp, mountPath: /tmp}
            - {name: initdb, mountPath: /docker-entrypoint-initdb.d, readOnly: true}
            - {name: auth, mountPath: /run/secrets/postgres, readOnly: true}
      volumes:
        - name: data
          emptyDir: {sizeLimit: 1Gi}
        - name: run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
        - name: initdb
          secret:
            secretName: demo-postgres-initdb
            defaultMode: 0440
        - name: auth
          secret:
            secretName: demo-postgres-auth
            defaultMode: 0440
            items:
              - {key: POSTGRES_PASSWORD, path: POSTGRES_PASSWORD}
---
apiVersion: v1
kind: Service
metadata:
  name: demo-postgres
  namespace: $ns
  labels:
$(labels '    ' demo-postgres)
spec:
  selector:
    app.kubernetes.io/name: demo-postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
      appProtocol: tcp
YAML
}

render_redis() {
  cat <<YAML
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo-redis
  namespace: $ns
  labels:
$(labels '    ' demo-redis)
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: demo-redis
  template:
    metadata:
      labels:
$(labels '        ' demo-redis)
    spec:
$(pod_security 999 1000)
      terminationGracePeriodSeconds: 15
      containers:
        - name: redis
          image: $redis_image
          imagePullPolicy: IfNotPresent
          args: ["redis-server", "/etc/redis/redis.conf"]
          ports:
            - name: redis
              containerPort: 6379
          # The probes read the password from the mounted file into REDISCLI_AUTH
          # for redis-cli only: never argv, never a container env value (DE-D13 r3.3).
          readinessProbe:
            exec:
              command: ["sh", "-c", "REDISCLI_AUTH=\"\$(cat /etc/redis/password)\" redis-cli ping | grep -qx PONG"]
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["sh", "-c", "REDISCLI_AUTH=\"\$(cat /etc/redis/password)\" redis-cli ping | grep -qx PONG"]
            initialDelaySeconds: 10
            periodSeconds: 20
          resources:
            requests: {cpu: ${redis_cpu_m}m, memory: ${redis_memory_mi}Mi}
            limits: {memory: ${redis_limit_mi}Mi}
$(hardening)
          volumeMounts:
            - {name: data, mountPath: /data}
            - {name: tmp, mountPath: /tmp}
            - {name: conf, mountPath: /etc/redis, readOnly: true}
      volumes:
        - name: data
          emptyDir: {sizeLimit: 256Mi}
        - name: tmp
          emptyDir: {}
        - name: conf
          secret:
            secretName: demo-redis-auth
            defaultMode: 0440
            items:
              - {key: redis.conf, path: redis.conf}
              - {key: password, path: password}
---
apiVersion: v1
kind: Service
metadata:
  name: demo-redis
  namespace: $ns
  labels:
$(labels '    ' demo-redis)
spec:
  selector:
    app.kubernetes.io/name: demo-redis
  ports:
    - name: redis
      port: 6379
      targetPort: 6379
      appProtocol: tcp
YAML
}

# broker_hardening: no privilege escalation, no capability. The root file
# system stays writable: the MX15 brokers ran so (testing/k8s/messaging/probe.sh)
# and a read-only root is unproven for these two images (MX18 measures it).
broker_hardening() {
  cat <<YAML
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
YAML
}

render_kafka() {
  cat <<YAML
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo-kafka
  namespace: $ns
  labels:
$(labels '    ' demo-kafka)
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: demo-kafka
  template:
    metadata:
      labels:
$(labels '        ' demo-kafka)
    spec:
      # No KAFKA_* service-link variables reach the image's env-to-property step.
      enableServiceLinks: false
$(pod_security 1000 1000)
      terminationGracePeriodSeconds: 20
      containers:
        - name: kafka
          image: $kafka_image
          imagePullPolicy: IfNotPresent
          env:
            # Single-node KRaft as MX15; one plaintext listener, advertised as the
            # Service name inside the namespace (no credentials, MQ-D25 item 9).
            - {name: KAFKA_NODE_ID, value: "1"}
            - {name: KAFKA_PROCESS_ROLES, value: "broker,controller"}
            - {name: KAFKA_LISTENERS, value: "PLAINTEXT://:9092,CONTROLLER://:9093"}
            - {name: KAFKA_ADVERTISED_LISTENERS, value: "PLAINTEXT://demo-kafka:9092"}
            - {name: KAFKA_CONTROLLER_LISTENER_NAMES, value: CONTROLLER}
            - {name: KAFKA_LISTENER_SECURITY_PROTOCOL_MAP, value: "CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT"}
            - {name: KAFKA_CONTROLLER_QUORUM_VOTERS, value: "1@localhost:9093"}
            - {name: KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR, value: "1"}
            - {name: KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR, value: "1"}
            - {name: KAFKA_TRANSACTION_STATE_LOG_MIN_ISR, value: "1"}
            - {name: KAFKA_SHARE_COORDINATOR_STATE_TOPIC_REPLICATION_FACTOR, value: "1"}
            - {name: KAFKA_SHARE_COORDINATOR_STATE_TOPIC_MIN_ISR, value: "1"}
            - {name: KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS, value: "0"}
            # The apps declare their topics (MQ-D25 item 2).
            - {name: KAFKA_AUTO_CREATE_TOPICS_ENABLE, value: "false"}
            - {name: KAFKA_LOG_DIRS, value: /var/lib/kafka/data}
            # Short retention by time and size; small segments so that it applies
            # (only closed segments are deleted).
            - {name: KAFKA_LOG_RETENTION_HOURS, value: "6"}
            - {name: KAFKA_LOG_RETENTION_BYTES, value: "67108864"}
            - {name: KAFKA_LOG_SEGMENT_BYTES, value: "16777216"}
            - {name: KAFKA_LOG_ROLL_HOURS, value: "1"}
            # An explicit small heap (the image default is 1 GiB; MX15 value).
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
            requests: {cpu: ${kafka_cpu_m}m, memory: ${kafka_memory_mi}Mi}
            limits: {memory: ${kafka_limit_mi}Mi}
$(broker_hardening)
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
  name: demo-kafka
  namespace: $ns
  labels:
$(labels '    ' demo-kafka)
spec:
  selector:
    app.kubernetes.io/name: demo-kafka
  ports:
    - name: kafka
      port: 9092
      targetPort: 9092
      appProtocol: tcp
YAML
}

render_rabbitmq() {
  cat <<YAML
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo-rabbitmq
  namespace: $ns
  labels:
$(labels '    ' demo-rabbitmq)
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: demo-rabbitmq
  template:
    metadata:
      labels:
$(labels '        ' demo-rabbitmq)
    spec:
      enableServiceLinks: false
      # The image's rabbitmq user (uid 100, gid 101 in the 4.4 alpine Dockerfile).
$(pod_security 100 101)
      terminationGracePeriodSeconds: 20
      containers:
        - name: rabbitmq
          image: $rabbitmq_image
          imagePullPolicy: IfNotPresent
          env:
            # Erlang schedulers stop busy-waiting when idle: the idle broker used 116-263m on k8s01
            # (MX18, 2026-12-16) against a 50m request.
            - {name: RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS, value: "+sbwt none +sbwtdcpu none +sbwtdio none"}
          ports:
            - name: amqp
              containerPort: 5672
          # Neither probe uses the password (MQ-D25 item 9; as MX15). The readiness exec starts an Erlang
          # node per run, so it runs every 30 s, not 10 s (MX18 measurement).
          startupProbe:
            tcpSocket: {port: 5672}
            periodSeconds: 3
            failureThreshold: 60
          readinessProbe:
            exec:
              command: ["rabbitmq-diagnostics", "-q", "ping"]
            periodSeconds: 30
            timeoutSeconds: 10
          livenessProbe:
            tcpSocket: {port: 5672}
            periodSeconds: 20
          resources:
            requests: {cpu: ${rabbitmq_cpu_m}m, memory: ${rabbitmq_memory_mi}Mi}
            limits: {memory: ${rabbitmq_limit_mi}Mi}
$(broker_hardening)
          volumeMounts:
            - {name: data, mountPath: /var/lib/rabbitmq}
            - {name: tmp, mountPath: /tmp}
            # Next to the image's conf.d/10-defaults.conf: user and password only.
            - {name: conf, mountPath: /etc/rabbitmq/conf.d/20-demo.conf, subPath: 20-demo.conf, readOnly: true}
      volumes:
        - name: data
          emptyDir: {sizeLimit: 512Mi}
        - name: tmp
          emptyDir: {sizeLimit: 64Mi}
        - name: conf
          secret:
            secretName: demo-rabbitmq-auth
            defaultMode: 0440
            items:
              - {key: rabbitmq.conf, path: 20-demo.conf}
---
apiVersion: v1
kind: Service
metadata:
  name: demo-rabbitmq
  namespace: $ns
  labels:
$(labels '    ' demo-rabbitmq)
spec:
  selector:
    app.kubernetes.io/name: demo-rabbitmq
  ports:
    - name: amqp
      port: 5672
      targetPort: 5672
      appProtocol: amqp
YAML
}

# mongo_rs_init <indent>: the rs-init loop (MG-D10). Initiates the one-member
# replica set when rs.status() says it has none (NotYetInitialized, 94; an
# AlreadyInitialized, 23, from that race is retried). When the set exists but
# this member is not in its config (InvalidReplicaSetConfig, 93: the pod kept
# its emptyDir across a node reboot and got a new IP), force-reconfigures the
# one-member set to demo-mongo:27017 (rs.reconfig takes the stored _id and bumps
# the version). Until demo-mongo resolves to the new IP the reconfig itself
# fails and the loop retries. Any other error fails the attempt. Loops until the member is a
# writable primary, then sleeps; after 120 s without one it exits non-zero, so
# the restart is visible. Quoted heredoc: the script is literal.
mongo_rs_init() {
  sed "s/^/$1/" <<'SH' | sed "s/@REPLSET@/$mongo_replset/"
pid=""
trap 'kill "$pid" 2>/dev/null; exit 0' TERM INT
js='try { rs.status() } catch (e) { if (e.code === 94) { try { rs.initiate({_id: "@REPLSET@", members: [{_id: 0, host: "demo-mongo:27017"}]}) } catch (i) { if (i.code !== 23) throw i } } else if (e.code === 93) { const c = rs.conf(); c.members = [{_id: 0, host: "demo-mongo:27017"}]; rs.reconfig(c, {force: true}) } else { throw e } }; quit(db.hello().isWritablePrimary ? 0 : 1)'
end=$(( $(date +%s) + 120 ))
until out=$(mongosh --quiet --host localhost --port 27017 --eval "$js" 2>&1); do
  if [ "$(date +%s)" -ge "$end" ]; then
    echo "rs-init: demo-mongo is not a writable primary after 120 s: $(printf '%s' "$out" | tail -n 3)" >&2
    exit 1
  fi
  sleep 3
done
echo "rs-init: demo-mongo is a writable primary (replica set @REPLSET@)"
while :; do sleep 3600 & pid=$!; wait "$pid"; done
SH
}

render_mongo() {
  cat <<YAML
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo-mongo
  namespace: $ns
  labels:
$(labels '    ' demo-mongo)
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: demo-mongo
  template:
    metadata:
      labels:
$(labels '        ' demo-mongo)
    spec:
      enableServiceLinks: false
$(pod_security 999 999)
      terminationGracePeriodSeconds: 20
      containers:
        - name: mongod
          image: $mongo_image
          imagePullPolicy: IfNotPresent
          # mongod itself, not the image's entrypoint (no chown, no init scripts), as MT7.
          command: ["mongod"]
          args:
            - --replSet=$mongo_replset
            - --port=27017
            - --bind_ip_all
            - --dbpath=/data/db
            - --nounixsocket
            - --wiredTigerCacheSizeGB=0.25
            - --setParameter=diagnosticDataCollectionEnabled=false
          env:
            # mongosh of the readiness probe writes under HOME; the root is read-only.
            - {name: HOME, value: /tmp}
          ports:
            - name: mongo
              containerPort: 27017
          startupProbe:
            tcpSocket: {port: 27017}
            periodSeconds: 2
            failureThreshold: 90
          # Ready only as a writable primary (MG-D10). Each run starts mongosh (a Node.js process): idle
          # mongod measured 47-62m with a 15 s period on k8s01 (MX18, 2026-12-16), so the period is 30 s.
          readinessProbe:
            exec:
              command: ["mongosh", "--quiet", "--eval", "quit(db.hello().isWritablePrimary ? 0 : 1)"]
            periodSeconds: 30
            timeoutSeconds: 5
          livenessProbe:
            tcpSocket: {port: 27017}
            periodSeconds: 20
          resources:
            requests: {cpu: ${mongo_cpu_m}m, memory: ${mongo_memory_mi}Mi}
            limits: {memory: ${mongo_limit_mi}Mi}
$(hardening)
          volumeMounts:
            - {name: data, mountPath: /data/db}
            - {name: tmp, mountPath: /tmp}
        - name: rs-init
          image: $mongo_image
          imagePullPolicy: IfNotPresent
          command:
            - sh
            - -c
            - |
$(mongo_rs_init '              ')
          env:
            - {name: HOME, value: /tmp}
          resources:
            requests: {cpu: ${mongo_init_cpu_m}m, memory: ${mongo_init_memory_mi}Mi}
            limits: {memory: ${mongo_init_limit_mi}Mi}
$(hardening)
          volumeMounts:
            - {name: tmp, mountPath: /tmp}
      volumes:
        - name: data
          emptyDir: {sizeLimit: 1Gi}
        - name: tmp
          emptyDir: {sizeLimit: 64Mi}
---
apiVersion: v1
kind: Service
metadata:
  name: demo-mongo
  namespace: $ns
  labels:
$(labels '    ' demo-mongo)
spec:
  # Headless and published before readiness: demo-mongo resolves to the pod while
  # rs-init initiates the set, and the member is Ready only as primary (MG-D10).
  clusterIP: None
  publishNotReadyAddresses: true
  selector:
    app.kubernetes.io/name: demo-mongo
  ports:
    - name: mongo
      port: 27017
      targetPort: 27017
      appProtocol: tcp
YAML
}

render_workloads() {
  render_postgres
  render_redis
  render_kafka
  render_rabbitmq
  render_mongo
}

app_labels() { # <indent> <name> <lang>
  labels "$1" "$2"
  printf '%sotel-libs/lang: %s\n' "$1" "$3"
}

env_var() { # <name> <value>
  printf '            - name: %s\n              value: "%s"\n' "$1" "$2"
}

# ── Env-override hook (task DE13; design DE-D7 amendments 2026-11-19 and
# 2026-11-23). Parallel arrays, one entry per accepted DEMO_ENV_FILE line
# (bash 3.2 has no associative arrays): selector language and app ("*" = any),
# variable name, value.
ov_lang=() ov_app=() ov_name=() ov_value=() ov_line=()
env_mask="" # render: show every *_HEADERS value as <set>

# env_file_error <line> <message>: the value of a refused line is never printed.
env_file_error() {
  echo "demo: DEMO_ENV_FILE line $1: $2; nothing applied" >&2
  exit 2
}

# env_name_denied <name>: the identity the soak checks read (K2, K3, K5) and
# the DE-D13 credential wiring are not overridable.
env_name_denied() {
  case "$1" in
    OTEL_SERVICE_NAME|OTEL_RESOURCE_ATTRIBUTES|DEMO_PG_*|DEMO_REDIS_*) return 0 ;;
    DEMO_KAFKA_*|DEMO_RABBITMQ_*|DEMO_MONGO_*|DEMO_*_PASSWORD_FILE) return 0 ;;
  esac
  return 1
}

# load_env_file <path>: parses and validates every line before anything renders.
load_env_file() {
  local file=$1 raw line n=0 l a name value i
  local re='^([a-z]+|\*)/([a-z]+|\*)[[:space:]]+([A-Za-z0-9_]+)=(.*)$'
  if [ ! -f "$file" ] || [ ! -r "$file" ]; then
    echo "demo: DEMO_ENV_FILE '$file' is not a readable file; nothing applied" >&2
    exit 2
  fi
  while IFS= read -r raw || [ -n "$raw" ]; do
    n=$((n + 1))
    line=${raw#"${raw%%[![:space:]]*}"} # leading whitespace
    case "$line" in ''|'#'*) continue ;; esac
    [[ "$line" =~ $re ]] || env_file_error "$n" "not '<lang>/<app> NAME=VALUE'"
    l=${BASH_REMATCH[1]} a=${BASH_REMATCH[2]} name=${BASH_REMATCH[3]} value=${BASH_REMATCH[4]}
    case "$l" in go|python|node|dotnet|'*') ;; *) env_file_error "$n" "unknown language '$l' (go python node dotnet *)" ;; esac
    case "$a" in worker|api|backend|'*') ;; *) env_file_error "$n" "unknown app '$a' (worker api backend *)" ;; esac
    [[ "$name" =~ ^(OTEL|DEMO)_[A-Z0-9_]+$ ]] || env_file_error "$n" "$name is not an OTEL_* or DEMO_* name"
    ! env_name_denied "$name" || env_file_error "$n" "$name may not be overridden (identity or credential wiring)"
    # The value goes into a YAML double-quoted scalar: no quote, backslash or control character.
    if [[ "$value" == *'"'* || "$value" == *'\'* || "$value" =~ [[:cntrl:]] ]]; then
      env_file_error "$n" "the value of $name holds a quote, a backslash or a control character"
    fi
    for ((i = 0; i < ${#ov_name[@]}; i++)); do
      if [ "${ov_name[i]}" = "$name" ] \
        && { [ "${ov_lang[i]}" = "$l" ] || [ "${ov_lang[i]}" = '*' ] || [ "$l" = '*' ]; } \
        && { [ "${ov_app[i]}" = "$a" ] || [ "${ov_app[i]}" = '*' ] || [ "$a" = '*' ]; }; then
        env_file_error "$n" "duplicate: $name is already set for an overlapping app by line ${ov_line[i]}"
      fi
    done
    ov_lang+=("$l") ov_app+=("$a") ov_name+=("$name") ov_value+=("$value") ov_line+=("$n")
  done <"$file"
}

# ov_matches <index> <lang> <app>
ov_matches() {
  { [ "${ov_lang[$1]}" = '*' ] || [ "${ov_lang[$1]}" = "$2" ]; } \
    && { [ "${ov_app[$1]}" = '*' ] || [ "${ov_app[$1]}" = "$3" ]; }
}

env_out() { # <name> <value>
  if [ -n "$env_mask" ] && [[ "$1" == *_HEADERS ]]; then
    env_var "$1" "<set>"
  else
    env_var "$1" "$2"
  fi
}

# emit_env <lang> <app> <name> <value> [...]: the app's defaults, each replaced
# in place by a matching override, then the overrides that add a variable.
emit_env() {
  local lang=$1 app=$2 name value i used=" "
  shift 2
  while [ $# -gt 0 ]; do
    name=$1 value=$2
    shift 2
    for ((i = 0; i < ${#ov_name[@]}; i++)); do
      if [ "${ov_name[i]}" = "$name" ] && ov_matches "$i" "$lang" "$app"; then
        value=${ov_value[i]} used="$used$i "
      fi
    done
    env_out "$name" "$value"
  done
  for ((i = 0; i < ${#ov_name[@]}; i++)); do
    if [[ "$used" != *" $i "* ]] && ov_matches "$i" "$lang" "$app"; then
      env_out "${ov_name[i]}" "${ov_value[i]}"
    fi
  done
}

# app_env <lang> <app>: DE-D2 telemetry settings plus the DE-D13 r3.3 wiring,
# with the DEMO_ENV_FILE overrides applied.
app_env() {
  local lang=$1 app=$2 defaults
  defaults=(
    OTEL_SERVICE_NAME "demo-$lang-$app"
    OTEL_RESOURCE_ATTRIBUTES "deployment.environment.name=dev,otel_libs.run=$run"
    OTEL_EXPORTER_OTLP_ENDPOINT "$agent"
    OTEL_EXPORTER_OTLP_PROTOCOL grpc
    OTEL_METRIC_EXPORT_INTERVAL 10000
  )
  case "$app" in
    worker)
      defaults+=(DEMO_API_URL "http://demo-$lang-api:$http_port"
        DEMO_REDIS_ADDR "demo-redis:6379"
        DEMO_REDIS_PASSWORD_FILE /run/secrets/demo-redis/password
        DEMO_KAFKA_BOOTSTRAP "demo-kafka:9092"
        DEMO_RABBITMQ_HOST demo-rabbitmq
        DEMO_RABBITMQ_PORT_AMQP 5672
        DEMO_RABBITMQ_USER "$rabbitmq_user"
        DEMO_RABBITMQ_PASSWORD_FILE /run/secrets/demo-rabbitmq/password) ;;
    api)
      defaults+=(DEMO_HTTP_PORT "$http_port"
        DEMO_BACKEND_ADDR "demo-$lang-backend:$grpc_port"
        DEMO_REDIS_ADDR "demo-redis:6379"
        DEMO_REDIS_PASSWORD_FILE /run/secrets/demo-redis/password
        DEMO_KAFKA_BOOTSTRAP "demo-kafka:9092"
        DEMO_RABBITMQ_HOST demo-rabbitmq
        DEMO_RABBITMQ_PORT_AMQP 5672
        DEMO_RABBITMQ_USER "$rabbitmq_user"
        DEMO_RABBITMQ_PASSWORD_FILE /run/secrets/demo-rabbitmq/password) ;;
    backend)
      defaults+=(DEMO_GRPC_PORT "$grpc_port"
        DEMO_PG_HOST demo-postgres
        DEMO_PG_DB "demo_$lang"
        DEMO_PG_USER "demo_$lang"
        DEMO_PG_PASSWORD_FILE /run/secrets/demo-postgres/password
        DEMO_MONGO_URI "mongodb://demo-mongo:27017/?replicaSet=$mongo_replset")
      # Without it the .NET gRPC server spans are not RPC-shaped (DE-D2).
      [ "$lang" != dotnet ] || defaults+=(OTEL_DOTNET_EXPERIMENTAL_ASPNETCORE_ENABLE_GRPC_INSTRUMENTATION true) ;;
  esac
  emit_env "$lang" "$app" "${defaults[@]}"
}

# app_probes <app>: startup and readiness on the app's own health check, a
# TCP liveness check (a backing-service outage must not restart the pod).
app_probes() {
  case "$1" in
    api) cat <<YAML
          ports:
            - name: http
              containerPort: $http_port
          startupProbe:
            httpGet: {path: /health, port: $http_port}
            periodSeconds: 5
            failureThreshold: 60
          readinessProbe:
            httpGet: {path: /health, port: $http_port}
            periodSeconds: 10
          livenessProbe:
            tcpSocket: {port: $http_port}
            periodSeconds: 20
            failureThreshold: 3
YAML
    ;;
    backend) cat <<YAML
          ports:
            - name: grpc
              containerPort: $grpc_port
          startupProbe:
            grpc: {port: $grpc_port}
            periodSeconds: 5
            failureThreshold: 60
          readinessProbe:
            grpc: {port: $grpc_port}
            periodSeconds: 10
          livenessProbe:
            tcpSocket: {port: $grpc_port}
            periodSeconds: 20
            failureThreshold: 3
YAML
    ;;
    worker) ;; # no listener: the worker's health is its traces (DE-D11)
  esac
}

# app_secret_mount <lang> <app>: least privilege — each app mounts only the
# password it uses, as a file (DE-D13 r3.3).
app_secret_mount() {
  case "$2" in
    worker|api) printf '            - {name: redis-auth, mountPath: /run/secrets/demo-redis, readOnly: true}\n'
                # MX19: the apps' RabbitMQ password (key `password` of demo-rabbitmq-auth, never the conf key).
                printf '            - {name: rabbitmq-auth, mountPath: /run/secrets/demo-rabbitmq, readOnly: true}\n' ;;
    backend)    printf '            - {name: pg-auth, mountPath: /run/secrets/demo-postgres, readOnly: true}\n' ;;
  esac
}

app_secret_volume() {
  case "$2" in
    worker|api) cat <<YAML
        - name: redis-auth
          secret:
            secretName: demo-redis-auth
            defaultMode: 0440
            items:
              - {key: password, path: password}
        - name: rabbitmq-auth
          secret:
            secretName: demo-rabbitmq-auth
            defaultMode: 0440
            items:
              - {key: password, path: password}
YAML
    ;;
    backend) cat <<YAML
        - name: pg-auth
          secret:
            secretName: demo-postgres-auth
            defaultMode: 0440
            items:
              - {key: demo_$1, path: password}
YAML
    ;;
  esac
}

render_app() { # <lang> <app>
  local lang=$1 app=$2 name="demo-$1-$2" uid
  app_budget "$lang"
  uid=$(app_user "$lang")
  cat <<YAML
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: $name
  namespace: $ns
  labels:
$(app_labels '    ' "$name" "$lang")
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: $name
  template:
    metadata:
      labels:
$(app_labels '        ' "$name" "$lang")
    spec:
$(pod_security "$uid" "$uid")
      # The broker Services would inject DEMO_KAFKA_PORT and other service-link variables (MX19).
      enableServiceLinks: false
      terminationGracePeriodSeconds: 15
      containers:
        - name: $app
          image: $registry/otel-libs-demo-$lang-$app:$tag
          imagePullPolicy: IfNotPresent
          env:
$(app_env "$lang" "$app")
$(app_probes "$app")
          resources:
            requests: {cpu: ${app_cpu_m}m, memory: ${app_memory_mi}Mi}
            limits: {memory: ${app_limit_mi}Mi}
$(hardening)
          volumeMounts:
            - {name: tmp, mountPath: /tmp}
$(app_secret_mount "$lang" "$app")
      volumes:
        - name: tmp
          emptyDir: {sizeLimit: 64Mi}
$(app_secret_volume "$lang" "$app")
YAML
  case "$app" in
    api) render_app_service "$lang" "$name" http "$http_port" ;;
    backend) render_app_service "$lang" "$name" grpc "$grpc_port" ;;
  esac
}

render_app_service() { # <lang> <name> <port name> <port>
  cat <<YAML
---
apiVersion: v1
kind: Service
metadata:
  name: $2
  namespace: $ns
  labels:
$(app_labels '    ' "$2" "$1")
spec:
  selector:
    app.kubernetes.io/name: $2
  ports:
    - name: $3
      port: $4
      targetPort: $4
      appProtocol: $3
YAML
}

render_apps() { # <langs>
  local lang app
  for lang in $1; do
    for app in $apps; do render_app "$lang" "$app"; done
  done
}

placeholder_credentials() {
  local lang
  pg_super_pw="<generated>"
  redis_pw="<generated>"
  rabbitmq_pw="<generated>"
  for lang in $langs; do
    printf -v "pw_$lang" '%s' "<generated>"
    printf -v "verifier_$lang" '%s' "<generated>"
  done
}

# 48 hex characters per password (openssl rand -hex 24), kept in variables;
# each role's verifier is computed from the password on stdin (DE-D13).
generate_credentials() {
  local lang pw verifier
  pg_super_pw=$(openssl rand -hex 24)
  redis_pw=$(openssl rand -hex 24)
  rabbitmq_pw=$(openssl rand -hex 24)
  for lang in $langs; do
    pw=$(openssl rand -hex 24)
    verifier=$(printf '%s\n' "$pw" | python3 -I "$here/scram.py")
    printf -v "pw_$lang" '%s' "$pw"
    printf -v "verifier_$lang" '%s' "$verifier"
  done
  pw="" verifier=""
  local v hex='^[0-9a-f]{48}$'
  # shellcheck disable=SC2016 # literal $ in the regex
  local scram='^SCRAM-SHA-256\$4096:[A-Za-z0-9+/]{22}==\$[A-Za-z0-9+/]{43}=:[A-Za-z0-9+/]{43}=$'
  for v in pg_super_pw redis_pw rabbitmq_pw $(for lang in $langs; do printf 'pw_%s ' "$lang"; done); do
    [[ "${!v}" =~ $hex ]] || { echo "demo: password generation failed ($v)" >&2; exit 1; }
  done
  for lang in $langs; do
    v="verifier_$lang"
    [[ "${!v}" =~ $scram ]] || { echo "demo: verifier generation failed ($v)" >&2; exit 1; }
  done
}

forget_credentials() {
  local lang
  unset pg_super_pw redis_pw rabbitmq_pw
  for lang in $langs; do unset "pw_$lang" "verifier_$lang"; done
}

k() { kubectl --context "$ctx" -n "$ns" "$@"; }

guard_target() {
  if [ "$ctx/$ns" != "k8s01/dev-otel-libs" ] && [ "${DEMO_ALLOW_OTHER_TARGET:-0}" != 1 ]; then
    echo "demo: refusing target context '$ctx', namespace '$ns' (expected k8s01/dev-otel-libs; set DEMO_ALLOW_OTHER_TARGET=1 to override)" >&2
    exit 2
  fi
}

# The initdb script runs once, on an empty PGDATA. A container restart during
# init leaves PGDATA half-initialized, and the entrypoint then skips the script.
# A restart after a complete init is harmless (PGDATA is an emptyDir, kept across
# container restarts, and the script does not run again): with a restart the check
# also needs the script's last effects — the four databases and no PUBLIC CONNECT
# on template1 (DE-D13 correction 2026-11-25, after two node reboots). The entrypoint
# runs the script with ON_ERROR_STOP=1 and the template1 REVOKE is its last lasting
# statement, so seeing it proves every earlier one ran.
verify_init() {
  local restarts roles marks
  restarts=$(k get pods -l app.kubernetes.io/name=demo-postgres -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.restartCount}{" "}{end}{end}')
  roles=$(k exec deploy/demo-postgres -- psql -X -q -U postgres -d postgres -tAc \
    "select count(*) from pg_roles where rolname in ('demo_go','demo_python','demo_node','demo_dotnet')" 2>/dev/null || echo error)
  roles=${roles//[[:space:]]/}
  if [ -z "${restarts// /}" ] || [ "$roles" != 4 ]; then
    echo "demo: PostgreSQL init check failed (restarts: ${restarts:-none}; demo roles: $roles of 4): PGDATA may be half-initialized; run '$0 delete --all' and apply again" >&2
    exit 1
  fi
  if [ -z "$(tr -d '0 ' <<<"$restarts")" ]; then
    echo "demo: PostgreSQL init verified (no restart, 4 demo roles)"
    return
  fi
  marks=$(k exec deploy/demo-postgres -- psql -X -q -U postgres -d postgres -tAc \
    "select (select count(*) from pg_database where datname in ('demo_go','demo_python','demo_node','demo_dotnet')) || '|' || has_database_privilege('public','template1','CONNECT')" 2>/dev/null || echo error)
  marks=${marks//[[:space:]]/}
  if [ "$marks" != "4|false" ]; then
    echo "demo: PostgreSQL init check failed (restarts: $restarts; demo roles: 4 of 4; databases|template1 PUBLIC CONNECT: $marks, want 4|false): PGDATA may be half-initialized; run '$0 delete --all' and apply again" >&2
    exit 1
  fi
  echo "demo: PostgreSQL init verified (restarts: $restarts after a complete init: 4 demo roles, 4 databases, template1 closed)"
}

# backing_state: read-only look at the backing services (MQ-D25 item 9). Sets
# backing_mode to "reuse" (all five Deployments of one run, every Secret
# present; run takes their run id) or "absent" (none); any other state is
# partial and exits without a write.
backing_mode=""
backing_state() {
  kubectl --context "$ctx" get namespace "$ns" -o name >/dev/null

  local present svc line first="" seen="" runs="" disagree="" missing="" secret
  present=$(k get deployments -l "$selector,!otel-libs/lang" -o jsonpath='{range .items[*]}{.metadata.name}={.metadata.labels.otel-libs/run}{"\n"}{end}')
  if [ -z "$present" ]; then
    backing_mode=absent
    return 0
  fi
  for svc in $backing_services; do
    line=$(grep "^$svc=" <<<"$present" || true)
    if [ -z "$line" ]; then
      missing="$missing $svc"
      continue
    fi
    runs="$runs $svc=${line#*=}"
    # The first service found sets the run, even an empty label (review LOW: an empty first label hid a mismatch).
    if [ -z "$seen" ]; then seen=yes; first=${line#*=}; elif [ "${line#*=}" != "$first" ]; then disagree=yes; fi
  done
  for secret in $backing_secrets; do
    k get secret "$secret" -o name >/dev/null 2>&1 || missing="$missing secret/$secret"
  done
  if [ -n "$missing" ]; then
    echo "demo: partial demo state in $ns (deployments: $(tr '\n' ' ' <<<"$present"); missing:$missing); run '$0 delete --all' first" >&2
    exit 1
  fi
  if [ -n "$disagree" ]; then
    echo "demo: the backing services disagree on the run (${runs# }); run '$0 delete --all' first" >&2
    exit 1
  fi
  if [ -n "$run_explicit" ] && [ "$run" != "$first" ]; then
    echo "demo: RUN=$run differs from the running backing services (run $first); unset RUN to reuse them, or '$0 delete --all' first" >&2
    exit 1
  fi
  run=$first
  backing_mode=reuse
}

# apply_backing: reuses the five backing services, or creates them. The K-D2
# pre-flight on run_* is skipped when the caller already counted them
# (backing_preflight_done, apply --all).
backing_preflight_done=""
apply_backing() {
  [ -n "$backing_mode" ] || backing_state
  if [ "$backing_mode" = reuse ]; then
    echo "demo: backing services already running (run $run); nothing created"
    verify_init
    echo "demo: run=$run"
    return 0
  fi

  if [ -z "$backing_preflight_done" ]; then
    echo "demo: pre-flight (soak K-D2) for run $run"
    python3 -I "$here/preflight.py" --context "$ctx" --cpu "$run_cpu" --memory "$run_memory" --pods "$run_pods" || {
      echo "demo: pre-flight failed; nothing applied" >&2
      exit 1
    }
  fi

  # Render everything before writing anything.
  local workloads secrets deploys="" svc
  workloads=$(render_workloads)
  generate_credentials
  secrets=$(render_secrets)
  forget_credentials

  # A crashed earlier apply may have left Secrets behind (DE-D13).
  # shellcheck disable=SC2086 # word list
  k delete secret $backing_secrets --ignore-not-found
  printf '%s\n' "$secrets" | kubectl --context "$ctx" create -f -
  secrets=""
  printf '%s\n' "$workloads" | kubectl --context "$ctx" apply --server-side --field-manager=otel-libs-demo -f -
  backing_created=yes
  for svc in $backing_services; do deploys="$deploys deployment/$svc"; done
  # shellcheck disable=SC2086 # word list
  k rollout status $deploys --timeout=600s
  verify_init
  echo "demo: run=$run"
}

# scale_apps_down <selector>: the K-D2 reaction to a platform FailedScheduling.
scale_apps_down() {
  echo "demo: a platform pod failed to schedule after this run started; scaling the apps of this apply to 0" >&2
  k scale deployment -l "$1" --replicas=0 || true
}

# sched_check <since> <selector>: one K-D2 FailedScheduling look-up; counts
# the look-ups and the blind ones (schedwatch exit 2) in sched_checks/sched_blind.
sched_checks=0 sched_blind=0
sched_check() {
  local rc=0
  sched_checks=$((sched_checks + 1))
  python3 -I "$here/schedwatch.py" --context "$ctx" --namespace "$ns" --since "$1" || rc=$?
  case "$rc" in
    0) ;;
    10) scale_apps_down "$2"; exit 1 ;;
    *) sched_blind=$((sched_blind + 1))
       echo "demo: FailedScheduling watch could not look (exit $rc)" >&2 ;;
  esac
}

# sched_verdict: a watch that never looked proves nothing, so apply fails.
sched_verdict() {
  if [ "$sched_checks" -gt 0 ] && [ "$sched_blind" -eq "$sched_checks" ]; then
    echo "demo: the FailedScheduling watch was blind for all $sched_checks look-ups; the apps stay up, but this apply is not proven safe for the node — check events by hand or '$0 delete --lang <lang>'" >&2
    exit 1
  fi
  if [ "$sched_blind" -gt 0 ]; then
    echo "demo: warning: the FailedScheduling watch was blind for $sched_blind of $sched_checks look-ups" >&2
  fi
}

# backing_note: said whenever apps are not applied, so the reader knows what
# this run did create.
backing_note() {
  if [ -n "$backing_created" ]; then
    echo "demo: note: the backing services were created by this apply (run $run) and stay up; the apps were not applied" >&2
  fi
}

# check_images <langs>: read-only existence check of every app image (skipped
# for an explicit TAG: the caller vouches for it).
check_images() {
  local lang app image missing=""
  [ -z "$tag_explicit" ] || return 0
  for lang in $1; do
    for app in $apps; do
      image="$registry/otel-libs-demo-$lang-$app:$tag"
      docker buildx imagetools inspect "$image" >/dev/null 2>&1 || missing="$missing $image"
    done
  done
  if [ -n "$missing" ]; then
    echo "demo: image(s) not found (or not readable) for the default tag $tag:$missing" >&2
    echo "demo: build them with testing/k8s/build-demo.sh, or set TAG explicitly; nothing applied" >&2
    exit 1
  fi
  echo "demo: images present for tag $tag"
}

# app_deploys <langs>: the demo app Deployment names of those languages.
app_deploys() {
  local lang app out=""
  for lang in $1; do
    for app in $apps; do out="$out demo-$lang-$app"; done
  done
  echo "$out"
}

# lang_csv <langs>: "go,python" for an `otel-libs/lang in (...)` selector,
# which matches only the demo apps (the backing services carry no lang label).
lang_csv() {
  local lang req=""
  for lang in $1; do req="$req${req:+,}$lang"; done
  echo "$req"
}

# await_rollout <deploys> <selector> <since>: waits up to 600 s for the
# Deployments, with the K-D2 FailedScheduling watch during the rollout and
# DEMO_WATCH_SECONDS after it.
await_rollout() {
  local deploys=$1 sel=$2 since=$3 d deadline pending
  deadline=$((SECONDS + 600))
  while :; do
    sched_check "$since" "$sel"
    pending=""
    for d in $deploys; do
      k rollout status "deployment/$d" --timeout=1s >/dev/null 2>&1 || pending="$pending $d"
    done
    [ -n "$pending" ] || break
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "demo: rollout not complete after 600 s:$pending" >&2
      k get pods -l "$sel" -o wide >&2 || true
      exit 1
    fi
    sleep 15
  done
  echo "demo: apps rolled out:$deploys"
  deadline=$((SECONDS + watch_seconds))
  while [ "$SECONDS" -lt "$deadline" ]; do
    sleep 15
    sched_check "$since" "$sel"
  done
  k get pods -l "$sel" -o wide
  sched_verdict
}

# apply_apps <langs> [all]: the apps of the given languages on the running (or
# just created) backing services, with their run id. With "all" (apply --all)
# one K-D2 pre-flight covers the apps and, when this call creates them, the
# backing services, before anything is written (MQ-D25 item 9).
apply_apps() {
  local sel_langs=$1 mode=${2:-} cpu mem pods since sel what
  resolve_tag
  check_images "$sel_langs"

  read -r cpu mem pods <<<"$(apps_requests "$sel_langs")"
  if [ "$restore" = 1 ]; then
    apply_backing
    require_applied "$sel_langs"
    restore_check_apply "$sel_langs"
    echo "demo: restore of the running apps of: $sel_langs (DEMO_RESTORE=1: no K-D2 pre-flight; run $run, image tag $tag)"
  elif [ "$mode" = all ]; then
    backing_state
    what="the apps of: $sel_langs"
    if [ "$backing_mode" = absent ]; then
      cpu=$(( ${cpu%m} + ${run_cpu%m} ))m mem=$(( ${mem%Mi} + ${run_memory%Mi} ))Mi pods=$((pods + run_pods))
      what="the five backing services and $what"
    fi
    echo "demo: pre-flight (soak K-D2, one call) for $what (run $run, image tag $tag)"
    if ! python3 -I "$here/preflight.py" --context "$ctx" --cpu "$cpu" --memory "$mem" --pods "$pods"; then
      echo "demo: $what do not fit together; nothing applied. Languages are not rotated for the combined window; ask the owner (MQ-D25 item 9)" >&2
      exit 1
    fi
    backing_preflight_done=yes
    apply_backing
  else
    apply_backing
    echo "demo: pre-flight (soak K-D2) for the apps of: $sel_langs (run $run, image tag $tag)"
    if ! python3 -I "$here/preflight.py" --context "$ctx" --cpu "$cpu" --memory "$mem" --pods "$pods"; then
      echo "demo: pre-flight failed for $sel_langs; nothing applied" >&2
      backing_note
      exit 1
    fi
  fi

  sel="$selector,otel-libs/run=$run,otel-libs/lang in ($(lang_csv "$sel_langs"))"
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  # --force-conflicts: `scale` leaves .spec.replicas owned by the kubectl field
  # manager; this apply takes it back (replicas 1) instead of failing.
  render_apps "$sel_langs" | kubectl --context "$ctx" apply --server-side --force-conflicts --field-manager=otel-libs-demo -f -
  await_rollout "$(app_deploys "$sel_langs")" "$sel" "$since"
  echo "demo: run=$run langs=$sel_langs"
}

# scale_apps <langs> <n>: the demo app Deployments of those languages to n
# replicas (task DE13; the backing services are never scaled).
# restore_state <langs>: "<name> <replicas> <image>" per app Deployment.
restore_state() {
  k get deployments -l "$selector,otel-libs/lang in ($(lang_csv "$1"))" \
    -o jsonpath='{range .items[*]}{.metadata.name} {.spec.replicas} {.spec.template.spec.containers[0].image}{"\n"}{end}'
}

# restore_check_apply <langs>: DEMO_RESTORE=1 apply only re-applies running
# apps at their running tag (never a scale-up from 0, never another tag).
restore_check_apply() {
  local name n image
  while read -r name n image; do
    [ -n "$name" ] || continue
    if [ "$n" = 0 ]; then
      echo "demo: DEMO_RESTORE=1: $name has replicas 0 (apply would scale it up); nothing applied" >&2
      exit 1
    fi
    if [ "${image##*:}" != "$tag" ]; then
      echo "demo: DEMO_RESTORE=1: $name runs image tag ${image##*:}, not TAG=$tag; nothing applied" >&2
      exit 1
    fi
  done <<<"$(restore_state "$1")"
}

# restore_check_scale <langs> <n>: DEMO_RESTORE=1 scale never goes above the
# current replicas of any target (a scale-up needs the K-D2 pre-flight).
restore_check_scale() {
  local name cur image above=""
  while read -r name cur image; do
    [ -n "$name" ] || continue
    [ "$2" -gt "${cur:-0}" ] && above="$above $name"
  done <<<"$(restore_state "$1")"
  [ -z "$above" ] || {
    echo "demo: DEMO_RESTORE=1: $2 replica(s) is above the current replicas of:$above; scale up without DEMO_RESTORE; nothing scaled" >&2
    exit 1
  }
}

# require_applied <langs>: every demo app Deployment of those languages exists.
require_applied() {
  local sel_langs=$1 sel present d
  sel="$selector,otel-libs/lang in ($(lang_csv "$sel_langs"))"
  present=$(k get deployments -l "$sel" -o name)
  for d in $(app_deploys "$sel_langs"); do
    grep -qxF "deployment.apps/$d" <<<"$present" || {
      echo "demo: $d is not applied; run '$0 apply --lang <lang>' first; nothing changed" >&2
      exit 1
    }
  done
}

scale_apps() {
  local sel_langs=$1 n=$2 sel since deploys cpu mem pods
  sel="$selector,otel-libs/lang in ($(lang_csv "$sel_langs"))"
  deploys=$(app_deploys "$sel_langs")
  require_applied "$sel_langs"
  if [ "$n" -eq 0 ]; then
    k scale deployment -l "$sel" --replicas=0
    if [ -n "$(k get pods -l "$sel" -o name)" ]; then
      k wait --for=delete pods -l "$sel" --timeout=120s
    fi
    echo "demo: scaled to 0: $sel_langs"
    return 0
  fi
  if [ "$restore" = 1 ]; then
    restore_check_scale "$sel_langs" "$n"
    echo "demo: restore to $n replica(s) of the apps of: $sel_langs (DEMO_RESTORE=1: no K-D2 pre-flight)"
  else
  read -r cpu mem pods <<<"$(apps_requests "$sel_langs")"
  cpu=$(( ${cpu%m} * n ))m mem=$(( ${mem%Mi} * n ))Mi pods=$((pods * n))
  echo "demo: pre-flight (soak K-D2) for $n replica(s) of the apps of: $sel_langs"
  python3 -I "$here/preflight.py" --context "$ctx" --cpu "$cpu" --memory "$mem" --pods "$pods" || {
    echo "demo: pre-flight failed for $n replica(s) of $sel_langs; nothing scaled" >&2
    exit 1
  }
  fi
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  k scale deployment -l "$sel" --replicas="$n"
  await_rollout "$deploys" "$sel" "$since"
  echo "demo: scaled to $n: $sel_langs"
}

# scale_count <n>: a whole number 0-999 without a leading zero.
scale_count() {
  [[ "${1:-}" =~ ^(0|[1-9][0-9]{0,2})$ ]] || {
    echo "demo: scale needs a replica count 0-999 (got '${1:-}')" >&2
    exit 2
  }
}

case "$action" in render|apply) [ -z "${DEMO_ENV_FILE:-}" ] || load_env_file "$DEMO_ENV_FILE" ;; esac

restore=${DEMO_RESTORE:-}
case "$restore" in
  "") ;;
  1)
    case "$action ${2:-}" in
      "apply --all"|"apply --lang"|"scale --all"|"scale --lang") ;;
      *) echo "demo: DEMO_RESTORE=1 applies only to apply --lang/--all and scale; nothing done" >&2; exit 2 ;;
    esac
    [ -z "${DEMO_ENV_FILE:-}" ] || { echo "demo: DEMO_RESTORE=1 removes the hook's values: it refuses DEMO_ENV_FILE; nothing done" >&2; exit 2; } ;;
  *) echo "demo: DEMO_RESTORE must be 1 or unset (got '$restore')" >&2; exit 2 ;;
esac

case "$action" in
  render)
    env_mask=yes
    placeholder_credentials
    render_secrets
    render_workloads
    resolve_tag
    render_apps "$app_langs"
    ;;
  apply)
    guard_target
    case "${2:-}" in
      "") apply_backing ;;
      --all) apply_apps "$app_langs" all ;;
      --lang)
        case "${3:-}" in
          go|python|node|dotnet) apply_apps "$3" ;;
          *) echo "demo: apply --lang needs one of go python node dotnet" >&2; exit 2 ;;
        esac ;;
      *) echo "demo: apply takes no option (backing services), --lang <lang> or --all" >&2; exit 2 ;;
    esac ;;
  scale)
    guard_target
    case "${2:-}" in
      --all) scale_count "${3:-}"; [ $# -eq 3 ] || { echo "demo: scale --all takes one count" >&2; exit 2; }
        scale_apps "$app_langs" "$3" ;;
      --lang)
        case "${3:-}" in
          go|python|node|dotnet) scale_count "${4:-}"; [ $# -eq 4 ] || { echo "demo: scale --lang takes one language and one count" >&2; exit 2; }
            scale_apps "$3" "$4" ;;
          *) echo "demo: scale --lang needs one of go python node dotnet" >&2; exit 2 ;;
        esac ;;
      *) echo "demo: scale needs --lang <lang> <n> or --all <n>" >&2; exit 2 ;;
    esac ;;
  delete)
    guard_target
    case "${2:-}" in
      --all) k delete deployments,services,secrets -l "$selector" --ignore-not-found --wait ;;
      --lang)
        case "${3:-}" in
          go|python|node|dotnet)
            k delete deployments,services -l "$selector,otel-libs/lang=$3" --ignore-not-found --wait
            # The Deployments are gone; wait for their pods too, so a rotation
            # window's pre-flight does not count them.
            if [ -n "$(k get pods -l "$selector,otel-libs/lang=$3" -o name)" ]; then
              k wait --for=delete pods -l "$selector,otel-libs/lang=$3" --timeout=120s
            fi ;;
          *) echo "demo: delete --lang needs one of go python node dotnet" >&2; exit 2 ;;
        esac ;;
      *) echo "demo: delete needs --lang <lang> (apps only) or --all (backing services and Secrets too)" >&2; exit 2 ;;
    esac ;;
  *) echo "usage: $0 apply [--lang <lang> | --all] | scale --lang <lang> <n> | scale --all <n> | delete --lang <lang> | delete --all | render" >&2; exit 2 ;;
esac
