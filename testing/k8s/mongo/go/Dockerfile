# Go MongoDB probe (specs/mongodb-instrumentation MT7, design MG-D8). Build
# context: the repository root (testing/k8s/build-mongoprobe.sh exports HEAD
# with git archive); Dockerfile.dockerignore next to this file keeps the
# context to the helper and ext/otelmongo with its test-only mongotest module
# (the probe is go/ext/otelmongo/mongotest/cmd/mongoprobe; its go.sum is a copy
# of ext/otelmongo's).
#   docker buildx build --platform linux/amd64 -f testing/k8s/mongo/go/Dockerfile -t otel-libs-mongoprobe-go:dev .
# Base images pinned by digest, as the demo images (DE-D7 r3.5).
FROM --platform=$BUILDPLATFORM golang:1.26@sha256:4165ee6bf3b7811fd7b40373290405c83d0167dcb87ee5f29c427cdcef45ff8f AS build
WORKDIR /src/go
COPY go/go.mod go/go.sum ./
COPY go/ext/otelmongo/go.mod go/ext/otelmongo/go.sum ./ext/otelmongo/
COPY go/ext/otelmongo/mongotest/go.mod go/ext/otelmongo/mongotest/go.sum ./ext/otelmongo/mongotest/
WORKDIR /src/go/ext/otelmongo/mongotest
RUN go mod download
WORKDIR /src/go
COPY go/ ./
WORKDIR /src/go/ext/otelmongo/mongotest
ARG TARGETARCH=amd64
RUN CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH go build -trimpath -buildvcs=false -ldflags="-s -w" -o /out/mongoprobe ./cmd/mongoprobe

FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /out/mongoprobe /usr/local/bin/mongoprobe
USER 65534:65534
ENTRYPOINT ["/usr/local/bin/mongoprobe"]
