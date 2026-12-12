# syntax=docker/dockerfile:1
# Python MySQL probe (specs/semconv-v1.45 SM11, design SV-D9): raw PyMySQL, raw
# mysqlclient and SQLAlchemy over PyMySQL, picked by PROBE_VARIANT at run time.
# Build context: the repository root (testing/k8s/build-mysqlprobe.sh exports
# HEAD with git archive); Dockerfile.dockerignore next to this file limits it.
#   docker buildx build --platform linux/amd64 -f testing/k8s/mysql/python/Dockerfile -t otel-libs-mysqlprobe-python:dev .
# Third-party packages come from two hashed locks: the demo's (SQLAlchemy, the
# instrumentations, the helper's dependencies) and requirements-drivers.lock.
# mysqlclient has no Linux wheel: it is built against libmariadb (apt, not pinned).

# python:3.11-slim (the steering pin), by digest, as the demo images.
ARG PYTHON_IMAGE=python:3.11-slim@sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535

FROM ${PYTHON_IMAGE} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc pkg-config default-libmysqlclient-dev \
 && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY python/demo/requirements.lock /tmp/requirements.lock
COPY testing/k8s/mysql/python/requirements-drivers.lock /tmp/requirements-drivers.lock
RUN pip install --require-hashes --no-deps -r /tmp/requirements.lock
# --no-build-isolation: mysqlclient's build backend (setuptools) comes from the hashed demo lock.
RUN pip install --require-hashes --no-deps --no-build-isolation -r /tmp/requirements-drivers.lock
COPY python/pyproject.toml /tmp/helper/
COPY python/staffops_otel_helper/ /tmp/helper/staffops_otel_helper/
COPY python/otel_helper/ /tmp/helper/otel_helper/
RUN pip install --no-deps --no-build-isolation /tmp/helper \
 && pip uninstall -y -q grpcio-tools setuptools hatchling pathspec pluggy trove-classifiers && pip check
COPY testing/k8s/mysql/python/probe.py /app/probe.py
RUN python -m compileall -q /opt/venv /app

FROM ${PYTHON_IMAGE}
# The client library mysqlclient links against.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libmariadb3 \
 && rm -rf /var/lib/apt/lists/*
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /opt/venv /opt/venv
COPY --from=build /app /app
WORKDIR /app
USER 65532:65532
ENTRYPOINT ["python", "probe.py"]
