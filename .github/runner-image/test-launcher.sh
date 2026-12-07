#!/usr/bin/env bash
set -euo pipefail
export PRELOOP_DISABLE_TELEMETRY=true

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
mkdir "$scratch/bin" "$scratch/credentials"
cp "$(dirname "$0")/launch.sh" "$scratch/launch.sh"
printf '#!/usr/bin/env bash\nexit 0\n' > "$scratch/seed-cache.sh"

cat > "$scratch/bin/docker" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[[ $* != *fixture_credential* && $* != *fixture-registration* ]]
[[ -z ${ACTIONS_RUNNER_INPUT_TOKEN+x} ]]
case "$1" in
    info)
        case "$3" in
            *CgroupDriver*) printf '%s\n' "${TEST_DOCKER_DRIVER:-systemd} 2" ;;
            *SecurityOptions*) printf '[]\n' ;;
            *) exit 2 ;;
        esac
        ;;
    image)
        [[ $2 == inspect ]]
        if [[ $3 == --format ]]; then
            printf '%s linux/amd64\n' "$TEST_IMAGE_ID"
        fi
        ;;
    run)
        IFS= read -r registration
        [[ $registration == fixture-registration ]]
        [[ $* == *'--env PRELOOP_RUNNER_REPO=preloop/preloop'* ]]
        [[ $* == *'--env PRELOOP_RUNNER_REPLACE=true'* ]]
        expected_labels=${UNIFORM_LABELS:-preloop-ci-uniform}
        [[ -z ${UNIFORM_POOL:-} ]] || expected_labels+=,preloop-ci,preloop-ci-pool-$UNIFORM_POOL
        [[ $* == *"--env PRELOOP_RUNNER_LABELS=$expected_labels "* ]]
        touch "$TEST_SCRATCH/runner-started"
        ;;
    container)
        [[ $2 == inspect && $3 == --format && $4 == *io.preloop.uniform-runner* ]]
        printf '%s\n' "${TEST_CONTAINER_LABEL:-false}"
        ;;
    stop)
        [[ $2 == preloop-uniform-test-1 ]]
        touch "$TEST_SCRATCH/runner-stopped"
        ;;
    *) exit 2 ;;
esac
MOCK

cat > "$scratch/bin/curl" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[[ $1 == --config && $2 == - ]]
[[ $* != *fixture_credential* ]]
[[ $* == *'https://api.github.com/repos/preloop/preloop/actions/runners/registration-token' ]]
IFS= read -r header
[[ $header == 'header = "Authorization: Bearer fixture_credential"' ]]
touch "$TEST_SCRATCH/credential-checked"
printf '%s\n' '{"token":"fixture-registration"}'
MOCK
chmod +x "$scratch/bin/"{docker,curl} "$scratch/seed-cache.sh"
printf '%s\n' fixture_credential > "$scratch/credentials/registration"
chmod 0600 "$scratch/credentials/registration"

export PATH="$scratch/bin:$PATH"
export TEST_SCRATCH="$scratch"
export CREDENTIALS_DIRECTORY="$scratch/credentials"
export TEST_IMAGE_ID=sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
export RUNNER_IMAGE="ghcr.io/preloop/ci-runner@$TEST_IMAGE_ID"
export UNIFORM_REPOSITORY=preloop/preloop
launcher="$scratch/launch.sh"
name=preloop-uniform-test-1

expect_failure() {
    if "$@" >/dev/null 2>&1; then
        echo "Launcher accepted invalid configuration" >&2
        exit 1
    fi
}

expect_failure "$launcher" serve other-runner
expect_failure env RUNNER_IMAGE=ghcr.io/preloop/ci-runner:latest "$launcher" serve "$name"
expect_failure env UNIFORM_REPOSITORY=wrong/repo/shape "$launcher" serve "$name"
expect_failure env UNIFORM_POOL=unrecognized "$launcher" serve "$name"
expect_failure env UNIFORM_LABELS=preloop-ci-uniform,ubuntu-24.04 "$launcher" serve "$name"
expect_failure env TEST_DOCKER_DRIVER=none "$launcher" serve "$name"
[[ ! -e "$scratch/credential-checked" && ! -e "$scratch/runner-started" ]]

"$launcher" serve "$name"
[[ -f "$scratch/credential-checked" && -f "$scratch/runner-started" ]]
RUNNER_IMAGE="$TEST_IMAGE_ID" UNIFORM_POOL=dip UNIFORM_LABELS=preloop-ci-uniform,preloop-ci-local \
    "$launcher" serve "$name"
"$launcher" stop "$name"
[[ ! -e "$scratch/runner-stopped" ]]
TEST_CONTAINER_LABEL=true "$launcher" stop "$name"
[[ -f "$scratch/runner-stopped" ]]
