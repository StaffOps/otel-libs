#!/usr/bin/env bash
# Builds the messaging probe images (specs/messaging-instrumentation MX15, design MQ-D22) for
# linux/amd64 and pushes them, to run with testing/k8s/messaging/probe.sh. The build context is the
# repository root of the committed HEAD exported with `git archive` (uncommitted work never lands
# in an image). Dockerfiles:
#   go      testing/k8s/messaging/go/Dockerfile      (go/ext/otelkafka/kafkatest/cmd/kafkaprobe and
#                                                     go/ext/otelrabbitmq/rabbitmqtest/cmd/rabbitmqprobe)
#   python  testing/k8s/messaging/python/Dockerfile  (confluent-kafka and pika through the [kafka] and
#                                                     [rabbitmq] extras)
#   node    testing/k8s/messaging/node/Dockerfile    (kafkajs and amqplib through
#                                                     @staffops/otel-helper-kafka and -rabbitmq)
#   dotnet  testing/k8s/messaging/dotnet/Dockerfile  (Confluent.Kafka and RabbitMQ.Client through
#                                                     StaffOps.OtelHelper.Kafka and .RabbitMQ)
# One image at a time; the local Docker disk is checked before each build.
#
# Usage: testing/k8s/build-messagingprobe.sh [target ...]   (default: all four)
#   TAG          image tag      (default: the short HEAD sha; never `latest`, which is refused)
#   REGISTRY     image prefix   (default: harbor.staffops.space/development)
#   BUILDER      buildx builder (default: multiarch)
#   MIN_FREE_GB  stop when the local Docker daemon has less free disk (default: 5)
#   DF_IMAGE     image that runs `df` for that check, never pulled (default: postgres:17.11-alpine)
#   PUSH         1 pushes (default), 0 builds into the builder cache only
# Images: $REGISTRY/otel-libs-mqprobe-<target>:$TAG
# Exit: 0 done, 2 usage, 3 disk guard, 4 the registry refused authentication
# (pull or push: log in yourself and re-run; this script never logs in),
# other = build failure.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(git -C "$here" rev-parse --show-toplevel)"
TAG="${TAG:-$(git -C "$root" rev-parse --short HEAD)}"
REGISTRY="${REGISTRY:-harbor.staffops.space/development}"
BUILDER="${BUILDER:-multiarch}"
MIN_FREE_GB="${MIN_FREE_GB:-5}"
DF_IMAGE="${DF_IMAGE:-postgres:17.11-alpine}"
PUSH="${PUSH:-1}"
all=(go python node dotnet)

# dockerfile_for <target> -> repository-relative Dockerfile
dockerfile_for() {
  case "$1" in
    go|python|node|dotnet) printf 'testing/k8s/messaging/%s/Dockerfile' "$1" ;;
    *) return 1 ;;
  esac
}

[ $# -gt 0 ] || set -- "${all[@]}"
targets=("$@")
for target in "${targets[@]}"; do
  dockerfile_for "$target" >/dev/null || {
    echo "build-messagingprobe: unknown target '$target' (${all[*]})" >&2
    exit 2
  }
done
case "$PUSH" in 0|1) ;; *) echo "build-messagingprobe: PUSH must be 0 or 1" >&2; exit 2 ;; esac
if ! [[ "$TAG" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]] || [ "$TAG" = latest ]; then
  echo "build-messagingprobe: TAG '$TAG' is not a valid image tag (or is latest)" >&2
  exit 2
fi
[[ "$MIN_FREE_GB" =~ ^[0-9]+$ ]] || { echo "build-messagingprobe: MIN_FREE_GB must be a whole number" >&2; exit 2; }

ctx="$(mktemp -d)"
log="$(mktemp)"
trap 'rm -rf "$ctx" "$log"' EXIT
git -C "$root" archive HEAD | tar -x -C "$ctx"

# Free disk of the local Docker daemon (its VM on macOS), in whole GB. --pull=never:
# the check never downloads anything. It does not measure a remote buildx builder.
free_gb() {
  docker run --rm --pull=never "$DF_IMAGE" df -k / | awk 'NR==2 {printf "%d", $4 / 1048576}'
}

output=(--push)
[ "$PUSH" = 1 ] || output=()

built=0
for target in "${targets[@]}"; do
  df="$(dockerfile_for "$target")"
  [ -f "$ctx/$df" ] || { echo "build-messagingprobe: $df is not in HEAD ($(git -C "$root" rev-parse --short HEAD))" >&2; exit 1; }

  free=$(free_gb || true)
  if ! [[ "$free" =~ ^[0-9]+$ ]]; then
    echo "build-messagingprobe: could not read the free Docker disk (is $DF_IMAGE present locally?); stopping before $target" >&2
    exit 3
  fi
  if [ "$free" -lt "$MIN_FREE_GB" ]; then
    echo "build-messagingprobe: only ${free} GB free on the Docker disk (< ${MIN_FREE_GB}); stopping before $target" >&2
    exit 3
  fi

  image="$REGISTRY/otel-libs-mqprobe-$target:$TAG"
  echo "build-messagingprobe: [$((built + 1))/${#targets[@]}] $image (${df}), ${free} GB free"
  if ! docker buildx build --builder "$BUILDER" --platform linux/amd64 \
      --provenance=false --sbom=false ${output[@]+"${output[@]}"} \
      -f "$ctx/$df" -t "$image" "$ctx" 2>&1 | tee "$log"; then
    # A refused authentication ends the run with its own code; never retry with a login.
    if grep -qiE 'unauthorized|authentication required|denied: requested access|insufficient_scope' "$log"; then
      echo "build-messagingprobe: registry refused authentication (pull or push) while building $image; log in yourself and re-run" >&2
      exit 4
    fi
    echo "build-messagingprobe: build of $target failed" >&2
    exit 1
  fi
  built=$((built + 1))
done
echo "build-messagingprobe: $built image(s) built$([ "$PUSH" = 1 ] && echo ' and pushed'), tag $TAG"
