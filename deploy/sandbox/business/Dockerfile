ARG PYTHON_BASE=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
FROM ${PYTHON_BASE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONNOUSERSITE=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/haigong-cache

WORKDIR /opt/haigong/backend
COPY backend/requirements.txt backend/constraints.txt ./
RUN --network=none --mount=type=bind,source=offline,target=/tmp/offline,readonly \
    --mount=type=bind,source=install_deps.sh,target=/tmp/install_deps.sh,readonly \
    python -c "import sys; assert sys.version_info[:2] == (3, 12)" \
    && sh /tmp/install_deps.sh \
    && python -c "import cv2, onnxruntime, psycopg; from rapidocr_onnxruntime import RapidOCR"
COPY --chmod=0555 backend/.lark-cli/bin/lark-cli ./.lark-cli/bin/lark-cli
RUN --network=none echo 'd9ac68ef91f81548e37481b42d9703376a7f0c89a50f00ef45f2d4307637db49  .lark-cli/bin/lark-cli' | sha256sum -c - \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/haigong-lark
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
COPY desktop/directory_files.py /opt/haigong/desktop/directory_files.py
RUN --network=none install -d -o 10001 -g 10001 -m 0700 /run/haigong-zip
USER 10001:10001
