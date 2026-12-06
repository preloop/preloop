#!/usr/bin/env bash
# Route CI jobs: GitHub-hosted while hosted has free slots, then idle private
# runners with the needed capability, then hosted again (queued).
#
# early: runs in Detect changed paths. Chooses the runner for the control jobs
#   (shard plan, pickers, gates, aggregator) and for the fast jobs.
# late: runs in Pick test runner. Backend shards, frontend, the reusable
#   leaves and the jobs that wait for CI Fast.
#
# Hosted budget: hosted jobs queued or in progress across this repository's
# active runs, against CI_HOSTED_LIMIT (default 20, the account's concurrent
# hosted job limit; Linux, Windows and macOS jobs all count). Other
# repositories sharing the account are not counted: lower the limit by
# their typical usage.
# Private capacity: idle online registrations minus jobs already queued on
# that pool. Postgres and browser jobs only use the local (dip) pool; other
# jobs use the local pool, then the general pool on the execution hosts.
# Neither count is a reservation: see .github/self-hosted-runners.md.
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
# Idle general slots other jobs leave for the control jobs of other runs.
GENERAL_RESERVE=1
# Runs whose jobs are fetched at once while measuring hosted usage.
FETCH_PARALLEL=8
# More active runs than this means hosted is full; stop counting there so
# the API cost stays bounded (two pages plus this many job requests).
MAX_SCAN_RUNS=40
# Control jobs a run starts that may need hosted slots: shard plan, Pick
# test runner, CI Fast and the CI aggregator.
CONTROL_JOBS=4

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

# Count online registrations with every required label. With a second
# argument, count idle ones under that parallelism limit (0: no limit).
count_runners() {
  printf '%s' "$runners" | jq -es --argjson required "$1" --arg limit "${2:-}" '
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
      | if $limit == "" then $online | length
        elif $limit == "0" then $idle
        else [$idle, ([($limit | tonumber) - (($online | length) - $idle), 0] | max)] | min
        end
    end' 2>/dev/null
}

# Measure hosted usage and private queues across the repository's active runs
# (every workflow). Sets hosted_used and queued_{general,local,postgres,browser}.
# Fails when any page cannot be read, so the caller can fall back.
scan_active_jobs() {
  local runs ids id dir count=0 result
  runs=$( { api 10s "repos/${REPO}/actions/runs?status=in_progress&per_page=100" &&
            api 10s "repos/${REPO}/actions/runs?status=queued&per_page=100"; } 2>/dev/null) || return 1
  ids=$(jq -rs '[.[].workflow_runs[]?.id | numbers] | unique | .[]' <<< "$runs" 2>/dev/null) || return 1
  if (( $(wc -w <<< "$ids") > MAX_SCAN_RUNS )); then
    # Each active run holds at least one job, so hosted is saturated.
    hosted_used=$MAX_SCAN_RUNS queued_general=0 queued_local=0 queued_postgres=0 queued_browser=0
    scan_truncated=true
    return 0
  fi
  dir=$(mktemp -d) || return 1
  for id in $ids; do
    api 10s "repos/${REPO}/actions/runs/${id}/jobs?per_page=100&filter=latest" \
      > "$dir/$id.json" 2>/dev/null &
    count=$((count + 1))
    (( count % FETCH_PARALLEL == 0 )) && wait
  done
  wait
  for id in $ids; do
    [[ -s "$dir/$id.json" ]] || { rm -rf "$dir"; return 1; }
  done
  # Hosted images are named <os>-<version>; private labels never are.
  result=$(cat /dev/null "$dir"/*.json 2>/dev/null | jq -enr '
    def hosted: (.labels | length) > 0
      and all(.labels[]; test("^(ubuntu|windows|macos)-"));
    # jq 1.6 reserves $label and $end as variable names.
    def waiting($name): .status != "in_progress" and (.labels | index($name)) != null;
    [inputs | .jobs[]
      | select(.status | IN("queued", "in_progress", "waiting", "pending", "requested"))
    ] as $active
    | [ ($active | map(select(hosted)) | length),
        ($active | map(select(waiting("preloop-ci-general"))) | length),
        ($active | map(select(waiting("preloop-ci-local"))) | length),
        ($active | map(select(waiting("preloop-ci-postgres"))) | length),
        ($active | map(select(waiting("preloop-ci-browser"))) | length)
      ] | @tsv' 2>/dev/null)
  rm -rf "$dir"
  [[ -n "$result" ]] || return 1
  read -r hosted_used queued_general queued_local queued_postgres queued_browser <<< "$result"
}

# Returns 0 for an assigned private failure, 1 for a clean attempt, and
# 2 when the complete previous attempt could not be inspected.
previous_private_failure() {
  local page jobs result count total failed seen=0
  [[ "$run_attempt" =~ ^[1-9][0-9]*$ && "${GITHUB_RUN_ID:-}" =~ ^[1-9][0-9]*$ ]] || return 2
  for ((page=1; page<=20; page++)); do
    jobs=$(api 10s "repos/${REPO}/actions/runs/${GITHUB_RUN_ID}/attempts/$((run_attempt - 1))/jobs?per_page=100&page=$page" 2>/dev/null) || return 2
    result=$(jq -er '
      select((.total_count | type) == "number" and .total_count > 0
        and (.jobs | type) == "array")
      | [.total_count, (.jobs | length), any(.jobs[];
          (.conclusion | IN("failure", "cancelled", "timed_out"))
          and (.runner_name | type == "string" and length > 0)
          and (.labels | index("self-hosted") != null))]
      | @tsv' <<< "$jobs" 2>/dev/null) || return 2
    read -r total count failed <<< "$result"
    [[ "$failed" == false ]] || return 0
    seen=$((seen + count))
    (( seen == total )) && return 1
    (( count == 100 && seen < total )) || return 2
  done
  return 2
}

general_online=0
general_idle=0
local_idle=0
local_postgres=0
local_browser=0
aws_idle=0
aws_browser=0
# Without a measurement every job stays hosted.
hosted_free=1000
trusted_attempt=false
scan_truncated=false
run_attempt="${RUN_ATTEMPT:-1}"
out "routing_attempt=$run_attempt"
if [[ "${TRUSTED_SOURCE:-false}" != true ]]; then
  note "Untrusted sources use hosted runners."
elif [[ -z "${RUNNER_READ_TOKEN:-}" ]]; then
  note "CI_RUNNER_READ_TOKEN is unavailable; using hosted runners."
elif [[ "$run_attempt" != 1 && "${RERUN_RUNNERS:-}" == hosted ]]; then
  note "CI_RERUN_RUNNERS=hosted forces hosted runners for this rerun."
elif [[ "$run_attempt" != 1 ]]; then
  previous_attempt_status=0
  previous_private_failure || previous_attempt_status=$?
  case "$previous_attempt_status" in
    0) note "The previous attempt had a failed, timed-out, or cancelled job on a private runner. This rerun uses hosted runners." ;;
    1) note "The previous attempt had no failed or cancelled jobs on private runners."; trusted_attempt=true ;;
    *) note "Could not inspect the previous attempt's jobs. This rerun uses hosted runners." ;;
  esac
else
  trusted_attempt=true
fi
if [[ "$trusted_attempt" == true ]] && runners=$(GH_TOKEN="$RUNNER_READ_TOKEN" api 15s \
    "repos/${REPO}/actions/runners" --paginate 2>/dev/null); then
  general_online=$(count_runners "$GENERAL") || general_online=0
  if [[ "${LIGHT_RUNNERS:-}" != hosted ]] && (( general_online > 0 )); then
    general_idle=$(count_runners "$GENERAL" 0) || general_idle=0
  fi
  if [[ "${LOCAL_RUNNERS:-}" != false ]]; then
    # Online local runners that lack a capability label can never take
    # Postgres or Chromium jobs. Say so instead of silently routing hosted.
    local_online=$(count_runners "$LOCAL") || local_online=0
    for capability in postgres browser; do
      labels=$LOCAL_POSTGRES
      [[ "$capability" == browser ]] && labels=$LOCAL_BROWSER
      capable=$(count_runners "$labels") || capable=0
      if (( local_online > 0 && capable == 0 )); then
        echo "::warning title=Local runners lack preloop-ci-${capability}::$local_online local runners are online but none carries preloop-ci-${capability}; those jobs stay hosted."
        note "WARNING: $local_online local runners online, none with preloop-ci-${capability}."
      fi
    done
    local_limit="${LOCAL_PARALLELISM:-3}"
    [[ "$local_limit" =~ ^[1-9][0-9]?$ ]] || local_limit=3
    local_idle=$(count_runners "$LOCAL" "$local_limit") || local_idle=0
    local_postgres=$(count_runners "$LOCAL_POSTGRES" 0) || local_postgres=0
    local_browser=$(count_runners "$LOCAL_BROWSER" 0) || local_browser=0
  fi
  if [[ "${AWS_RUNNERS:-}" == true ]]; then
    aws_idle=$(count_runners "$AWS" 0) || aws_idle=0
    aws_browser=$(count_runners "$AWS_BROWSER" 0) || aws_browser=0
  fi
  limit="${HOSTED_LIMIT:-20}"
  [[ "$limit" =~ ^[1-9][0-9]{0,2}$ ]] || limit=20
  if scan_active_jobs; then
    if [[ "$scan_truncated" == true ]]; then
      hosted_used=$limit
      note "More than $MAX_SCAN_RUNS active runs: hosted counted as full; private queues not counted."
    fi
    hosted_free=$((limit - hosted_used))
    (( hosted_free > 0 )) || hosted_free=0
    general_idle=$((general_idle - queued_general - GENERAL_RESERVE))
    local_idle=$((local_idle - queued_local))
    local_postgres=$((local_postgres - queued_postgres))
    local_browser=$((local_browser - queued_browser))
    note "Hosted jobs: $hosted_used of $limit in use. Queued on private: general $queued_general, local $queued_local."
  else
    echo "::warning title=Hosted usage unknown::Could not read the active runs' jobs (API error, rate limit or timeout); every job of this run stays hosted."
    note "WARNING: could not measure hosted usage; using hosted runners."
    general_idle=0 local_idle=0 local_postgres=0 local_browser=0 aws_idle=0 aws_browser=0
  fi
elif [[ "$trusted_attempt" == true ]]; then
  note "Could not list repository runners; no idle private slots observed."
fi
(( general_idle > 0 )) || general_idle=0

note "Free: hosted $hosted_free; idle general $general_idle of $general_online online, local $local_idle ($local_postgres Postgres, $local_browser Chromium), AWS $aws_idle."

# Route one job: a free hosted slot, else an idle private runner with the
# capability, else hosted (queued). Classes:
#   light     local, then general (CI_LIGHT_RUNNERS=local|aws|hosted narrows)
#   postgres  local Postgres-ready slot
#   browser   local Chromium-ready slot, then AWS Chromium
#   fixture   any local slot, then AWS Chromium (browser-fixture leaf)
#   fuzz      FUZZ_SLOTS local slots, then AWS
#   ubuntu    general only: needs Python 3.11.5+ (Debian 12 has 3.11.2)
#   hosted    hosted only, regardless of available private slots
# Sets picked (the runner) and overflow (true when hosted was full and no
# private runner fitted). Updates the counters.
route() {
  local class=$1 slots=1
  [[ "$class" == fuzz ]] && slots=$FUZZ_SLOTS
  overflow=false
  picked="$HOSTED"
  if (( hosted_free >= slots )); then
    hosted_free=$((hosted_free - slots))
    return
  fi
  case "$class" in
    postgres)
      if (( local_idle > 0 && local_postgres > 0 )); then
        local_idle=$((local_idle - 1)); local_postgres=$((local_postgres - 1))
        local_browser=$((local_browser - 1)); picked="$LOCAL_POSTGRES"; return
      fi
      ;;
    browser|fixture)
      if [[ "$class" == fixture ]] && (( local_idle > 0 )); then
        local_idle=$((local_idle - 1)); local_postgres=$((local_postgres - 1))
        local_browser=$((local_browser - 1)); picked="$LOCAL"; return
      fi
      if [[ "$class" == browser ]] && (( local_idle > 0 && local_browser > 0 )); then
        local_idle=$((local_idle - 1)); local_postgres=$((local_postgres - 1))
        local_browser=$((local_browser - 1)); picked="$LOCAL_BROWSER"; return
      fi
      if (( aws_idle > 0 && aws_browser > 0 )); then
        aws_idle=$((aws_idle - 1)); aws_browser=$((aws_browser - 1))
        picked="$AWS_BROWSER"; return
      fi
      ;;
    fuzz)
      if (( local_idle >= slots )); then
        local_idle=$((local_idle - slots)); picked="$LOCAL"; return
      fi
      if (( aws_idle >= slots )); then
        aws_idle=$((aws_idle - slots)); aws_browser=$((aws_browser - slots))
        picked="$AWS"; return
      fi
      ;;
    ubuntu)
      if [[ "${LIGHT_RUNNERS:-}" != hosted ]] && (( general_idle > 0 )); then
        general_idle=$((general_idle - 1)); picked="$GENERAL"; return
      fi
      ;;
    light)
      if [[ "${LIGHT_RUNNERS:-}" == hosted ]]; then
        :
      elif [[ "${LIGHT_RUNNERS:-}" == aws ]]; then
        if (( aws_idle > 0 )); then
          aws_idle=$((aws_idle - 1)); aws_browser=$((aws_browser - 1))
          picked="$AWS"; return
        fi
      elif (( local_idle > 0 )); then
        local_idle=$((local_idle - 1)); local_postgres=$((local_postgres - 1))
        local_browser=$((local_browser - 1)); picked="$LOCAL"; return
      elif [[ "${LIGHT_RUNNERS:-}" != local ]] && (( general_idle > 0 )); then
        general_idle=$((general_idle - 1)); picked="$GENERAL"; return
      fi
      ;;
  esac
  overflow=true
}

# Route a job and record the choice.
assign() {
  route "$2"
  out "${1}_runner=$picked"
  note "$1: $picked"
}

case "${1:-}" in
  early)
    # Control jobs are seconds long and must not wait in the hosted queue.
    # Any online general runner takes them; with none (or for untrusted
    # runs) they stay hosted.
    # Online, not idle: they take seconds, light jobs leave GENERAL_RESERVE
    # idle runners for them, so a busy pool delays them briefly at most.
    control="$HOSTED"
    if [[ "${CONTROL_RUNNERS:-}" != hosted ]] && (( general_online > 0 )); then
      control="$GENERAL"
    else
      # Control jobs on hosted use slots from the same budget.
      hosted_free=$((hosted_free - CONTROL_JOBS))
      (( hosted_free > 0 )) || hosted_free=0
    fi
    out "control_runner=$control"
    note "control jobs: $control"
    [[ "${BACKEND_REQUIRED:-false}" == true ]] && assign backend_fast postgres
    assign lint light
    if [[ "${CLI_REQUIRED:-false}" == true ]]; then
      assign cli_fast light
    else
      out "cli_fast_runner=$HOSTED"
    fi
    # Resolves every lock, including docs.txt (Python 3.11.5+).
    [[ "${REQUIREMENTS_REQUIRED:-false}" == true ]] && assign requirements ubuntu
    ;;
  late)
    # Routes are keyed by the exact GitHub matrix group, starting at one.
    splits="${BACKEND_SHARDS:-0}"
    [[ "$splits" =~ ^[1-9][0-9]?$ && "${BACKEND_REQUIRED:-false}" == true ]] || splits=0
    private_groups="${PRIVATE_BACKEND_GROUPS:-[]}"
    private_group_ids=$(jq -er 'if type == "array" then map(numbers) | join(" ") else error("invalid groups") end' \
      <<< "$private_groups" 2>/dev/null) || private_group_ids=""
    aws_limit=0
    if [[ "$run_attempt" == 1 && "$trusted_attempt" == true && -n "$private_group_ids" && "${AWS_RUNNERS:-}" == true &&
          "${AWS_BACKEND_RECOVERABLE:-false}" == true ]]; then
      aws_limit="${AWS_MAX_SHARDS:-1}"
      [[ "$aws_limit" =~ ^(0|[1-9][0-9]?)$ ]] || aws_limit=1
    fi
    routes='{'
    hosted_shards=0
    local_shards=0
    aws_shards=0
    private_eligible=0
    for ((group=1; group<=splits; group++)); do
      if [[ " $private_group_ids " == *" $group "* ]]; then
        private_eligible=$((private_eligible + 1))
        route postgres
        if [[ "$overflow" == true ]] && (( aws_shards < aws_limit )); then
          # AWS starts a VM on demand, so it needs no idle registration.
          picked="$AWS_BACKEND"
          aws_idle=$((aws_idle - 1)); aws_browser=$((aws_browser - 1))
        fi
      else
        route hosted
      fi
      case "$picked" in
        "$LOCAL_POSTGRES") local_shards=$((local_shards + 1)) ;;
        "$AWS_BACKEND") aws_shards=$((aws_shards + 1)) ;;
        *) hosted_shards=$((hosted_shards + 1)) ;;
      esac
      routes+="\"$group\":$picked,"
    done
    if (( splits > 0 )); then
      note "Backend private eligibility: $private_eligible/$splits groups fit the job budget. $((splits - private_eligible)) exceed it."
      if (( private_eligible == 0 && local_postgres > 0 )); then
        echo "::warning title=No backend shards eligible for private runners::All $splits backend groups exceed the private job budget with $local_postgres idle Postgres-capable runners."
      fi
    fi
    out "backend_runner=${routes%,}}"
    private_shards=$((local_shards + aws_shards))
    out "self_hosted=$([ "$private_shards" -gt 0 ] && echo true || echo false)"
    out "observed_idle=$local_shards"
    reason="Backend shards: hosted $hosted_shards, local $local_shards, AWS $aws_shards."
    out "routing_reason=$reason"
    note "$reason"

    # Its timing-sensitive Web Test Runner suite failed on loaded local
    # browser slots and passes on hosted runners. Keep it hosted until the
    # local pool runs it reliably.
    if [[ "${FRONTEND_REQUIRED:-false}" == true ]]; then
      out "frontend_runner=$HOSTED"
      note "frontend: $HOSTED (timing-sensitive browser suite)"
    fi
    [[ "${LEAF_BROWSER_FIXTURE:-false}" == true ]] && assign browser_fixture fixture
    [[ "${LEAF_FUZZ:-false}" == true ]] && assign fuzz fuzz
    # Jobs that start after CI Fast. Helm's nginx smoke test needs Docker,
    # which every general and local runner provides.
    [[ "${BROWSER_PROFILE_REQUIRED:-false}" == true ]] && assign browser_profile browser
    [[ "${CLI_REQUIRED:-false}" == true ]] && assign cli_linux light
    # go test -race needs cgo and a C compiler, which the private runners
    # are not verified to have (the local pool has none).
    if [[ "${EGRESS_REQUIRED:-false}" == true ]]; then
      out "egress_runner=$HOSTED"
      note "egress: $HOSTED (needs a C compiler for the race detector)"
    fi
    [[ "${PLUGINS_REQUIRED:-false}" == true ]] && assign plugins light
    [[ "${HELM_REQUIRED:-false}" == true ]] && assign helm light
    assign cli_vuln light
    ;;
  *) echo "usage: pick-runners.sh early|late" >&2 ;;
esac
exit 0
