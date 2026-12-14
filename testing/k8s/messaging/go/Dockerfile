# Go messaging probes, image otel-libs-mqprobe-go (specs/messaging-instrumentation
# MX15, design MQ-D22), built by testing/k8s/build-messagingprobe.sh. Build
# context: the repository root (the script exports HEAD with git archive);
# Dockerfile.dockerignore next to this file keeps the context to the helper,
# ext/otelkafka and ext/otelrabbitmq with their test-only modules (kafkatest,
# rabbitmqtest; each go.sum is a copy of its ext module's). Both binaries go in
# one image; there is no entrypoint: probe.sh sets
# command: ["/usr/local/bin/<system>probe"].
#   docker buildx build --platform linux/amd64 -f testing/k8s/messaging/go/Dockerfile -t otel-libs-mqprobe-go:dev .
# Base images pinned by digest, as the demo images (DE-D7 r3.5).
FROM --platform=$BUILDPLATFORM golang:1.26@sha256:4165ee6bf3b7811fd7b40373290405c83d0167dcb87ee5f29c427cdcef45ff8f AS build
WORKDIR /src/go
COPY go/go.mod go/go.sum ./
COPY go/ext/otelkafka/go.mod go/ext/otelkafka/go.sum ./ext/otelkafka/
COPY go/ext/otelkafka/kafkatest/go.mod go/ext/otelkafka/kafkatest/go.sum ./ext/otelkafka/kafkatest/
COPY go/ext/otelrabbitmq/go.mod go/ext/otelrabbitmq/go.sum ./ext/otelrabbitmq/
COPY go/ext/otelrabbitmq/rabbitmqtest/go.mod go/ext/otelrabbitmq/rabbitmqtest/go.sum ./ext/otelrabbitmq/rabbitmqtest/
WORKDIR /src/go/ext/otelkafka/kafkatest
RUN go mod download
WORKDIR /src/go/ext/otelrabbitmq/rabbitmqtest
RUN go mod download
WORKDIR /src/go
COPY go/ ./
ARG TARGETARCH=amd64
WORKDIR /src/go/ext/otelkafka/kafkatest
RUN CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH go build -trimpath -buildvcs=false -ldflags="-s -w" -o /out/kafkaprobe ./cmd/kafkaprobe
WORKDIR /src/go/ext/otelrabbitmq/rabbitmqtest
RUN CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH go build -trimpath -buildvcs=false -ldflags="-s -w" -o /out/rabbitmqprobe ./cmd/rabbitmqprobe

FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /out/kafkaprobe /usr/local/bin/kafkaprobe
COPY --from=build /out/rabbitmqprobe /usr/local/bin/rabbitmqprobe
USER 65534:65534
