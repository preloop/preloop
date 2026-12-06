#!/usr/bin/env bash
set -euo pipefail

# The tool cache volume is seeded from the image and mounted read-only. Digests
# have separate volumes. Actions can install a cache miss in this container.
seed=/opt/preloop-tool-seed
install -d -o runner -g docker "$RUNNER_TOOL_CACHE" /home/runner/.cache /home/runner/.cache/ms-playwright
runuser -u runner -- cp -as "$seed/cache/." "$RUNNER_TOOL_CACHE/"
# setup-helm changes the cached binary's mode, including on a cache hit.
runuser -u runner -- cp -R --preserve=mode --remove-destination \
    "$seed/cache/helm/." "$RUNNER_TOOL_CACHE/helm/"
runuser -u runner -- cp -as "$seed/browsers/." /home/runner/.cache/ms-playwright/

# Read the short-lived token from stdin, before any job can run. In particular
# it is never part of docker create's args or environment.
if [[ ${1:-} != --smoke ]]; then
    : "${PRELOOP_RUNNER_NAME:?}" "${PRELOOP_RUNNER_REPO:?}"
    IFS= read -r registration_token
    [[ -n $registration_token ]]
    exec </dev/null
fi

cd /home/runner
unset DOCKER_HOST DOCKER_CONTEXT
# A private daemon in the runner's namespaces makes localhost port mappings
# and workspace paths work just as they do on a GitHub-hosted Linux runner.
dockerd --host=unix:///var/run/docker.sock --group=docker --exec-opt native.cgroupdriver=cgroupfs \
    --storage-driver=overlay2 --bip=198.18.0.1/24 \
    --default-address-pool base=198.19.0.0/16,size=24 > /tmp/runner-dockerd.log 2>&1 &
daemon_pid=$!
listener_pid=
stop() {
    if [[ -n $listener_pid ]]; then
        kill -TERM "$listener_pid" 2>/dev/null || true
        wait "$listener_pid" || true
    fi
    kill -TERM "$daemon_pid" 2>/dev/null || true
    wait "$daemon_pid" || true
}
trap stop EXIT
trap 'exit 143' TERM INT

for ((try = 0; try < 30; try++)); do
    if docker info >/dev/null 2>&1; then
        break
    fi
    kill -0 "$daemon_pid" 2>/dev/null || break
    sleep 1
done
if ! docker info >/dev/null 2>&1; then
    cat /tmp/runner-dockerd.log >&2
    exit 1
fi

runuser -u runner -- preloop-runner-check-deps

if [[ ${1:-} == --smoke ]]; then
    runuser -u runner -- preloop-runner-smoke
    exit
fi

replace=()
if [[ ${PRELOOP_RUNNER_REPLACE:-false} == true ]]; then
    replace=(--replace)
fi

# Do not export the token to the listener, even if configuration fails.
ACTIONS_RUNNER_INPUT_TOKEN=$registration_token runuser -u runner -- ./config.sh \
    --unattended --ephemeral --disableupdate --url "https://github.com/$PRELOOP_RUNNER_REPO" \
    --name "$PRELOOP_RUNNER_NAME" --work _work \
    --labels "${PRELOOP_RUNNER_LABELS:-preloop-ci-uniform}" "${replace[@]}"
unset registration_token

runuser -u runner -- ./run.sh &
listener_pid=$!
wait "$listener_pid"
