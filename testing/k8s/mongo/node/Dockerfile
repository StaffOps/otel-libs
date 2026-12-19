# Node.js MongoDB probe (specs/mongodb-instrumentation MT7, design MG-D8). Build context:
# the repository root (testing/k8s/build-mongoprobe.sh exports HEAD with git
# archive); Dockerfile.dockerignore next to this file limits it to the Node.js
# workspace and the probe.
#   docker buildx build --platform linux/amd64 -f testing/k8s/mongo/node/Dockerfile -t otel-libs-mongoprobe-node:dev .
# The probe runs inside the workspace: mongodb is the workspace's locked
# development dependency (nodejs/package-lock.json, ~7.10, the version the -mongo
# tests run), and @staffops/otel-helper{,-mongo} resolve to the packages built from
# this commit. No new lockfile; the image carries the workspace's dev dependencies.

# Base image pinned by digest, as the demo images (DE-D7 r3.5).
FROM node:22.23.4-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d
WORKDIR /src
COPY nodejs/package.json nodejs/package-lock.json nodejs/.npmrc nodejs/tsconfig.base.json ./
COPY nodejs/packages/otel-helper/package.json packages/otel-helper/
COPY nodejs/packages/otel-helper-aws/package.json packages/otel-helper-aws/
COPY nodejs/packages/otel-helper-pino/package.json packages/otel-helper-pino/
COPY nodejs/packages/otel-helper-redis/package.json packages/otel-helper-redis/
COPY nodejs/packages/otel-helper-sql/package.json packages/otel-helper-sql/
COPY nodejs/packages/otel-helper-winston/package.json packages/otel-helper-winston/
COPY nodejs/packages/otel-helper-mongo/package.json packages/otel-helper-mongo/
COPY nodejs/packages/otel-helper-kafka/package.json packages/otel-helper-kafka/
COPY nodejs/packages/otel-helper-rabbitmq/package.json packages/otel-helper-rabbitmq/
RUN npm ci --ignore-scripts --no-audit --no-fund && npm cache clean --force
COPY nodejs/packages/ ./packages/
# The core first: the -mongo package compiles against its types.
RUN npm run build --workspace=@staffops/otel-helper \
 && npm run build --workspace=@staffops/otel-helper-mongo
COPY testing/k8s/mongo/node/probe.js /src/probe.js
ENV NODE_ENV=production
USER node
CMD ["node", "/src/probe.js"]
