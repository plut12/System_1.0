# Build from the repository root with this file's allowlist.
ARG DOCKER_CLI=docker:29-cli@sha256:7033d6e9290fd5ef08d3844decb87257ec87670a62865d5be57f8fa10bbb3a08
ARG PYTHON_BASE=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
FROM ${DOCKER_CLI} AS docker-cli
FROM ${PYTHON_BASE}
ENV HOME=/tmp PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin
WORKDIR /opt/haigong
COPY deploy/sandbox/runner/requirements.lock /opt/runner.lock
RUN python -I -m venv /opt/venv && \
    /opt/venv/bin/python -I -m pip --isolated install --disable-pip-version-check --no-cache-dir \
    --only-binary=:all: --require-hashes -r /opt/runner.lock && \
    /opt/venv/bin/python -I -m pip --isolated check
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY backend/app/__init__.py app/
COPY backend/app/sandbox/ app/sandbox/
COPY deploy/sandbox/code_runner/node_status.py ./
RUN --network=none mkdir -p /run/haigong-code /var/lib/haigong-code && \
    docker --version && python -E -B -s -c "from app.sandbox.code_runner import Engine"
USER 65532:65532
ENTRYPOINT ["/opt/venv/bin/python", "-B", "-E", "-s", "-m", "app.sandbox.code_runner"]
