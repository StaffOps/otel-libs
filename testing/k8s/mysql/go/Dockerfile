# Go MySQL probe (specs/semconv-v1.45 SM11, design SV-D9). Build context: the
# repository root (testing/k8s/build-mysqlprobe.sh exports HEAD with git
# archive); Dockerfile.dockerignore next to this file keeps the context to the
# helper, ext/otelsql and its test-only mysqltest module, whose go.sum already
# pins go-sql-driver/mysql (the probe is go/ext/otelsql/mysqltest/cmd/mysqlprobe).
#   docker buildx build --platform linux/amd64 -f testing/k8s/mysql/go/Dockerfile -t otel-libs-mysqlprobe-go:dev .
# Base images pinned by digest, as the demo images (DE-D7 r3.5).
FROM --platform=$BUILDPLATFORM golang:1.26@sha256:4165ee6bf3b7811fd7b40373290405c83d0167dcb87ee5f29c427cdcef45ff8f AS build
WORKDIR /src/go
COPY go/go.mod go/go.sum ./
COPY go/ext/otelsql/go.mod go/ext/otelsql/go.sum ./ext/otelsql/
COPY go/ext/otelsql/mysqltest/go.mod go/ext/otelsql/mysqltest/go.sum ./ext/otelsql/mysqltest/
WORKDIR /src/go/ext/otelsql/mysqltest
RUN go mod download
WORKDIR /src/go
COPY go/ ./
WORKDIR /src/go/ext/otelsql/mysqltest
ARG TARGETARCH=amd64
RUN CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH go build -trimpath -buildvcs=false -ldflags="-s -w" -o /out/mysqlprobe ./cmd/mysqlprobe

FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /out/mysqlprobe /usr/local/bin/mysqlprobe
USER 65534:65534
ENTRYPOINT ["/usr/local/bin/mysqlprobe"]
