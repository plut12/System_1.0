# Build context: deploy/sandbox/code_runner. No application code or credentials.
ARG PYTHON_BASE=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
FROM ${PYTHON_BASE}
USER 0:0
COPY compute-requirements.txt /opt/compute-requirements.txt
COPY wheels*/ /opt/wheels/
RUN set -eu; \
    test -x /usr/bin/timeout; \
    if [ -f /opt/wheels/compute.lock ]; then \
        python -I -m pip --isolated install --no-index --no-cache-dir --only-binary=:all: --find-links=/opt/wheels --require-hashes -r /opt/wheels/compute.lock; \
    else \
        python -I -m pip --isolated install --no-cache-dir --only-binary=:all: -r /opt/compute-requirements.txt; \
    fi; \
    python -I -m pip --isolated check; \
    mkdir -p /snapshot /work /out; \
    ln -s /snapshot/input /input; \
    ln -s /snapshot/prior /prior; \
    ln -s /snapshot/code /code; \
    chmod 1777 /work
ENV HOME=/work TMPDIR=/work MPLCONFIGDIR=/work/.matplotlib MPLBACKEND=Agg \
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_MAX_THREADS=1
WORKDIR /work
USER 65534:65534
RUN --network=none python -I -B -c "import pandas,openpyxl,matplotlib,PIL,defusedxml"
ENTRYPOINT ["/usr/local/bin/python"]
CMD ["-I", "-B", "/code/main.py"]
