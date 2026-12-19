# syntax=docker/dockerfile:1
# Python messaging probe (specs/messaging-instrumentation MX15, design MQ-D22): confluent-kafka through
# staffops_otel_helper.ext.kafka and pika through staffops_otel_helper.ext.rabbitmq. Build context: the
# repository root (testing/k8s/build-messagingprobe.sh exports HEAD with git archive);
# Dockerfile.dockerignore next to this file limits it.
#   docker buildx build --platform linux/amd64 -f testing/k8s/messaging/python/Dockerfile -t otel-libs-mqprobe-python:dev .
# Third-party packages come from two hashed locks: the demo's (the helper's dependencies) and
# requirements-drivers.lock (confluent-kafka, pika). Every wheel is prebuilt: no compiler
# (confluent-kafka's manylinux wheel bundles librdkafka).

# python:3.11-slim (the steering pin), by digest, as the demo images.
ARG PYTHON_IMAGE=python:3.11-slim@sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535

FROM ${PYTHON_IMAGE} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY python/demo/requirements.lock /tmp/requirements.lock
COPY testing/k8s/messaging/python/requirements-drivers.lock /tmp/requirements-drivers.lock
RUN pip install --require-hashes --no-deps -r /tmp/requirements.lock
RUN pip install --require-hashes --no-deps --only-binary=:all: -r /tmp/requirements-drivers.lock
COPY python/pyproject.toml /tmp/helper/
COPY python/staffops_otel_helper/ /tmp/helper/staffops_otel_helper/
COPY python/otel_helper/ /tmp/helper/otel_helper/
RUN pip install --no-deps --no-build-isolation /tmp/helper \
 && pip uninstall -y -q grpcio-tools setuptools hatchling pathspec pluggy trove-classifiers && pip check
COPY testing/k8s/messaging/python/probe.py /app/probe.py
RUN python -m compileall -q /opt/venv /app

FROM ${PYTHON_IMAGE}
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /opt/venv /opt/venv
COPY --from=build /app /app
WORKDIR /app
USER 65532:65532
ENTRYPOINT ["python", "probe.py"]
