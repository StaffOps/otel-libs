#!/usr/bin/env bash
# Unit tests of the Go demo apps with the 90 % statement coverage gate
# (specs/demo-environment DE17 (a); DE-D7 amendment 2026-12-01), inside Docker
# from a read-only mount; no host toolchain is used. The gate leaves out the
# generated stubs (go/demo/gen/), the test helpers (internal/demotest/) and
# every main.go (process wiring, as the .NET demo leaves out Program.cs).
#
# A second run, on the Debian golang image (cgo for the race detector), runs
# the worker's scheduler tests under -race (outside the gate).
#
# Usage: go/demo/cover.sh
# Env:   GO_IMAGE (golang:1.26-alpine, the go.mod floor, by digest)
#        GO_RACE_IMAGE (golang:1.26 Debian, by digest, as go/demo/*/Dockerfile)
#        DOCKER_RUN_OPTS (extra `docker run` options, e.g. "--cpus 2 --memory 4g")
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
image=${GO_IMAGE:-golang:1.26-alpine@sha256:ecb67f987aa1a57794c91d19ade7ae0209f2f0f5496aaef9e6ae85ddf92d02ab}
race_image=${GO_RACE_IMAGE:-golang:1.26@sha256:4165ee6bf3b7811fd7b40373290405c83d0167dcb87ee5f29c427cdcef45ff8f}
# shellcheck disable=SC2086 # DOCKER_RUN_OPTS is a word list on purpose
docker run --rm ${DOCKER_RUN_OPTS:-} \
  --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,exec,size=4g \
  -e HOME=/tmp -e GOPATH=/tmp/go -e GOCACHE=/tmp/gocache -e GOFLAGS=-buildvcs=false \
  -v "$root:/src:ro" -w /src/go/demo \
  "$image" sh -euc '
    go test -covermode=atomic -coverprofile=/tmp/cover.out ./...
    grep -v -e "/demo/gen/" -e "/internal/demotest/" -e "/main.go:" /tmp/cover.out > /tmp/gated.out
    total=$(go tool cover -func=/tmp/gated.out | awk "/^total:/ {sub(\"%\", \"\", \$3); print \$3}")
    echo "Go demo coverage (gen, demotest and main.go excluded): ${total}%"
    awk -v t="$total" "BEGIN { exit !(t >= 90) }" || { echo "cover: below the 90 % gate" >&2; exit 1; }
  '
# shellcheck disable=SC2086 # DOCKER_RUN_OPTS is a word list on purpose
docker run --rm ${DOCKER_RUN_OPTS:-} \
  --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,exec,size=4g \
  -e HOME=/tmp -e GOPATH=/tmp/go -e GOCACHE=/tmp/gocache -e GOFLAGS=-buildvcs=false \
  -v "$root:/src:ro" -w /src/go/demo \
  "$race_image" go test -race -count=1 ./worker/
