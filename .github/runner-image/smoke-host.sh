#!/usr/bin/env bash
set -euo pipefail

image=${1:?Pass the runner image reference}
prefix="preloop-uniform-smoke-$$"
seed="$prefix-tools"

# shellcheck disable=SC2329 # Invoked by the EXIT trap.
cleanup() {
    docker rm -f -v "$prefix-1" "$prefix-2" >/dev/null 2>&1 || true
    docker volume rm "$seed" >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'exit 143' TERM INT

smoke() {
    "$(dirname "$0")/seed-cache.sh" "$image" "$seed"
    docker run --rm --init --privileged --cgroupns private --shm-size 1g \
        --network "${UNIFORM_NETWORK:-bridge}" --cpu-shares 256 --memory 3g --memory-swap 3g \
        --mount type=volume,destination=/var/lib/docker \
        --mount "type=volume,source=$seed,destination=/opt/preloop-tool-seed/cache,volume-nocopy,readonly" \
        --name "$1" --hostname "$1" "$image" --smoke
}

smoke "$prefix-1" &
first=$!
smoke "$prefix-2" &
second=$!
result=0
wait "$first" || result=1
wait "$second" || result=1
exit "$result"
