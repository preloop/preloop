#!/usr/bin/env bash
# Route jobs using idle runner registrations and observed hosted queue pressure.
# early: runs in Detect changed paths. Chooses the runner for the control jobs
#   (shard plan, pickers, gates, aggregator) and for the fast light jobs.
# late: allocate backend shards first, then frontend, the reusable leaves and
#   the light jobs that wait for CI Fast.
# Light jobs take an idle general slot, then an idle local slot, then hosted.
# Local backend shards require idle slots with Postgres. AWS starts on demand.
# Frontend and AWS browser fixture jobs require Chromium readiness.
# A snapshot cannot reserve slots or prevent another run from taking them.
set -uo pipefail

HOSTED='"ubuntu-24.04"'
GENERAL='["self-hosted","Linux","X64","preloop-ci-general"]'
LOCAL='["self-hosted","Linux","X64","preloop-ci-local"]'
LOCAL_POSTGRES='["self-hosted","Linux","X64","preloop-ci-local","preloop-ci-postgres"]'
LOCAL_BROWSER='["self-hosted","Linux","X64","preloop-ci-local","preloop-ci-browser"]'
AWS='["self-hosted","Linux","X64","preloop-ci-aws"]'
AWS_BACKEND='["self-hosted","preloop-ci-aws"]'
AWS_BROWSER='["self-hosted","Linux","X64","preloop-ci-aws","preloop-ci-browser"]'
# Concurrent legs of fuzz.yml (its matrix max-parallel).
FUZZ_SLOTS=2
# Only divert when a hosted shard has waited longer than the ~60s cold start.
HOSTED_QUEUE_SECONDS=120
# Idle general slots light jobs leave for the control jobs of other runs.
GENERAL_RESERVE=1

out() { echo "$1" >> "$GITHUB_OUTPUT"; }
note() { echo "$1"; echo "- $1" >> "$GITHUB_STEP_SUMMARY"; }

# GitHub API GET. Some private runners have no gh CLI; use curl there.
# Usage: api SECONDS ENDPOINT [--paginate]. GH_TOKEN authenticates.
api() {
  local seconds=$1 endpoint=$2
  shift 2
  if command -v gh >/dev/null 2>&1; then
    timeout "$seconds" gh api "$endpoint" "$@"
    return
  fi
  # One page of 100 covers the repository's runner registrations.
  [[ "${1:-}" == --paginate ]] && endpoint+="$([[ "$endpoint" == *\?* ]] && echo '&' || echo '?')per_page=100"
  curl -fsS --max-time "${seconds%s}" \
    -H "Authorization: Bearer ${GH_TOKEN:-}" \
    -H "Accept: application/vnd.github+json" \
    "${GITHUB_API_URL:-https://api.github.com}/$endpoint"
}

# Count online registrations with every required label.
count_online() {
  printf '%s' "$runners" | jq -es --argjson required "$1" '
    if length == 0 or any(.[]; (.runners | type) != "array") then
      error("missing runners")
    else
      [ .[].runners[]
        | select(.status == "online")
        | [.labels[].name] as $labels
        | select(($required - $labels | length) == 0
            and ($labels | index("gce-tests-only")) == null)
      ] | length
    end' 2>/dev/null
}

# Count matching idle registrations under the supplied parallelism limit.
count_idle() {
  printf '%s' "$runners" | jq -es --argjson required "$1" --argjson limit "${2:-0}" '
    if length == 0 or any(.[]; (.runners | type) != "array") then
      error("missing runners")
    else
      [ .[].runners[]
        | select(.status == "online")
        | [.labels[].name] as $labels
        | select(($required - $labels | length) == 0
            and ($labels | index("gce-tests-only")) == null)
      ] as $online
      | ([$online[] | select(.busy == false)] | length) as $idle
      | if $limit == 0 then $idle
        else [$idle, ([$limit - (($online | length) - $idle), 0] | max)] | min
        end
    end' 2>/dev/null
}

# Sample the latest other active CI runs for an actual hosted backend queue.
# Workflow-level status includes time spent running dependencies and self-hosted
# jobs. Only an aged queued hosted shard is positive evidence of pressure.
hosted_queue_backed_up() {
  local runs ids run_id jobs now cutoff
  runs=$(api 5s \
    "repos/${REPO}/actions/workflows/ci.yml/runs?status=in_progress&per_page=6" 2>/dev/null) || return 1
  ids=$(jq -r --arg current "${GITHUB_RUN_ID:-}" '
    [.workflow_runs[].id | select(type == "number" and tostring != $current)]
    | .[:5][]' <<< "$runs" 2>/dev/null) || return 1
  now=$(date +%s)
  cutoff=$((now - HOSTED_QUEUE_SECONDS))
  while IFS= read -r run_id; do
    [[ -n "$run_id" ]] || continue
    jobs=$(api 5s \
      "repos/${REPO}/actions/runs/${run_id}/jobs?per_page=100" 2>/dev/null) || continue
    if jq -e --argjson cutoff "$cutoff" '
      .jobs as $jobs
      | all(["Detect changed paths", "Plan backend shards", "Pick test runner"][];
          . as $prerequisite
          | any($jobs[];
              .name == $prerequisite and .conclusion == "success"
              and ((.completed_at | fromdateiso8601?) <= $cutoff)))
      and any($jobs[];
        .status == "queued" and .labels == ["ubuntu-24.04"]
        and (.name | test("^Backend Tests \\(\\d+/\\d+\\)$"))
        and ((.created_at | fromdateiso8601?) <= $cutoff))' \
      <<< "$jobs" >/dev/null 2>&1; then
      return 0
    fi
  done <<< "$ids"
  return 1
}

general_online=0
general_idle=0
local_idle=0
local_postgres=0
local_browser=0
aws_idle=0
aws_browser=0
trusted_attempt=false
if [[ "${TRUSTED_SOURCE:-false}" != true || "${RUN_ATTEMPT:-1}" != 1 ]]; then
  note "Untrusted sources and later attempts use hosted runners."
elif [[ -z "${RUNNER_READ_TOKEN:-}" ]]; then
  note "CI_RUNNER_READ_TOKEN is unavailable; using hosted runners."
else
  trusted_attempt=true
fi
if [[ "$trusted_attempt" == true ]] && runners=$(GH_TOKEN="$RUNNER_READ_TOKEN" api 15s \
    "repos/${REPO}/actions/runners" --paginate 2>/dev/null); then
  if [[ "${CONTROL_RUNNERS:-}" != hosted ]]; then
    general_online=$(count_online "$GENERAL") || general_online=0
  fi
  if [[ "${LIGHT_RUNNERS:-}" != hosted ]] && (( general_online > 0 )); then
    general_idle=$(count_idle "$GENERAL") || general_idle=0
    general_idle=$((general_idle - GENERAL_RESERVE))
    (( general_idle > 0 )) || general_idle=0
  fi
  if [[ "${LOCAL_RUNNERS:-}" != false ]]; then
    local_limit="${LOCAL_PARALLELISM:-3}"
    [[ "$local_limit" =~ ^[1-9][0-9]?$ ]] || local_limit=3
    local_idle=$(count_idle "$LOCAL" "$local_limit") || local_idle=0
    local_postgres=$(count_idle "$LOCAL_POSTGRES") || local_postgres=0
    local_browser=$(count_idle "$LOCAL_BROWSER") || local_browser=0
  fi
  if [[ "${AWS_RUNNERS:-}" == true ]]; then
    aws_idle=$(count_idle "$AWS") || aws_idle=0
    aws_browser=$(count_idle "$AWS_BROWSER") || aws_browser=0
  fi
elif [[ "$trusted_attempt" == true ]]; then
  note "Could not list repository runners; no idle private slots observed."
fi

note "Idle slots: general $general_idle of $general_online online, local $local_idle ($local_postgres Postgres), AWS $aws_idle ($aws_browser Chromium)."

# Light jobs: an idle general slot first, then an idle local slot, then hosted.
# CI_LIGHT_RUNNERS=local or aws restricts them to that pool; hosted disables.
light() {
  local target=$1 runner="$HOSTED"
  case "${LIGHT_RUNNERS:-}" in
    hosted) ;;
    aws)
      if (( aws_idle > 0 )); then
        runner="$AWS"; aws_idle=$((aws_idle - 1)); aws_browser=$((aws_browser - 1))
        local_claimed=$((local_claimed + 1))
      fi
      ;;
    *)
      if [[ "${LIGHT_RUNNERS:-}" != local ]] && (( general_idle > 0 )); then
        runner="$GENERAL"; general_idle=$((general_idle - 1))
        general_claimed=$((general_claimed + 1))
      elif (( local_idle > 0 )); then
        runner="$LOCAL"; local_idle=$((local_idle - 1))
        local_postgres=$((local_postgres - 1)); local_browser=$((local_browser - 1))
        local_claimed=$((local_claimed + 1))
      fi
      ;;
  esac
  out "${target}_runner=$runner"
  note "$target: $runner"
}
general_claimed=0
# Slots taken from the local pool (from AWS with CI_LIGHT_RUNNERS=aws).
local_claimed=0

case "${1:-}" in
  early)
    # The control jobs are seconds long. Any online general runner takes them;
    # with none online (or for untrusted runs) they stay hosted.
    control="$HOSTED"
    (( general_online > 0 )) && control="$GENERAL"
    out "control_runner=$control"
    note "control jobs: $control"
    light lint
    if [[ "${CLI_REQUIRED:-false}" == true ]]; then light cli_fast; else out "cli_fast_runner=$HOSTED"; fi
    if [[ "${REQUIREMENTS_REQUIRED:-false}" == true ]]; then light requirements; fi
    # Backend Fast needs a Postgres-ready local slot.
    if [[ "${BACKEND_REQUIRED:-false}" == true ]]; then
      runner="$HOSTED"
      if [[ "${LIGHT_RUNNERS:-}" != hosted ]] && (( local_idle > 0 && local_postgres > 0 )); then
        runner="$LOCAL_POSTGRES"; local_idle=$((local_idle - 1))
        local_postgres=$((local_postgres - 1)); local_browser=$((local_browser - 1))
        local_claimed=$((local_claimed + 1))
      fi
      out "backend_fast_runner=$runner"
      note "backend_fast: $runner"
    fi
    out "light_claimed=$local_claimed"
    out "general_claimed=$general_claimed"
    ;;
  late)
    # Light jobs and this picker start together. Keep their assigned slots
    # out of this plan even if they have not arrived in the queue yet.
    light_claimed="${LIGHT_CLAIMED:-0}"
    [[ "$light_claimed" =~ ^[1-9]$ ]] || light_claimed=0
    general_early="${GENERAL_CLAIMED:-0}"
    [[ "$general_early" =~ ^[1-9]$ ]] || general_early=0
    general_idle=$((general_idle - general_early))
    (( general_idle > 0 )) || general_idle=0
    case "${LIGHT_RUNNERS:-}" in
      aws)
        aws_idle=$((aws_idle - light_claimed))
        aws_browser=$((aws_browser - light_claimed))
        ;;
      *)
        local_idle=$((local_idle - light_claimed))
        local_postgres=$((local_postgres - light_claimed))
        local_browser=$((local_browser - light_claimed))
        ;;
    esac

    # Routes are keyed by the exact GitHub matrix group, starting at one.
    splits="${BACKEND_SHARDS:-0}"
    [[ "$splits" =~ ^[1-9][0-9]?$ && "${BACKEND_REQUIRED:-false}" == true ]] || splits=0
    aws_limit=0
    if [[ "$trusted_attempt" == true && "${AWS_RUNNERS:-}" == true &&
          "${AWS_BACKEND_RECOVERABLE:-false}" == true ]]; then
      cap="${AWS_MAX_SHARDS:-1}"
      [[ "$cap" =~ ^(0|[1-9][0-9]?)$ ]] || cap=1
      # Skip the pressure probe when the matrix already fits on local slots.
      if (( cap > 0 && splits > 0 && (splits > local_idle || splits > local_postgres) )); then
        if hosted_queue_backed_up; then
          aws_limit=$cap
          note "Hosted backend shard queued for at least ${HOSTED_QUEUE_SECONDS}s after prerequisites. AWS spillover is capped at $aws_limit per run."
        else
          note "No sustained hosted backend queue observed."
        fi
      fi
    fi
    routes='{'
    local_shards=0
    aws_shards=0
    for ((group=1; group<=splits; group++)); do
      runner="$HOSTED"
      if (( local_idle > 0 && local_postgres > 0 )); then
        runner="$LOCAL_POSTGRES"
        local_idle=$((local_idle - 1))
        local_postgres=$((local_postgres - 1))
        local_browser=$((local_browser - 1))
        local_shards=$((local_shards + 1))
      elif (( aws_shards < aws_limit )); then
        runner="$AWS_BACKEND"
        aws_browser=$((aws_browser - 1))
        aws_idle=$((aws_idle - 1))
        aws_shards=$((aws_shards + 1))
      fi
      routes+="\"$group\":$runner,"
    done
    out "backend_runner=${routes%,}}"
    private_shards=$((local_shards + aws_shards))
    out "self_hosted=$([ "$private_shards" -gt 0 ] && echo true || echo false)"
    out "observed_idle=$local_shards"
    reason="Backend shards: local $local_shards, AWS $aws_shards, hosted $((splits - private_shards))."
    out "routing_reason=$reason"
    note "$reason"

    # Allocate conservatively when AWS capability labels overlap.
    take() {
      local target=$1 slots=$2 local_runner=$3 local_slots=$4
      local aws_runner=$5 aws_slots=$6 runner="$HOSTED"
      if (( local_idle >= slots && local_slots >= slots )); then
        runner="$local_runner"
        local_idle=$((local_idle - slots))
      elif (( aws_slots >= slots && aws_idle >= slots )); then
        runner="$aws_runner"
        aws_idle=$((aws_idle - slots))
        aws_browser=$((aws_browser - slots))
      fi
      out "${target}_runner=$runner"
      note "$target: $runner"
    }

    [[ "${FRONTEND_REQUIRED:-false}" == true ]] && take frontend 1 "$LOCAL_BROWSER" "$local_browser" "$AWS_BROWSER" "$aws_browser"
    [[ "${LEAF_BROWSER_FIXTURE:-false}" == true ]] && take browser_fixture 1 "$LOCAL" "$local_idle" "$AWS_BROWSER" "$aws_browser"
    [[ "${LEAF_FUZZ:-false}" == true ]] && take fuzz "$FUZZ_SLOTS" "$LOCAL" "$local_idle" "$AWS" "$aws_idle"

    # Light jobs that start after CI Fast. Helm's nginx smoke test needs
    # Docker, which every general and local runner provides.
    [[ "${CLI_REQUIRED:-false}" == true ]] && light cli_linux
    [[ "${EGRESS_REQUIRED:-false}" == true ]] && light egress
    [[ "${PLUGINS_REQUIRED:-false}" == true ]] && light plugins
    [[ "${HELM_REQUIRED:-false}" == true ]] && light helm
    light cli_vuln
    if [[ "${BROWSER_PROFILE_REQUIRED:-false}" == true ]]; then
      runner="$HOSTED"
      if [[ "${LIGHT_RUNNERS:-}" != hosted ]] && (( local_idle > 0 && local_browser > 0 )); then
        runner="$LOCAL_BROWSER"; local_idle=$((local_idle - 1)); local_browser=$((local_browser - 1))
      fi
      out "browser_profile_runner=$runner"
      note "browser_profile: $runner"
    fi
    ;;
  *) echo "usage: pick-runners.sh early|late" >&2 ;;
esac
exit 0
