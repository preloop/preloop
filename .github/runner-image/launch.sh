#!/usr/bin/env bash
set -euo pipefail

usage() {
    echo 'Usage: launch.sh {serve|manual|stop} NAME' >&2
    exit 2
}

[[ $# == 2 && $2 =~ ^preloop-uniform-[a-z0-9][a-z0-9-]*$ && ${#2} -le 64 ]] || usage
mode=$1
name=$2
if [[ -n ${UNIFORM_DOCKER_HOST:-} ]]; then
    export DOCKER_HOST=$UNIFORM_DOCKER_HOST
fi
unset DOCKER_CONTEXT

if [[ $mode == stop ]]; then
    if [[ $(docker container inspect --format '{{index .Config.Labels "io.preloop.uniform-runner"}}' "$name" 2>/dev/null) == true ]]; then
        docker stop "$name" >/dev/null
    fi
    exit 0
fi

: "${RUNNER_IMAGE:?Set RUNNER_IMAGE to a runner image digest}"
repo=${UNIFORM_REPOSITORY:-preloop/preloop}
labels=${UNIFORM_LABELS:-preloop-ci-uniform}
[[ $repo =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || usage
[[ $labels =~ ^preloop-ci-uniform(,preloop-ci-(local|postgres|browser|general))*$ ]] || usage
if [[ -n ${UNIFORM_POOL:-} ]]; then
    [[ $UNIFORM_POOL =~ ^(aws|dip|local|asg)$ ]] || usage
    labels+=,preloop-ci,preloop-ci-pool-$UNIFORM_POOL
fi
# Every slot by default: such a runner takes any job, whatever run it belongs to.
slots=${UNIFORM_RUN_SLOTS:-0}
[[ $slots =~ ^(0|[1-9]|[1-7][0-9]|80)$ ]] || usage
all_slots=
for ((i = 0; i < slots; i++)); do
    printf -v all_slots '%s,ci-slot-%02d' "$all_slots" "$i"
done
image_digest='^ghcr\.io/[a-z0-9_./-]+@sha256:[a-f0-9]{64}$'
local_image_id='^sha256:[a-f0-9]{64}$'
case "$mode" in
    serve|manual) [[ $RUNNER_IMAGE =~ $image_digest || $RUNNER_IMAGE =~ $local_image_id ]] || usage ;;
    *) usage ;;
esac

# Docker can silently ignore memory and CPU controls on rootless daemons
# without delegated cgroups. Refuse to register a runner in that state.
read -r driver version < <(docker info --format '{{.CgroupDriver}} {{.CgroupVersion}}')
if [[ $driver == none || $version != 2 ]] ||
    docker info --format '{{json .SecurityOptions}}' | grep -q 'name=rootless'; then
    echo 'A rootful Docker daemon with cgroup v2 is required' >&2
    exit 1
fi

if ! docker image inspect "$RUNNER_IMAGE" >/dev/null 2>&1; then
    [[ $RUNNER_IMAGE =~ $image_digest ]] || { echo 'Pinned local image is missing' >&2; exit 1; }
    docker pull --platform linux/amd64 "$RUNNER_IMAGE" >&2
fi
read -r image_id platform < <(docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$RUNNER_IMAGE")
[[ $platform == linux/amd64 ]] || { echo 'Expected a linux/amd64 runner image' >&2; exit 1; }

volume="preloop-uniform-toolcache-${image_id#sha256:}"
"$(dirname "$0")/seed-cache.sh" "$image_id" "$volume"

# One line: the time it was written, then the slots to serve first. Anything
# old, malformed or unreachable means every slot, so the queue controller can
# stop at any moment without stopping a runner.
preferred_slots() {
    local line='' slot chosen=
    if ((slots > 0)) && [[ -n ${UNIFORM_FOCUS_URL:-} ]]; then
        line=$(curl --silent --fail --max-time 3 --max-filesize 1024 \
            "$UNIFORM_FOCUS_URL" 2>/dev/null) || line=
    fi
    if [[ $line =~ ^([0-9]{10})(\ [0-9]{2})+$ ]]; then
        local age=$(($(date +%s) - BASH_REMATCH[1]))
        if ((age > -60 && age < 300)); then
            for slot in ${line#* }; do
                ((10#$slot < slots)) && chosen+=",ci-slot-$slot"
            done
        fi
    fi
    printf '%s' "${chosen:-$all_slots}"
}

# A runner that prefers some runs and finds no work there must not stay idle.
# This host adds the other slots itself, with the credential it already has.
widen_when_idle() {
    local credential runner id body
    credential=$(<"${CREDENTIALS_DIRECTORY:?}/registration")
    body=$(jq -cn --arg names "${all_slots#,}" '{labels: ($names | split(","))}')
    sleep "${UNIFORM_WIDEN_AFTER:-120}"
    while true; do
        if runner=$(printf 'header = "Authorization: Bearer %s"\n' "$credential" |
            curl --config - --silent --fail --max-time 30 \
                --header 'Accept: application/vnd.github+json' \
                "https://api.github.com/repos/$repo/actions/runners?name=$name" |
            jq -r '.runners[0] | select(.status == "online") | "\(.id) \(.busy)"'); then
            id=${runner% *}
            [[ $runner == *' true' ]] && return
            if [[ $id =~ ^[0-9]+$ ]] &&
                printf 'header = "Authorization: Bearer %s"\n' "$credential" |
                curl --config - --silent --fail --max-time 30 --output /dev/null \
                    --request POST --header 'Accept: application/vnd.github+json' \
                    --data "$body" \
                    "https://api.github.com/repos/$repo/actions/runners/$id/labels"; then
                return
            fi
        fi
        sleep "${UNIFORM_WIDEN_RETRY:-60}"
    done
}

run() {
    local memory=${UNIFORM_MEMORY:-8g}
    docker run --rm --init -i --name "$name" --hostname "$name" \
        --label io.preloop.uniform-runner=true --pull never --stop-timeout 60 \
        --privileged --cgroupns private --shm-size 1g --network "${UNIFORM_NETWORK:-bridge}" \
        --cpu-shares "${UNIFORM_CPU_SHARES:-1024}" --cpus "${UNIFORM_CPUS:-4}" \
        --memory "$memory" --memory-swap "$memory" \
        --log-driver local --log-opt max-size=20m --log-opt max-file=2 \
        --mount type=volume,destination=/var/lib/docker \
        --mount "type=volume,source=$volume,destination=/opt/preloop-tool-seed/cache,volume-nocopy,readonly" \
        --env ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=0 \
        --env "PRELOOP_TEST_CONCURRENCY=${UNIFORM_BROWSER_CONCURRENCY:-2}" \
        --env "PRELOOP_RUNNER_NAME=$name" --env "PRELOOP_RUNNER_REPO=$repo" \
        --env "PRELOOP_RUNNER_LABELS=$labels" \
        --env "PRELOOP_RUNNER_REPLACE=$1" "$image_id"
}

mint_registration_token() {
    local credential
    credential=$(<"${CREDENTIALS_DIRECTORY:?}/registration")
    if [[ ! $credential =~ ^[a-zA-Z0-9_]+$ ]]; then
        echo 'Invalid runner registration credential' >&2
        return 1
    fi
    # curl takes the Authorization header from stdin. It stays out of argv.
    printf 'header = "Authorization: Bearer %s"\n' "$credential" |
        curl --config - --silent --show-error --fail --max-time 30 --request POST \
            --header 'Accept: application/vnd.github+json' \
            "https://api.github.com/repos/$repo/actions/runners/registration-token" |
        jq -er '.token | strings | select(length > 0)'
}

if [[ $mode == manual ]]; then
    labels+=$all_slots
    run false
else
    # Mint before starting the runner. systemd retries after RestartSec if
    # the registration API call fails.
    registration_token=$(mint_registration_token)
    preferred=$(preferred_slots)
    labels+=$preferred
    if [[ $preferred != "$all_slots" ]]; then
        widen_when_idle &
        widener=$!
        trap 'kill "$widener" 2>/dev/null || true' EXIT
    fi
    printf '%s\n' "$registration_token" | run true
fi
