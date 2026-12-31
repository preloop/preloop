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
        expected_labels+=${TEST_EXPECTED_SLOTS:-}
        [[ $* == *"--env PRELOOP_RUNNER_LABELS=$expected_labels "* ]]
        # Stay up until the launcher has widened this runner.
        for ((try = 0; try < ${TEST_WAIT_FOR_WIDEN:-0}; try++)); do
            [[ ! -e "$TEST_SCRATCH/widened" ]] || break
            sleep 0.1
        done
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
if [[ $* == *http://queue.test/focus* ]]; then
    [[ $* != *Authorization* ]]
    [[ -n ${TEST_FOCUS:-} ]] || exit 7
    printf '%s\n' "$TEST_FOCUS"
    exit
fi
[[ $1 == --config && $2 == - ]]
[[ $* != *fixture_credential* ]]
if [[ $* == *'/actions/runners?name=preloop-uniform-test-1' ]]; then
    grep -q fixture_credential
    # The first answer fails: a short GitHub outage must not stop the retry.
    if [[ ! -e "$TEST_SCRATCH/api-failed" ]]; then
        touch "$TEST_SCRATCH/api-failed"
        exit 22
    fi
    printf '{"runners":[{"id":7,"status":"online","busy":%s}]}\n' "${TEST_BUSY:-false}"
    touch "$TEST_SCRATCH/looked"
    exit
fi
if [[ $* == *'/actions/runners/7/labels' ]]; then
    grep -q fixture_credential
    [[ $* == *'{"labels":["ci-slot-00","ci-slot-01","ci-slot-02"]}'* ]]
    touch "$TEST_SCRATCH/widened"
    exit
fi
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

# Slots: every one, unless a fresh and valid preference names some.
now=$(date +%s)
every=,ci-slot-00,ci-slot-01,ci-slot-02
export UNIFORM_RUN_SLOTS=3 UNIFORM_WIDEN_AFTER=0 UNIFORM_WIDEN_RETRY=0.1
expect_failure env UNIFORM_RUN_SLOTS=81 "$launcher" serve "$name"
TEST_EXPECTED_SLOTS=$every "$launcher" serve "$name"
export UNIFORM_FOCUS_URL=http://queue.test/focus
for focus in '' "$now" "$((now - 301)) 01" "$((now + 120)) 01" "$now 07" \
    "$now 1" "$now 01,ubuntu-24.04" '<html>' "$now 01 "; do
    TEST_FOCUS=$focus TEST_EXPECTED_SLOTS=$every "$launcher" serve "$name"
done
[[ ! -e "$scratch/looked" ]]

# A preferred runner without work gets the other slots from its own host.
TEST_FOCUS="$now 02 01" TEST_EXPECTED_SLOTS=,ci-slot-02,ci-slot-01 \
    TEST_WAIT_FOR_WIDEN=50 "$launcher" serve "$name"
[[ -e "$scratch/api-failed" && -e "$scratch/widened" ]]

# A busy runner keeps its labels.
rm -f "$scratch/widened" "$scratch/looked"
TEST_FOCUS="$now 01" TEST_EXPECTED_SLOTS=,ci-slot-01 TEST_BUSY=true \
    TEST_WAIT_FOR_WIDEN=10 "$launcher" serve "$name"
[[ -e "$scratch/looked" && ! -e "$scratch/widened" ]]
