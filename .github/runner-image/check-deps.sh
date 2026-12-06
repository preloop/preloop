#!/usr/bin/env bash
# Fail before registration if the image cannot provide its base toolchain.
set -euo pipefail

fail() {
    echo "Uniform runner dependency check: $*" >&2
    exit 1
}

for tool in cc make patchelf npm pg_isready Xvfb; do
    command -v "$tool" >/dev/null || fail "missing $tool"
done
env -u LD_LIBRARY_PATH python - <<'PY' || fail 'Python 3.11, SSL or Python headers unavailable'
import ssl
import sys
import sysconfig
from pathlib import Path

assert sys.version_info[:2] == (3, 11)
assert (Path(sysconfig.get_path("include")) / "Python.h").is_file()
PY
[[ $(go version) == 'go version go1.26.'* ]] || fail 'Go 1.26 is required'
[[ $(node --version) == v22.* ]] || fail 'Node 22 is required'
uv --version >/dev/null || fail 'uv failed to start'
pkg-config --exists libpq || fail 'libpq development files missing'
timeout 10 docker info >/dev/null || fail 'Docker daemon unreachable'
docker buildx version >/dev/null || fail 'Docker Buildx unavailable'
docker compose version >/dev/null || fail 'Docker Compose unavailable'
available=$(df -Pk -- . /var/lib/docker | awk 'NR > 1 && $4 < 3145728 { print $6 }')
[[ -z $available ]] || fail "under 3 GiB free on $available"
