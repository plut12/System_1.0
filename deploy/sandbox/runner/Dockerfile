FROM docker:29-cli@sha256:7033d6e9290fd5ef08d3844decb87257ec87670a62865d5be57f8fa10bbb3a08 AS docker-cli
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS python-base

FROM python-base AS dependencies
WORKDIR /release
COPY app/ app/
COPY wheels/ wheels/
COPY requirements.lock ledger_id.py SHA256SUMS ./
RUN --network=none set -eu; \
    export LC_ALL=C; \
    { find app wheels -type f -exec sha256sum '{}' +; sha256sum requirements.lock ledger_id.py; } | sort > /tmp/build-inputs; \
    grep -E '  (app/|wheels/|requirements\.lock$|ledger_id\.py$)' SHA256SUMS | sort | cmp /tmp/build-inputs -; \
    python -I -m venv /opt/venv; \
    /opt/venv/bin/python -I -m pip --isolated --disable-pip-version-check install \
        --no-index --find-links=/release/wheels --no-cache-dir --only-binary=:all: --require-hashes -r requirements.lock; \
    /opt/venv/bin/python -I -m pip --isolated --disable-pip-version-check check

FROM python-base AS runner
ENV HOME=/tmp \
    PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin
WORKDIR /opt/haigong
COPY --from=dependencies /opt/venv /opt/venv
COPY --from=dependencies /release/app ./app
COPY --from=dependencies /release/ledger_id.py ./ledger_id.py
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
RUN --network=none set -eu; \
    mkdir -p /run/haigong /var/lib/haigong-sandbox; \
    docker --version; \
    python -B -E -s -c 'from app.sandbox import runner, credentials'
USER 65532:65532
ENTRYPOINT ["/opt/venv/bin/python", "-B", "-E", "-s", "-m", "app.sandbox.runner"]
