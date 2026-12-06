#!/usr/bin/env bash
set -euo pipefail

[[ ":$PATH:" == *":$HOME/.local/bin:"* ]]
python3 --version
python3.11 --version
workdir=$(mktemp -d)
trap 'rm -rf -- "$workdir"' EXIT
python3.11 -m venv "$workdir/venv"
env -i PATH="$PATH" HOME="$HOME" PRELOOP_DISABLE_TELEMETRY=true \
    "$workdir/venv/bin/python" -c 'import bz2, ctypes, lzma, readline, sqlite3, ssl, venv'
"$workdir/venv/bin/python" -m pip --version
go version
"$RUNNER_TOOL_CACHE/go/1.26.11/x64/bin/go" env -json > /dev/null
node --version
npm --version
gh --version
helm version --short
# Exercise the mode change setup-helm makes on a seeded cache hit.
chmod 0755 "$RUNNER_TOOL_CACHE"/helm/*/x64/helm
patchelf --version
jq --version
zstd --version
git lfs version
docker --version
docker buildx version
docker compose version
pg_isready --version
# The discovery fixture must use loopback without inheriting the runner network.
# shellcheck disable=SC2016 # Expanded inside the new namespace.
sudo -n /usr/local/sbin/preloop-ci-offline bash -c \
    '[[ $(id -u) == "$1" && $PRELOOP_DISCOVERY_OFFLINE == true && -z $(ip route show) ]]' _ "$UID"

for browser in "$HOME"/.cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell; do
    "$browser" --no-sandbox --disable-gpu --disable-dev-shm-usage --dump-dom about:blank |
        grep -q '<html><head></head><body></body></html>'
done

# Both test containers may bind this fixed port and name at the same time.
# Checking the value written by this container detects cross-runner traffic.
docker network create ci-smoke >/dev/null
docker run -d --name ci-db --network ci-smoke -p 127.0.0.1:5432:5432 \
    -e POSTGRES_HOST_AUTH_METHOD=trust pgvector/pgvector:pg16 >/dev/null
for ((try = 0; try < 30; try++)); do
    if pg_isready -h 127.0.0.1 -q; then
        break
    fi
    sleep 1
done
query() {
    psql -h 127.0.0.1 -U postgres -At -v ON_ERROR_STOP=1 "$@"
}
query -c 'CREATE EXTENSION vector; CREATE TABLE runner_identity (name text);'
query -c "INSERT INTO runner_identity VALUES ('$(hostname)');"
[[ $(query -c 'SELECT name FROM runner_identity;') == "$(hostname)" ]]
hostname > "$workdir/bind-check"
read_back=$(docker run --rm --network ci-smoke --mount "type=bind,src=$workdir,dst=/test,readonly" \
    pgvector/pgvector:pg16 cat /test/bind-check)
[[ $read_back == "$(hostname)" ]]
