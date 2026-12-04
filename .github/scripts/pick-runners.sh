#!/usr/bin/env bash
# Route jobs using one snapshot of online, idle runner registrations.
# early: optional capacity for Lint and CLI Fast after path detection.
# late: allocate backend shards first, then frontend and the reusable leaves.
# Backend shards require Postgres and demonstrated shard capacity.
# Frontend and AWS browser fixture jobs require Chromium readiness.
# A snapshot cannot reserve slots or prevent another run from taking them.
set -uo pipefail

HOSTED='"ubuntu-24.04"'
LOCAL='["self-hosted","Linux","X64","preloop-ci-local"]'
LOCAL_POSTGRES='["self-hosted","Linux","X64","preloop-ci-local","preloop-ci-postgres"]'
LOCAL_BROWSER='["self-hosted","Linux","X64","preloop-ci-local","preloop-ci-browser"]'
AWS='["self-hosted","Linux","X64","preloop-ci-aws"]'
AWS_POSTGRES='["self-hosted","Linux","X64","preloop-ci-aws","preloop-ci-postgres"]'
AWS_BROWSER='["self-hosted","Linux","X64","preloop-ci-aws","preloop-ci-browser"]'
# Concurrent legs of fuzz.yml (its matrix max-parallel).
FUZZ_SLOTS=2

out() { echo "$1" >> "$GITHUB_OUTPUT"; }
note() { echo "$1"; echo "- $1" >> "$GITHUB_STEP_SUMMARY"; }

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

local_idle=0
local_postgres=0
local_browser=0
aws_idle=0
aws_postgres=0
aws_browser=0
if [[ "${TRUSTED_SOURCE:-false}" != true || "${RUN_ATTEMPT:-1}" != 1 ]]; then
  note "Untrusted sources and later attempts use hosted runners."
elif [[ "${LOCAL_RUNNERS:-}" == false && "${AWS_RUNNERS:-}" != true ]]; then
  note "Private runner pools are disabled."
elif [[ -z "${RUNNER_READ_TOKEN:-}" ]]; then
  note "CI_RUNNER_READ_TOKEN is unavailable; using hosted runners."
elif runners=$(GH_TOKEN="$RUNNER_READ_TOKEN" timeout 15s gh api \
    "repos/${REPO}/actions/runners" --paginate 2>/dev/null); then
  if [[ "${LOCAL_RUNNERS:-}" != false ]]; then
    local_limit="${LOCAL_PARALLELISM:-3}"
    [[ "$local_limit" =~ ^[1-9][0-9]?$ ]] || local_limit=3
    local_idle=$(count_idle "$LOCAL" "$local_limit") || local_idle=0
    local_postgres=$(count_idle "$LOCAL_POSTGRES") || local_postgres=0
    local_browser=$(count_idle "$LOCAL_BROWSER") || local_browser=0
  fi
  if [[ "${AWS_RUNNERS:-}" == true ]]; then
    aws_idle=$(count_idle "$AWS") || aws_idle=0
    aws_postgres=$(count_idle "$AWS_POSTGRES") || aws_postgres=0
    aws_browser=$(count_idle "$AWS_BROWSER") || aws_browser=0
  fi
else
  note "Could not list repository runners; using hosted runners."
fi

note "Idle slots: local $local_idle ($local_postgres Postgres), AWS $aws_idle ($aws_postgres Postgres, $aws_browser Chromium)."

case "${1:-}" in
  early)
    lint="$HOSTED"
    cli_fast="$HOSTED"
    case "${LIGHT_RUNNERS:-}" in
      local) light_idle=$local_idle; light="$LOCAL" ;;
      aws) light_idle=$aws_idle; light="$AWS" ;;
      *) light_idle=0; light="$HOSTED" ;;
    esac
    claimed=0
    if (( light_idle >= 1 )); then
      lint="$light"; claimed=1
    fi
    if (( light_idle >= 2 )) && [[ "${CLI_REQUIRED:-false}" == true ]]; then
      cli_fast="$light"; claimed=2
    fi
    out "lint_runner=$lint"
    out "cli_fast_runner=$cli_fast"
    out "light_claimed=$claimed"
    ;;
  late)
    # Light jobs and this picker start together. Keep their assigned slots
    # out of this plan even if they have not arrived in the queue yet.
    light_claimed="${LIGHT_CLAIMED:-0}"
    [[ "$light_claimed" =~ ^[12]$ ]] || light_claimed=0
    case "${LIGHT_RUNNERS:-}" in
      local)
        local_idle=$((local_idle - light_claimed))
        local_postgres=$((local_postgres - light_claimed))
        local_browser=$((local_browser - light_claimed))
        ;;
      aws)
        aws_idle=$((aws_idle - light_claimed))
        aws_postgres=$((aws_postgres - light_claimed))
        aws_browser=$((aws_browser - light_claimed))
        ;;
    esac

    # Routes are keyed by the exact GitHub matrix group, starting at one.
    # Place the serial group on hosted when the private pools cannot fit it.
    splits="${BACKEND_SHARDS:-0}"
    [[ "$splits" =~ ^[1-9][0-9]?$ && "${BACKEND_REQUIRED:-false}" == true ]] || splits=0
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
      elif (( aws_postgres > 0 && aws_idle > 0 )); then
        runner="$AWS_POSTGRES"
        aws_postgres=$((aws_postgres - 1))
        aws_browser=$((aws_browser - 1))
        aws_idle=$((aws_idle - 1))
        aws_shards=$((aws_shards + 1))
      fi
      routes+="\"$group\":$runner,"
    done
    out "backend_runner=${routes%,}}"
    private_shards=$((local_shards + aws_shards))
    out "self_hosted=$([ "$private_shards" -gt 0 ] && echo true || echo false)"
    out "observed_idle=$private_shards"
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
    ;;
  *) echo "usage: pick-runners.sh early|late" >&2 ;;
esac
exit 0
