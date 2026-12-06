#!/usr/bin/env bash
set -euo pipefail

image=${1:?Pass the runner image reference}
volume=${2:?Pass the tool cache volume name}

# Docker's automatic volume copy can expose a partial cache to a second
# container during the first start. Seed once under the host lock.
(
    flock 9
    docker run --rm --network none --entrypoint bash \
        --mount "type=volume,source=$volume,destination=/tool-cache,volume-nocopy" \
        "$image" -euc '
            if [[ ! -f /tool-cache/.seed-complete ]]; then
                cp -a /opt/preloop-tool-seed/cache/. /tool-cache/
                touch /tool-cache/.seed-complete
            fi
        '
) 9>"$(dirname "$0")/.tool-cache.lock"
