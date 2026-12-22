#!/bin/sh
set -eu
export DEBIAN_FRONTEND=noninteractive
(cd /tmp/offline && sha256sum --check --quiet SHA256SUMS)
dpkg --unpack /tmp/offline/debs/*.deb
dpkg --configure --pending
python -I -m pip --isolated --disable-pip-version-check install --no-index --no-cache-dir \
    --find-links=/tmp/offline/wheels --only-binary=:all: -r requirements.txt
python -I -m pip --isolated --disable-pip-version-check check
