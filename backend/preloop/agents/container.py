"""Container-based agent executor for Docker and Kubernetes."""

import asyncio
import dataclasses
import base64
import binascii
import gzip
import io
import inspect
import json
import logging
import os
import random
import re
import shlex
import tarfile
import uuid
from urllib.parse import quote, urlsplit
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Any, Dict, List, Optional

import aiodocker
import aiohttp
from aiodocker.exceptions import DockerError

from preloop.agents.docker_lifecycle import (
    INSTANCE_LABEL,
    ensure_agent_image,
    image_pull_timeout,
    open_docker_client,
)
from preloop.services.upstream_identity import instance_id
from preloop.agents.docker_workspace import own_workspace
from preloop.agents.git_output_guard import GUARD_SECRET, git_output_guard
from preloop.agents.resources import docker_memory_bytes
from preloop.services.native_result import (
    NATIVE_RESULT_BUNDLE_PATH,
    RESULT_TRANSPORT_MAX_BYTES,
)
from preloop.config import settings
from preloop.utils import pr_metadata
from preloop.services.flow_failure_category import (
    FAILURE_CATEGORY_LAUNCH_PAYLOAD_TOO_LARGE,
    FAILURE_CATEGORY_RUNNER_CONFLICT,
    FAILURE_CATEGORY_RUNNER_ERROR,
)

from .base import AgentExecutionResult, AgentExecutor, AgentStatus, ContainerTermination
from .errors import AgentStartError
from .failure_analysis import (
    AgentFailureAnalysis,
    analyze_agent_failure,
    runtime_log_text,
)
from .publication_failure import (
    MR_REASON_UNRESOLVED,
    PUBLICATION_FAILED_MARKER,
    PUSH_REASON_APP_WORKFLOWS,
    PUSH_REASON_REJECTED,
    PUSH_REASON_TOKEN_WORKFLOW,
)
from .log_lines import LogLine, StampedLines, map_line, read_tail
from .kubernetes_placement import (
    client_tolerations as agent_client_tolerations,
    node_selector as agent_node_selector,
    runtime_class_name as agent_runtime_class_name,
    priority_class_name as agent_priority_class_name,
)
from preloop.services.mcp_config_service import MCPConfigService
from preloop.agents.verification import (
    build_verification_gate_shell,
    build_whitespace_repair_shell,
)
from preloop.services.managed_credentials import MANAGED_AUTH_TYPE
from preloop.services.tracker_git_token import APP_AUTH_TYPES
from preloop.services.submodule_access import access_env, checkout_shell
from preloop.services.submodule_checkout import ACCESS_ENV as SUBMODULE_ACCESS_ENV
from preloop.utils.git_credentials import (
    GIT_CREDENTIALS_FILE,
    GitCredential,
    build_credential_env,
    build_credential_setup_shell,
    build_push_auth_setup_shell,
    credential_username,
    git_token_env_var,
    needs_http_path_scoping,
    strip_url_credentials,
)
from preloop.utils.execve_limits import (
    LAUNCH_PAYLOAD_DIR,
    MAX_LAUNCH_STRING_BYTES,
    MAX_LAUNCH_TOTAL_BYTES,
    LaunchPayloadTooLargeError,
    build_chunk_materialization_shell,
    check_launch_payload,
    chunk_bytes_env,
    chunk_count_env,
    chunked_env,
    prompt_transport_env,
)
from preloop.utils.repo_urls import (
    repo_url_log_location,
    tracker_clone_url,
    tracker_host_kind,
)
from preloop.utils.repository_setup import (
    SETUP_CONTEXT_KEY,
    SETUP_DIRECTORY,
    SETUP_FILE_MODE,
    SETUP_FILENAME,
    encode_setup,
    repository_count,
    repository_names,
    setup_archive,
    setup_seed_env,
    setup_seed_shell,
    setup_shell,
)
from preloop.utils.bitbucket import (
    payload_commit_hash as bitbucket_payload_commit_hash,
    pr_source_branch as bitbucket_pr_source_branch,
    pr_target_branch as bitbucket_pr_target_branch,
)
from preloop.utils.secret_scrubbing import scrub_secrets
from preloop.utils.workspace_baseline import (
    BaselineDelivery,
    baseline_env,
    build_workspace_baseline_shell,
)
from preloop.utils.workspace_seed import (
    build_workspace_seed_shell,
    parse_workspace_files,
    workspace_seed_env_from_payload,
    workspace_seed_payload,
)
from preloop.utils.workspace_snapshot import (
    WORKSPACE_SNAPSHOT_PATH,
    WORKSPACE_VOLUME_PREFIX,
    build_setup_commands_shell,
    build_workspace_snapshot_shell,
)
from preloop.agents.runner_launch import PRIVATE_DOCKER_HARNESSES
from preloop.services.flow_failure_messages import out_of_memory_message
from preloop.services.instance_service import is_hosted_instance
from preloop.services.no_progress_guard import NO_COMMITS_MARKER
from preloop.services.verification import resolve_verification_policy

logger = logging.getLogger(__name__)


def _termination_timestamp(value: Any) -> Optional[str]:
    """Normalize runtime timestamps for JSON persistence."""
    if isinstance(value, datetime):
        return value.isoformat()
    return value if isinstance(value, str) else None


def _log_override_analysis(
    analysis: AgentFailureAnalysis, reason: Optional[str]
) -> AgentFailureAnalysis:
    """Name the log rule that failed a clean exit, unless the logs say more.

    When the container exited 0 and only the log heuristic failed the run,
    the analyser's fallback is whatever error-shaped line it found last,
    which can be any line of agent output. Keep a classified verdict (an
    upstream status or error class); otherwise report the rule that fired.

    Args:
        analysis: The full-log failure analysis.
        reason: The heuristic's sentence, or None when it did not decide.

    Returns:
        The analysis to store on the result.
    """
    if reason is None or not analysis.fallback or analysis.transient:
        return analysis
    return dataclasses.replace(analysis, message=reason, evidence=analysis.message)


def _pod_memory_limit(pod: Any) -> Optional[int]:
    """Read the memory limit the pod's agent container was started with.

    Args:
        pod: The Kubernetes pod that ran the agent.

    Returns:
        The limit in bytes, or None when the pod has none or it is unreadable.
    """
    for container in getattr(getattr(pod, "spec", None), "containers", None) or []:
        if container.name != "agent":
            continue
        limits = getattr(container.resources, "limits", None) or {}
        try:
            return docker_memory_bytes(str(limits["memory"]))
        except (KeyError, ValueError):
            return None
    return None


def _oom_failure_analysis(
    termination: ContainerTermination, *, agent_type: str, limit_bytes: Optional[int]
) -> AgentFailureAnalysis:
    """Explain a confirmed memory kill without retrying historical provider errors."""
    return AgentFailureAnalysis(
        message=out_of_memory_message(
            limit_bytes=limit_bytes,
            exit_code=termination.exit_code,
            hosted=is_hosted_instance(),
            private_runner=agent_type in PRIVATE_DOCKER_HARNESSES,
        ),
        transient=False,
        error_class="container_oom_killed",
        evidence=f"{termination.runtime} runtime reported OOMKilled",
    )


# Git ref names interpolated into generated shell (origin/<branch>..HEAD).
# Charset is unquoted-shell-safe so we never splice shlex.quote into the
# middle of a token (origin/'feat/x'). Extra checks below match git's
# own refname rules: no ``..``, leading ``-``, trailing ``.``, or
# ``~``/``^``/``:`` (the last three are already outside the charset).
_SAFE_GIT_REF_CHARS = re.compile(r"^[A-Za-z0-9._/\-]+$")


def _validated_git_ref(name: Optional[str]) -> Optional[str]:
    """Return ``name`` when it is a safe git branch/ref, otherwise None."""

    if not name or not isinstance(name, str):
        return None
    if not _SAFE_GIT_REF_CHARS.fullmatch(name):
        return None
    if name.startswith("-") or name.startswith("/") or name.endswith("."):
        return None
    if name.endswith("/") or ".." in name or "//" in name:
        return None
    for part in name.split("/"):
        if not part or part.startswith(".") or part.endswith(".lock"):
            return None
    return name


def _git_identity_commands(git_user_name: str, git_user_email: str) -> list[str]:
    """Identity plus a workspace trust exception, safe to run inside the repo.

    Kubernetes ``fsGroup`` leaves an emptyDir owned by root and writable by
    the runtime group. A non-root harness (DeepSeek and Pi run as uid 10000)
    can clone into that directory, and Git then refuses every later command
    with ``dubious ownership`` because the worktree uid is not the process
    uid. ``safe.directory`` has to be recorded before the first command that
    enters the new repository. ``-c`` lets these config writes succeed when
    the current directory is already such a checkout.
    """

    trust = "git -c safe.directory='*' config --global"
    return [
        f"{trust} user.name {shlex.quote(git_user_name)}",
        f"{trust} user.email {shlex.quote(git_user_email)}",
        f"{trust} --add safe.directory '*'",
    ]


# Path inside the agent container where eval/observe flows write their
# structured result report (see backend/presets/003-observe-eval.yaml).
RESULT_ARTIFACT_PATH = "/workspace/result.json"
# Guardrail: refuse to persist oversized artifacts (the preset asks agents to
# keep result.json small and reference workspace files for bulky output).
MAX_RESULT_ARTIFACT_BYTES = 256 * 1024


# Where the live no-progress reminder's prompt is written in the container,
# so the harness reads it from a file and no prompt text is ever interpreted
# by a shell (the same rule the completion nudge follows).
LIVE_NUDGE_PROMPT_PATH = "/tmp/preloop-no-progress-nudge-prompt.txt"

# Where the reminder's own output goes. Deliberately NOT the agent output log
# the completion contract reads: a reminder session must not be able to write
# the success sentinel into the transcript the original session is judged on.
LIVE_NUDGE_LOG_PATH = "/tmp/preloop-no-progress-nudge.log"

# The one line the workspace progress probe prints, followed by ``dirty``,
# ``clean`` or ``unknown``.
WORKSPACE_PROBE_MARKER = "PRELOOP_WORKSPACE_PROBE"

# Where the probe collects the repositories it found, one path per line. A
# file rather than a pipe because a ``while read`` fed by a pipe runs in a
# subshell in POSIX sh and its counters would be lost on the way out.
WORKSPACE_PROBE_REPO_LIST = "/tmp/preloop-workspace-probe-repos"

# Asks every repository under the roots it is given whether the agent has
# produced anything yet: an uncommitted change (tracked or untracked), or a
# commit that is not on any remote. The roots arrive as arguments (``"$@"``),
# never interpolated into the script, so a checkout path containing a space
# is probed rather than word-split into nonsense.
#
# ``safe.directory`` is set on the command line because the probe runs as the
# exec user, which need not be the uid that owns the checkout, and a
# dubious-ownership refusal must read as "no answer" rather than as "nothing
# happened". A repository that cannot be read, a root that does not exist, a
# checkout with no remote at all (where "not pushed yet" has no meaning), or
# a set of roots with no repository in them yields ``unknown``: the guard
# stops runs, and a stop is never made on a failed probe.
#
# Evidence of work is checked before the unknowns, so one unreadable
# repository can never mask a sibling that is plainly being worked on.
WORKSPACE_PROGRESS_PROBE_SCRIPT = f"""
dirty=0
seen=0
bad=0
probed=""
list={WORKSPACE_PROBE_REPO_LIST}.$$
if ! : > "$list" 2>/dev/null; then
    echo "{WORKSPACE_PROBE_MARKER} unknown"
    exit 0
fi
for root in "$@"; do
    if [ ! -d "$root" ]; then
        bad=$((bad+1))
        continue
    fi
    find "$root" -maxdepth 4 -type d -name .git >> "$list" 2>/dev/null
done
while IFS= read -r g; do
    repo=$(dirname "$g")
    case ":$probed:" in
        *":$repo:"*) continue ;;
    esac
    probed="$probed:$repo"
    seen=$((seen+1))
    if ! status=$(git -c safe.directory='*' -C "$repo" status --porcelain 2>/dev/null); then
        bad=$((bad+1))
        continue
    fi
    if [ -n "$status" ]; then
        dirty=1
        continue
    fi
    if [ -z "$(git -c safe.directory='*' -C "$repo" remote 2>/dev/null)" ]; then
        bad=$((bad+1))
        continue
    fi
    local_commits=$(git -c safe.directory='*' -C "$repo" rev-list --count HEAD --not --remotes 2>/dev/null || echo 0)
    if [ "$local_commits" -gt 0 ] 2>/dev/null; then
        dirty=1
    fi
done < "$list"
rm -f "$list" 2>/dev/null
if [ "$dirty" -eq 1 ]; then
    echo "{WORKSPACE_PROBE_MARKER} dirty"
elif [ "$seen" -eq 0 ] || [ "$bad" -gt 0 ]; then
    echo "{WORKSPACE_PROBE_MARKER} unknown"
else
    echo "{WORKSPACE_PROBE_MARKER} clean"
fi
"""


# Directory inside the agent container where audit-style presets write their
# evidence pack (see backend/presets/004..006). Captured as a tar.gz archive.
EVIDENCE_DIR_PATH = "/workspace/evidence"
# Cap on the COMPRESSED evidence archive. On Kubernetes the archive travels
# base64-encoded through the pod log stream, so this must stay comfortably
# inside the kubelet's default 10 MiB container-log rotation limit.
MAX_EVIDENCE_ARCHIVE_BYTES = 2 * 1024 * 1024


def evidence_capture_max_bytes() -> int:
    """Compressed evidence cap: durable upload budget, else the log-channel cap."""
    if getattr(settings, "flow_artifact_direct_upload", False):
        return int(getattr(settings, "flow_evidence_max_bytes", 0) or 0) or (
            MAX_EVIDENCE_ARCHIVE_BYTES
        )
    return MAX_EVIDENCE_ARCHIVE_BYTES


# The wrapper opens PRs/MRs itself (post-execution curl). The response is kept
# under the evidence dir and the resulting URL is echoed on one line so the
# orchestrator can bind the execution to the PR it opened.
PR_RESPONSE_FILE = f"{EVIDENCE_DIR_PATH}/pr.json"
PR_LOOKUP_FILE = f"{EVIDENCE_DIR_PATH}/pr-lookup.json"
PR_PAYLOAD_FILE = f"{EVIDENCE_DIR_PATH}/pr-payload.json"
PR_FIX_LABEL_FILE = f"{EVIDENCE_DIR_PATH}/pr-fix-label.json"
PR_OPENED_LOG_MARKER = "PRELOOP_PR_OPENED"
FLOW_PR_TITLE_FILE = "/tmp/preloop-flow-pr-title.txt"
FLOW_PR_BODY_FILE = "/tmp/preloop-flow-pr-body.txt"
COMMIT_PR_TITLE_FILE = "/tmp/preloop-commit-pr-title.txt"
COMMIT_PR_BODY_FILE = "/tmp/preloop-commit-pr-body.txt"
COMMIT_PR_LIST_FILE = "/tmp/preloop-commit-pr-list.txt"

# GitHub issue webhooks store title/number under ``issue.*``. The
# automated-issue-implementation preset templates use GitLab's
# ``object_attributes.*`` paths, so those names alias onto the GitHub shape.
_GIT_CONFIG_PLACEHOLDER_RE = re.compile(r"\{\{(\w+(?:\.\w+)*)\}\}")
_GIT_CONFIG_PATH_ALIASES = {
    # issue.fields.summary: Jira issue webhooks (repository binding, #957).
    "object_attributes.title": ("issue.title", "issue.fields.summary"),
    "object_attributes.description": ("issue.body", "issue.description"),
    "object_attributes.number": ("issue.number",),
    "object_attributes.iid": ("issue.number",),
}

# Builds the GitHub/GitLab/Bitbucket create payload in the container so title
# and body can contain quotes and newlines. Reads, in order: result.json (agent),
# flow-configured title/body, then the commit subject/body (with a flow
# execution link, and a **Commits:** list when the push is more than one
# commit).
WRITE_PR_PAYLOAD_PY = (
    inspect.getsource(pr_metadata)
    + r"""
import os
import stat
import sys

out_path, head, base, kind = sys.argv[1:5]
issue_number, flow_name, execution_link = sys.argv[5:8]
commit_count = int(sys.argv[8] or "0")
head_sha = sys.argv[9] if len(sys.argv) > 9 else ""
fix_title, fix_label, fix_label_path = (sys.argv[10:] + ["", "", ""])[:3]


def _read(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return b"invalid artifact"
            return stream.read(MAX_ARTIFACT_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        return b"unreadable artifact"


def _text(path):
    try:
        return (_read(path) or b"").decode("utf-8").strip()
    except UnicodeDecodeError:
        return ""


commit_title = _text("/tmp/preloop-commit-pr-title.txt")
commit_body = _text("/tmp/preloop-commit-pr-body.txt")
if commit_count > 1:
    commit_title = f"[Preloop] {flow_name}" if flow_name else commit_title
    commit_body = "**Commits:**\n" + _text("/tmp/preloop-commit-pr-list.txt")
raw_result = _read("/workspace/result.json")
title, body, warnings = select_metadata(
    raw_result,
    configured_title=_text("/tmp/preloop-flow-pr-title.txt"),
    configured_body=_text("/tmp/preloop-flow-pr-body.txt"),
    commit_title=commit_title,
    commit_body=commit_body,
    issue_number=issue_number,
)
if fix_title:
    title = fix_title
if fix_label_path:
    Path(fix_label_path).unlink(missing_ok=True)
if fix_label and title.startswith(DEFAULT_BRANCH_FIX_TITLE_PREFIX):
    if kind == "github":
        Path(fix_label_path).write_text(json.dumps({"labels": [fix_label]}), encoding="utf-8")
else:
    fix_label = ""
for warning in warnings:
    print("PRELOOP_PR_METADATA_WARNING: " + warning, file=sys.stderr)
if execution_link and head_sha:
    public_url, execution_id = execution_link.rsplit("/console/flows/executions/", 1)
    body = upsert_provenance(body, [PublicationRecord(execution_id, head_sha)], public_url)
elif execution_link:
    # Compatibility for callers predating the explicit published SHA argument.
    body += f"\n\nAutomated changes from Preloop flow: [{flow_name}]({execution_link})"
reason = result_failure_reason(raw_result)
applied = False
if reason and execution_link:
    try:
        body = merge_failure_notice(body, failure_notice(reason, execution_link))
        applied = True
    except ValueError:
        pass
if reason and not applied:
    extra = "\n\nExecution incomplete: " + reason
    budget = 65536 - len(body.encode("utf-8"))
    if budget > 0:
        encoded = extra.encode("utf-8")
        body += extra if len(encoded) <= budget else encoded[:budget].decode("utf-8", "ignore")
if kind == "gitlab":
    # GitLab expects raw branch names, including any namespace separators.
    payload = {
        "title": title,
        "description": body,
        "source_branch": head,
        "target_branch": base,
    }
    if fix_label:
        payload["labels"] = fix_label
elif kind == "bitbucket":
    payload = {
        "title": title,
        "description": body,
        "source": {"branch": {"name": head}},
        "destination": {"branch": {"name": base}},
    }
else:
    payload = {"title": title, "body": body, "head": head, "base": base}
Path(out_path).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
"""
)


def _existing_pr_failure_update_shell(
    *,
    kind: str,
    api_url: str,
    authorization: str,
    branch: str,
    execution_link: str = "",
) -> str:
    """Refresh failure disclosure and upsert provenance on an open PR.

    A lookup that does not identify exactly one PR/MR, an invalid number, or an
    unmergeable notice aborts without writing. A provenance parse or size
    failure skips only the owned region; an already-merged failure disclosure
    is still posted (exit 2). A non-2xx provider response sets
    ``PRELOOP_PROVENANCE_FAILED`` so the caller does not claim success.
    """
    script = (
        inspect.getsource(pr_metadata)
        + r"""
import sys
lookup_path, payload_path, update_path, kind, branch = sys.argv[1:6]
execution_link = sys.argv[6] if len(sys.argv) > 6 else ""
head_sha = sys.argv[7] if len(sys.argv) > 7 else ""
update_required = False
try:
    with open(lookup_path, "rb") as stream:
        raw = stream.read(MAX_ARTIFACT_BYTES + 1)
    if len(raw) > MAX_ARTIFACT_BYTES:
        raise ValueError("lookup response too large")
    candidates = json.loads(raw)
    if kind == "bitbucket" and isinstance(candidates, dict):
        # Bitbucket wraps list responses in {"values": [...]}.
        candidates = candidates.get("values")
    if not isinstance(candidates, list):
        raise ValueError("lookup response is not a list")
    field = "body" if kind == "github" else "description"
    payload = {}
    try:
        with open(payload_path, "rb") as stream:
            payload_raw = stream.read(MAX_ARTIFACT_BYTES + 1)
        if len(payload_raw) > MAX_ARTIFACT_BYTES:
            raise ValueError("payload too large")
        payload = json.loads(payload_raw)
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        payload = {}
    notices = []
    if isinstance(payload, dict) and isinstance(payload.get(field), str):
        notices = re.findall(
            r"<!-- preloop:failure:([0-9a-f-]{36}):start -->.*?<!-- preloop:failure:\1:end -->",
            payload[field], re.DOTALL,
        )
    def _source_branch(item):
        if kind == "gitlab":
            return item.get("source_branch")
        if kind == "bitbucket":
            return ((item.get("source") or {}).get("branch") or {}).get("name")
        return (item.get("head") or {}).get("ref")

    candidates = [
        item
        for item in candidates
        if isinstance(item, dict) and _source_branch(item) == branch
    ]
    if execution_link and candidates:
        update_required = True
    if len(candidates) != 1:
        raise ValueError("lookup did not identify one source branch")
    existing = candidates[0]
    number_key = {"gitlab": "iid", "bitbucket": "id"}.get(kind, "number")
    number = existing.get(number_key)
    if type(number) is not int or number <= 0:
        raise ValueError("invalid PR number")
    original = existing.get(field) or ""
    if not isinstance(original, str):
        raise ValueError("invalid existing description")
    body = original
    provenance_failed = False
    for execution_id in notices:
        start = f"<!-- preloop:failure:{execution_id}:start -->"
        end = f"<!-- preloop:failure:{execution_id}:end -->"
        notice = payload[field].split(start, 1)[1].split(end, 1)[0]
        body = merge_failure_notice(body, start + notice + end)
    if execution_link and head_sha:
        public_url, separator, current_id = execution_link.rpartition(
            "/console/flows/executions/"
        )
        if not separator or not public_url:
            raise ValueError("Execution link is not a console execution URL")
        try:
            body = append_provenance(
                body, PublicationRecord(current_id, head_sha), public_url
            )
        except ValueError as exc:
            print("PRELOOP_PR_METADATA_WARNING: " + str(exc), file=sys.stderr)
            provenance_failed = True
    if body != original:
        Path(update_path).write_text(json.dumps({field: body}), encoding="utf-8")
        print(number)
    if provenance_failed:
        sys.exit(2)
    if body == original:
        sys.exit(0)
except SystemExit:
    raise
except (OSError, ValueError, KeyError, TypeError, RecursionError):
    print("PRELOOP_PR_METADATA_WARNING: could not refresh existing pull request body", file=sys.stderr)
    if update_required:
        sys.exit(3)
"""
    )
    update_path = f"{EVIDENCE_DIR_PATH}/pr-failure-update.json"
    method = "PATCH" if kind == "github" else "PUT"
    provenance_args = ""
    if execution_link:
        provenance_args = f' {shlex.quote(execution_link)} "$(git rev-parse HEAD)"'
    return f"""
      PRELOOP_PROVENANCE_FAILED=
      py_status=0
      # ``|| py_status=$?``: exit 2 is an expected outcome, and the harness
      # runs this block under ``set -e``, which would abort on a bare call.
      python3 - {PR_LOOKUP_FILE} {PR_PAYLOAD_FILE} {update_path} {kind} {shlex.quote(branch)}{provenance_args} > {update_path}.number <<'PRELOOP_FAILURE_UPDATE' || py_status=$?
{script}
PRELOOP_FAILURE_UPDATE
      if [ "$py_status" -ne 0 ]; then
        PRELOOP_PROVENANCE_FAILED=1
      fi
      PRELOOP_UPDATE_NUMBER=$(cat {update_path}.number 2>/dev/null || true)
      # Exit 2 means provenance was skipped after the failure disclosure was
      # merged. Still post that body. Any other failure leaves it unchanged.
      if {{ [ "$py_status" -eq 0 ] || [ "$py_status" -eq 2 ]; }} && [ -n "$PRELOOP_UPDATE_NUMBER" ] && [ -s {update_path} ]; then
        UPDATE_HTTP=$(curl -sS -o /dev/null -w "%{{http_code}}" -X {method} \\
          -H "{authorization}" \\
          -H 'Content-Type: application/json' \\
          --data-binary @{update_path} \\
          "{api_url}/$PRELOOP_UPDATE_NUMBER" || echo "000")
        case "$UPDATE_HTTP" in
          2??) PRELOOP_BODY_UPDATED=1 ;;
          *)
            echo "PRELOOP_PR_METADATA_WARNING: failed to update existing pull request body" >&2
            PRELOOP_PROVENANCE_FAILED=1
            ;;
        esac
      fi
"""


def provenance_failure_exit_shell() -> str:
    """Non-zero exit for the plain push path when a body update failed.

    Capture shells only set ``PRELOOP_PROVENANCE_FAILED``. A bare ``exit``
    inside them also kills the report-publication wrapper, which must stay
    at status zero and print one marker. Call this after the capture shell
    on the plain push path only.
    """
    return """
if [ -n "${PRELOOP_PROVENANCE_FAILED:-}" ]; then
  exit 1
fi
"""


def build_github_pr_capture_shell(
    *,
    token_ref: str,
    owner: str,
    repo: str,
    branch: str,
    execution_link: str = "",
) -> str:
    """Shell that turns the create-PR response into one recognizable line.

    Falls back to a head-branch lookup so an already-existing PR (the
    "may already exist" branch) still binds to this execution.
    """

    grep_pr = 'grep -o \'"html_url"[[:space:]]*:[[:space:]]*"[^"]*/pull/[0-9]*"\''
    sed_url = 'sed \'s/.*"\\(https[^"]*\\)"$/\\1/\''
    return f"""
    # Initialised here, not only in the lookup fallback: the happy path
    # (URL in the create response) reads these under ``set -u``. The harness
    # runs this under ``set -euo pipefail``, so a grep with no match must not
    # end the block before the fallback (``|| true`` on each capture).
    PRELOOP_PROVENANCE_FAILED=
    PRELOOP_BODY_UPDATED=
    PR_URL=$({grep_pr} {PR_RESPONSE_FILE} 2>/dev/null | head -1 | {sed_url}) || true
    if [ -z "$PR_URL" ]; then
      echo "No PR URL in the create response; looking it up by head branch"
      curl -sS \\
        -H "Authorization: token {token_ref}" \\
        -H "Accept: application/vnd.github.v3+json" \\
        -o {PR_LOOKUP_FILE} \\
        "https://api.github.com/repos/{owner}/{repo}/pulls?state=open&head={owner}:{branch}" \\
        || echo "PR lookup by head branch failed"
      PR_URL=$({grep_pr} {PR_LOOKUP_FILE} 2>/dev/null | head -1 | {sed_url}) || true
      {_existing_pr_failure_update_shell(kind="github", api_url=f"https://api.github.com/repos/{owner}/{repo}/pulls", authorization=f"Authorization: token {token_ref}", branch=branch, execution_link=execution_link)}
    fi
    if [ -n "${{PRELOOP_PROVENANCE_FAILED:-}}" ] && [ -z "${{PRELOOP_BODY_UPDATED:-}}" ]; then
      echo "PRELOOP_PR_METADATA_WARNING: existing pull request body was left unchanged" >&2
    elif [ -n "${{PR_URL:-}}" ]; then
      echo "{PR_OPENED_LOG_MARKER} {{\\"url\\": \\"$PR_URL\\", \\"branch\\": \\"{branch}\\", \\"provider\\": \\"github\\"}}"
    else
      echo "No pull request URL could be resolved for branch {branch}"
    fi
"""


def build_gitlab_mr_capture_shell(
    *,
    token_ref: str,
    gitlab_host: str,
    encoded_path: str,
    branch: str,
    execution_link: str = "",
    scheme: str = "https",
    expected_url: str = "",
    target: str = "",
) -> str:
    """GitLab counterpart of :func:`build_github_pr_capture_shell`."""

    # Only a single matching MR may supply the marker or receive a body update.
    args = shlex.join([branch, target, expected_url])
    extract_url = r"""
import json, re, sys
from pathlib import Path

path, mode, branch, target, expected = sys.argv[1:]
try:
    with Path(path).open("rb") as stream:
        raw = stream.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        sys.exit(1)
    value = json.loads(raw)
except (OSError, ValueError, RecursionError):
    sys.exit(1)
if mode == "lookup":
    if not isinstance(value, list) or len(value) != 1:
        sys.exit(1)
    value = value[0]
if not isinstance(value, dict) or value.get("source_branch") != branch:
    sys.exit(1)
if target and value.get("target_branch", target) != target:
    sys.exit(1)
if value.get("source_project_id") != value.get("target_project_id"):
    sys.exit(1)
if value.get("state", "opened") != "opened":
    sys.exit(1)
url = value.get("web_url")
if not isinstance(url, str) or not re.fullmatch(r'https?://[^"\\\s]+/merge_requests/[0-9]+', url):
    sys.exit(1)
if expected and (url != expected or not url.endswith("/merge_requests/" + str(value.get("iid")))):
    sys.exit("Feedback merge request binding mismatch")
print(url)
"""
    return f"""
    # Initialised here, not only in the lookup fallback: the happy path
    # (URL in the create response) reads these under ``set -u``.
    PRELOOP_PROVENANCE_FAILED=
    PRELOOP_BODY_UPDATED=
    MR_URL=
    # Reserved feedback repairs must ignore stale create responses.
    if [ -z {shlex.quote(expected_url)} ] && [ "${{MR_CREATE_HTTP:-201}}" = 201 ]; then
      MR_URL=$(python3 - {PR_RESPONSE_FILE} create {args} <<'PRELOOP_MR_URL'
{extract_url}
PRELOOP_MR_URL
      ) || MR_URL=
    fi
    if [ -z "$MR_URL" ]; then
      echo "No MR URL in the create response; looking it up by source branch"
      if rm -f {PR_LOOKUP_FILE} && curl -fsS --connect-timeout 5 --max-time 15 \\
        -H "PRIVATE-TOKEN: {token_ref}" \\
        -o {PR_LOOKUP_FILE} \\
        "{scheme}://{gitlab_host}/api/v4/projects/{encoded_path}/merge_requests?state=opened&source_branch={branch}"; then
        MR_URL=$(python3 - {PR_LOOKUP_FILE} lookup {args} <<'PRELOOP_MR_URL'
{extract_url}
PRELOOP_MR_URL
        ) || MR_URL=
      fi
      if [ -n "$MR_URL" ]; then
        {_existing_pr_failure_update_shell(kind="gitlab", api_url=f"{scheme}://{gitlab_host}/api/v4/projects/{encoded_path}/merge_requests", authorization=f"PRIVATE-TOKEN: {token_ref}", branch=branch, execution_link=execution_link)}
      fi
    fi
    if [ -n "${{PRELOOP_PROVENANCE_FAILED:-}}" ] && [ -z "${{PRELOOP_BODY_UPDATED:-}}" ]; then
      echo "PRELOOP_PR_METADATA_WARNING: existing pull request body was left unchanged" >&2
    elif [ -n "${{MR_URL:-}}" ]; then
      echo "{PR_OPENED_LOG_MARKER} {{\\"url\\": \\"$MR_URL\\", \\"branch\\": \\"{branch}\\", \\"provider\\": \\"gitlab\\"}}"
    else
      PRELOOP_PROVENANCE_FAILED=1
      echo "No merge request URL could be resolved for branch {branch}"
      echo "{PUBLICATION_FAILED_MARKER} reason={MR_REASON_UNRESOLVED}"
      {"exit 1" if expected_url else ""}
    fi
"""


def build_bitbucket_pr_capture_shell(
    *,
    repo_path: str,
    branch: str,
    execution_link: str = "",
) -> str:
    """Bitbucket counterpart of :func:`build_github_pr_capture_shell`.

    Reads the ``PRELOOP_BB_AUTH`` header variable the create shell set, so the
    lookup and the body update reuse whichever auth scheme the create call
    settled on (Bearer, or Basic after a 401).
    """

    grep_pr = (
        'grep -o \'"href"[[:space:]]*:[[:space:]]*'
        '"https://bitbucket.org/[^"]*/pull-requests/[0-9]*"\''
    )
    sed_url = 'sed \'s/.*"\\(https[^"]*\\)"$/\\1/\''
    api_url = f"https://api.bitbucket.org/2.0/repositories/{repo_path}/pullrequests"
    return f"""
    # Initialised here, not only in the lookup fallback: the happy path
    # (URL in the create response) reads these under ``set -u``. The harness
    # runs this under ``set -euo pipefail``, so a grep with no match must not
    # end the block before the fallback (``|| true`` on each capture).
    PRELOOP_PROVENANCE_FAILED=
    PRELOOP_BODY_UPDATED=
    PR_URL=$({grep_pr} {PR_RESPONSE_FILE} 2>/dev/null | head -1 | {sed_url}) || true
    if [ -z "$PR_URL" ]; then
      echo "No PR URL in the create response; looking it up by source branch"
      curl -sS --get \\
        -H "$PRELOOP_BB_AUTH" \\
        --data-urlencode 'state=OPEN' \\
        --data-urlencode 'q=source.branch.name = "{branch}"' \\
        -o {PR_LOOKUP_FILE} \\
        "{api_url}" \\
        || echo "PR lookup by source branch failed"
      PR_URL=$({grep_pr} {PR_LOOKUP_FILE} 2>/dev/null | head -1 | {sed_url}) || true
      {_existing_pr_failure_update_shell(kind="bitbucket", api_url=api_url, authorization="$PRELOOP_BB_AUTH", branch=branch, execution_link=execution_link)}
    fi
    if [ -n "${{PRELOOP_PROVENANCE_FAILED:-}}" ] && [ -z "${{PRELOOP_BODY_UPDATED:-}}" ]; then
      echo "PRELOOP_PR_METADATA_WARNING: existing pull request body was left unchanged" >&2
    elif [ -n "${{PR_URL:-}}" ]; then
      echo "{PR_OPENED_LOG_MARKER} {{\\"url\\": \\"$PR_URL\\", \\"branch\\": \\"{branch}\\", \\"provider\\": \\"bitbucket\\"}}"
    else
      echo "No pull request URL could be resolved for branch {branch}"
    fi
"""


def _lookup_trigger_path(root: Any, path: str) -> Optional[str]:
    """Return a dotted path from a trigger dict as a string, if present."""

    value: Any = root
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    if value is None or isinstance(value, (dict, list)):
        return None
    return str(value)


def _git_config_payload(trigger: Dict[str, Any]) -> Dict[str, Any]:
    """Payload with provider ``object_attributes`` filled in.

    Pull-request title and body are rendered here, not by
    ``TriggerEventResolver.resolve``, so a Jira issue webhook needs the same
    normalization. Otherwise ``{{object_attributes.*}}`` stays unresolved and
    the whole body is dropped.

    ``repository.*`` is not filled here. The bound code-host name is resolved
    on the prompt path, which has a database session. This renderer only has
    the trigger payload, and preset 011 does not put ``repository.name`` in
    the pull request title or body.
    """
    from preloop.services.prompt_resolvers.trigger_event import TriggerEventResolver

    if isinstance(trigger.get("payload"), dict):
        event: Dict[str, Any] = trigger
    else:
        event = {"payload": trigger, "source": trigger.get("source", "")}
    normalized = TriggerEventResolver()._normalize_event_data(event)
    payload = normalized.get("payload")
    return payload if isinstance(payload, dict) else {}


def interpolate_git_config_text(
    text: Optional[str], trigger_data: Optional[Dict[str, Any]]
) -> str:
    """Resolve ``{{trigger_event.payload...}}`` placeholders in git config.

    Unresolved placeholders (still containing ``{{``) are treated as empty so
    they cannot become a PR title. GitLab ``object_attributes.*`` paths also
    read GitHub ``issue.*`` so the shipped implementer preset works on both.
    Jira issue webhooks are normalized to the same ``object_attributes`` keys
    before lookup, including ``close_reference`` (``#N`` or a bare issue key).
    """

    if not text or not isinstance(text, str):
        return ""
    trigger = trigger_data if isinstance(trigger_data, dict) else {}
    payload = _git_config_payload(trigger)

    def repl(match: re.Match) -> str:
        raw = match.group(1)
        parts = raw.split(".")
        if parts and parts[0] == "trigger_event":
            parts = parts[1:]
        if parts and parts[0] == "payload":
            parts = parts[1:]
        path = ".".join(parts)
        if not path:
            return match.group(0)
        candidates = (path,) + _GIT_CONFIG_PATH_ALIASES.get(path, ())
        for candidate in candidates:
            found = _lookup_trigger_path(payload, candidate)
            if found is None:
                found = _lookup_trigger_path(trigger, candidate)
            if found is not None:
                return found
        return match.group(0)

    resolved = _GIT_CONFIG_PLACEHOLDER_RE.sub(repl, text)
    if "{{" in resolved:
        return ""
    return resolved.strip()


def _github_fix_label_shell(*, token_ref: str, api_url: str, label: str) -> str:
    """Apply the configured label only after this run opened its own PR."""
    label_path = quote(label, safe="")
    create_json = shlex.quote(json.dumps({"name": label, "color": "b60205"}))
    auth = f'-H "Authorization: token {token_ref}"'
    return f"""
    if [ "${{HTTP_CODE:-}}" = "201" ] && [ -s {PR_FIX_LABEL_FILE} ]; then
      PR_NUMBER=$("$PRELOOP_PR_PY" -c 'import json,sys; n=json.load(sys.stdin)["number"]; assert type(n) is int and n > 0; print(n)' < {PR_RESPONSE_FILE}) || PR_NUMBER=
      if [ -n "$PR_NUMBER" ]; then
        LABEL_HTTP=$(curl -sS -o /dev/null -w "%{{http_code}}" {auth} \
          "{api_url}/labels/{label_path}") || LABEL_HTTP=000
        # A concurrent publisher may create it between these requests.
        if [ "$LABEL_HTTP" = "404" ]; then
          curl -sS -o /dev/null {auth} -H 'Content-Type: application/json' \
            --data-binary {create_json} "{api_url}/labels" || true
        fi
        LABEL_HTTP=$(curl -sS -o /dev/null -w "%{{http_code}}" {auth} \
          -H 'Content-Type: application/json' \
          --data-binary @{PR_FIX_LABEL_FILE} "{api_url}/issues/$PR_NUMBER/labels") || LABEL_HTTP=000
        if [ "$LABEL_HTTP" != "200" ]; then
          echo "PRELOOP_PR_METADATA_WARNING: default-branch fix label could not be applied (HTTP $LABEL_HTTP)" >&2
        fi
      fi
    fi
"""


def build_write_pr_payload_shell(
    *,
    head: str,
    base: str,
    kind: str,
    issue_number: str = "",
    flow_name: str = "",
    execution_link: str = "",
    fix_title: str = "",
    fix_label: str = "",
) -> str:
    """Shell that JSON-encodes the create-PR/MR body from files + result.json."""

    # Evidence paths are shared across repositories. A failed encoder must
    # never let the next GitLab request send the previous repository's refs.
    reset = f"rm -f {PR_PAYLOAD_FILE} {PR_RESPONSE_FILE}" if kind == "gitlab" else ""
    argv = " ".join(
        [
            PR_PAYLOAD_FILE,
            shlex.quote(head),
            shlex.quote(base),
            shlex.quote(kind),
            shlex.quote(issue_number),
            shlex.quote(flow_name),
            shlex.quote(execution_link),
            '"$COMMIT_COUNT"',
        ]
    )
    return f"""
    {reset}
    if command -v python3 >/dev/null 2>&1; then
      PRELOOP_PR_PY=python3
    elif command -v python >/dev/null 2>&1; then
      PRELOOP_PR_PY=python
    else
      PRELOOP_PR_PY=
    fi
    if [ -z "$PRELOOP_PR_PY" ]; then
      echo "Cannot encode PR payload: python3 is required in the agent image"
    else
      $PRELOOP_PR_PY - {argv} "$(git rev-parse HEAD)" {shlex.quote(fix_title)} {shlex.quote(fix_label)} {PR_FIX_LABEL_FILE} <<'PRELOOP_PR_PY'
{WRITE_PR_PAYLOAD_PY}
PRELOOP_PR_PY
    fi
"""


def build_flow_pr_text_files_shell(*, title: str, body: str) -> str:
    """Write flow-configured PR title/body into files via base64 (newline-safe)."""

    title_b64 = base64.b64encode(title.encode("utf-8")).decode("ascii")
    body_b64 = base64.b64encode(body.encode("utf-8")).decode("ascii")
    return f"""
    printf '%s' '{title_b64}' | base64 -d > {FLOW_PR_TITLE_FILE} 2>/dev/null || : > {FLOW_PR_TITLE_FILE}
    printf '%s' '{body_b64}' | base64 -d > {FLOW_PR_BODY_FILE} 2>/dev/null || : > {FLOW_PR_BODY_FILE}
"""


def build_commit_pr_text_files_shell(*, source_branch: str) -> str:
    """Capture the commit subject/body/list for the PR fallback title and body."""

    safe_source = _validated_git_ref(source_branch) or "main"
    return f"""
    git log -1 --format=%s origin/{safe_source}..HEAD > {COMMIT_PR_TITLE_FILE} 2>/dev/null \\
      || git log -1 --format=%s {safe_source}..HEAD > {COMMIT_PR_TITLE_FILE} 2>/dev/null \\
      || git log -1 --format=%s > {COMMIT_PR_TITLE_FILE} 2>/dev/null \\
      || : > {COMMIT_PR_TITLE_FILE}
    git log -1 --format=%b origin/{safe_source}..HEAD > {COMMIT_PR_BODY_FILE} 2>/dev/null \\
      || git log -1 --format=%b {safe_source}..HEAD > {COMMIT_PR_BODY_FILE} 2>/dev/null \\
      || git log -1 --format=%b > {COMMIT_PR_BODY_FILE} 2>/dev/null \\
      || : > {COMMIT_PR_BODY_FILE}
    git log --format="- %s" origin/{safe_source}..HEAD > {COMMIT_PR_LIST_FILE} 2>/dev/null \\
      || git log --format="- %s" {safe_source}..HEAD > {COMMIT_PR_LIST_FILE} 2>/dev/null \\
      || : > {COMMIT_PR_LIST_FILE}
"""


def extract_issue_number_from_trigger(
    trigger_data: Optional[Dict[str, Any]],
) -> Optional[str]:
    """Return the triggering issue/MR number when the payload has one."""

    if not isinstance(trigger_data, dict):
        return None
    payload = trigger_data.get("payload", trigger_data)
    if not isinstance(payload, dict):
        return None
    issue = payload.get("issue")
    if isinstance(issue, dict) and issue.get("number") is not None:
        number = str(issue["number"]).strip()
        if number.isdigit():
            return number
    obj_attrs = payload.get("object_attributes")
    if isinstance(obj_attrs, dict):
        for key in ("iid", "number"):
            value = obj_attrs.get(key)
            if value is None:
                continue
            number = str(value).strip()
            if number.isdigit():
                return number
    return None


_JIRA_ISSUE_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,30}-[0-9]{1,10}$")
_UNSAFE_BRANCH_SLUG_CHARS = re.compile(r"[^a-z0-9._-]+")


def extract_jira_issue_key_from_trigger(
    trigger_data: Optional[Dict[str, Any]],
) -> Optional[str]:
    """Return the Jira issue key (``ABC-123``) of a Jira issue trigger.

    Only for branch naming: Jira links a Bitbucket branch to an issue when the
    branch name carries the key. Callers that need a numeric issue number
    keep using :func:`extract_issue_number_from_trigger`.
    """
    if not isinstance(trigger_data, dict):
        return None
    payload = trigger_data.get("payload", trigger_data)
    if not isinstance(payload, dict):
        return None
    issue = payload.get("issue")
    if not isinstance(issue, dict):
        return None
    key = str(issue.get("key") or "").strip()
    return key if _JIRA_ISSUE_KEY.fullmatch(key) else None


def branch_slug(name: Optional[str], *, max_length: int = 30) -> str:
    """Reduce a free-text name (a flow name) to a safe git branch segment.

    Flow names are user text: a cloned preset is called ``Copy of X (2)``.
    Anything outside ``[a-z0-9._-]`` collapses to ``-`` so the generated
    branch passes :func:`_validated_git_ref`; otherwise publication is
    skipped for the whole run.
    """
    slug = _UNSAFE_BRANCH_SLUG_CHARS.sub("-", str(name or "").lower())
    slug = re.sub(r"\.{2,}", ".", slug)[:max_length].strip("-.")
    if slug.endswith(".lock"):
        slug = slug[: -len(".lock")].strip("-.")
    return slug or "flow"


# Bounded tail for terminal-path pod log reads on Kubernetes. The artifact
# emission always TRAILS the agent output and its payload is capped by the two
# byte limits above, so a window of (worst-case emission lines + a generous
# status-scan window) is guaranteed to contain the COMPLETE emission plus at
# least as much real agent output as the pre-wrapper tail=1000 status read
# inspected. Worst case emission: both byte caps base64-encoded at the
# narrowest wrap width in the wild (60 cols), plus marker lines.
# Cap on the workspace snapshot that travels through the Kubernetes pod log
# stream. The configured WORKSPACE_SNAPSHOT_MAX_BYTES (512 MiB by default) is
# a Docker-path budget: there the archive is copied out of the container over
# the Docker API. On Kubernetes the only channel a finished pod still has is
# its log, so the snapshot must stay inside the same kubelet log-rotation
# budget as the evidence pack. Larger workspaces are skipped on Kubernetes
# with a logged reason until snapshots move to object storage.
K8S_WORKSPACE_STREAM_MAX_BYTES = 2 * 1024 * 1024


# Docker named volume holding /workspace for one execution. Created on start,
# reaped by the workspace janitor once WORKSPACE_SNAPSHOT_TTL_HOURS has passed.
# Prefix lives in preloop.utils.workspace_snapshot so the janitor does not
# import this module.


def workspace_volume_name(execution_id: str) -> str:
    """Return the Docker volume name backing /workspace for an execution."""

    return f"{WORKSPACE_VOLUME_PREFIX}{execution_id}"


def k8s_workspace_snapshot_limit() -> int:
    """Effective workspace-snapshot cap for the Kubernetes log channel."""

    configured = int(
        getattr(
            settings, "workspace_snapshot_max_bytes", K8S_WORKSPACE_STREAM_MAX_BYTES
        )
        or 0
    )
    if configured <= 0:
        return 0
    return min(configured, K8S_WORKSPACE_STREAM_MAX_BYTES)


_WORST_CASE_EMISSION_LINES = (
    RESULT_TRANSPORT_MAX_BYTES
    + MAX_EVIDENCE_ARCHIVE_BYTES
    + K8S_WORKSPACE_STREAM_MAX_BYTES
) * 4 // (3 * 60) + 64
K8S_TERMINAL_LOG_TAIL_LINES = _WORST_CASE_EMISSION_LINES + 2000

# Marker-line prefix for the Kubernetes artifact log channel. Every line the
# emission wrapper prints starts with this prefix, so operator-facing log
# consumers can filter the (potentially large, base64) blocks statelessly.
# Grammar:
#   PRELOOP_ARTIFACT_BEGIN <channel> <status> [<size_bytes_or_reason>]
#   PRELOOP_ARTIFACT_B64 <base64-chunk>          (0..n lines)
#   PRELOOP_ARTIFACT_END <channel>
# where <channel> is "result", "evidence", or "workspace" and <status> is
# one of present | absent | too_large | error | uploaded | unavailable |
# skipped. A non-numeric fourth token is a reason (plaintext_disabled).
ARTIFACT_STREAM_LINE_PREFIX = "PRELOOP_ARTIFACT_"
#: Following a pod log: when silence means the connection may be dead, how much
#: already seen log to ask for again (clocks differ), and how to keep trying.
LOG_READ_TIMEOUT_SECONDS = 120
LOG_REOPEN_OVERLAP_SECONDS = 30
LOG_REOPEN_MAX_DELAY_SECONDS = 15.0
LOG_REOPEN_ATTEMPTS = 10

# Environment variable carrying the original (unwrapped) agent script when the
# Kubernetes artifact-emission wrapper is applied.
#
# The script now travels base64-chunked across ``PRELOOP_INNER_SCRIPT_<n>``
# (see preloop.utils.execve_limits), because a generated agent script can be
# well over the 128 KiB MAX_ARG_STRLEN the kernel allows for one execve
# string. The bare name is still honoured by the wrapper for a pod started by
# an older control plane, and is the prefix the chunk names extend.
K8S_INNER_SCRIPT_ENV = "PRELOOP_INNER_SCRIPT"
K8S_INNER_SCRIPT_ENV_PREFIX = f"{K8S_INNER_SCRIPT_ENV}_"
K8S_INNER_SCRIPT_CHUNKS_ENV = chunk_count_env(K8S_INNER_SCRIPT_ENV_PREFIX)
K8S_INNER_SCRIPT_BYTES_ENV = chunk_bytes_env(K8S_INNER_SCRIPT_ENV_PREFIX)

# Where the wrapper reassembles the agent script before running it.
K8S_INNER_SCRIPT_PATH = f"{LAUNCH_PAYLOAD_DIR}/agent-script.sh"

# Docker: a `bash -c <script>` larger than this travels as chunked env
# variables and is rebuilt here (same transport as Kubernetes, without the
# log-artifact epilogue Docker does not need).
DOCKER_SCRIPT_ENV_PREFIX = "PRELOOP_DOCKER_SCRIPT_"
DOCKER_SCRIPT_PATH = f"{LAUNCH_PAYLOAD_DIR}/docker-agent-script.sh"
DOCKER_INLINE_SCRIPT_MAX_BYTES = 64 * 1024
# Exported by the loader so a script that re-execs itself can find its file.
DOCKER_SCRIPT_PATH_ENV = "PRELOOP_DOCKER_SCRIPT_PATH"

# Key under which the orchestrator names the SESSION (not the execution) that
# is being started. One execution can legitimately start several agent
# sessions — attempt 2 of the transient-failure retry, the completion
# confirmation nudge — and each needs its own Kubernetes Job. Without a
# discriminator every session of one execution asks the API server for the
# same Job name, and the second one fails with 409 AlreadyExists while the
# first Job is still around (it lingers for AGENT_JOB_TTL_SECONDS after it
# finishes). That is the staging "Failed to start agent Job: (409) Conflict"
# signature.
AGENT_SESSION_SUFFIX_KEY = "agent_session_suffix"

# Kubernetes object names must be DNS-1123 labels: <=63 chars, lowercase
# alphanumeric and '-', starting and ending alphanumeric.
K8S_NAME_MAX_LENGTH = 63
_K8S_NAME_INVALID_RE = re.compile(r"[^a-z0-9-]+")

# Bounded wait for a leftover finished Job to actually disappear after a
# delete, before the name can be reused.
_JOB_DELETE_POLL_INTERVAL_SECONDS = 0.5
_JOB_DELETE_MAX_WAIT_SECONDS = 15.0


def kubernetes_job_name(
    execution_id: str, *, session_suffix: Optional[str] = None
) -> str:
    """Build the DNS-1123 Job name for one agent session of an execution.

    The execution id stays the readable core of the name (operators grep for
    it), and the optional session suffix keeps a retry attempt or the
    confirmation nudge from colliding with the Job of the session before it.

    Args:
        execution_id: Flow execution UUID (string).
        session_suffix: Short discriminator for this session within the
            execution (``"a2"``, ``"nudge"``). None/empty keeps the historic
            ``agent-<execution_id>`` name, so an in-flight first attempt is
            still found by its stored session reference across a deploy.

    Returns:
        A valid Kubernetes Job name.
    """
    base = f"agent-{execution_id}".replace("_", "-").lower()
    suffix = (session_suffix or "").replace("_", "-").lower()
    suffix = _K8S_NAME_INVALID_RE.sub("", suffix)
    if suffix:
        base = f"{base[: K8S_NAME_MAX_LENGTH - len(suffix) - 1]}-{suffix}"
    base = _K8S_NAME_INVALID_RE.sub("", base)[:K8S_NAME_MAX_LENGTH]
    return base.strip("-")


def _job_create_retry_delay_seconds(attempt: int) -> float:
    """Jittered exponential backoff before re-attempting a Job creation.

    Args:
        attempt: Zero-based index of the attempt that just failed.

    Returns:
        Seconds to wait. Jitter matters here because the collisions this
        guards against are caused by *concurrent* actors (two dispatchers,
        a reclaiming worker): a fixed backoff would keep them in lockstep.
    """
    base = max(0.0, float(settings.agent_job_create_retry_base_seconds))
    return (base * (2**attempt)) + random.uniform(0, base)


async def _sleep_before_job_create_retry(seconds: float) -> None:
    """Sleep hook tests can patch without slowing the suite."""
    await asyncio.sleep(seconds)


# Wrapper applied to Kubernetes agent scripts. Runs the unchanged agent script
# in a CHILD shell (so its own `trap ... EXIT` and `exit $rc` cannot skip the
# epilogue), then emits result.json and the evidence pack into stdout between
# PRELOOP_ARTIFACT_* markers. `base64 < file` (stdin form) is portable across
# GNU coreutils, busybox and BSD; wrapped or single-line output are both
# accepted by the parser.
#
# Direct upload (PRELOOP_EVIDENCE_PUT_TOKEN): the wrapper never prints
# evidence or result.json bytes. Markers report uploaded/absent/error only.
# The child script's EXIT trap would PUT the same pack. The wrapper exports
# PRELOOP_EVIDENCE_WRAPPER_OWNS_UPLOAD before the child starts so that trap
# skips, and this epilogue is the only evidence emit. Docker has no wrapper,
# so its trap still uploads once.
# The Kubernetes log channel remains the legacy path when the token is unset
# and PRELOOP_EVIDENCE_LOG_PLAINTEXT is not 0. When plaintext is 0 and the
# token is absent, the wrapper prints unavailable/skipped markers and no bytes.
K8S_ARTIFACT_WRAPPER_SCRIPT = f"""
_preloop_emit_artifacts() {{
    _pl_result={RESULT_ARTIFACT_PATH}
    _pl_result_limit={MAX_RESULT_ARTIFACT_BYTES}
    if [ -f {NATIVE_RESULT_BUNDLE_PATH} ]; then
        _pl_result={NATIVE_RESULT_BUNDLE_PATH}
        _pl_result_limit={RESULT_TRANSPORT_MAX_BYTES}
    fi
    if [ -n "${{PRELOOP_EVIDENCE_PUT_TOKEN:-}}" ]; then
        _pl_ev_rc=1
        if [ -f /tmp/preloop-checkpoint-client.py ]; then
            python3 /tmp/preloop-checkpoint-client.py evidence
            _pl_ev_rc=$?
            if [ "$_pl_ev_rc" -eq 0 ]; then
                echo "PRELOOP_ARTIFACT_BEGIN evidence uploaded"
                echo "PRELOOP_ARTIFACT_END evidence"
            elif [ "$_pl_ev_rc" -eq 2 ]; then
                echo "PRELOOP_ARTIFACT_BEGIN evidence absent"
                echo "PRELOOP_ARTIFACT_END evidence"
            else
                echo "PRELOOP_ARTIFACT_BEGIN evidence error"
                echo "PRELOOP_ARTIFACT_END evidence"
            fi
        else
            echo "PRELOOP_ARTIFACT_BEGIN evidence error"
            echo "PRELOOP_ARTIFACT_END evidence"
        fi
        if [ -f "$_pl_result" ]; then
            if [ "$_pl_ev_rc" -eq 0 ]; then
                echo "PRELOOP_ARTIFACT_BEGIN result uploaded"
                echo "PRELOOP_ARTIFACT_END result"
            else
                echo "PRELOOP_ARTIFACT_BEGIN result error"
                echo "PRELOOP_ARTIFACT_END result"
            fi
        else
            echo "PRELOOP_ARTIFACT_BEGIN result absent"
            echo "PRELOOP_ARTIFACT_END result"
        fi
        return
    fi
    if [ "${{PRELOOP_EVIDENCE_LOG_PLAINTEXT:-1}}" = "0" ]; then
        echo "PRELOOP_ARTIFACT_BEGIN result unavailable plaintext_disabled"
        echo "PRELOOP_ARTIFACT_END result"
        echo "PRELOOP_ARTIFACT_BEGIN evidence unavailable plaintext_disabled"
        echo "PRELOOP_ARTIFACT_END evidence"
        echo "PRELOOP_ARTIFACT_BEGIN workspace skipped plaintext_disabled"
        echo "PRELOOP_ARTIFACT_END workspace"
        return
    fi
    if [ -L "$_pl_result" ]; then
        echo "PRELOOP_ARTIFACT_BEGIN result error"
        echo "PRELOOP_ARTIFACT_END result"
    elif [ -f "$_pl_result" ]; then
        if ! _pl_size=$(stat -c %s "$_pl_result" 2>/dev/null || stat -f %z "$_pl_result"); then
            echo "PRELOOP_ARTIFACT_BEGIN result error"
        elif [ "$_pl_size" -gt "$_pl_result_limit" ] 2>/dev/null; then
            echo "PRELOOP_ARTIFACT_BEGIN result too_large $_pl_size"
        else
            echo "PRELOOP_ARTIFACT_BEGIN result present $_pl_size"
            base64 < "$_pl_result" | sed 's/^/PRELOOP_ARTIFACT_B64 /'
        fi
        echo "PRELOOP_ARTIFACT_END result"
    else
        echo "PRELOOP_ARTIFACT_BEGIN result absent"
        echo "PRELOOP_ARTIFACT_END result"
    fi
    if [ -d {EVIDENCE_DIR_PATH} ]; then
        if tar -czf /tmp/preloop-evidence.tar.gz -C /workspace evidence 2>/dev/null; then
            _pl_esize=$(wc -c < /tmp/preloop-evidence.tar.gz | tr -d ' ')
            if [ "$_pl_esize" -gt {MAX_EVIDENCE_ARCHIVE_BYTES} ] 2>/dev/null; then
                echo "PRELOOP_ARTIFACT_BEGIN evidence too_large $_pl_esize"
            else
                echo "PRELOOP_ARTIFACT_BEGIN evidence present $_pl_esize"
                base64 < /tmp/preloop-evidence.tar.gz | sed 's/^/PRELOOP_ARTIFACT_B64 /'
            fi
        else
            echo "PRELOOP_ARTIFACT_BEGIN evidence error"
        fi
        echo "PRELOOP_ARTIFACT_END evidence"
    else
        echo "PRELOOP_ARTIFACT_BEGIN evidence absent"
        echo "PRELOOP_ARTIFACT_END evidence"
    fi
if [ -z "${{PRELOOP_CHECKPOINT_PUT_TOKEN:-}}" ]; then
{build_workspace_snapshot_shell(max_bytes=k8s_workspace_snapshot_limit())}
    if [ -f {WORKSPACE_SNAPSHOT_PATH} ]; then
        _pl_wssize=$(wc -c < {WORKSPACE_SNAPSHOT_PATH} | tr -d ' ')
        echo "PRELOOP_ARTIFACT_BEGIN workspace present $_pl_wssize"
        base64 < {WORKSPACE_SNAPSHOT_PATH} | sed 's/^/PRELOOP_ARTIFACT_B64 /'
        echo "PRELOOP_ARTIFACT_END workspace"
    else
        echo "PRELOOP_ARTIFACT_BEGIN workspace absent"
        echo "PRELOOP_ARTIFACT_END workspace"
    fi
fi
}}
mkdir -p {LAUNCH_PAYLOAD_DIR}
_pl_inner={K8S_INNER_SCRIPT_PATH}
if [ -n "${{{K8S_INNER_SCRIPT_CHUNKS_ENV}:-}}" ]; then
    # Chunked transport: the script arrives as N base64 environment
    # variables, none of which can exceed MAX_ARG_STRLEN on its own, and is
    # reassembled into a file here. `bash <file>` then execs with a tiny
    # argv, instead of carrying the whole script as one execve string.
    : > "$_pl_inner.b64"
    _pl_i=0
    while [ "$_pl_i" -lt "${{{K8S_INNER_SCRIPT_CHUNKS_ENV}}}" ]; do
        eval "_pl_c=\\${{{K8S_INNER_SCRIPT_ENV}_$_pl_i:-}}"
        if [ -z "$_pl_c" ]; then
            echo "ERROR: {K8S_INNER_SCRIPT_ENV}_$_pl_i is not set" >&2
            exit 1
        fi
        printf '%s' "$_pl_c" >> "$_pl_inner.b64"
        unset -v "{K8S_INNER_SCRIPT_ENV}_$_pl_i"
        _pl_i=$((_pl_i + 1))
    done
    base64 -d < "$_pl_inner.b64" > "$_pl_inner"
    rm -f "$_pl_inner.b64"
    _pl_have=$(wc -c < "$_pl_inner" | tr -d ' ')
    if [ -n "${{{K8S_INNER_SCRIPT_BYTES_ENV}:-}}" ] && [ "$_pl_have" != "${{{K8S_INNER_SCRIPT_BYTES_ENV}}}" ]; then
        echo "ERROR: agent script reassembled to $_pl_have bytes, expected ${{{K8S_INNER_SCRIPT_BYTES_ENV}}}" >&2
        exit 1
    fi
elif [ -n "${{{K8S_INNER_SCRIPT_ENV}:-}}" ]; then
    # Legacy whole-value transport, kept so a pod started by an older
    # control plane (or a test that sets only this variable) still runs.
    printf '%s' "${{{K8S_INNER_SCRIPT_ENV}}}" > "$_pl_inner"
else
    echo "ERROR: {K8S_INNER_SCRIPT_ENV} is not set" >&2
    exit 1
fi
# The agent reads the script file. Drop the launch-only environment.
unset -v {K8S_INNER_SCRIPT_ENV} {K8S_INNER_SCRIPT_CHUNKS_ENV} {K8S_INNER_SCRIPT_BYTES_ENV}
if [ -n "${{PRELOOP_EVIDENCE_PUT_TOKEN:-}}" ]; then
    export PRELOOP_EVIDENCE_WRAPPER_OWNS_UPLOAD=1
fi
# Deleting the Job signals the whole process group. The child answers by saving
# its final checkpoint; dying here first would end the container and lose it.
trap ':' TERM
bash "$_pl_inner"
_preloop_rc=$?
_preloop_emit_artifacts
exit $_preloop_rc
"""


def _exception_message(exc: BaseException) -> str:
    """Return a useful message for exceptions whose str() is empty."""
    return str(exc) or exc.__class__.__name__


try:
    from kubernetes_asyncio import client, config
    from kubernetes_asyncio.client.rest import ApiException

    from .execution_clusters import (
        CLUSTER_LOOKUP_TIMEOUT_SECONDS,
        NEXT_CLUSTER,
        PRIMARY_CLUSTER,
        ExecutionClusterLookupError,
        next_kubeconfig,
        starts_on_next_cluster,
    )

    KUBERNETES_AVAILABLE = True
except ImportError:
    KUBERNETES_AVAILABLE = False
    logger.warning(
        "kubernetes_asyncio not available, Kubernetes execution will not be supported"
    )


#: The pod's default termination grace (30 s) plus time for the last upload.
KUBERNETES_STOP_GRACE_SECONDS = 35.0

#: ``execution_context`` key carrying the seconds an agent runtime may live.
#: The orchestrator writes it; the Kubernetes executor reads it for the Job's
#: ``activeDeadlineSeconds``. One constant so a rename cannot drop the backstop.
RUNTIME_DEADLINE_CONTEXT_KEY = "runtime_deadline_seconds"

#: ``execution_context`` key carrying the execution's deadline as a Unix
#: timestamp (whole seconds). The orchestrator writes it with the runtime
#: backstop; an agent script uses it to keep optional extra sessions (such as
#: a native result repair) inside the run's budget.
RUN_DEADLINE_EPOCH_CONTEXT_KEY = "run_deadline_epoch"


def runtime_deadline_seconds(execution_context: Dict[str, Any]) -> Optional[int]:
    """``activeDeadlineSeconds`` for an agent Job, or None for no deadline.

    The orchestrator puts the execution's remaining wall-clock budget plus a
    teardown grace into the context (``RUNTIME_DEADLINE_CONTEXT_KEY``). A
    confirmation nudge writes its own timeout plus that grace instead. Anything
    that is not a positive whole number leaves the Job without a deadline,
    as before.
    """
    value = execution_context.get(RUNTIME_DEADLINE_CONTEXT_KEY)
    if isinstance(value, bool):
        return None
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


@dataclasses.dataclass(frozen=True)
class _KubernetesClients:
    """API clients that share one cluster's connection."""

    api: Any
    batch: Any
    core: Any
    authorization: Any


class ContainerAgentExecutor(AgentExecutor):
    """
    Execute agents in isolated Docker containers or Kubernetes pods.

    This is the production-ready executor that runs agents in isolated
    environments with proper resource limits, networking, and security.
    """

    def __init__(
        self,
        agent_type: str,
        config: Dict[str, Any],
        image: str,
        use_kubernetes: bool = False,
    ):
        """
        Initialize the container agent executor.

        Args:
            agent_type: Type of agent
            config: Agent configuration
            image: Docker image to use for the agent
            use_kubernetes: Whether to use Kubernetes instead of Docker
        """
        super().__init__(agent_type, config)
        self.image = image
        from preloop.services.flow_environment import resolve_profile

        self.environment_profile = resolve_profile(
            config,
            agent_type=agent_type,
            runner="kubernetes" if use_kubernetes else "docker",
        )
        if self.environment_profile:
            self.image = self.environment_profile.image
        self._environment_containers: list[Any] = []
        self._environment_network: Any = None
        self._direct_checkpoints = False
        self._direct_evidence = False
        self.evidence_transport_error: Optional[str] = None
        self.use_kubernetes = use_kubernetes
        self._agent_image_ready = False
        self._last_pull_report = -30
        self.pull_wait_reason: str | None = None
        self._pull_failure: str | None = None
        #: Whether this executor has seen the agent container itself start.
        #: None until a status read settles it either way (a monitor that
        #: resumes after a handoff knows nothing yet), False while reads show
        #: it has not started, True from the first read that shows it running
        #: or finished. A run that spends its whole budget at False did no
        #: work: the monitor reports a runner failure, not the flow's timeout.
        self.start_observed: bool | None = None
        self.check_launch_claim: Callable[[], None] | None = None
        self.pull_progress: Callable[[int], Awaitable[None]] | None = None
        self._docker_client: Optional[aiodocker.Docker] = None
        self._containers: Dict[str, Any] = {}  # Track running containers
        self._k8s_initialized = False
        self._k8s_api_client: Optional[Any] = None  # Store ApiClient for proper cleanup
        self._k8s_batch_api: Optional[Any] = None
        self._k8s_core_api: Optional[Any] = None
        self._k8s_authorization_api: Optional[Any] = None
        # With a second execution cluster, the clients above belong to
        # ``_k8s_cluster`` and ``_k8s_bound_job`` is the Job known to be there.
        self._k8s_lock = asyncio.Lock()
        self._k8s_clusters: Dict[str, _KubernetesClients] = {}
        self._k8s_cluster = "primary"
        self._k8s_bound_job: Optional[str] = None
        # Its server, which outlives the client connections and a swap.
        self._k8s_host: Optional[str] = None
        #: Set by the orchestrator when it has no record of an earlier attempt
        #: at this launch. Such a launch may proceed while a cluster is down.
        self.launch_is_first = False
        # Get agent namespace from environment or use default
        self.agent_namespace = os.getenv(
            "AGENT_EXECUTION_NAMESPACE", "agent-executions"
        )
        # One bounded pod-log read per finished job, shared by the terminal
        # path's three consumers (status scan, result channel, evidence
        # channel). Executor instances live for a single execution, so no
        # eviction is needed.
        self._k8s_terminal_log_cache: Dict[str, list[str]] = {}

    def launch_name(self, context: dict[str, Any]) -> str:
        """Return the recoverable backend and provider name before submission."""
        backend = "job" if self.use_kubernetes and KUBERNETES_AVAILABLE else "docker"
        name = kubernetes_job_name(
            context["execution_id"],
            session_suffix=context.get(AGENT_SESSION_SUFFIX_KEY),
        )
        return f"{backend}:{name}"

    async def find_launch(
        self,
        name: str,
        *,
        execution_id: str,
        flow_id: str,
        require_finished: bool = False,
    ) -> str | None:
        """Find a previously submitted session, including a finished agent.

        A Docker container interrupted before its first start can be discarded
        and seeded again. Only the lease holder performs this reconciliation.
        """
        backend, _, reference = name.partition(":")
        if backend == "job":
            await self._find_job_before_launch(reference)
            await self._init_kubernetes_clients()
            try:
                job = await self._k8s_batch_api.read_namespaced_job(
                    reference, self.agent_namespace
                )
            except ApiException as exc:
                if exc.status == 404:
                    return None
                raise
            labels = job.metadata.labels or {}
            live = self._job_is_live(job)
        elif backend == "docker":
            docker = await self._get_docker_client()
            try:
                container = await docker.containers.get(reference)
                info = await container.show()
            except DockerError as exc:
                if exc.status == 404:
                    return None
                raise
            labels = info["Config"].get("Labels") or {}
            state = info["State"]["Status"]
            live = state not in {"dead", "exited"}
            reference = container.id
        else:
            raise ValueError("Unknown agent launch backend")
        if (
            labels.get("preloop.execution_id") != execution_id
            or labels.get("preloop.flow_id") != flow_id
            or not labels.get("preloop.agent_type")
        ):
            raise RuntimeError("Stored launch name belongs to a different runtime")
        if require_finished and live:
            raise RuntimeError("Previous agent session is still live")
        if backend == "docker" and state == "created":
            await container.delete(v=True)
            return None
        return reference

    async def _prepare_environment_services(
        self, execution_context: dict[str, Any]
    ) -> None:
        """Provision isolated Docker dependencies using operator-approved images."""
        profile = self.environment_profile
        if profile is None or not profile.services:
            return
        docker = await self._get_docker_client()
        network_name = "preloop-env-" + execution_context["execution_id"]
        self._environment_network = await docker.networks.create(
            {
                "Name": network_name,
                "Labels": {"preloop.execution_id": execution_context["execution_id"]},
            }
        )
        execution_context["environment_network"] = network_name
        try:
            for service in profile.services:
                await docker.images.pull(service.image)
                dependency = await docker.containers.create(
                    config={
                        "Image": service.image,
                        "Cmd": service.command or None,
                        "Env": [f"{key}={value}" for key, value in service.env.items()],
                        "HostConfig": {
                            "NetworkMode": network_name,
                            "AutoRemove": False,
                        },
                        "NetworkingConfig": {
                            "EndpointsConfig": {
                                network_name: {"Aliases": [service.name]}
                            }
                        },
                        "Labels": {
                            "preloop.execution_id": execution_context["execution_id"]
                        },
                    }
                )
                self._environment_containers.append(dependency)
                await dependency.start()
        except Exception:
            await self.aclose()
            raise

    def _environment_sidecars(self) -> list[Any]:
        """Use native sidecars so Kubernetes terminates services with the job."""
        if self.environment_profile is None:
            return []
        return [
            client.V1Container(
                name=service.name,
                image=service.image,
                args=service.command or None,
                env=[
                    client.V1EnvVar(name=key, value=value)
                    for key, value in service.env.items()
                ],
                restart_policy="Always",
                startup_probe=client.V1Probe(
                    tcp_socket=client.V1TCPSocketAction(port=service.port),
                    period_seconds=1,
                    failure_threshold=self.environment_profile.setup_timeout_seconds,
                ),
                security_context=client.V1SecurityContext(
                    allow_privilege_escalation=False
                ),
            )
            for service in self.environment_profile.services
        ]

    async def _get_docker_client(self) -> aiodocker.Docker:
        """Get or create Docker client."""
        if self._docker_client is None:
            self._docker_client = open_docker_client()
        return self._docker_client

    async def _init_kubernetes_clients(self, job_name: Optional[str] = None) -> None:
        """Initialize Kubernetes API clients.

        Args:
            job_name: Existing Job the caller is about to act on. With a second
                execution cluster the clients are switched to the cluster that
                has it. Without one this changes nothing.

        Raises:
            ExecutionClusterLookupError: The Job was not found, and not every
                cluster could answer.
        """
        if not KUBERNETES_AVAILABLE:
            raise RuntimeError("kubernetes_asyncio is not installed")

        if not next_kubeconfig():
            if not self._k8s_initialized:
                self._use_kubernetes_clients(
                    await self._load_kubernetes_clients(
                        os.getenv("PRELOOP_EXECUTION_KUBECONFIG")
                    )
                )
            return

        async with self._k8s_lock:
            if job_name is not None and job_name != self._k8s_bound_job:
                await self._bind_existing_job(job_name)
            if not self._k8s_initialized:
                await self._reopen_current_cluster()

    async def _load_kubernetes_clients(
        self, kubeconfig: Optional[str]
    ) -> _KubernetesClients:
        """Build clients from a kubeconfig, or from the local cluster's identity."""
        # Keep execution credentials private to this executor. Other application
        # clients must continue to use the control-plane cluster.
        configuration = client.Configuration()
        if kubeconfig:
            await config.load_kube_config(
                config_file=kubeconfig,
                client_configuration=configuration,
            )
        else:
            try:
                config.load_incluster_config(client_configuration=configuration)
            except config.ConfigException:
                await config.load_kube_config(
                    config_file=os.environ.get("KUBECONFIG"),
                    client_configuration=configuration,
                )
        api = client.ApiClient(configuration=configuration)
        return _KubernetesClients(
            api=api,
            batch=client.BatchV1Api(api),
            core=client.CoreV1Api(api),
            authorization=client.AuthorizationV1Api(api),
        )

    def _use_kubernetes_clients(self, clients: _KubernetesClients) -> None:
        """Point every later Kubernetes call at these clients."""
        self._k8s_api_client = clients.api
        self._k8s_batch_api = clients.batch
        self._k8s_core_api = clients.core
        self._k8s_authorization_api = clients.authorization
        self._k8s_initialized = True

    async def _cluster_clients(self, cluster: str) -> _KubernetesClients:
        """Return one execution cluster's clients, loading them on first use."""
        clients = self._k8s_clusters.get(cluster)
        if clients is None:
            clients = await self._load_kubernetes_clients(
                next_kubeconfig()
                if cluster == NEXT_CLUSTER
                else os.getenv("PRELOOP_EXECUTION_KUBECONFIG")
            )
            self._k8s_clusters[cluster] = clients
        return clients

    async def _bind_job_to_cluster(self, job_name: str, cluster: str) -> None:
        """Act on one cluster from now on; it is the only one with this Job."""
        clients = await self._cluster_clients(cluster)
        self._use_kubernetes_clients(clients)
        self._k8s_cluster = cluster
        self._k8s_host = clients.api.configuration.host
        self._k8s_bound_job = job_name

    async def _reopen_current_cluster(self) -> None:
        """Connect to the cluster this executor last worked on, or the primary.

        The two kubeconfigs may have been swapped since, so the server decides
        which of them is that cluster, not its earlier name.
        """
        clients = await self._cluster_clients(self._k8s_cluster)
        if self._k8s_host not in (None, clients.api.configuration.host):
            other = (
                PRIMARY_CLUSTER if self._k8s_cluster == NEXT_CLUSTER else NEXT_CLUSTER
            )
            candidate = await self._cluster_clients(other)
            if candidate.api.configuration.host == self._k8s_host:
                clients = candidate
                self._k8s_cluster = other
        self._use_kubernetes_clients(clients)

    async def _bind_existing_job(self, job_name: str) -> bool:
        """Find the cluster that has a Job and bind this executor to it.

        The current cluster is asked first. A Job name is only ever submitted
        to one cluster, so the first cluster that has it settles the question,
        and a later 404 from that cluster means the Job is gone.

        Args:
            job_name: Job to look for.

        Returns:
            True when found, False when every cluster answered that it has
            neither the Job nor a Pod of it.

        Raises:
            ExecutionClusterLookupError: Not found, but not ruled out either.
        """
        other = PRIMARY_CLUSTER if self._k8s_cluster == NEXT_CLUSTER else NEXT_CLUSTER
        unanswered = False
        for cluster in (self._k8s_cluster, other):
            try:
                if await self._cluster_has_job(cluster, job_name):
                    await self._bind_job_to_cluster(job_name, cluster)
                    return True
            except Exception as exc:  # noqa: BLE001 - any failure is "no answer"
                unanswered = True
                self.logger.warning(
                    "Could not look up Job %s on the %s execution cluster: %s",
                    job_name,
                    cluster,
                    type(exc).__name__,
                )
        if not unanswered:
            # While an operator swaps the two kubeconfigs both can briefly name
            # one server. The other cluster was then never asked.
            hosts = {
                clients.api.configuration.host
                for clients in self._k8s_clusters.values()
            }
            unanswered = len(hosts) < 2
            if unanswered:
                self.logger.warning(
                    "Both execution kubeconfigs name the same server; cannot "
                    "rule out that Job %s runs elsewhere",
                    job_name,
                )
        if unanswered:
            # Read the kubeconfigs again next time: they may have been replaced.
            await self._close_kubernetes_clients()
            raise ExecutionClusterLookupError(job_name)
        self._k8s_bound_job = None
        return False

    async def _cluster_has_job(self, cluster: str, job_name: str) -> bool:
        """Whether a cluster has the Job, or Pods that have outlived it."""
        clients = await self._cluster_clients(cluster)
        try:
            await clients.batch.read_namespaced_job(
                name=job_name,
                namespace=self.agent_namespace,
                _request_timeout=CLUSTER_LOOKUP_TIMEOUT_SECONDS,
            )
            return True
        except ApiException as exc:
            if exc.status != 404:
                raise
        pods = await clients.core.list_namespaced_pod(
            namespace=self.agent_namespace,
            label_selector=f"job-name={job_name}",
            _request_timeout=CLUSTER_LOOKUP_TIMEOUT_SECONDS,
        )
        return bool(pods.items)

    async def _find_job_before_launch(self, job_name: str) -> bool:
        """Look for a Job a launch may already have created, riding out blips.

        A repeated launch must not proceed on an unanswered lookup, so that
        lookup gets as many attempts as creating the Job does. Does nothing
        without a second execution cluster.
        """
        if not KUBERNETES_AVAILABLE or not next_kubeconfig():
            return False
        attempts = (
            1
            if self.launch_is_first
            else max(1, int(settings.agent_job_create_max_attempts))
        )
        for attempt in range(attempts):
            try:
                async with self._k8s_lock:
                    return await self._bind_existing_job(job_name)
            except ExecutionClusterLookupError:
                if attempt == attempts - 1:
                    raise
            await _sleep_before_job_create_retry(
                _job_create_retry_delay_seconds(attempt)
            )
        return False

    async def _choose_launch_cluster(self, job_name: str, account_id: Any) -> None:
        """Bind a launch to the cluster it must use, before anything is created.

        A repeated launch goes back to the cluster that already has its Job,
        whatever the account list says now. Otherwise the list decides.
        """
        if not KUBERNETES_AVAILABLE or not next_kubeconfig():
            return
        try:
            if await self._find_job_before_launch(job_name):
                return
        except ExecutionClusterLookupError as exc:
            if not self.launch_is_first:
                raise AgentStartError(
                    f"Did not start agent Job {job_name}: an earlier attempt of "
                    "this launch may be running on an execution cluster that "
                    "did not answer",
                    category=FAILURE_CATEGORY_RUNNER_ERROR,
                ) from exc
        cluster = (
            NEXT_CLUSTER if starts_on_next_cluster(account_id) else PRIMARY_CLUSTER
        )
        async with self._k8s_lock:
            await self._bind_job_to_cluster(job_name, cluster)

    async def _close_kubernetes_clients(self) -> None:
        """Close every cluster connection and forget which Job is where.

        The current cluster is kept: a publication check that reuses this
        executor after cleanup runs next to the agent it verifies.
        """
        clients = [item.api for item in self._k8s_clusters.values()]
        if self._k8s_api_client is not None and self._k8s_api_client not in clients:
            clients.append(self._k8s_api_client)
        self._k8s_clusters.clear()
        self._k8s_api_client = None
        self._k8s_batch_api = None
        self._k8s_core_api = None
        self._k8s_authorization_api = None
        self._k8s_initialized = False
        self._k8s_bound_job = None
        for api in clients:
            await api.close()

    async def aclose(self) -> None:
        """Release Docker and Kubernetes client connections."""
        for dependency in self._environment_containers:
            try:
                await dependency.delete(force=True, v=True)
            except DockerError:
                self.logger.warning("Failed to remove environment dependency")
        self._environment_containers.clear()
        if self._environment_network is not None:
            try:
                await self._environment_network.delete()
            except DockerError:
                self.logger.warning("Failed to remove environment network")
            self._environment_network = None
        if self._docker_client is not None:
            await self._docker_client.close()
            self._docker_client = None

        await self._close_kubernetes_clients()

    async def start(self, execution_context: Dict[str, Any]) -> str:
        """
        Start the agent in a Docker container or K8s pod.

        Args:
            execution_context: Execution context with prompt, config, etc.

        Returns:
            Container ID or K8s pod name as session reference
        """
        execution_id = execution_context["execution_id"]
        self._direct_checkpoints = bool(
            (execution_context.get("checkpoint_env") or {}).get(
                "PRELOOP_CHECKPOINT_PUT_TOKEN"
            )
        )
        self._direct_evidence = bool(
            (execution_context.get("evidence_env") or {}).get(
                "PRELOOP_EVIDENCE_PUT_TOKEN"
            )
        )
        # PRELOOP_EVIDENCE_LOG_PLAINTEXT is applied with the token in
        # _apply_git_credential_env (1 when the log channel is allowed, 0
        # when it is refused).
        if (
            self.environment_profile
            and self.environment_profile.services
            and not self.use_kubernetes
        ):
            # Leave no dependency containers or network behind if the
            # worker dies during a cold agent-image pull.
            await ensure_agent_image(
                await self._get_docker_client(), self.image, self.pull_progress
            )
            await self._prepare_environment_services(execution_context)

        self.logger.info(
            f"Starting {self.agent_type} agent in container for execution {execution_id}"
        )

        # Check if Kubernetes is requested but not available - fall back to Docker
        if self.use_kubernetes and not KUBERNETES_AVAILABLE:
            self.logger.warning(
                "Kubernetes execution requested but kubernetes_asyncio is not available. "
                "Falling back to Docker execution."
            )
            return await self._start_docker_container(execution_context)

        if self.use_kubernetes:
            return await self._start_kubernetes_pod(execution_context)
        else:
            return await self._start_docker_container(execution_context)

    async def _start_docker_container(self, execution_context: Dict[str, Any]) -> str:
        """
        Start agent in a Docker container.

        Args:
            execution_context: Execution context

        Returns:
            Container ID
        """
        execution_id = execution_context["execution_id"]

        # Prepare environment variables. The prompt travels base64-chunked
        # (see preloop.utils.execve_limits): a rendered prompt carries
        # whatever a webhook payload interpolated into it, and one execve
        # string (argv element or NAME=value entry) cannot exceed
        # MAX_ARG_STRLEN, 128 KiB.
        env = {
            "FLOW_ID": execution_context["flow_id"],
            "EXECUTION_ID": execution_id,
            "AGENT_CONFIG": str(execution_context.get("agent_config", {})),
        }
        env.update(prompt_transport_env(execution_context["prompt"]))

        # Add AI model credentials if available
        if "model_api_key" in execution_context:
            env["AI_MODEL_API_KEY"] = execution_context["model_api_key"]
        if "model_identifier" in execution_context:
            env["AI_MODEL"] = execution_context["model_identifier"]
        if "model_provider" in execution_context:
            env["AI_MODEL_PROVIDER"] = execution_context["model_provider"]

        # Add MCP configuration using MCP config service
        allowed_mcp_servers = execution_context.get("allowed_mcp_servers", [])
        allowed_mcp_tools = execution_context.get("allowed_mcp_tools", [])
        account_api_token = execution_context.get("account_api_token")

        if allowed_mcp_servers or allowed_mcp_tools:
            # Generate MCP environment variables
            mcp_env = MCPConfigService.generate_mcp_environment_vars(
                allowed_mcp_servers, allowed_mcp_tools
            )
            env.update(mcp_env)

            # Add account API token for Preloop MCP authentication
            if account_api_token:
                env["PRELOOP_API_TOKEN"] = account_api_token
            else:
                self.logger.warning(
                    "No account API token provided for Preloop MCP access"
                )

            # Generate MCP config file (will be used by agents that support config files)
            mcp_config = MCPConfigService.generate_mcp_config(
                allowed_mcp_servers,
                allowed_mcp_tools,
                account_api_token=account_api_token,
            )
            env.setdefault("MCP_CONFIG_JSON", json.dumps(mcp_config))

        # Create a writable workspace volume for the container
        # This ensures the agent has write permissions
        workspace_volume = workspace_volume_name(execution_id)

        # Determine working directory based on git clone configuration
        working_dir = "/workspace"
        git_clone_config = execution_context.get("git_clone_config")
        if git_clone_config:
            repositories = git_clone_config.get("repositories", [])
            if repositories:
                # Use the first repository's clone path as working directory
                clone_path = repositories[0].get("clone_path", "/workspace")
                if clone_path.startswith("/"):
                    # Absolute path
                    working_dir = clone_path
                else:
                    # Relative path - prepend /workspace/
                    working_dir = f"/workspace/{clone_path}"
                self.logger.info(
                    f"Setting container working directory to git repository: {working_dir}"
                )

        # Container configuration
        container_config = {
            "Image": self.image,
            "Env": [
                f"{k}={v}"
                for k, v in self._apply_git_credential_env(
                    env, execution_context
                ).items()
            ],
            "User": execution_context.get("_container_user", "10000:10000"),
            "WorkingDir": working_dir,  # Set working directory to git repo if configured
            "Labels": {
                "preloop.flow_id": execution_context["flow_id"],
                "preloop.execution_id": execution_id,
                "preloop.agent_type": self.agent_type,
            },
            "HostConfig": {
                "AutoRemove": False,  # Keep container for log retrieval
                "NetworkMode": execution_context.get("environment_network")
                or os.getenv("AGENT_NETWORK_MODE", "bridge"),  # Use bridge by default
                # Mount workspace volume with proper permissions
                "Binds": [f"{workspace_volume}:/workspace:rw"],
                # Resource limits
                "Memory": docker_memory_bytes(os.getenv("AGENT_MEMORY_LIMIT", "4g")),
                "CpuQuota": int(os.getenv("AGENT_CPU_QUOTA", "100000")),
            },
        }

        # Shared command/env seam for plugin-based CLI harnesses, matching K8s.
        if execution_context.get("_container_command"):
            container_config["Entrypoint"] = execution_context["_container_command"]
            container_config["Cmd"] = execution_context.get("_container_args", [])
        if execution_context.get("_agent_env"):
            env.update(execution_context["_agent_env"])
            container_config["Env"] = [
                f"{key}={value}"
                for key, value in self._apply_git_credential_env(
                    env, execution_context
                ).items()
            ]

        return await self._launch_docker_container(
            container_config, execution_context, restore_workspace=True
        )

    async def _launch_docker_container(
        self,
        container_config: dict[str, Any],
        execution_context: dict[str, Any],
        *,
        restore_workspace: bool = False,
    ) -> str:
        """Pull, create and seed one named session for every Docker harness."""
        execution_id = execution_context["execution_id"]
        docker = await self._get_docker_client()
        self._guard_docker_launch_payload(
            container_config, what=f"{self.agent_type} container for {execution_id}"
        )

        try:
            await ensure_agent_image(docker, self.image, self.pull_progress)
            if self.check_launch_claim:
                self.check_launch_claim()
            installation = instance_id()
            if installation:
                container_config["Labels"][INSTANCE_LABEL] = installation
            name = kubernetes_job_name(
                execution_id,
                session_suffix=execution_context.get(AGENT_SESSION_SUFFIX_KEY),
            )
            try:
                container = await docker.containers.create(
                    config=container_config, name=name
                )
            except DockerError as conflict:
                if conflict.status != 409:
                    raise
                container = await docker.containers.get(name)
                info = await container.show()
                labels = info["Config"].get("Labels") or {}
                if (
                    labels.get("preloop.execution_id") != execution_id
                    or labels.get("preloop.flow_id") != execution_context["flow_id"]
                    or labels.get("preloop.agent_type") != self.agent_type
                ):
                    raise RuntimeError(
                        "Conflicting Docker container has different ownership"
                    ) from conflict
                if info["State"]["Status"] != "created":
                    return container.id
            container_id = container.id

            # Restore a prior execution's workspace (correlated resume) into
            # the fresh volume BEFORE the entrypoint runs, so the init script
            # finds the repository already checked out and skips the clone.
            if restore_workspace:
                await self._restore_docker_workspace(container, execution_context)

            await self._own_docker_workspace(
                container,
                container_config.get("WorkingDir") or "/workspace",
                execution_context,
            )
            await self._seed_docker_repository_setup(container, execution_context)

            if self.check_launch_claim:
                self.check_launch_claim()
            await container.start()

            self._containers[container_id] = container

            self.logger.info(
                f"Started container {container_id[:12]} for execution {execution_id}"
            )
            return container_id

        except DockerError as e:
            self.logger.error(
                f"Failed to start container for execution {execution_id}: {type(e).__name__}"
            )
            raise RuntimeError(f"Failed to start agent container: {e}")

    async def _own_docker_workspace(
        self, container: Any, working_dir: str, execution_context: Dict[str, Any]
    ) -> None:
        """Let a non-root image write its workspace, before it starts.

        Best effort: an image that brings its own writable workspace still
        starts when its user cannot be resolved here.
        """
        clone_config = execution_context.get("git_clone_config") or {}
        checkouts = [
            self._resolve_repository_clone_path(repository, index)
            for index, repository in enumerate(clone_config.get("repositories") or [])
        ]
        try:
            await own_workspace(container, working_dir, checkouts)
        except (DockerError, KeyError, ValueError, tarfile.TarError) as exc:
            self.logger.warning(
                "Could not give the agent user its workspace: %s", type(exc).__name__
            )

    async def _seed_docker_repository_setup(
        self, container: Any, execution_context: Dict[str, Any]
    ) -> None:
        """Upload the setup file before the container's entrypoint starts."""
        if encoded := execution_context.get(SETUP_CONTEXT_KEY):
            # Owned by the user that runs init commands; the harness user
            # (setpriv in root containers) cannot read the credential store.
            uid, gid = 0, 0
            if container_user := execution_context.get("_container_user"):
                uid, gid = (int(part) for part in str(container_user).split(":"))
            await container.put_archive("/", setup_archive(encoded, uid=uid, gid=gid))

    @staticmethod
    def _workspace_restore_archive(
        execution_context: Dict[str, Any],
    ) -> Optional[bytes]:
        """Return the prior-execution workspace snapshot to restore, if any."""

        archive = execution_context.get("workspace_restore_archive")
        if isinstance(archive, (bytes, bytearray)) and archive:
            return bytes(archive)
        return None

    def workspace_restore_planned(self, execution_context: Dict[str, Any]) -> bool:
        """Whether this run starts from a restored workspace.

        Only the Docker runner can seed the workspace before the entrypoint
        runs (the volume is writable through the Docker API while the
        container is created but not started). On Kubernetes ``/workspace`` is
        an emptyDir with no pre-start write path, so a resume there falls back
        to the clone until snapshots move to object storage.
        """

        if (execution_context.get("checkpoint_env") or {}).get(
            "PRELOOP_CHECKPOINT_GET_TOKEN"
        ):
            return True
        if self._workspace_restore_archive(execution_context) is None:
            return False
        if self.use_kubernetes:
            self.logger.info(
                "Workspace snapshot available but the Kubernetes runner cannot "
                "seed an emptyDir before start; falling back to git clone"
            )
            return False
        return True

    async def _restore_docker_workspace(
        self, container: Any, execution_context: Dict[str, Any]
    ) -> bool:
        """Unpack a prior workspace snapshot into the created container.

        Best effort: a failure here leaves the workspace empty, and the init
        script's restore guard falls back to the normal clone.
        """

        archive = self._workspace_restore_archive(execution_context)
        if archive is None or self.use_kubernetes:
            return False
        try:
            tar_bytes = gzip.decompress(archive)
            # The snapshot is `tar -C / workspace`, so members are
            # "workspace/..." and the extraction root is "/".
            await container.put_archive("/", tar_bytes)
        except Exception as e:
            self.logger.warning(
                "Failed to restore workspace snapshot for execution %s: %s",
                execution_context.get("execution_id"),
                type(e).__name__,
            )
            return False
        self.logger.info(
            "Restored workspace snapshot (%d bytes compressed) for execution %s",
            len(archive),
            execution_context.get("execution_id"),
        )
        return True

    async def _start_kubernetes_pod(self, execution_context: Dict[str, Any]) -> str:
        """
        Start agent in a Kubernetes Job.

        Args:
            execution_context: Execution context

        Returns:
            Job name (used as session reference)
        """
        execution_id = execution_context["execution_id"]
        flow_id = execution_context["flow_id"]

        # Job name: execution id plus the per-session discriminator, so a
        # retry attempt or the confirmation nudge never asks for the name a
        # previous session of this execution already owns (see
        # AGENT_SESSION_SUFFIX_KEY).
        job_name = kubernetes_job_name(
            execution_id,
            session_suffix=execution_context.get(AGENT_SESSION_SUFFIX_KEY),
        )
        account_id = execution_context.get("account_id")
        await self._choose_launch_cluster(job_name, account_id)
        await self._init_kubernetes_clients()

        # Prepare environment variables
        # Start with agent-specific env if provided by any subclass.
        # Subclasses store their env under a generic key "_agent_env".
        # Falls back to "_codex_env" for backward compatibility.
        env = (
            execution_context.get("_agent_env")
            or execution_context.get("_codex_env")
            or {}
        ).copy()

        # Add base environment variables
        env.update(
            {
                "FLOW_ID": flow_id,
                "EXECUTION_ID": execution_id,
                "AGENT_CONFIG": str(execution_context.get("agent_config", {})),
            }
        )
        # The prompt travels base64-chunked; see the Docker path and
        # preloop.utils.execve_limits for why it cannot be one variable.
        env.update(prompt_transport_env(execution_context["prompt"]))

        # Add AI model credentials if available (only if not already set by agent-specific env)
        if "model_api_key" in execution_context and "OPENAI_API_KEY" not in env:
            env["AI_MODEL_API_KEY"] = execution_context["model_api_key"]
        if "model_identifier" in execution_context:
            env["AI_MODEL"] = execution_context["model_identifier"]
        if "model_provider" in execution_context:
            env["AI_MODEL_PROVIDER"] = execution_context["model_provider"]

        # Add MCP configuration
        allowed_mcp_servers = execution_context.get("allowed_mcp_servers", [])
        allowed_mcp_tools = execution_context.get("allowed_mcp_tools", [])
        account_api_token = execution_context.get("account_api_token")

        if allowed_mcp_servers or allowed_mcp_tools:
            mcp_env = MCPConfigService.generate_mcp_environment_vars(
                allowed_mcp_servers, allowed_mcp_tools
            )
            mcp_env["PRELOOP_MCP_URL"] = env.get("PRELOOP_MCP_URL") or os.getenv(
                "PRELOOP_MCP_URL_K8S", mcp_env["PRELOOP_MCP_URL"]
            )
            env.update(mcp_env)

            if account_api_token:
                env["PRELOOP_API_TOKEN"] = account_api_token

            mcp_config = MCPConfigService.generate_mcp_config(
                allowed_mcp_servers,
                allowed_mcp_tools,
                account_api_token=account_api_token,
                preloop_url=(
                    os.getenv("PRELOOP_EXECUTION_API_URL", "").rstrip("/")
                    or env["PRELOOP_MCP_URL"].removesuffix("/mcp/v1")
                ),
            )
            env.setdefault("MCP_CONFIG_JSON", json.dumps(mcp_config))

        if os.getenv("PRELOOP_EXECUTION_API_URL"):
            env["PRELOOP_MCP_URL"] = (
                os.environ["PRELOOP_EXECUTION_API_URL"].rstrip("/") + "/mcp/v1"
            )

        # Convert env dict to list of V1EnvVar. Git credentials are merged in
        # here rather than baked into the agent script, so the token stays out
        # of the pod's command line (issue #173).
        env_vars = [
            client.V1EnvVar(name=k, value=v)
            for k, v in self._apply_git_credential_env(env, execution_context).items()
        ]

        # Get resource limits from config or use defaults
        memory_limit = os.getenv("AGENT_MEMORY_LIMIT", "4Gi")
        cpu_limit = os.getenv("AGENT_CPU_LIMIT", "1")
        memory_request = os.getenv("AGENT_MEMORY_REQUEST", "512Mi")
        cpu_request = os.getenv("AGENT_CPU_REQUEST", "250m")

        # Optional sandbox runtime and node placement (issue #1076). Each
        # setting is empty/unset by default, so a stock install renders the
        # same pod spec as before.
        runtime_class_name = agent_runtime_class_name()
        pod_node_selector = agent_node_selector()
        pod_tolerations = agent_client_tolerations(client)

        # Keep the process cwd on the emptyDir mount root. The CRI creates
        # workingDir as root after fsGroup chown, so a clone subdirectory
        # that does not exist yet becomes root:root 0755. Unprivileged
        # harnesses (DeepSeek/Pi, UID 10000) then fail git clone with
        # `/workspace/workspace/.git: Permission denied`. Launch scripts
        # cd into the checkout after clone.
        working_dir = "/workspace"
        git_clone_config = execution_context.get("git_clone_config")
        if git_clone_config:
            repositories = git_clone_config.get("repositories", [])
            if repositories:
                self.logger.info(
                    "Pod working directory stays %s; clone target is %s",
                    working_dir,
                    self._resolve_repository_clone_path(repositories[0], 0),
                )

        # Check if subclass provided custom command/args (e.g., CodexAgent)
        command = execution_context.get("_container_command")
        args = execution_context.get("_container_args")

        encoded_setup = execution_context.get(SETUP_CONTEXT_KEY)
        if (
            encoded_setup
            and args
            and self._wrap_kubernetes_args_for_artifacts(args) is not None
            and not await self._may_create_setup_secret()
        ):
            # Ordinary flows already receive their git credentials in the pod
            # environment, so an execution identity without Secret access can
            # still run a report. The seed shell drops the variables before
            # the harness starts.
            self.logger.warning(
                "The execution identity cannot create Secrets in namespace %s; "
                "delivering repository setup for %s repositories in the pod "
                "environment. Grant `create` on `secrets` there to use a "
                "mounted Secret.",
                self.agent_namespace,
                repository_count(execution_context),
            )
            env_vars.extend(
                client.V1EnvVar(name=name, value=value)
                for name, value in setup_seed_env(encoded_setup).items()
            )
            args = ["-c", setup_seed_shell() + args[1]]
            encoded_setup = None

        # Wrap `bash -c <script>` invocations with the artifact-emission
        # epilogue so result.json / the evidence pack become retrievable from
        # the pod's log stream after completion (a finished pod's filesystem
        # is unreachable through the API). The original script moves into
        # base64 chunk env vars and runs unchanged in a child shell, which is
        # what keeps a large generated script (codex/gemini/opencode build
        # 20 KiB of shell before anything flow-specific is added) from
        # becoming one oversized execve string.
        wrapped = self._wrap_kubernetes_args_for_artifacts(args)
        if wrapped is not None:
            args, inner_script = wrapped
            env_vars.extend(
                client.V1EnvVar(name=name, value=value)
                for name, value in chunked_env(
                    K8S_INNER_SCRIPT_ENV_PREFIX, inner_script
                ).items()
            )

        bootstrap_entrypoint = execution_context.get("_credential_bootstrap_entrypoint")
        if bootstrap_entrypoint:
            from preloop.agents.credential_bootstrap import bootstrap_source

            command = ["python3", "-c", bootstrap_source(), bootstrap_entrypoint]
        elif command and args:
            from preloop.agents.credential_bootstrap import bootstrap_source

            invocation = list(command) + list(args)
            command = ["python3", "-c", bootstrap_source(), "/bin/bash"]
            args = (
                invocation[1:]
                if invocation[0] in ("bash", "/bin/bash")
                else ["-c", shlex.join(invocation)]
            )

        # Run as root by default — codex-universal installs runtimes (nvm, pyenv,
        # cargo, phpenv) under /root and hardcodes /root/.nvm/nvm.sh in /etc/profile.
        # Set AGENT_RUN_AS_NON_ROOT=true to use UID 1000 (for images that support it).
        run_as_non_root = os.getenv("AGENT_RUN_AS_NON_ROOT", "false").lower() == "true"
        agent_uid = 1000 if run_as_non_root else 0
        agent_gid = 1000 if run_as_non_root else 0
        # Honor the same numeric user override as Docker. Harness images can
        # run directly unprivileged, without SETUID/SETGID in their pod.
        container_user = execution_context.get("_container_user")
        if container_user is not None:
            agent_uid, agent_gid = (int(part) for part in container_user.split(":"))
            run_as_non_root = agent_uid != 0
        home_dir = env.get("HOME") or ("/home/agent" if run_as_non_root else "/root")

        # Volume mounts: /workspace for git repos.
        # No init container needed — the container overlay FS makes the image's
        # filesystem writable per-pod, so pre-installed tools (nvm, node, etc.)
        # in /root are available instantly without copying.
        volumes = [
            client.V1Volume(
                name="workspace",
                empty_dir=client.V1EmptyDirVolumeSource(),
            ),
        ]
        volume_mounts = [
            client.V1VolumeMount(
                name="workspace", mount_path="/workspace", sub_path=None
            ),
        ]

        # One Secret name per launch, so the agent manager only needs to create
        # Secrets; it never reads or replaces another object in the namespace.
        setup_secret_name = f"{job_name[:48]}-{uuid.uuid4().hex[:8]}-setup"
        if encoded_setup:
            volumes.append(
                client.V1Volume(
                    name="repository-setup",
                    secret=client.V1SecretVolumeSource(
                        secret_name=setup_secret_name,
                        default_mode=SETUP_FILE_MODE,
                    ),
                )
            )
            volume_mounts.append(
                client.V1VolumeMount(
                    name="repository-setup", mount_path=SETUP_DIRECTORY, read_only=True
                )
            )

        if run_as_non_root:
            # Non-root needs a writable HOME via emptyDir (can't write to /root).
            volumes.append(
                client.V1Volume(
                    name="agent-home",
                    empty_dir=client.V1EmptyDirVolumeSource(),
                )
            )
            volume_mounts.append(
                client.V1VolumeMount(
                    name="agent-home", mount_path=home_dir, sub_path=None
                )
            )
            if "HOME" not in env:
                env_vars.append(client.V1EnvVar(name="HOME", value=home_dir))
        # When running as root, /root comes from the image overlay (writable,
        # with all pre-installed tools) — no emptyDir mount needed.

        # Container specification with hardened security context
        # Everything the Job would hand to execve is now fixed. Measure it
        # here, not after the API server has accepted a Job whose pod cannot
        # start (see _guard_launch_payload).
        self._guard_launch_payload(
            command=list(command) if command else None,
            args=list(args) if args else None,
            env={var.name: var.value for var in env_vars},
            what=f"agent Job {job_name} ({repository_count(execution_context)} repositories)",
        )

        container = client.V1Container(
            name="agent",
            image=self.image,
            env=env_vars,
            command=command,  # Optional: set by subclasses like CodexAgent
            args=args,  # Optional: set by subclasses like CodexAgent
            working_dir=working_dir,  # Set working directory to git repo if configured
            resources=client.V1ResourceRequirements(
                limits={"memory": memory_limit, "cpu": cpu_limit},
                requests={"memory": memory_request, "cpu": cpu_request},
            ),
            security_context=client.V1SecurityContext(
                run_as_user=agent_uid,
                run_as_non_root=run_as_non_root,
                read_only_root_filesystem=False,
                allow_privilege_escalation=False,
                capabilities=client.V1Capabilities(
                    drop=["ALL"],
                    # Root needs DAC_OVERRIDE to write to image files that lack
                    # the owner-write bit (e.g. /root/.nvm/ in codex-universal).
                    # SETUID/SETGID let the launcher setpriv down to the image's
                    # unprivileged preloop-agent user before the agent starts.
                    add=["DAC_OVERRIDE", "CHOWN", "FOWNER", "SETUID", "SETGID"]
                    if not run_as_non_root
                    else None,
                ),
            ),
            volume_mounts=volume_mounts,
        )

        # Pod template specification — no init containers for instant startup.
        # Each pod gets a fresh overlay filesystem from the image, so there is
        # no data leakage between executions.
        pod_template = client.V1PodTemplateSpec(
            metadata=client.V1ObjectMeta(
                labels={
                    "preloop.flow_id": flow_id,
                    "preloop.execution_id": execution_id,
                    "preloop.agent_type": self.agent_type,
                    "app": "agent-execution",
                }
            ),
            spec=client.V1PodSpec(
                restart_policy="Never",
                priority_class_name=agent_priority_class_name() or None,
                # Sandbox runtime and node placement for the agent pod.
                # ``None`` omits the key, which is what keeps a stock
                # install on the node default.
                runtime_class_name=runtime_class_name or None,
                node_selector=pod_node_selector or None,
                tolerations=pod_tolerations or None,
                # Isolated agents must not retain cluster authority to create
                # residual writers after their owned Job has been removed.
                automount_service_account_token=False
                if (git_clone_config or {}).get("publication_mode") == "isolated"
                else None,
                containers=[container],
                init_containers=self._environment_sidecars() or None,
                security_context=client.V1PodSecurityContext(
                    run_as_user=agent_uid,
                    run_as_group=agent_gid,
                    fs_group=agent_gid,
                ),
                volumes=volumes,
            ),
        )

        # Job specification with TTL for auto-cleanup after completion
        # Set AGENT_JOB_TTL_SECONDS to a higher value (e.g., 86400 for 24 hours)
        # to keep completed/failed pods around for debugging with:
        #   kubectl exec -it <pod-name> -n <namespace> -- /bin/bash
        # Note: Pods are only accessible until TTL expires after completion
        ttl_seconds = int(os.getenv("AGENT_JOB_TTL_SECONDS", "3600"))
        job = client.V1Job(
            api_version="batch/v1",
            kind="Job",
            metadata=client.V1ObjectMeta(
                name=job_name,
                namespace=self.agent_namespace,
                labels={
                    "preloop.flow_id": flow_id,
                    "preloop.execution_id": execution_id,
                    "preloop.agent_type": self.agent_type,
                },
            ),
            spec=client.V1JobSpec(
                template=pod_template,
                backoff_limit=0,  # Don't retry failed jobs
                ttl_seconds_after_finished=ttl_seconds,  # Auto-cleanup after completion
                # Backstop for the execution's wall-clock deadline: the
                # orchestrator times the run out and stops the Job itself;
                # this ends it when the orchestrator cannot.
                active_deadline_seconds=runtime_deadline_seconds(execution_context),
            ),
        )

        name = await self._create_kubernetes_job(
            job, job_name=job_name, execution_id=execution_id
        )
        if next_kubeconfig():
            self.logger.info(
                "Execution %s of account %s runs on the %s execution cluster",
                execution_id,
                account_id,
                self._k8s_cluster,
            )
        if encoded_setup:
            try:
                await self._deliver_repository_setup(
                    name, encoded_setup, secret_name=setup_secret_name
                )
            except Exception as exc:
                try:
                    await self._k8s_batch_api.delete_namespaced_job(
                        name=name,
                        namespace=self.agent_namespace,
                        propagation_policy="Background",
                    )
                except Exception:
                    self.logger.warning(
                        "Could not remove Job after setup delivery failed"
                    )
                raise AgentStartError(
                    "Could not deliver repository setup for "
                    f"{repository_count(execution_context)} repositories "
                    f"({repository_names(execution_context)}): file "
                    f"{SETUP_FILENAME} was not stored as Secret "
                    f"{setup_secret_name} in namespace {self.agent_namespace}: "
                    f"{self._describe_setup_error(exc)}",
                    category=FAILURE_CATEGORY_RUNNER_ERROR,
                ) from exc
        return name

    async def _may_create_setup_secret(self) -> bool:
        """Ask the cluster whether this identity may create the setup Secret.

        A remote execution cluster has its own role, which the chart does not
        manage. Asking first avoids creating a Job that can never start.

        Returns:
            False only when the cluster answers that it is not allowed. An
            unanswered question keeps the Secret path, whose own error is
            then reported.
        """
        if self._k8s_authorization_api is None:
            return True
        review = client.V1SelfSubjectAccessReview(
            spec=client.V1SelfSubjectAccessReviewSpec(
                resource_attributes=client.V1ResourceAttributes(
                    namespace=self.agent_namespace, verb="create", resource="secrets"
                )
            )
        )
        try:
            answer = (
                await self._k8s_authorization_api.create_self_subject_access_review(
                    body=review
                )
            )
        except Exception as exc:  # noqa: BLE001 - the create reports the real error
            self.logger.warning(
                "Could not check Secret access for repository setup: %s",
                type(exc).__name__,
            )
            return True
        return answer.status.allowed is not False

    @staticmethod
    def _describe_setup_error(exc: Exception) -> str:
        """The API server's own reason, without response headers."""
        if not isinstance(exc, ApiException):
            return f"{type(exc).__name__}: {str(exc)[:300]}"
        message = ""
        try:
            message = str(json.loads(exc.body or "{}").get("message") or "")
        except (AttributeError, TypeError, ValueError):
            pass
        detail = f"HTTP {exc.status} {exc.reason or ''}".strip()
        return f"{detail}: {message[:300]}" if message else detail

    async def _deliver_repository_setup(
        self, name: str, encoded_setup: str, *, secret_name: str
    ) -> None:
        """Attach the compressed setup Secret to this Job's garbage collection.

        Args:
            name: The created Job's name.
            encoded_setup: Base64 gzip setup document.
            secret_name: The launch-unique Secret name the pod volume mounts.
        """
        # The pod waits for its Secret. Creating it after the Job lets the
        # API server attach an owner, so TTL cleanup also removes credentials.
        owner = await self._k8s_batch_api.read_namespaced_job(
            name=name, namespace=self.agent_namespace
        )
        secret = client.V1Secret(
            metadata=client.V1ObjectMeta(
                name=secret_name,
                owner_references=[
                    client.V1OwnerReference(
                        api_version="batch/v1",
                        kind="Job",
                        name=name,
                        uid=owner.metadata.uid,
                    )
                ],
            ),
            data={SETUP_FILENAME: encoded_setup},
        )
        await self._k8s_core_api.create_namespaced_secret(
            namespace=self.agent_namespace, body=secret
        )

    async def _create_kubernetes_job(
        self, job: Any, *, job_name: str, execution_id: str
    ) -> str:
        """Create the agent Job, tolerating conflicts and API-server blips.

        Two failure shapes must not kill a flow execution:

        * **409 AlreadyExists.** Either another actor already created the Job
          for this exact session (a duplicate dispatch, a worker reclaiming a
          lease) — in which case the existing Job IS our agent and is adopted
          instead of started twice — or a Job of the same name from an
          earlier, already-finished session is still lingering inside its
          TTL, in which case it is deleted (background propagation, so its
          pods go with it) and the name reused.
        * **429 / 5xx from the API server.** A transient control-plane
          failure; retried with jittered backoff.

        Anything else (403, invalid manifest, quota) is terminal and raised
        immediately — retrying it only delays a failure the user must see.

        Args:
            job: The V1Job body to create.
            job_name: Name on the body, used for conflict resolution.
            execution_id: Owning flow execution (for logs and the ownership
                check on an existing Job).

        Returns:
            The Job name (the agent session reference).

        Raises:
            AgentStartError: When the Job could not be created within the
                configured attempts, or the failure was terminal.
        """
        max_attempts = max(1, int(settings.agent_job_create_max_attempts))
        last_error: Optional[ApiException] = None

        for attempt in range(max_attempts):
            try:
                if self.check_launch_claim:
                    self.check_launch_claim()
                await self._k8s_batch_api.create_namespaced_job(
                    namespace=self.agent_namespace, body=job
                )
                self.logger.info(
                    f"Started Kubernetes Job {job_name} in namespace "
                    f"{self.agent_namespace} for execution {execution_id}"
                )
                return job_name
            except ApiException as e:
                last_error = e
                # Whether a create can still follow this attempt. Everything
                # that is only a *precondition* for another create - deleting
                # a finished leftover to free its name - is gated on it: with
                # AGENT_JOB_CREATE_MAX_ATTEMPTS=1 nothing would recreate the
                # Job, so deleting would throw away the leftover's logs and
                # still fail the run. Adoption is not gated: it returns a
                # started agent without needing another attempt.
                can_retry = attempt < max_attempts - 1
                if e.status == 409:
                    adopted = await self._resolve_job_name_conflict(
                        job_name=job_name,
                        execution_id=execution_id,
                        may_delete=can_retry,
                    )
                    if adopted:
                        self.logger.warning(
                            f"Adopted pre-existing Kubernetes Job {job_name} for "
                            f"execution {execution_id} instead of starting a "
                            "duplicate agent"
                        )
                        return job_name
                elif not self._is_retryable_job_api_error(e):
                    self.logger.error(
                        "Failed to create Kubernetes Job: execution_id=%s status=%s error_type=%s",
                        execution_id,
                        e.status,
                        type(e).__name__,
                    )
                    raise AgentStartError(
                        f"Failed to start agent Job: {e}",
                        category=FAILURE_CATEGORY_RUNNER_ERROR,
                    ) from e

                if not can_retry:
                    break

                delay = _job_create_retry_delay_seconds(attempt)
                self.logger.warning(
                    "Retrying Kubernetes Job creation for execution %s after HTTP %s (attempt %s/%s, delay=%.2fs)",
                    execution_id,
                    e.status,
                    attempt + 1,
                    max_attempts,
                    delay,
                )
                await _sleep_before_job_create_retry(delay)

        assert last_error is not None
        self.logger.error(
            "Kubernetes job creation failed: execution_id=%s attempts=%s status=%s error_type=%s",
            execution_id,
            max_attempts,
            last_error.status,
            type(last_error).__name__,
        )
        raise AgentStartError(
            f"Failed to start agent Job: {last_error}",
            category=(
                FAILURE_CATEGORY_RUNNER_CONFLICT
                if last_error.status == 409
                else FAILURE_CATEGORY_RUNNER_ERROR
            ),
        ) from last_error

    @staticmethod
    def _is_retryable_job_api_error(error: "ApiException") -> bool:
        """Whether a Job-create API error is worth another attempt."""
        status = getattr(error, "status", None)
        try:
            status = int(status)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return False
        return status == 429 or 500 <= status < 600

    async def _resolve_job_name_conflict(
        self, *, job_name: str, execution_id: str, may_delete: bool = True
    ) -> bool:
        """Adopt or clear the Job that owns a conflicting name.

        Args:
            job_name: Name that came back 409 AlreadyExists.
            execution_id: Execution the caller is starting.
            may_delete: Whether a finished leftover may be deleted to free
                its name. False when no create attempt remains, in which case
                the leftover (and its logs) is left in place: deleting it
                would help nobody and destroy the evidence.

        Returns:
            True when the existing Job is a live agent for this execution and
            was adopted (the caller must NOT create anything). False when the
            name was freed (or the Job vanished) and creation should be
            retried, and when a leftover was deliberately left in place.

        Raises:
            AgentStartError: When the conflicting Job does not provably
                belong to this execution. Deleting or adopting it would
                corrupt an unrelated run, so this fails loudly instead.
        """
        try:
            existing = await self._k8s_batch_api.read_namespaced_job(
                name=job_name, namespace=self.agent_namespace
            )
        except ApiException as read_error:
            if read_error.status == 404:
                # Raced with the owner's own cleanup: the name is free again.
                return False
            self.logger.warning(
                f"Could not read conflicting Job {job_name}: {type(read_error).__name__}"
            )
            return False

        # Fail closed on ownership: this guard is the only thing standing
        # between a name collision and someone else's agent being adopted or
        # deleted. Every Preloop job-creation path sets the label, so a
        # missing one means the Job is not ours to touch (an operator's, a
        # foreign tool's, or a label stripped after creation) - unknown
        # ownership is treated exactly like foreign ownership.
        labels = getattr(getattr(existing, "metadata", None), "labels", None) or {}
        owner = labels.get("preloop.execution_id")
        if not owner:
            raise AgentStartError(
                f"Failed to start agent Job: name {job_name} is already used by "
                "a Job with no preloop.execution_id label (unknown owner)",
                category=FAILURE_CATEGORY_RUNNER_CONFLICT,
            )
        if str(owner) != str(execution_id):
            raise AgentStartError(
                f"Failed to start agent Job: name {job_name} is already used by "
                f"execution {owner}",
                category=FAILURE_CATEGORY_RUNNER_CONFLICT,
            )

        if self._job_is_live(existing):
            return True

        if not may_delete:
            # Last attempt: nothing would recreate the Job, so deleting the
            # leftover would only cost its logs. Fail on the 409 instead.
            self.logger.warning(
                f"Leaving finished leftover Job {job_name} in place for "
                f"execution {execution_id}: no creation attempt remains "
                "(AGENT_JOB_CREATE_MAX_ATTEMPTS)"
            )
            return False

        self.logger.info(
            f"Deleting finished leftover Job {job_name} so execution "
            f"{execution_id} can reuse the name"
        )
        try:
            await self._k8s_batch_api.delete_namespaced_job(
                name=job_name,
                namespace=self.agent_namespace,
                # Background propagation removes the Job's pods with it;
                # without it the orphaned pods keep the name's resources
                # (and their logs) around.
                propagation_policy="Background",
            )
        except ApiException as delete_error:
            if delete_error.status != 404:
                self.logger.warning(
                    f"Could not delete leftover Job {job_name}: {type(delete_error).__name__}"
                )
                return False

        await self._wait_for_job_deletion(job_name)
        return False

    @staticmethod
    def _job_is_live(job: Any) -> bool:
        """Whether a Job still has (or may still get) a running pod."""
        status = getattr(job, "status", None)
        if status is None:
            # No status yet means the Job was only just created.
            return True
        if getattr(status, "active", None):
            return True
        if getattr(status, "succeeded", None) or getattr(status, "failed", None):
            return False
        # Created but not yet scheduled: no counters, no completion time.
        return getattr(status, "completion_time", None) is None

    async def _wait_for_job_deletion(self, job_name: str) -> None:
        """Poll until a deleted Job is gone, bounded by a hard deadline."""
        waited = 0.0
        while waited < _JOB_DELETE_MAX_WAIT_SECONDS:
            try:
                await self._k8s_batch_api.read_namespaced_job(
                    name=job_name, namespace=self.agent_namespace
                )
            except ApiException as e:
                if e.status == 404:
                    return
            await _sleep_before_job_create_retry(_JOB_DELETE_POLL_INTERVAL_SECONDS)
            waited += _JOB_DELETE_POLL_INTERVAL_SECONDS
        self.logger.warning(
            f"Leftover Job {job_name} still present after "
            f"{_JOB_DELETE_MAX_WAIT_SECONDS}s; retrying creation anyway"
        )

    async def get_status(self, session_reference: str) -> AgentStatus:
        """
        Get the status of a container and note once the agent has started.

        Args:
            session_reference: Container ID or Job name

        Returns:
            Agent status
        """
        status = await self._read_status(session_reference)
        if self.start_observed is not True:
            self.start_observed = await self._container_started(
                session_reference, status
            )
        return status

    async def _container_started(
        self, session_reference: str, status: AgentStatus
    ) -> bool | None:
        """Decide from one status read whether the agent container started.

        A Kubernetes Job reads as RUNNING as soon as its image is ready, while
        the container may still be waiting in ContainerCreating, so the pod's
        own container state decides there.

        Args:
            session_reference: Container ID or Job name.
            status: The status just read for it.

        Returns:
            True when it started, False when it has not, None when this read
            cannot tell.
        """
        if status == AgentStatus.STARTING:
            return False
        if status == AgentStatus.SUCCEEDED or not self.use_kubernetes:
            return True
        if status != AgentStatus.RUNNING:
            return None
        if next_kubeconfig() and self._k8s_bound_job != session_reference:
            # The status could not be read either; see _get_kubernetes_status.
            return None
        try:
            pods = await self._k8s_core_api.list_namespaced_pod(
                namespace=self.agent_namespace,
                label_selector=f"job-name={session_reference}",
            )
        except ApiException:
            return None
        for pod in pods.items:
            for item in pod.status.container_statuses or []:
                if item.name == "agent" and (
                    item.state.running or item.state.terminated
                ):
                    return True
        return False

    async def _read_status(self, session_reference: str) -> AgentStatus:
        """Read the runtime's current status for a container or Job."""
        if self.use_kubernetes:
            return await self._get_kubernetes_status(session_reference)

        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(session_reference)
            info = await container.show()

            state = info["State"]
            if state["Running"]:
                return AgentStatus.RUNNING
            elif state["Status"] == "created":
                return AgentStatus.STARTING
            elif state["Status"] == "exited":
                if state["ExitCode"] == 0:
                    return AgentStatus.SUCCEEDED
                else:
                    return AgentStatus.FAILED
            else:
                return AgentStatus.STOPPED

        except DockerError as e:
            self.logger.error(
                f"Failed to get status for container {session_reference}: {type(e).__name__}"
            )
            return AgentStatus.FAILED

    async def _kubernetes_pull_status(self, job_name: str) -> AgentStatus:
        """Observe the kubelet's agent-image pull while the pod is pending."""
        if self._agent_image_ready or self.pull_progress is None:
            return AgentStatus.RUNNING
        pods = await self._k8s_core_api.list_namespaced_pod(
            namespace=self.agent_namespace, label_selector=f"job-name={job_name}"
        )
        for pod in pods.items:
            states = pod.status.container_statuses or []
            agent = next((item for item in states if item.name == "agent"), None)
            if agent and (agent.state.running or agent.state.terminated):
                self._agent_image_ready = True
                self.pull_wait_reason = None
                return AgentStatus.RUNNING
            waiting = agent.state.waiting if agent else None
            reason = getattr(waiting, "reason", None)
            try:
                events = await self._k8s_core_api.list_namespaced_event(
                    namespace=self.agent_namespace,
                    field_selector=f"involvedObject.uid={pod.metadata.uid}",
                )
            except ApiException as exc:
                if exc.status != 403:
                    raise
                # External kubeconfigs may grant only pod status access.
                events = None
            agent_events = [
                event
                for event in (events.items if events else [])
                if event.involved_object.field_path == "spec.containers{agent}"
            ]
            if any(event.reason == "Pulled" for event in agent_events):
                self._agent_image_ready = True
                self.pull_wait_reason = None
                return AgentStatus.RUNNING
            starts = [
                event.first_timestamp or event.event_time
                for event in agent_events
                if event.reason == "Pulling"
            ]
            if not starts and reason not in {
                "ErrImagePull",
                "ImagePullBackOff",
                "InvalidImageName",
            }:
                continue
            start = min(
                (stamp for stamp in starts if stamp), default=pod.status.start_time
            )
            elapsed = (
                max(0, int((datetime.now(timezone.utc) - start).total_seconds()))
                if start
                else 0
            )
            self.pull_wait_reason = self._mask_execution_output(
                scrub_secrets(
                    getattr(waiting, "message", None) or reason or "pulling agent image"
                )
            )
            if elapsed >= self._last_pull_report + 30:
                await self.pull_progress(elapsed)
                self._last_pull_report = elapsed
            limit = image_pull_timeout()
            if reason == "InvalidImageName" or (limit > 0 and elapsed >= limit):
                detail = (
                    f"exceeded {limit}s" if reason != "InvalidImageName" else "failed"
                )
                await self._stop_kubernetes_pod(job_name)
                self._pull_failure = (
                    f"Pulling agent image {detail}: {self.pull_wait_reason}"
                )
                return AgentStatus.FAILED
        return AgentStatus.STARTING

    async def _get_kubernetes_status(self, job_name: str) -> AgentStatus:
        """
        Get status of a Kubernetes Job.

        Args:
            job_name: Name of the Job

        Returns:
            Agent status based on Job/Pod state
        """
        try:
            await self._init_kubernetes_clients(job_name)
        except ExecutionClusterLookupError:
            # Every caller fails the run on FAILED or an exception. A cluster
            # that did not answer says nothing about the run, so keep watching;
            # the run's own deadline still applies.
            return AgentStatus.RUNNING

        try:
            # Get Job status
            job = await self._k8s_batch_api.read_namespaced_job_status(
                name=job_name, namespace=self.agent_namespace
            )

            # Check Job conditions
            if job.status.active and job.status.active > 0:
                return await self._kubernetes_pull_status(job_name)

            if job.status.succeeded and job.status.succeeded > 0:
                return AgentStatus.SUCCEEDED

            if job.status.failed and job.status.failed > 0:
                return AgentStatus.FAILED

            # If no pods have started yet, it's starting
            if (
                not job.status.active
                and not job.status.succeeded
                and not job.status.failed
            ):
                return AgentStatus.STARTING

            return AgentStatus.RUNNING

        except ApiException as e:
            if e.status == 404:
                self.logger.warning(f"Job {job_name} not found")
                return AgentStatus.FAILED
            if next_kubeconfig():
                return self._status_unknown(job_name, e)
            self.logger.error(
                f"Failed to get status for Job {job_name}: {type(e).__name__}"
            )
            return AgentStatus.FAILED
        except (aiohttp.ClientError, OSError) as e:  # OSError covers timeouts
            if not next_kubeconfig():
                raise
            return self._status_unknown(job_name, e)

    def _status_unknown(self, job_name: str, error: Exception) -> AgentStatus:
        """Keep a run going when its cluster stopped answering status reads.

        The Job is looked up again next time, in case the kubeconfig changed.
        """
        self._k8s_bound_job = None
        self.logger.warning(
            "Could not read the status of Job %s on the %s execution cluster: %s",
            job_name,
            self._k8s_cluster,
            type(error).__name__,
        )
        return AgentStatus.RUNNING

    @staticmethod
    def _format_kubernetes_pod_wait_message(pod: Any) -> str:
        """Return a useful message for pods that exist but cannot stream logs yet."""
        pod_name = getattr(getattr(pod, "metadata", None), "name", "unknown")
        phase = getattr(getattr(pod, "status", None), "phase", None) or "unknown"

        status = getattr(pod, "status", None)
        for container_status in getattr(status, "container_statuses", None) or []:
            waiting = getattr(getattr(container_status, "state", None), "waiting", None)
            if waiting:
                reason = getattr(waiting, "reason", None) or "Waiting"
                message = getattr(waiting, "message", None)
                return f"[WARN] Kubernetes pod {pod_name} is {phase}: {reason}" + (
                    f" - {message}" if message else ""
                )

        for condition in getattr(status, "conditions", None) or []:
            if (
                getattr(condition, "type", None) == "PodScheduled"
                and getattr(condition, "status", None) == "False"
            ):
                reason = getattr(condition, "reason", None) or "Unschedulable"
                message = getattr(condition, "message", None)
                return f"[WARN] Kubernetes pod {pod_name} is {phase}: {reason}" + (
                    f" - {message}" if message else ""
                )

        return (
            f"[WARN] Kubernetes pod {pod_name} is {phase}; logs are not available yet"
        )

    async def get_result(self, session_reference: str) -> AgentExecutionResult:
        """
        Get the result of a container execution.

        Args:
            session_reference: Container ID or Job name

        Returns:
            Execution result
        """
        if self._pull_failure:
            return AgentExecutionResult(
                status=AgentStatus.FAILED,
                session_reference=session_reference,
                error_message=self._pull_failure,
            )
        if self.use_kubernetes:
            return await self._get_kubernetes_result(session_reference)

        status = await self.get_status(session_reference)

        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(session_reference)
            info = await container.show()

            # Get exit code
            state = info["State"]
            exit_code = state.get("ExitCode")
            termination = ContainerTermination(
                runtime="docker",
                container_name=(info.get("Name") or "").lstrip("/") or None,
                container_id=info.get("Id") or session_reference,
                exit_code=exit_code,
                reason="OOMKilled" if state.get("OOMKilled") is True else None,
                message=self._mask_execution_output(
                    scrub_secrets(str(state.get("Error") or ""))
                )[:400]
                or None,
                started_at=_termination_timestamp(state.get("StartedAt")),
                finished_at=_termination_timestamp(state.get("FinishedAt")),
                oom_killed=state.get("OOMKilled") is True,
            )

            # Get logs
            logs = await self.get_logs(session_reference, tail=1000)
            output_summary = "\n".join(logs[-50:]) if logs else None

            # Check for error patterns in logs even if exit code is 0
            error_message = None
            logs_text = "\n".join(logs) if logs else ""
            log_failure_reason = self._critical_log_reason(logs_text)
            has_error_pattern = log_failure_reason is not None

            # Override status if we detect errors in logs
            log_failure_override = has_error_pattern and status == AgentStatus.SUCCEEDED
            if has_error_pattern and status == AgentStatus.SUCCEEDED:
                self.logger.warning(
                    f"Container {session_reference[:12]} exited with code 0 but logs contain critical errors. "
                    "Marking as FAILED."
                )
                status = AgentStatus.FAILED
            elif not has_error_pattern and status == AgentStatus.SUCCEEDED:
                # Log when we successfully ignore benign error patterns
                if "error" in logs_text.lower() or "no commits" in logs_text.lower():
                    self.logger.info(
                        f"Container {session_reference[:12]} exited with code 0. "
                        "Logs contain benign messages (e.g., 'no commits'), not marking as failed."
                    )

            failure_analysis = None
            if termination.oom_killed:
                log_failure_override = False
                status = AgentStatus.FAILED
                failure_analysis = _oom_failure_analysis(
                    termination,
                    agent_type=self.agent_type,
                    limit_bytes=(info.get("HostConfig") or {}).get("Memory"),
                )
                error_message = failure_analysis.message
            elif status == AgentStatus.FAILED:
                # Analyse the full logs once and keep the whole verdict:
                # only the message survives into FlowExecution.error_message,
                # so the transient/terminal classification must travel on the
                # result itself for the orchestrator's retry decision.
                failure_analysis = _log_override_analysis(
                    analyze_agent_failure(logs_text),
                    log_failure_reason if log_failure_override else None,
                )
                error_message = (
                    info["State"].get("Error")
                    or failure_analysis.message
                    or f"Container exited with code {exit_code}"
                )

            return AgentExecutionResult(
                status=status,
                session_reference=session_reference,
                output_summary=output_summary,
                error_message=error_message,
                exit_code=exit_code,
                failure_analysis=failure_analysis,
                termination=termination,
                log_failure_override=log_failure_override,
            )

        except DockerError as e:
            self.logger.error(
                f"Failed to get result for container {session_reference}: {type(e).__name__}"
            )
            return AgentExecutionResult(
                status=AgentStatus.FAILED,
                session_reference=session_reference,
                error_message=str(e),
            )

    async def _get_kubernetes_result(self, job_name: str) -> AgentExecutionResult:
        """
        Get the result of a Kubernetes Job execution.

        Args:
            job_name: Name of the Job

        Returns:
            Execution result
        """
        status = await self.get_status(job_name)

        try:
            await self._init_kubernetes_clients(job_name)

            # Get logs from the shared bounded terminal read. A small tail
            # (the pre-wrapper tail=1000) is no longer safe: the server
            # applies tail_lines BEFORE we filter the artifact emission, and
            # a present evidence block can occupy tens of thousands of
            # trailing lines — evicting the success sentinel from any small
            # window. The shared read's bound is derived from the emission
            # byte caps, so after filtering the emission lines out we still
            # hold at least as much real agent output as before the wrapper.
            raw_lines = await self._get_kubernetes_terminal_logs(job_name)
            logs = [
                line
                for line in raw_lines
                if not line.strip().startswith(ARTIFACT_STREAM_LINE_PREFIX)
            ]
            output_summary = "\n".join(logs[-50:]) if logs else None

            # Check for error patterns in logs
            error_message = None
            logs_text = "\n".join(logs) if logs else ""
            log_failure_reason = self._critical_log_reason(logs_text)
            has_error_pattern = log_failure_reason is not None

            # Override status if we detect errors in logs
            log_failure_override = has_error_pattern and status == AgentStatus.SUCCEEDED
            if has_error_pattern and status == AgentStatus.SUCCEEDED:
                self.logger.warning(
                    f"Job {job_name} succeeded but logs contain critical errors. "
                    "Marking as FAILED."
                )
                status = AgentStatus.FAILED
            elif not has_error_pattern and status == AgentStatus.SUCCEEDED:
                # Log when we successfully ignore benign error patterns
                if "error" in logs_text.lower() or "no commits" in logs_text.lower():
                    self.logger.info(
                        f"Job {job_name} succeeded. "
                        "Logs contain benign messages (e.g., 'no commits'), not marking as failed."
                    )

            # Select the newest attempt and the named agent container. Sidecar
            # termination and an older attempt must not supply the agent's cause.
            exit_code = None
            termination = None
            memory_limit = None
            try:
                label_selector = f"job-name={job_name}"
                pods = await self._k8s_core_api.list_namespaced_pod(
                    namespace=self.agent_namespace, label_selector=label_selector
                )
                if pods.items:
                    pod = max(
                        pods.items,
                        key=lambda item: (
                            _termination_timestamp(item.metadata.creation_timestamp)
                            or ""
                        ),
                    )
                    memory_limit = _pod_memory_limit(pod)
                    for container_status in pod.status.container_statuses or []:
                        if container_status.name != "agent":
                            continue
                        terminated = container_status.state.terminated
                        if terminated is not None:
                            exit_code = terminated.exit_code
                            termination = ContainerTermination(
                                runtime="kubernetes",
                                container_name=container_status.name,
                                container_id=container_status.container_id,
                                pod_name=pod.metadata.name,
                                exit_code=exit_code,
                                reason=terminated.reason,
                                message=self._mask_execution_output(
                                    scrub_secrets(terminated.message or "")
                                )[:400]
                                or None,
                                signal=terminated.signal,
                                started_at=_termination_timestamp(
                                    terminated.started_at
                                ),
                                finished_at=_termination_timestamp(
                                    terminated.finished_at
                                ),
                                oom_killed=terminated.reason == "OOMKilled",
                            )
                        break
            except Exception as e:
                self.logger.warning(
                    f"Could not get exit code for Job {job_name}: {type(e).__name__}"
                )

            failure_analysis = None
            if termination is not None and termination.oom_killed:
                log_failure_override = False
                status = AgentStatus.FAILED
                failure_analysis = _oom_failure_analysis(
                    termination,
                    agent_type=self.agent_type,
                    limit_bytes=memory_limit,
                )
                error_message = failure_analysis.message
            elif status == AgentStatus.FAILED:
                # Same as the Docker path: keep the full-log verdict on the
                # result, not just the message.
                failure_analysis = _log_override_analysis(
                    analyze_agent_failure(logs_text),
                    log_failure_reason if log_failure_override else None,
                )
                error_message = failure_analysis.message or (
                    f"Job exited with code {exit_code}"
                    if exit_code is not None
                    else "Job failed"
                )

            return AgentExecutionResult(
                status=status,
                session_reference=job_name,
                output_summary=output_summary,
                error_message=error_message,
                exit_code=exit_code,
                failure_analysis=failure_analysis,
                termination=termination,
                log_failure_override=log_failure_override and exit_code in (None, 0),
            )

        except ApiException as e:
            self.logger.error(
                f"Failed to get result for Job {job_name}: {type(e).__name__}"
            )
            return AgentExecutionResult(
                status=AgentStatus.FAILED,
                session_reference=job_name,
                error_message=str(e),
            )

    # Success sentinel that agents print when completing successfully.
    # Must match FLOW_SUCCESS_SENTINEL in flow_orchestrator.py.
    FLOW_SUCCESS_SENTINEL = "FLOW_EXECUTION_SUCCESS"

    # Marker printed by the agent script before the agent command runs.
    # Must match AGENT_EXEC_START_MARKER in flow_orchestrator.py.
    AGENT_EXEC_START_MARKER = "PRELOOP_AGENT_EXEC_START"

    async def get_result_artifact(
        self, session_reference: str
    ) -> Optional[Dict[str, Any]]:
        """Capture the structured result artifact written by the agent.

        Reads ``RESULT_ARTIFACT_PATH`` (``/workspace/result.json``), preferring
        the separate native candidate bundle for Codex, via the Docker archive
        API. Works for both running and exited containers (containers are
        started with ``AutoRemove: False``).

        Returns the parsed JSON object, a wrapped ``{"error": ...}`` object
        when the file exists but is unusable (invalid JSON, not an object,
        oversized) or the fetch failed in a visible way, or ``None`` when the
        agent wrote no artifact — the normal case for non-eval flows.

        On Kubernetes a completed pod's filesystem is not reachable via the
        API, so the agent script is wrapped to emit the artifact into the pod
        log stream between ``PRELOOP_ARTIFACT_*`` markers; this method parses
        it back out of the logs (see ``K8S_ARTIFACT_WRAPPER_SCRIPT``).
        """
        if self.use_kubernetes:
            return await self._get_kubernetes_result_artifact(session_reference)

        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(session_reference)
            result_limit = MAX_RESULT_ARTIFACT_BYTES
            tar = None
            if self.agent_type == "codex":
                try:
                    tar = await container.get_archive(NATIVE_RESULT_BUNDLE_PATH)
                    result_limit = RESULT_TRANSPORT_MAX_BYTES
                except DockerError as exc:
                    if exc.status != 404:
                        raise
            if tar is None:
                tar = await container.get_archive(RESULT_ARTIFACT_PATH)
        except DockerError as e:
            if e.status == 404:
                # File (or container) not found: the agent did not write a
                # result artifact — the normal case for non-eval flows.
                return None
            # Any other daemon status (500, 429, ...) is an infra failure,
            # not "no artifact". Keep it visible: an eval run whose artifact
            # could not be fetched must not look identical to a run that
            # reported nothing.
            self.logger.warning(
                f"Failed to read result artifact from container {session_reference[:12]}: {type(e).__name__}"
            )
            return {
                "error": "result_artifact_fetch_failed",
                "detail": _exception_message(e)[:500],
                "docker_status": e.status,
            }
        except Exception as e:
            self.logger.warning(
                f"Failed to read result artifact from container {session_reference[:12]}: {type(e).__name__}"
            )
            return None

        try:
            member = next((m for m in tar.getmembers() if m.isfile()), None)
            if member is None:
                return None
            if member.size > result_limit:
                self.logger.warning(
                    f"Result artifact from container {session_reference[:12]} "
                    f"is too large ({member.size} bytes), not persisting content"
                )
                return {
                    "error": "result_artifact_too_large",
                    "size_bytes": member.size,
                    "limit_bytes": result_limit,
                }
            fileobj = tar.extractfile(member)
            if fileobj is None:
                return None
            raw = fileobj.read(result_limit + 1)
        finally:
            tar.close()

        return self._interpret_result_artifact_bytes(raw, session_reference)

    def _interpret_result_artifact_bytes(
        self, raw: bytes, session_reference: str
    ) -> Dict[str, Any]:
        """Parse captured result.json bytes with the shared validation rules.

        Shared by the Docker archive path and the Kubernetes log-channel path
        so both surface identical error objects.
        """
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            self.logger.warning(
                f"Result artifact from {session_reference[:40]} is not valid JSON: {type(e).__name__}"
            )
            return {
                "error": "result_artifact_invalid_json",
                "detail": str(e)[:500],
            }
        from preloop.services.native_result import result_transport_within_limit

        if not result_transport_within_limit(parsed):
            return {
                "error": "result_artifact_too_large",
                "limit_bytes": MAX_RESULT_ARTIFACT_BYTES,
            }
        if not isinstance(parsed, dict):
            return {
                "error": "result_artifact_not_object",
                "detail": f"expected a JSON object, got {type(parsed).__name__}",
            }
        return parsed

    def _guard_launch_payload(
        self,
        *,
        command: Optional[list] = None,
        args: Optional[list] = None,
        env: Optional[Dict[str, Any]] = None,
        what: str,
    ) -> None:
        """Refuse a launch the kernel would reject, before creating anything.

        The runtime's own verdict on an oversized launch is ``exec /bin/bash:
        argument list too long``: it names neither the string that was too
        long, nor its size, nor the limit it crossed, and it arrives as a
        container that never started rather than as an execution error a user
        can read. This runs the same arithmetic the kernel will run, a moment
        earlier, and turns it into an :class:`AgentStartError` carrying
        ``launch_payload_too_large`` and the offending item's name and size.

        Sizes are logged at WARNING whatever the outcome, because "the launch
        is at 92% of the limit" is the signal that precedes the failure and
        nothing else reports it.

        Raises:
            AgentStartError: When one string, or the total, is over budget.
        """
        try:
            if (
                env
                and env.get("PRELOOP_REPOSITORY_COUNT")
                and "repositories" not in what
            ):
                what += f" ({env['PRELOOP_REPOSITORY_COUNT']} repositories)"
            strings = check_launch_payload(
                command=command, args=args, env=env, what=what
            )
        except LaunchPayloadTooLargeError as exc:
            # This diagnostic is built from launch labels and byte counts.
            self.logger.warning("%s", str(exc))
            raise AgentStartError(
                str(exc), category=FAILURE_CATEGORY_LAUNCH_PAYLOAD_TOO_LARGE
            ) from exc
        if not strings:
            return
        biggest = max(strings, key=lambda item: item.size)
        total = sum(item.size for item in strings)
        self.logger.warning(
            "Launch payload for %s: largest execve string %s = %d bytes "
            "(limit %d), total %d bytes (limit %d)",
            what,
            biggest.label,
            biggest.size,
            MAX_LAUNCH_STRING_BYTES,
            total,
            MAX_LAUNCH_TOTAL_BYTES,
        )

    def _guard_docker_launch_payload(
        self, container_config: Dict[str, Any], *, what: str
    ) -> None:
        """Apply :meth:`_guard_launch_payload` to an aiodocker container config.

        Docker's ``Env`` is a list of ``NAME=value`` strings, which is exactly
        the execve form, so it is measured as-is rather than re-joined.

        Every Docker launch passes through here, so this is also where a large
        ``bash -c <script>`` moves into chunked environment variables, as on
        Kubernetes. Inline it would be one execve string over MAX_ARG_STRLEN:
        an implementation flow with the default verification gate generates
        ~140 KiB of shell.
        """
        cmd = container_config.get("Cmd")
        entrypoint = container_config.get("Entrypoint")
        chunked = None
        if isinstance(cmd, list) and len(cmd) >= 2:
            chunked = self._chunk_docker_script_args(list(cmd[-2:]))
            if chunked is not None:
                container_config["Cmd"] = list(cmd[:-2]) + chunked[0]
        elif (
            isinstance(entrypoint, list)
            and entrypoint
            and entrypoint[-1] == "-c"
            and isinstance(cmd, list)
            and len(cmd) == 1
        ):
            # Aider: Entrypoint ["bash", "-c"], Cmd [script].
            chunked = self._chunk_docker_script_args(["-c", cmd[0]])
            if chunked is not None:
                container_config["Cmd"] = [chunked[0][1]]
        if chunked is not None:
            container_config["Env"] = list(container_config.get("Env") or []) + [
                f"{name}={value}" for name, value in chunked[1].items()
            ]
        raw_env = container_config.get("Env") or []
        env: Dict[str, Any] = {}
        for entry in raw_env:
            name, _, value = str(entry).partition("=")
            env[name] = value
        command = list(container_config.get("Entrypoint") or [])
        args = list(container_config.get("Cmd") or [])
        if hasattr(self, "_credential_masker") and command[:2] != ["python3", "-c"]:
            from preloop.agents.credential_bootstrap import bootstrap_source

            invocation = command + args
            if invocation:
                command = ["python3", "-c", bootstrap_source(), "/bin/bash"]
                args = (
                    invocation[1:]
                    if invocation[0] in ("bash", "/bin/bash")
                    else ["-c", shlex.join(invocation)]
                )
                container_config["Entrypoint"] = command
                container_config["Cmd"] = args
        self._guard_launch_payload(
            command=command or None, args=args or None, env=env, what=what
        )

    @staticmethod
    def _chunk_docker_script_args(
        args: Any,
    ) -> Optional[tuple[list, Dict[str, str]]]:
        """Move an oversized ``["-c", script]`` into chunked env variables.

        Returns ``(args, env)`` where ``args`` runs a short loader that
        rebuilds the script at :data:`DOCKER_SCRIPT_PATH` and execs it, or
        None when the script is small enough to stay inline (the common
        case keeps its historic shape).
        """
        if not (
            isinstance(args, list)
            and len(args) == 2
            and args[0] == "-c"
            and isinstance(args[1], str)
            and len(args[1].encode("utf-8")) > DOCKER_INLINE_SCRIPT_MAX_BYTES
        ):
            return None
        script = args[1]
        loader = (
            build_chunk_materialization_shell(
                DOCKER_SCRIPT_ENV_PREFIX,
                script,
                DOCKER_SCRIPT_PATH,
                label="agent script",
            )
            + "\n"
            # Readable by a harness that drops privileges (pi/dsh re-exec the
            # script as uid 10000 through this exported path, since
            # BASH_EXECUTION_STRING is unset once the script runs from a file).
            + f"chmod 0644 {shlex.quote(DOCKER_SCRIPT_PATH)} || exit 1\n"
            + f"export {DOCKER_SCRIPT_PATH_ENV}={shlex.quote(DOCKER_SCRIPT_PATH)}\n"
            + f"exec bash {shlex.quote(DOCKER_SCRIPT_PATH)}\n"
        )
        return ["-c", loader], chunked_env(DOCKER_SCRIPT_ENV_PREFIX, script)

    @staticmethod
    def _wrap_kubernetes_args_for_artifacts(
        args: Any,
    ) -> Optional[tuple[list, str]]:
        """Return wrapped ``(args, inner_script)`` for ``["-c", script]`` args.

        Only the ``bash -c <script>`` shape used by the shell-scripted agents
        (codex, gemini, opencode) is wrapped; anything else is left untouched
        and artifact capture degrades to the pre-wrapper behaviour (None).
        """
        if (
            isinstance(args, list)
            and len(args) == 2
            and args[0] == "-c"
            and isinstance(args[1], str)
        ):
            return ["-c", K8S_ARTIFACT_WRAPPER_SCRIPT], args[1]
        return None

    @staticmethod
    def _extract_artifact_stream(
        lines: list[str], channel: str
    ) -> Optional[Dict[str, Any]]:
        """Extract one artifact channel from pod log lines.

        Returns ``None`` when no BEGIN marker for ``channel`` exists (wrapper
        not applied, or logs rotated away), otherwise a dict with:
        ``status``: present | absent | too_large | error | truncated | corrupt
            | unavailable | skipped | uploaded
        ``size``: declared byte size when the marker carried one
        ``reason``: non-numeric fourth token (for example plaintext_disabled)
        ``data``: decoded payload bytes when status == "present"
        """
        begin_prefix = f"{ARTIFACT_STREAM_LINE_PREFIX}BEGIN {channel}"
        end_line = f"{ARTIFACT_STREAM_LINE_PREFIX}END {channel}"
        b64_prefix = f"{ARTIFACT_STREAM_LINE_PREFIX}B64 "

        begin_idx = None
        for idx in range(len(lines) - 1, -1, -1):
            if lines[idx].strip().startswith(begin_prefix):
                begin_idx = idx
                break
        if begin_idx is None:
            return None

        marker_parts = lines[begin_idx].strip().split()
        # ["PRELOOP_ARTIFACT_BEGIN", channel, status, size_or_reason?]
        status = marker_parts[2] if len(marker_parts) > 2 else "error"
        size: Optional[int] = None
        reason: Optional[str] = None
        if len(marker_parts) > 3:
            try:
                size = int(marker_parts[3])
            except ValueError:
                reason = marker_parts[3]

        chunks: list[str] = []
        terminated = False
        for line in lines[begin_idx + 1 :]:
            stripped = line.strip()
            if stripped == end_line:
                terminated = True
                break
            if stripped.startswith(b64_prefix):
                chunks.append(stripped[len(b64_prefix) :])
        if not terminated:
            return {
                "status": "truncated",
                "size": size,
                "reason": reason,
                "data": None,
            }
        if status != "present":
            return {"status": status, "size": size, "reason": reason, "data": None}
        try:
            data = base64.b64decode("".join(chunks), validate=True)
        except (binascii.Error, ValueError):
            return {"status": "corrupt", "size": size, "reason": reason, "data": None}
        return {"status": "present", "size": size, "reason": reason, "data": data}

    def _evidence_log_plaintext_enabled(self) -> bool:
        """Whether this process may decode artifact bytes from pod logs.

        Direct upload never consults this. The default keeps the legacy
        channel. ``False`` refuses it even when a log line claims ``present``.
        """
        return bool(getattr(settings, "flow_evidence_log_plaintext", True))

    def _plaintext_log_refused(self) -> bool:
        """True when artifact bytes must not be taken from the pod log."""
        if self._direct_evidence:
            return False
        return not self._evidence_log_plaintext_enabled()

    @staticmethod
    def _marker_plaintext_disabled(stream: Optional[Dict[str, Any]]) -> bool:
        """True when a channel marker names the plaintext_disabled reason."""
        if not stream:
            return False
        return stream.get("reason") == "plaintext_disabled"

    async def _get_kubernetes_terminal_logs(self, job_name: str) -> list[str]:
        """Read the tail of a finished Job's pod log once and cache it.

        The terminal path has three log consumers — status summarisation and
        error-pattern scanning (``_get_kubernetes_result``), the ``result``
        artifact channel and the ``evidence`` channel. They all share this
        single bounded read instead of each re-downloading the log.

        ``K8S_TERMINAL_LOG_TAIL_LINES`` is sized so the trailing artifact
        emission is ALWAYS fully inside the window (its payload is byte-capped
        and it is the last thing the wrapper prints), with a generous window
        of real agent output to spare for the status scan. Returns raw lines
        (artifact streams included); callers filter what they don't need.
        """
        cached = self._k8s_terminal_log_cache.get(job_name)
        if cached is not None:
            return cached
        lines = await self._get_kubernetes_logs(
            job_name, tail=K8S_TERMINAL_LOG_TAIL_LINES, include_artifact_streams=True
        )
        if lines:
            # Don't cache empty reads: they can be transient (pod listing
            # hiccup) and each caller degrades gracefully on its own.
            self._k8s_terminal_log_cache[job_name] = lines
        return lines

    async def _get_kubernetes_result_artifact(
        self, job_name: str
    ) -> Optional[Dict[str, Any]]:
        """Capture result.json emitted into the pod log stream on Kubernetes.

        The agent script wrapper emits the artifact between structured marker
        lines right before the container exits (see
        ``K8S_ARTIFACT_WRAPPER_SCRIPT``); this parses the last ``result``
        channel block out of the shared terminal log read.
        """
        try:
            lines = await self._get_kubernetes_terminal_logs(job_name)
        except Exception as e:
            self.logger.warning(
                f"Failed to read logs for result artifact of Job {job_name}: {type(e).__name__}"
            )
            return None

        stream = self._extract_artifact_stream(lines, "result")
        if stream is None:
            # Wrapper not applied (custom runner image / legacy job) or the
            # emission was rotated out of the log — same visibility as before
            # this feature existed.
            self.logger.debug(
                f"No result artifact emission found in logs of Job {job_name}"
            )
            return None
        if self._marker_plaintext_disabled(stream) or self._plaintext_log_refused():
            # Same outcome as a missing result.json: no success, no payload.
            return None
        status = stream["status"]
        if status == "absent":
            return None
        if status == "uploaded":
            # Packed into the durable evidence artifact; orchestrator extracts.
            return None
        if status == "too_large":
            self.logger.warning(
                f"Result artifact from Job {job_name} is too large "
                f"({stream['size']} bytes), not persisting content"
            )
            return {
                "error": "result_artifact_too_large",
                "size_bytes": stream["size"],
                "limit_bytes": MAX_RESULT_ARTIFACT_BYTES,
            }
        if status != "present":
            # truncated / corrupt / error: an eval run whose artifact could
            # not be recovered must not look identical to one that reported
            # nothing.
            self.logger.warning(
                f"Result artifact emission from Job {job_name} is unusable "
                f"(status={status})"
            )
            return {
                "error": "result_artifact_fetch_failed",
                "detail": f"log emission {status}",
            }
        return self._interpret_result_artifact_bytes(stream["data"], job_name)

    def _record_direct_evidence_log_outcome(self, lines: list[str]) -> None:
        """Honor the last ``PRELOOP_EVIDENCE`` line; never decode pack bytes."""
        outcome: Optional[str] = None
        for raw in lines:
            text = raw.strip() if isinstance(raw, str) else str(raw).strip()
            if text.startswith("PRELOOP_EVIDENCE committed "):
                outcome = "uploaded"
            elif text == "PRELOOP_EVIDENCE absent" or text.startswith(
                "PRELOOP_EVIDENCE absent "
            ):
                outcome = "absent"
            elif text.startswith("PRELOOP_EVIDENCE failed"):
                outcome = "failed"
        if outcome == "failed":
            self.evidence_transport_error = "evidence_upload_failed"

    async def get_evidence_archive(self, session_reference: str) -> Optional[bytes]:
        """Capture the evidence pack (``/workspace/evidence``) as tar.gz bytes.

        Docker legacy: fetches the directory through the archive API and
        re-packs it as tar.gz. That copy does not read the log channel, so
        ``FLOW_EVIDENCE_LOG_PLAINTEXT`` does not change it. Docker direct
        upload: the EXIT trap already PUT the pack; logs carry
        ``PRELOOP_EVIDENCE committed|failed|absent`` and this getter returns
        no bytes so the orchestrator does not store a second copy. Kubernetes:
        decodes the base64 emission from the pod log stream (see
        ``K8S_ARTIFACT_WRAPPER_SCRIPT``) unless direct upload is configured
        or plaintext logging is off. In those cases logs carry no evidence
        payload. Plaintext off without a token sets
        ``evidence_transport_error`` to ``plaintext_disabled``.
        """
        if self.use_kubernetes:
            return await self._get_kubernetes_evidence_archive(session_reference)
        return await self._get_docker_evidence_archive(session_reference)

    async def _get_kubernetes_evidence_archive(self, job_name: str) -> Optional[bytes]:
        try:
            lines = await self._get_kubernetes_terminal_logs(job_name)
        except Exception as e:
            self.logger.warning(
                f"Failed to read logs for evidence archive of Job {job_name}: {type(e).__name__}"
            )
            return None
        stream = self._extract_artifact_stream(lines, "evidence")
        if self._marker_plaintext_disabled(stream) or self._plaintext_log_refused():
            self.evidence_transport_error = "plaintext_disabled"
            return None
        if stream is None or stream["status"] == "absent":
            return None
        if stream["status"] == "error":
            self.evidence_transport_error = "evidence_upload_failed"
            return None
        if self._direct_evidence or stream["status"] == "uploaded":
            # Direct path never decodes log bytes, including injected B64.
            return None
        if stream["status"] != "present":
            self.logger.warning(
                f"Evidence archive from Job {job_name} not captured "
                f"(status={stream['status']}, size={stream['size']})"
            )
            return None
        return bytes(stream["data"])

    async def _get_docker_evidence_archive(
        self, session_reference: str
    ) -> Optional[bytes]:
        if self._direct_evidence:
            try:
                lines = await self.get_logs(session_reference)
            except Exception as e:
                self.logger.warning(
                    f"Failed to read logs for evidence archive of container {session_reference[:12]}: {type(e).__name__}"
                )
                return None
            self._record_direct_evidence_log_outcome(lines)
            return None
        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(session_reference)
            tar = await container.get_archive(EVIDENCE_DIR_PATH)
        except DockerError as e:
            if e.status != 404:
                self.logger.warning(
                    f"Failed to read evidence archive from container {session_reference[:12]}: {type(e).__name__}"
                )
            return None
        except Exception as e:
            self.logger.warning(
                f"Failed to read evidence archive from container {session_reference[:12]}: {type(e).__name__}"
            )
            return None

        limit = evidence_capture_max_bytes()
        try:
            total_size = sum(m.size for m in tar.getmembers() if m.isfile())
            if total_size > limit:
                self.logger.warning(
                    f"Evidence pack from container {session_reference[:12]} "
                    f"is too large uncompressed ({total_size} bytes), "
                    "not capturing"
                )
                return None
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as out:
                for member in tar.getmembers():
                    if member.isfile():
                        fileobj = tar.extractfile(member)
                        if fileobj is not None:
                            out.addfile(member, fileobj)
                    elif member.isdir():
                        out.addfile(member)
        finally:
            tar.close()

        data = buffer.getvalue()
        if len(data) > limit:
            self.logger.warning(
                f"Evidence archive from container {session_reference[:12]} "
                f"is too large ({len(data)} bytes), not capturing"
            )
            return None
        return data

    async def _workspace_probe_roots(self, container: Any) -> List[str]:
        """Directories the progress probe should look in (#851).

        ``/workspace`` is always one of them. The container's configured
        working directory is added when it is an absolute path somewhere else,
        which is the case whenever a repository was cloned to an absolute
        ``clone_path``: the agent's real checkout is then outside the
        workspace volume and a probe that only looked at ``/workspace`` would
        report a clean tree for a run that is busy editing.

        Args:
            container: The running container object.

        Returns:
            The roots, ``/workspace`` first, without duplicates.
        """
        roots = ["/workspace"]
        try:
            details = await container.show()
            working_dir = ((details or {}).get("Config") or {}).get("WorkingDir") or ""
        except Exception as e:
            self.logger.debug(
                "Could not read the working directory for the progress probe: %s",
                _exception_message(e),
            )
            return roots
        working_dir = working_dir.strip()
        if (
            working_dir.startswith("/")
            and working_dir != "/"
            and working_dir != "/workspace"
            and not working_dir.startswith("/workspace/")
        ):
            roots.append(working_dir)
        return roots

    async def probe_workspace_changed(self, session_reference: str) -> Optional[bool]:
        """Whether the live checkout holds any work yet (#851).

        "Work" is a tracked or untracked change reported by ``git status
        --porcelain`` in any probed repository, or a commit that is not on any
        remote yet: a run that has already committed has made progress even
        though its tree is clean again.

        The probed roots are ``/workspace`` and the container's own working
        directory, because a repository's ``clone_path`` may be absolute and
        then the checkout the agent edits lives outside ``/workspace``
        entirely. A root that cannot be read answers ``unknown``, so a run
        that works somewhere this probe cannot see is never stopped for it.

        Docker only. A Kubernetes Job's pod is reachable only through the
        websocket exec API, which this executor does not open, so the probe
        returns None there and the guard stays inert rather than stopping
        runs it cannot see (see the PR for #851).

        Args:
            session_reference: The running container id.

        Returns:
            True when the workspace holds work, False when it provably holds
            none, None when the question could not be answered: no
            repository, a git invocation that failed, an exec that failed, or
            a runtime without a live exec channel.
        """
        if self.use_kubernetes:
            return None
        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(session_reference)
            roots = await self._workspace_probe_roots(container)
            exec_handle = await container.exec(
                cmd=["sh", "-c", WORKSPACE_PROGRESS_PROBE_SCRIPT, "sh", *roots],
                stdout=True,
                stderr=False,
            )
            output = ""
            async with exec_handle.start(detach=False) as stream:
                while True:
                    message = await stream.read_out()
                    if message is None:
                        break
                    output += message.data.decode("utf-8", "replace")
                    if len(output) > 4096:
                        break
        except Exception as e:
            self.logger.warning(
                "Workspace progress probe failed in container %s: %s",
                session_reference[:12],
                type(e).__name__,
            )
            return None

        verdict = ""
        for line in output.splitlines():
            stripped = line.strip()
            if stripped.startswith(WORKSPACE_PROBE_MARKER):
                verdict = stripped[len(WORKSPACE_PROBE_MARKER) :].strip()
        if verdict == "dirty":
            return True
        if verdict == "clean":
            return False
        return None

    async def deliver_live_nudge(self, session_reference: str, prompt: str) -> bool:
        """Hand one reminder to the harness session that is still running.

        The prompt is written into the container base64-encoded (no shell
        ever sees its text) and the harness's own resume command is started
        detached, so the orchestrator's poll loop is not blocked for the
        length of a model round trip. The exit code is not collected: this is
        a reminder, and a reminder that fails leaves the run exactly where it
        was, which the guard's grace period then ends.

        Only runtimes whose agent script advertises an in-place resume
        (``supports_inplace_completion_nudge``) define
        :data:`live_nudge_command`; the others return False here and the
        guard gives them the stop without the reminder.

        Args:
            session_reference: The running container id.
            prompt: The reminder text.

        Returns:
            True when the command was started in the container.
        """
        command = getattr(self, "live_nudge_command", None)
        if self.use_kubernetes or not command:
            return False
        encoded = base64.b64encode(prompt.encode("utf-8")).decode("ascii")
        script = (
            f"printf %s '{encoded}' | base64 -d > {LIVE_NUDGE_PROMPT_PATH} && {command}"
        )
        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(session_reference)
            exec_handle = await container.exec(
                cmd=["sh", "-c", script], stdout=True, stderr=True
            )
            await exec_handle.start(detach=True)
        except Exception as e:
            self.logger.warning(
                "Live nudge delivery failed in container %s: %s",
                session_reference[:12],
                type(e).__name__,
            )
            return False
        self.logger.info(
            "Delivered a live no-progress nudge to container %s",
            session_reference[:12],
        )
        return True

    async def get_workspace_snapshot(self, session_reference: str) -> Optional[bytes]:
        """Capture ``/workspace`` as a size-capped tar.gz for later restore.

        Runs on every terminal path, success or failure, so an execution that
        died before its push still leaves the commits somewhere recoverable
        (issue #386). Docker: a short-lived helper container mounts the
        execution's workspace volume and builds the archive there, so the cap
        is enforced before any bytes cross the Docker API. Kubernetes: the
        archive is decoded from the artifact log channel written by
        ``K8S_ARTIFACT_WRAPPER_SCRIPT``.

        Best effort: returns ``None`` when there is nothing to capture, when
        the workspace exceeds ``WORKSPACE_SNAPSHOT_MAX_BYTES``, or on any
        error (all logged).
        """
        if self._direct_checkpoints:
            return None
        limit = int(getattr(settings, "workspace_snapshot_max_bytes", 0) or 0)
        if limit <= 0:
            self.logger.info(
                "Workspace snapshot disabled (workspace_snapshot_max_bytes=%s)",
                limit,
            )
            return None
        if self.use_kubernetes:
            return await self._get_kubernetes_workspace_snapshot(session_reference)
        return await self._get_docker_workspace_snapshot(session_reference, limit)

    async def _get_kubernetes_workspace_snapshot(
        self, job_name: str
    ) -> Optional[bytes]:
        try:
            lines = await self._get_kubernetes_terminal_logs(job_name)
        except Exception as e:
            self.logger.warning(
                f"Failed to read logs for workspace snapshot of Job {job_name}: {type(e).__name__}"
            )
            return None
        stream = self._extract_artifact_stream(lines, "workspace")
        if stream is not None and (
            self._marker_plaintext_disabled(stream)
            or not self._evidence_log_plaintext_enabled()
        ):
            self.logger.info(
                f"Workspace snapshot from Job {job_name} skipped "
                "(plaintext log channel disabled)"
            )
            return None
        if stream is None or stream["status"] == "absent":
            self.logger.info(
                f"No workspace snapshot emitted by Job {job_name} "
                "(too large for the log channel, or wrapper not applied)"
            )
            return None
        if stream["status"] != "present":
            self.logger.warning(
                f"Workspace snapshot from Job {job_name} not captured "
                f"(status={stream['status']}, size={stream['size']})"
            )
            return None
        return bytes(stream["data"])

    async def _get_docker_workspace_snapshot(
        self, session_reference: str, limit: int
    ) -> Optional[bytes]:
        """Build and fetch the snapshot through a helper container.

        The agent container has already exited, so its filesystem cannot run
        `tar`; the workspace itself lives on the named volume
        ``agent-workspace-<execution_id>`` which outlives it. A helper
        container from the same image mounts that volume, writes the capped
        archive to its own /tmp, and is removed afterwards.
        """
        docker = None
        helper = None
        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(session_reference)
            info = await container.show()
            labels = (info.get("Config") or {}).get("Labels") or {}
            execution_id = labels.get("preloop.execution_id")
            if not execution_id:
                self.logger.warning(
                    f"Container {session_reference[:12]} has no execution label; "
                    "cannot locate its workspace volume"
                )
                return None
            volume_name = workspace_volume_name(execution_id)
            snapshot_shell = build_workspace_snapshot_shell(max_bytes=limit)
            helper = await docker.containers.create(
                config={
                    "Image": self.image,
                    "Entrypoint": ["/bin/sh", "-c"],
                    "Cmd": [snapshot_shell],
                    "Labels": {
                        "preloop.execution_id": execution_id,
                        "preloop.role": "workspace-snapshot",
                    },
                    "HostConfig": {
                        "AutoRemove": False,
                        "NetworkMode": "none",
                        "Binds": [f"{volume_name}:/workspace:rw"],
                    },
                }
            )
            await helper.start()
            await helper.wait()
            tar = await helper.get_archive(WORKSPACE_SNAPSHOT_PATH)
        except DockerError as e:
            if e.status != 404:
                self.logger.warning(
                    f"Failed to build workspace snapshot for container {session_reference[:12]}: {type(e).__name__}"
                )
            else:
                self.logger.info(
                    f"No workspace snapshot produced for container "
                    f"{session_reference[:12]} (nothing to capture or over cap)"
                )
            return None
        except Exception as e:
            self.logger.warning(
                f"Failed to build workspace snapshot for container {session_reference[:12]}: {type(e).__name__}"
            )
            return None
        finally:
            if helper is not None:
                try:
                    await helper.delete(force=True)
                except Exception as cleanup_error:
                    self.logger.debug(
                        f"Failed to remove workspace snapshot helper: "
                        f"{_exception_message(cleanup_error)}"
                    )

        try:
            data = None
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                fileobj = tar.extractfile(member)
                if fileobj is not None:
                    data = fileobj.read()
                    break
        finally:
            tar.close()

        if not data:
            return None
        if len(data) > limit:
            self.logger.warning(
                f"Workspace snapshot for container {session_reference[:12]} "
                f"is too large ({len(data)} bytes > {limit}), not capturing"
            )
            return None
        return data

    def _detect_error_in_logs(self, logs_text: str) -> bool:
        """Whether the logs hold a critical error (see ``_critical_log_reason``).

        Args:
            logs_text: Full log text

        Returns:
            True if critical error patterns detected, False otherwise
        """
        return self._critical_log_reason(logs_text) is not None

    def _critical_log_reason(self, logs_text: str) -> Optional[str]:
        """
        Detect if logs contain critical error patterns that indicate failure.

        This is a safety net for cases where the container exits with code 0
        but logs contain system-level errors (e.g. API auth failures, unhandled
        exceptions).  It does NOT determine success — that is solely based on
        the container exit code.

        The success sentinel is checked only in the portion of logs AFTER
        the AGENT_EXEC_START_MARKER to avoid false positives from prompt echo.

        Args:
            logs_text: Full log text

        Returns:
            A sentence naming the matched pattern when the logs hold a
            critical error, otherwise None. The sentence is what the
            execution reports, so it names the rule, never a raw log line.
        """
        logs_text = runtime_log_text(logs_text)
        # Extract only the agent output (after the exec start marker)
        # to avoid false positives from prompt echo in init commands.
        agent_output = logs_text
        marker_idx = logs_text.find(self.AGENT_EXEC_START_MARKER)
        if marker_idx >= 0:
            agent_output = logs_text[marker_idx + len(self.AGENT_EXEC_START_MARKER) :]
            self.logger.info(
                f"[Sentinel] Exec start marker found at char {marker_idx}, "
                f"checking sentinel in {len(agent_output)} chars of agent output"
            )
        else:
            self.logger.warning(
                "[Sentinel] Exec start marker NOT found in logs — "
                "sentinel check will scan full log output"
            )

        # If the agent printed the success sentinel on its own line
        # (post-exec-marker), trust that it succeeded.
        sentinel_in_agent_output = any(
            line.strip() == self.FLOW_SUCCESS_SENTINEL
            for line in agent_output.splitlines()
        )
        # Also check if sentinel appears in the pre-marker section (prompt echo)
        sentinel_in_prompt = False
        if marker_idx >= 0:
            sentinel_in_prompt = any(
                line.strip() == self.FLOW_SUCCESS_SENTINEL
                for line in logs_text[:marker_idx].splitlines()
            )
            if sentinel_in_prompt:
                self.logger.info(
                    "[Sentinel] Sentinel also found in pre-marker output (prompt echo) — ignored"
                )

        if sentinel_in_agent_output:
            self.logger.info(
                "[Sentinel] Success sentinel found in agent output — "
                "treating as successful execution"
            )
            return None

        logs_lower = logs_text.lower()

        # Critical error patterns that always indicate failure
        # These are system-level errors, not user code output
        critical_error_patterns = [
            "litellm.badrequesterror",
            "litellm.authenticationerror",
            "litellm.ratelimiterror",
            "openaiexception",
            "anthropicexception",
            "traceback (most recent call last)",
            "fatal error",
            "critical:",
            "agent execution failed",
            "unhandled exception",
        ]

        for pattern in critical_error_patterns:
            if pattern in logs_lower:
                self.logger.info(
                    f"Critical error pattern '{pattern}' found in logs - "
                    "treating as failed execution"
                )
                line = next(
                    (
                        candidate.strip()
                        for candidate in logs_text.splitlines()
                        if pattern in candidate.lower()
                    ),
                    "",
                )
                detail = self._mask_execution_output(scrub_secrets(line))[:300]
                return (
                    "The agent exited cleanly, but its output contained the "
                    f"critical error marker {pattern!r}"
                    + (f": {detail}" if detail else ".")
                )

        # Heuristic: multiple "ERROR:" lines without benign context

        # Benign patterns - these are informational messages that might contain
        # "error" but don't indicate actual failure
        benign_patterns = [
            "no commits",
            "skipping push",
            "nothing to commit",
            "no changes",
            "up to date",
            "up-to-date",
            "already up to date",
            "everything up-to-date",
            "failed to create pr (may already exist)",
            "failed to create mr (may already exist)",
        ]

        # Check for "ERROR:" but filter out benign cases
        if "error:" in logs_lower:
            # Count occurrences to filter out single informational errors
            error_count = logs_lower.count("error:")

            # Check if any benign pattern is present in the logs
            # If a benign pattern exists, we're more lenient with error count threshold
            contains_benign_pattern = any(
                pattern in logs_lower for pattern in benign_patterns
            )

            # Multiple errors without any benign patterns suggest real failure
            if error_count >= 3 and not contains_benign_pattern:
                self.logger.info(
                    f"Heuristic detection: {error_count} 'error:' occurrences found "
                    "without benign patterns - treating as failed execution"
                )
                return (
                    "The agent exited cleanly, but its own output contained "
                    f"{error_count} 'error:' lines."
                )

        return None

    def _extract_error_from_logs(self, logs_text: str) -> str:
        """
        Extract a human-actionable error message from logs.

        Delegates to :func:`analyze_agent_failure`, which looks for the
        *meaningful* failure signal (an upstream provider status and the
        agent's own exhausted retry loop) anywhere in the log, rather than
        returning whatever the last error-shaped line happened to be. The tail
        of a failed run is usually a stack trace or a stringified error object
        (``[object Object]``), which names no cause.

        Message-only view: ``get_result`` calls :func:`analyze_agent_failure`
        directly so the full classification (``transient`` verdict, evidence)
        can travel on the ``AgentExecutionResult``.

        Args:
            logs_text: Full log text

        Returns:
            Extracted error message or empty string
        """
        return analyze_agent_failure(logs_text).message

    async def is_stopped(self, session_reference: str) -> bool:
        """Verify actual runtime termination after a stop request.

        Status classifiers can return FAILED on lookup errors. They are not
        termination evidence. Kubernetes foreground deletion is confirmed only
        once both the Job and its Pods are authoritatively absent.
        """
        if self.use_kubernetes:
            await self._init_kubernetes_clients(session_reference)
            try:
                await self._k8s_batch_api.read_namespaced_job_status(
                    name=session_reference,
                    namespace=self.agent_namespace,
                )
                return False
            except ApiException as exc:
                if exc.status != 404:
                    raise
            pods = await self._k8s_core_api.list_namespaced_pod(
                namespace=self.agent_namespace,
                label_selector=f"job-name={session_reference}",
            )
            return len(pods.items) == 0
        docker = await self._get_docker_client()
        try:
            container = await docker.containers.get(session_reference)
            state = (await container.show())["State"]
        except DockerError as exc:
            # A container that no longer exists is not running.
            if getattr(exc, "status", None) == 404:
                return True
            raise
        return state.get("Running") is False and state.get("Status") in {
            "exited",
            "dead",
        }

    async def stop(self, session_reference: str) -> None:
        """
        Stop a running container.

        Args:
            session_reference: Container ID
        """
        if self.use_kubernetes:
            await self._stop_kubernetes_pod(session_reference)
            return

        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(session_reference)

            self.logger.info(f"Stopping container {session_reference[:12]}")
            await container.stop(t=30)  # 30 second grace period

            # Remove from tracking
            if session_reference in self._containers:
                del self._containers[session_reference]

        except DockerError as e:
            self.logger.error(
                f"Failed to stop container {session_reference}: {type(e).__name__}"
            )
            raise

    @property
    def park_checkpoint_grace_seconds(self) -> Optional[float]:
        """How long after ``stop`` this run may still be saving its checkpoint.

        Returns:
            None when the control plane captures the workspace itself. Zero on
            Docker, where ``stop`` returns after the container has exited. On
            Kubernetes the delete call returns at once and the pod saves its
            checkpoint inside its termination grace period.
        """
        if not self._direct_checkpoints:
            return None
        return KUBERNETES_STOP_GRACE_SECONDS if self.use_kubernetes else 0.0

    async def _stop_kubernetes_pod(self, job_name: str) -> None:
        """
        Stop a Kubernetes Job by deleting it.

        Args:
            job_name: Name of the Job to delete
        """
        await self._init_kubernetes_clients(job_name)

        try:
            self.logger.info(f"Deleting Kubernetes Job {job_name}")

            # Delete the Job (this will also delete associated Pods)
            await self._k8s_batch_api.delete_namespaced_job(
                name=job_name,
                namespace=self.agent_namespace,
                propagation_policy="Foreground",  # Delete pods before deleting the job
            )

            self.logger.info(f"Successfully deleted Job {job_name}")

        except ApiException as e:
            if e.status == 404:
                self.logger.warning(f"Job {job_name} not found, already deleted")
            else:
                self.logger.error(
                    f"Failed to delete Job {job_name}: {type(e).__name__}"
                )
                raise

    async def get_logs(
        self, session_reference: str, tail: int | None = None
    ) -> list[str]:
        """
        Get logs from a container (batch mode).

        Output is scrubbed of known credential formats before it is returned,
        because every consumer of this method either persists the lines or
        shows them to a user (issue #173).

        Args:
            session_reference: Container ID or Job name
            tail: Number of recent log lines, or None for all logs

        Returns:
            List of log lines, with secrets redacted
        """
        if self.use_kubernetes:
            return self._clean_lines(
                await self._get_kubernetes_logs(session_reference, tail)
            )

        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(session_reference)

            async def fetch(count: int | None = None) -> list[str]:
                limit = {} if count is None else {"tail": count}
                logs = await container.log(
                    stdout=True, stderr=True, timestamps=True, **limit
                )
                # Handle both bytes and str (aiodocker API can return either)
                return [
                    line.decode("utf-8", errors="replace")
                    if isinstance(line, bytes)
                    else line
                    for line in logs
                ]

            if tail is not None:
                return self._clean_lines(await read_tail(fetch, tail))
            stamped = StampedLines()
            return self._clean_lines([stamped.read(line) for line in await fetch()])

        except DockerError as e:
            self.logger.error(
                f"Failed to get logs for container {session_reference}: {type(e).__name__}"
            )
            return []

    def _clean_lines(self, lines: list[str]) -> list[str]:
        """Scrub and mask lines, keeping each one's time and identity."""
        return [
            map_line(
                line,
                lambda text: self._mask_execution_output(scrub_secrets(text) or ""),
            )
            for line in lines
        ]

    def _mask_execution_output(self, value: Any) -> Any:
        """Mask this adapter's captured text before parsing or forwarding."""
        from preloop.utils.execution_credentials import CredentialMasker

        return getattr(self, "_credential_masker", CredentialMasker()).mask(value)

    async def stream_logs(self, session_reference: str):
        """
        Stream logs from a container in real-time.

        Lines are scrubbed of known credential formats before they are yielded,
        so neither the persisted execution log nor the live console feed can
        carry a token (issue #173).

        Args:
            session_reference: Container ID or Job name

        Yields:
            Log lines as they are produced, with secrets redacted
        """
        if self.use_kubernetes:
            source = self._stream_kubernetes_logs(session_reference)
        else:
            source = self._stream_docker_logs(session_reference)
        async for line in source:
            yield self._clean_lines([line])[0]

    async def _stream_docker_logs(self, container_id: str):
        """
        Stream logs from a Docker container.

        Args:
            container_id: Container ID

        Yields:
            Log lines in real-time
        """
        self.logger.info(
            f"Starting Docker log stream for container {container_id[:12]}"
        )
        line_count = 0

        try:
            docker = await self._get_docker_client()
            container = await docker.containers.get(container_id)

            self.logger.info(
                f"Got container object, starting log follow for {container_id[:12]}"
            )

            # Stream logs with follow=True
            stamped = StampedLines()
            async for line in container.log(
                stdout=True, stderr=True, follow=True, stream=True, timestamps=True
            ):
                line_count += 1
                # Handle both bytes and str (aiodocker API can return either)
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="replace")
                decoded_line = map_line(stamped.read(line), str.rstrip)

                if decoded_line:  # Skip empty lines
                    yield decoded_line

            self.logger.info(
                f"Docker log stream ended for {container_id[:12]}, total lines: {line_count}"
            )

        except DockerError as e:
            self.logger.error(
                f"Error streaming logs from container {container_id}: {type(e).__name__}"
            )
            yield f"[ERROR] Failed to stream logs: {e}"
        except Exception as e:
            error_message = _exception_message(e)
            self.logger.error(
                f"Unexpected error streaming Docker logs for {container_id}: {type(e).__name__}"
            )
            yield f"[ERROR] Unexpected error: {error_message}"

    async def _get_kubernetes_logs(
        self,
        job_name: str,
        tail: int | None = None,
        include_artifact_streams: bool = False,
    ) -> list[str]:
        """
        Get logs from the Pod associated with a Kubernetes Job.

        Args:
            job_name: Name of the Job
            tail: Number of recent log lines, or None for all logs
            include_artifact_streams: Keep the ``PRELOOP_ARTIFACT_*`` emission
                lines (base64 result/evidence blocks). Off by default so
                operator-facing logs and summaries stay readable; only the
                artifact-capture paths turn this on.

        Returns:
            List of log lines
        """
        try:
            await self._init_kubernetes_clients(job_name)

            # List pods for this Job
            label_selector = f"job-name={job_name}"
            pods = await self._k8s_core_api.list_namespaced_pod(
                namespace=self.agent_namespace, label_selector=label_selector
            )

            if not pods.items:
                self.logger.warning(f"No pods found for Job {job_name}")
                return []

            # Get logs from the first pod (Jobs typically have one pod)
            pod_name = pods.items[0].metadata.name
            pod = pods.items[0]
            if getattr(pod.status, "phase", None) == "Pending":
                return [self._pod_wait_line(pod)]

            log_kwargs: dict = {
                "name": pod_name,
                "namespace": self.agent_namespace,
                "_preload_content": False,  # Get raw response
            }
            if not include_artifact_streams:
                log_kwargs["timestamps"] = True

            async def fetch(count: int | None) -> list[str]:
                limit = {} if count is None else {"tail_lines": count}
                logs = await self._k8s_core_api.read_namespaced_pod_log(
                    **log_kwargs, **limit
                )
                log_data = await logs.read()
                log_text = log_data.decode("utf-8", errors="replace").strip()
                return log_text.split("\n") if log_text else []

            if include_artifact_streams:
                return await fetch(tail)
            if tail is not None:
                lines = await read_tail(fetch, tail)
            else:
                stamped = StampedLines()
                lines = [stamped.read(line) for line in await fetch(None)]
            return [
                line
                for line in lines
                if not line.strip().startswith(ARTIFACT_STREAM_LINE_PREFIX)
            ]

        except ApiException as e:
            if e.status == 404:
                self.logger.warning(f"Job or Pod for {job_name} not found")
                return []
            self.logger.error(
                f"Failed to get logs for Job {job_name}: {type(e).__name__}"
            )
            return []

    def _pod_wait_line(self, pod: Any) -> LogLine:
        """The one line for a wait, however often it is read."""
        message = self._format_kubernetes_pod_wait_message(pod)
        return LogLine(message, key=f"wait/{message}")

    async def _follow_pod_log(self, pod_name: str, pod: Any):
        """
        Follow the agent container's log until the container has finished.

        A followed log can end while the container still runs: the node can run
        out of file watches, a proxy can close the connection, or the network can
        stop passing data. The server reports none of these as an error, and the
        read of a finished container's log can be cut the same way. So the log is
        opened again until the container has finished and a read brings nothing new.

        Args:
            pod_name: Name of the pod
            pod: The pod as last read, with its container status

        Yields:
            Each log line once, in order
        """
        stamped = StampedLines()
        last: tuple[datetime, int] | None = None
        cut_line: bytes | None = None
        progressed = False
        finished_reads = 0  # Of the finished log, since the last new line
        failures = 0
        delay = 1.0

        def take(raw: bytes) -> LogLine | None:
            """The line of one raw line, or None when it was read before."""
            nonlocal last, progressed
            text = raw.decode("utf-8", errors="replace")
            line = map_line(stamped.read(text), str.rstrip)
            at, place = getattr(line, "at", None), getattr(line, "place", None)
            if at is not None and place is not None:
                if last is not None and (at, place) <= last:
                    return None
                last = (at, place)
                progressed = True
            # Skip empty lines and the artifact emission block (base64
            # result/evidence payload): noise for live viewers. The
            # capture path reads it from the pod log afterwards.
            if not line or line.startswith(ARTIFACT_STREAM_LINE_PREFIX):
                return None
            return line

        while True:
            finished = self._agent_container_finished(pod)
            options: Dict[str, Any] = {}
            if last is not None:
                # The API takes only an age, so ask for a little more and skip it.
                age = (datetime.now(timezone.utc) - last[0]).total_seconds()
                options["since_seconds"] = max(int(age), 0) + LOG_REOPEN_OVERLAP_SECONDS
                stamped = StampedLines()
            progressed = False
            error: Exception | None = None
            unfinished_line: bytes | None = None
            try:
                response = await self._k8s_core_api.read_namespaced_pod_log(
                    name=pod_name,
                    namespace=self.agent_namespace,
                    container="agent",  # The main container, not the init container
                    follow=True,
                    timestamps=True,
                    _preload_content=False,  # Required for streaming
                    # A quiet agent is normal. Silence only means "open it again".
                    _request_timeout=(
                        CLUSTER_LOOKUP_TIMEOUT_SECONDS,
                        LOG_READ_TIMEOUT_SECONDS,
                    ),
                    **options,
                )
                try:
                    async for raw in response.content:
                        if not raw.endswith(b"\n"):
                            # The read may have ended inside this line. Taking it now
                            # would make the next read skip the complete one.
                            unfinished_line = raw
                            break
                        if (line := take(raw)) is not None:
                            yield line
                finally:
                    release = getattr(response, "close", None)
                    if callable(release):
                        closing = release()
                        if inspect.isawaitable(closing):
                            await closing
                if progressed:
                    finished_reads, cut_line = 0, None
                finished_reads += finished
                settled = finished_reads > 1 and unfinished_line == cut_line
                cut_line = max(cut_line or b"", unfinished_line or b"", key=len) or None
                if settled or finished_reads >= LOG_REOPEN_ATTEMPTS:
                    # What is left is a last line that really has no newline.
                    if cut_line and (line := take(cut_line)) is not None:
                        yield line
                    return
            except (ApiException, aiohttp.ClientError, TimeoutError) as e:
                if isinstance(e, ApiException) and e.status == 404 and last is None:
                    raise
                if isinstance(e, ApiException) and e.status == 404:
                    return  # The pod was removed after its log had been read.
                # A running agent may be quiet for as long as it likes. Only the
                # status below tells whether the server still answers.
                if finished or not isinstance(e, TimeoutError):
                    error = e
                self.logger.info(
                    "Log of pod %s interrupted (%s), opening it again",
                    pod_name,
                    type(e).__name__,
                )

            try:
                pod = await self._k8s_core_api.read_namespaced_pod(
                    name=pod_name,
                    namespace=self.agent_namespace,
                    _request_timeout=CLUSTER_LOOKUP_TIMEOUT_SECONDS,
                )
            except (ApiException, aiohttp.ClientError, TimeoutError) as e:
                if isinstance(e, ApiException) and e.status == 404:
                    return
                error = e
            failures = 0 if error is None or progressed else failures + 1
            if error is not None and failures >= LOG_REOPEN_ATTEMPTS:
                raise error
            just_finished = self._agent_container_finished(pod) and not finished
            if error is None and (just_finished or finished_reads == 1):
                continue  # Read what is left, without waiting.
            delay = 1.0 if progressed else min(delay * 2, LOG_REOPEN_MAX_DELAY_SECONDS)
            await asyncio.sleep(delay)

    @staticmethod
    def _agent_container_finished(pod: Any) -> bool:
        """Whether the pod's main container has ended, so its log is complete."""
        statuses = pod.status.container_statuses
        return bool(statuses and statuses[0].state.terminated)

    async def _stream_kubernetes_logs(self, job_name: str):
        """
        Stream logs from a Kubernetes Job's Pod in real-time.

        Args:
            job_name: Name of the Job

        Yields:
            Log lines as they are produced
        """
        try:
            await self._init_kubernetes_clients(job_name)
        except ExecutionClusterLookupError as e:
            yield f"[ERROR] Failed to stream logs: {e.reason}"
            return

        try:
            # Wait for pod to be created (may take time after Job creation + init container)
            label_selector = f"job-name={job_name}"
            pod_name = None

            # Retry for up to 60 seconds to find the pod
            for attempt in range(60):
                pods = await self._k8s_core_api.list_namespaced_pod(
                    namespace=self.agent_namespace, label_selector=label_selector
                )

                if pods.items:
                    pod_name = pods.items[0].metadata.name
                    self.logger.info(f"Found pod {pod_name} for Job {job_name}")
                    break

                if attempt < 59:
                    await asyncio.sleep(1)

            if not pod_name:
                self.logger.warning(
                    f"No pods found for Job {job_name} after 60 seconds"
                )
                yield f"[WARN] No pods found for Job {job_name}"
                return

            # Wait for main container to start (after init container completes)
            # Poll pod status until the main container is running or terminated
            pod = None
            container_ready = False
            for attempt in range(60):
                pod = await self._k8s_core_api.read_namespaced_pod(
                    name=pod_name, namespace=self.agent_namespace
                )

                # Check if pod has container statuses
                if pod.status.container_statuses:
                    container_status = pod.status.container_statuses[0]
                    # Container is running or terminated - logs are available
                    if (
                        container_status.state.running
                        or container_status.state.terminated
                    ):
                        self.logger.info(f"Main container ready for {pod_name}")
                        container_ready = True
                        break

                if attempt < 59:
                    await asyncio.sleep(1)

            if not container_ready:
                if pod is not None:
                    yield self._pod_wait_line(pod)
                else:
                    yield f"[WARN] Kubernetes pod {pod_name} is not ready for log streaming"
                return

            async for line in self._follow_pod_log(pod_name, pod):
                yield line

        except ApiException as e:
            if e.status == 404:
                self.logger.warning(f"Job or Pod for {job_name} not found")
                yield "[WARN] Job or Pod not found"
            else:
                self.logger.error(
                    f"Error streaming logs for Job {job_name}: {type(e).__name__}"
                )
                yield f"[ERROR] Failed to stream logs: {e}"
        except Exception as e:
            error_message = _exception_message(e)
            self.logger.error(
                f"Unexpected error streaming Kubernetes logs for {job_name}: {type(e).__name__}"
            )
            yield f"[ERROR] Unexpected error: {error_message}"

    # Keys under which resolved git secrets are stashed on the execution
    # context, to be turned into container environment variables. Private to
    # this class; nothing outside the agent layer should read them.
    GIT_CREDENTIALS_CONTEXT_KEY = "_git_credentials"
    GIT_API_TOKENS_CONTEXT_KEY = "_git_api_tokens"
    SUBMODULE_ENV_CONTEXT_KEY = "_submodule_env"

    def _register_git_credentials(
        self,
        execution_context: Dict[str, Any],
        credentials: Dict[int, GitCredential],
    ) -> None:
        """Stash resolved git-transport credentials for conversion to env vars."""

        if credentials:
            execution_context[self.GIT_CREDENTIALS_CONTEXT_KEY] = credentials

    def _register_git_api_token(
        self, execution_context: Dict[str, Any], repo_index: int, token: str
    ) -> str:
        """Stash a REST API token for one repository and return its env var name.

        The post-execution PR/MR calls talk to the GitHub/GitLab REST API, not
        to git, so they cannot use the credential helper. They read the token
        from this variable instead of having it baked into the shell script.
        """

        tokens = execution_context.setdefault(self.GIT_API_TOKENS_CONTEXT_KEY, {})
        tokens[repo_index] = token
        return git_token_env_var(repo_index)

    def _git_credential_env(self, execution_context: Dict[str, Any]) -> Dict[str, str]:
        """Return env vars carrying git secrets for this execution.

        Called by every container start path after the init and post-execution
        commands have been built, since that is when secrets are resolved.
        Returns an empty dict when the flow clones nothing or has no token.
        """

        env = {}
        if GUARD_SECRET in execution_context:
            env[GUARD_SECRET] = execution_context[GUARD_SECRET]
        if execution_context.get(SETUP_CONTEXT_KEY):
            return env
        credentials: Dict[int, GitCredential] = (
            execution_context.get(self.GIT_CREDENTIALS_CONTEXT_KEY) or {}
        )
        env.update(execution_context.get("_publication_refresh_env") or {})
        env.update(
            build_credential_env(credentials[index] for index in sorted(credentials))
        )

        env.update(execution_context.get(self.SUBMODULE_ENV_CONTEXT_KEY) or {})

        api_tokens: Dict[int, str] = (
            execution_context.get(self.GIT_API_TOKENS_CONTEXT_KEY) or {}
        )
        for repo_index, token in api_tokens.items():
            env[git_token_env_var(repo_index)] = token

        return env

    def _apply_git_credential_env(
        self, env: Dict[str, str], execution_context: Dict[str, Any]
    ) -> Dict[str, str]:
        """Merge git credential env vars into an agent's environment."""

        if (execution_context.get("git_clone_config") or {}).get(
            "publication_mode"
        ) in {"isolated", "read_only"}:
            if execution_context.get(
                self.GIT_API_TOKENS_CONTEXT_KEY
            ) or execution_context.get("_publication_refresh_env"):
                raise ValueError("Write API tokens cannot enter an isolated agent")
        env.update(execution_context.get("checkpoint_env") or {})
        env.update(execution_context.get("conversation_env") or {})
        env.update(execution_context.get("evidence_env") or {})
        if self.use_kubernetes:
            env["PRELOOP_EVIDENCE_LOG_PLAINTEXT"] = (
                "1" if self._evidence_log_plaintext_enabled() else "0"
            )
        # Workspace seeds travel in the environment, not in the launch
        # command: the command is one execve string capped at MAX_ARG_STRLEN
        # (128 KiB) and shared with the rendered prompt. See
        # preloop/preloop#505 and preloop.utils.workspace_seed.
        env.update(self._workspace_seed_env(execution_context))
        # A baseline resolved from a previous execution travels the same way,
        # split across one variable per base64 chunk because a result envelope
        # does not fit in a single execve string.
        env.update(self._workspace_baseline_env(execution_context))
        if self.environment_profile:
            from preloop.services.flow_environment import profile_env

            env.update(
                profile_env(self.environment_profile, kubernetes=self.use_kubernetes)
            )
        env.update(self._git_credential_env(execution_context))
        if execution_context.get(SETUP_CONTEXT_KEY):
            env["PRELOOP_REPOSITORY_COUNT"] = str(repository_count(execution_context))
        from preloop.utils.execution_credentials import (
            CredentialMasker,
            credential_values,
        )

        self._credential_masker = CredentialMasker.from_values(credential_values(env))
        register = execution_context.get("_register_credentials")
        if register is not None:
            register(env)
        return env

    def _prepare_init_commands(self, execution_context: Dict[str, Any]) -> str:
        """
        Prepare initialization commands (git clone, custom commands).

        Args:
            execution_context: Execution context

        Returns:
            Shell command string to run before agent starts, or empty string if none
        """
        commands = []
        from preloop.services.checkpoint_runtime import checkpoint_shell, evidence_shell

        checkpoint = checkpoint_shell(execution_context)
        if checkpoint:
            commands.append(checkpoint.rstrip())
        evidence = evidence_shell(execution_context)
        if evidence:
            commands.append(evidence.rstrip())

        # Review execution requires a source checkout even if context is altered.
        review_checkout = (
            execution_context.get("read_only_review") is True
            or (execution_context.get("git_clone_config") or {}).get("publication_mode")
            == "read_only"
        )
        if review_checkout and not (
            execution_context.get("git_clone_config") or {}
        ).get("repositories"):
            raise ValueError("Read-only review requires its admitted repository")

        # Prepare git clone command if enabled
        if review_checkout:
            commands.append("echo 'PRELOOP_REVIEW_PHASE clone_started'")
        git_clone_config = execution_context.get("git_clone_config")
        self.logger.info(
            "Git clone configuration: keys=%s", sorted(git_clone_config or {})
        )

        if git_clone_config:
            is_enabled = git_clone_config.get("enabled", False)
            repositories = git_clone_config.get("repositories", [])
            trigger_project_id = execution_context.get("trigger_project_id")

            self.logger.info(
                f"Git clone check: enabled={is_enabled}, "
                f"repositories={len(repositories)}, "
                f"trigger_project_id={trigger_project_id}"
            )

            # Attempt clone if: has repositories OR (enabled AND has trigger project)
            if repositories or (is_enabled and trigger_project_id):
                self.logger.info(
                    f"Attempting git clone with {len(repositories)} repositories "
                    f"(trigger fallback: {not repositories and bool(trigger_project_id)})"
                )
                git_cmd = self._prepare_git_clone_command(execution_context)
                if git_cmd:
                    git_cmd = self._wrap_clone_with_workspace_restore(
                        git_cmd, execution_context
                    )
                    if not is_enabled and not review_checkout:
                        # Kept for flows created through the API with an
                        # explicit list and the flag off. The console clears
                        # the list when it saves cloning disabled, and the
                        # orchestrator no longer adds the trigger repository
                        # to a disabled flow, so only such a list gets here.
                        commands.append(
                            "echo 'Git workspace cloning is off, but this flow "
                            "lists repositories in its git_clone_config; "
                            "cloning them. Remove the list or turn cloning on "
                            "to make this explicit.'"
                        )
                    commands.append(git_cmd)
                    # After the clone-or-restore wrapper, so a restored
                    # workspace (which skips the clone) is covered too.
                    commands.extend(self._evidence_exclude_commands(execution_context))
                    self.logger.info(
                        "Git clone commands added (length=%d)", len(git_cmd)
                    )
                else:
                    self.logger.warning(
                        "Git clone was configured but no commands were generated. "
                        f"Check trigger_project_id={trigger_project_id} and credentials."
                    )
            else:
                self.logger.info(
                    f"Git clone skipped: enabled={is_enabled}, "
                    f"repositories={len(repositories)}, "
                    f"trigger_project_id={trigger_project_id}"
                )
        else:
            self.logger.debug("No git_clone_config in execution context")

        if review_checkout:
            from preloop.services import review_diff

            for name in ("head_sha", "base_sha", "base_ref"):
                commands.append(
                    f"export PRELOOP_REVIEW_{name.upper()}="
                    + shlex.quote(execution_context.get("read_only_" + name) or "")
                )
            diff_script = inspect.getsource(review_diff) + (
                "\nimport sys\nfor line in diff_lines("
                "compute_diff(sys.argv[1], sys.argv[2] or None, sys.argv[3])):\n    print(line)\n"
            )
            commands.append("echo 'PRELOOP_REVIEW_PHASE clone_finished'")
            commands.append(
                "python3 -c "
                + shlex.quote(diff_script)
                + " "
                + shlex.quote(
                    self._primary_workspace_path(execution_context, git_clone_config)
                )
                + " "
                + shlex.quote(execution_context.get("read_only_base_sha") or "")
                + " "
                + shlex.quote(self._read_only_admitted_commit(execution_context))
            )
            commands.append("echo 'PRELOOP_REVIEW_PHASE setup_started'")

        if isinstance(git_clone_config, dict) and git_clone_config.get(
            "create_pull_request"
        ):
            template_root = self._primary_workspace_path(
                execution_context, git_clone_config
            )
            configured = git_clone_config.get("pull_request_template") or ""
            # Repository directories are not provider authority. Resolve the
            # provider from the controller's tracker binding (including
            # self-hosted GitLab), then pass it as data to template discovery.
            repos = git_clone_config.get("repositories") or [{}]
            _, template_provider, _ = self._resolve_repository_token(
                repos[0], execution_context
            )
            if template_provider not in {"github", "gitlab"}:
                template_provider = "github"
            template_script = (
                inspect.getsource(pr_metadata)
                + "\n"
                + (
                    "import sys\n"
                    "root = Path(sys.argv[1])\n"
                    "provider = sys.argv[3]\n"
                    "name, template = repository_template(root, provider=provider, configured=sys.argv[2] or None)\n"
                    "target = Path('/workspace/evidence/pr-template.md')\n"
                    "target.parent.mkdir(parents=True, exist_ok=True)\n"
                    "target.write_text(template, encoding='utf-8')\n"
                    "print('PR template: ' + (name or 'Summary and Testing fallback'))\n"
                )
            )
            commands.append(
                "python3 -c "
                + shlex.quote(template_script)
                + " "
                + shlex.quote(template_root)
                + " "
                + shlex.quote(configured)
                + " "
                + shlex.quote(template_provider)
            )

        # Write the review baseline resolved from a previous execution (or
        # its mismatch marker) before the seeds, so an explicitly seeded
        # file at the same path is written last and wins.
        baseline_cmd = self._prepare_workspace_baseline_commands(execution_context)
        if baseline_cmd:
            commands.append(baseline_cmd)

        # Seed /workspace files declared on the trigger payload. After git
        # clone (whose pre-clone backup would sweep earlier writes away) and
        # before custom commands (which may consume the seeded files).
        seed_cmd = self._prepare_workspace_seed_commands(execution_context)
        if seed_cmd:
            commands.append(seed_cmd)

        # Prepare custom commands if enabled
        custom_commands = execution_context.get("custom_commands")
        if custom_commands and custom_commands.get("enabled"):
            custom_cmds = custom_commands.get("commands", [])
            for cmd in custom_cmds:
                # Sanitize command to prevent shell injection
                # Note: These commands come from admin-only configuration
                commands.append(cmd)

        # Repository setup (dependency install, service bring-up) declared on
        # git_clone_config.setup_commands: after clone/restore, before the
        # agent, output captured to the evidence pack.
        setup_cmd = self._prepare_setup_commands(execution_context)
        if setup_cmd:
            commands.append(setup_cmd)

        if checkpoint:
            commands.append("_preloop_start_checkpoint_loop")
        if review_checkout:
            # Last link of the chain: printed only after the pinned checkout
            # was verified and setup completed. The controller records it as
            # the startup receipt. ``set -e`` does not stop a failed non-final
            # link of an ``&&`` list, so the review fails closed explicitly.
            from preloop.services.read_only_review import read_only_startup_line

            commands.append("echo 'PRELOOP_REVIEW_PHASE setup_finished'")
            commands.append(
                "echo "
                + shlex.quote(
                    read_only_startup_line(
                        self._read_only_admitted_commit(execution_context)
                    )
                )
            )
            return " && ".join(command.rstrip() for command in commands) + " || exit 1"
        # Join all commands with &&
        if commands:
            return " && ".join(command.rstrip() for command in commands)
        return ""

    @staticmethod
    def _read_only_admitted_commit(execution_context: Dict[str, Any]) -> str:
        """The admitted commit a read-only review checkout is pinned to.

        Raises:
            ValueError: When the context does not carry exactly one pinned
                repository.
        """
        config = execution_context.get("git_clone_config") or {}
        repositories = config.get("repositories") or []
        commit = (
            repositories[0].get("commit")
            if len(repositories) == 1 and isinstance(repositories[0], dict)
            else None
        )
        if not isinstance(commit, str) or not commit:
            raise ValueError("Read-only review requires its admitted commit")
        from preloop.services.review_context import require_primary_only

        require_primary_only(config)
        require_primary_only(repositories[0])
        return commit

    @staticmethod
    def _workspace_seed_payload(
        execution_context: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """The trigger payload the seed declaration lives on, if any.

        ``workspace_seed_payload`` resolves the same lookup every other
        reader uses (inside ``payload`` first, then beside it), so a body
        that puts ``workspace_files`` next to ``payload`` seeds the same
        files here that the trigger endpoint validated.
        """
        trigger_data = execution_context.get("trigger_event_data") or {}
        return workspace_seed_payload(trigger_data)

    def _workspace_seed_env(self, execution_context: Dict[str, Any]) -> Dict[str, str]:
        """Per-seed environment variables carrying the base64 contents."""
        return workspace_seed_env_from_payload(
            self._workspace_seed_payload(execution_context)
        )

    def _prepare_workspace_seed_commands(
        self, execution_context: Dict[str, Any]
    ) -> str:
        """Build shell commands writing trigger-payload ``workspace_files``.

        The orchestrator has already validated the declaration (and failed
        the execution otherwise); re-parsing here is a defense-in-depth guard
        that raises rather than materializing an unvalidated path.
        """
        seeds = parse_workspace_files(self._workspace_seed_payload(execution_context))
        if not seeds:
            return ""
        self.logger.info(
            "Seeding %d workspace file(s) from trigger payload: %s",
            len(seeds),
            [seed.path for seed in seeds],
        )
        return build_workspace_seed_shell(seeds)

    @staticmethod
    def _workspace_baseline_delivery(
        execution_context: Dict[str, Any],
    ) -> Optional[BaselineDelivery]:
        """The baseline the orchestrator resolved for this run, if any.

        The orchestrator does the account-scoped read and records the
        outcome on the context; the agent layer only transports it. A
        context without the key (an older execution, a flow that never
        asked for a baseline) delivers nothing.
        """
        declared = execution_context.get("baseline_delivery")
        if not isinstance(declared, dict):
            return None
        return BaselineDelivery.model_validate(declared)

    def _workspace_baseline_env(
        self, execution_context: Dict[str, Any]
    ) -> Dict[str, str]:
        """Environment variables carrying the baseline's base64 chunks."""
        return baseline_env(self._workspace_baseline_delivery(execution_context))

    def _prepare_workspace_baseline_commands(
        self, execution_context: Dict[str, Any]
    ) -> str:
        """Build shell commands writing the baseline or its mismatch marker."""
        delivery = self._workspace_baseline_delivery(execution_context)
        if delivery is None:
            return ""
        if delivery.delivered:
            self.logger.info(
                "Delivering review baseline from execution %s to /workspace/%s",
                delivery.source_execution_id,
                delivery.path,
            )
        else:
            self.logger.info(
                "No review baseline delivered (%s); writing mismatch marker "
                "to /workspace/%s",
                delivery.mismatch_reason,
                delivery.marker_path,
            )
        return build_workspace_baseline_shell(delivery)

    def _prepare_setup_commands(self, execution_context: Dict[str, Any]) -> str:
        """Build the ``git_clone_config.setup_commands`` block, if declared."""

        git_config = execution_context.get("git_clone_config") or {}
        if not isinstance(git_config, dict):
            return ""
        if self.environment_profile:
            from preloop.services.flow_environment import profile_setup_shell

            return profile_setup_shell(
                self.environment_profile,
                kubernetes=self.use_kubernetes,
                working_dir=self._primary_workspace_path(execution_context, git_config),
            )
        setup_commands = git_config.get("setup_commands") or []
        if not isinstance(setup_commands, (list, tuple)):
            self.logger.warning(
                "Ignoring git_clone_config.setup_commands: expected a list, got %s",
                type(setup_commands).__name__,
            )
            return ""
        working_dir = self._primary_workspace_path(execution_context, git_config)
        shell = build_setup_commands_shell(setup_commands, working_dir=working_dir)
        if shell:
            self.logger.info(
                "Prepared %d setup command(s) running in %s",
                len(setup_commands),
                working_dir,
            )
        return shell

    def _primary_workspace_path(
        self, execution_context: Dict[str, Any], git_config: Dict[str, Any]
    ) -> str:
        """Absolute path of the first cloned repository (or /workspace)."""

        repositories = self._resolve_git_clone_repositories(
            execution_context, git_config
        )
        if not repositories:
            return "/workspace"
        return self._resolve_repository_clone_path(repositories[0], 0)

    def _wrap_clone_with_workspace_restore(
        self, clone_command: str, execution_context: Dict[str, Any]
    ) -> str:
        """Skip the clone when a prior workspace was restored into the volume.

        A correlated resume seeds ``/workspace`` from the previous execution's
        snapshot, which keeps commits that were never pushed. In that case the
        repository is already there: compare the remote head without changing
        local commits or dirty files. A never-pushed branch has no remote head.
        The container checks for the restored repository. Direct recovery fails
        explicitly if it is missing; only the legacy path permits a cold clone.
        """

        if not self.workspace_restore_planned(execution_context):
            return clone_command

        git_config = execution_context.get("git_clone_config") or {}
        repo_path = self._primary_workspace_path(execution_context, git_config)
        branch = _validated_git_ref(execution_context.get("_git_source_branch"))
        git_user_name = git_config.get("git_user_name", "Preloop")
        git_user_email = git_config.get("git_user_email", "git@preloop.ai")

        restore_steps = [
            f'echo "Restored workspace found at {repo_path}, skipping git clone"',
            *_git_identity_commands(git_user_name, git_user_email),
            build_credential_setup_shell(),
            f"unset {SUBMODULE_ACCESS_ENV}",
            f"cd {shlex.quote(repo_path)}",
            # The snapshot keeps submodule files but no git configuration, so
            # a fetch must not descend into them.
            "git config fetch.recurseSubmodules false",
        ]
        direct_restore = bool(
            (execution_context.get("checkpoint_env") or {}).get(
                "PRELOOP_CHECKPOINT_GET_TOKEN"
            )
        )
        if direct_restore:
            repositories = self._resolve_git_clone_repositories(
                execution_context, git_config
            )
            # Bindings from issue trackers identify the code-host project rather
            # than carrying a URL. Restore must resolve it exactly as clone does:
            # checkpoint capture intentionally removes the original git config.
            repo_url = self._resolve_repository_clone_url(
                repositories[0] if repositories else {},
                0,
                execution_context,
                execution_context.get("trigger_event_data") or {},
            )
            if repo_url:
                repo_url = strip_url_credentials(repo_url)
                restore_steps.append(
                    f"(git remote add origin {shlex.quote(repo_url)} || git remote set-url origin {shlex.quote(repo_url)})"
                )
            if branch:
                restore_steps.extend(
                    [
                        f"""{{
if [ "$(git symbolic-ref --quiet --short HEAD)" != {shlex.quote(branch)} ]; then
    echo PRELOOP_CHECKPOINT branch_mismatch
    exit 1
fi
if git ls-remote --exit-code --heads origin {shlex.quote("refs/heads/" + branch)} >/dev/null; then
    git fetch origin {shlex.quote("refs/heads/" + branch)} || {{
        echo PRELOOP_CHECKPOINT remote_unavailable; exit 1;
    }}
    git merge-base --is-ancestor FETCH_HEAD HEAD || {{
        echo PRELOOP_CHECKPOINT remote_diverged; exit 1;
    }}
else
    _pl_remote_rc=$?
    if [ "$_pl_remote_rc" -eq 2 ]; then
        echo PRELOOP_CHECKPOINT remote_branch_absent preserving_local_work
    else
        echo PRELOOP_CHECKPOINT remote_unavailable
        exit 1
    fi
fi
}}""",
                    ]
                )
        if branch and not direct_restore:
            restore_steps.extend(
                [
                    f"git fetch origin {branch} || true",
                    (
                        f"git checkout {branch} "
                        f"|| git checkout -b {branch} origin/{branch} || true"
                    ),
                    # Fast-forward only: a resume must never discard the local
                    # commits that are the reason the snapshot was kept.
                    f"git merge --ff-only origin/{branch} || true",
                ]
            )
        restore_steps.append("(git log --oneline -3 || true)")

        restore_block = " && ".join(restore_steps)
        metadata_clone = clone_command
        if direct_restore:
            clone_command = "echo PRELOOP_CHECKPOINT repository_missing; exit 1"
        q_repo = shlex.quote(repo_path)
        # A metadata-only checkpoint has no .git. The code host still has the
        # commit, so clone it. A missing repository that was supposed to be a
        # full restore stays a hard failure.
        meta_args = " ".join(
            [
                shlex.quote("/workspace/.preloop-checkpoint.json"),
                shlex.quote(repo_path.rstrip("/") + "/.preloop-checkpoint.json"),
            ]
        )
        checker = (
            "python3 -c '"
            "import json,sys\n"
            "for candidate in sys.argv[1:]:\n"
            "    try:\n"
            "        document = json.load(open(candidate))\n"
            "    except Exception:\n"
            "        continue\n"
            '    if isinstance(document, dict) and document.get("metadata_only") is True:\n'
            "        raise SystemExit(0)\n"
            "raise SystemExit(1)' " + meta_args
        )
        return (
            f"if [ -d {q_repo}/.git ]; then\n"
            f"{restore_block}\n"
            f"elif {checker}; then\n"
            f"{metadata_clone}\n"
            "else\n"
            f"{clone_command}\n"
            "fi"
        )

    def _resolve_git_clone_repositories(
        self, execution_context: Dict[str, Any], git_config: Dict[str, Any]
    ) -> list[Dict[str, Any]]:
        """Resolve repository entries from config or trigger project fallback."""

        repositories = git_config.get("repositories", [])
        if repositories:
            return repositories

        trigger_project_id = execution_context.get("trigger_project_id")
        if trigger_project_id:
            self.logger.info(
                f"No repositories configured, using trigger project: {trigger_project_id}"
            )
            return [
                {
                    "project_id": trigger_project_id,
                    "clone_path": "/workspace",
                }
            ]

        self.logger.warning(
            "No repositories configured and no trigger project available for git clone"
        )
        return []

    def _default_branch_fix(
        self, execution_context: Dict[str, Any], repo_url: str | None
    ) -> tuple[str, str] | None:
        """Return the observed default branch and repair title for this clone."""
        config = execution_context.get("git_clone_config") or {}
        if not config.get("default_branch_fix_label") or not repo_url:
            return None
        trigger = execution_context.get("trigger_event_data")
        if not isinstance(trigger, dict) or trigger.get("source") != "schedule":
            return None
        payload = trigger.get("payload")
        precheck = payload.get("precheck") if isinstance(payload, dict) else None
        if (
            not isinstance(precheck, dict)
            or precheck.get("decision") != "run"
            or precheck.get("precheck_error")
        ):
            return None
        checks = precheck.get("checks")
        if not isinstance(checks, dict):
            return None
        path = (
            urlsplit(strip_url_credentials(repo_url))
            .path.rstrip("/")
            .removesuffix(".git")
        )
        for check_id, check in checks.items():
            # Stored trigger documents from earlier runs only have the preset ID.
            if (
                not isinstance(check, dict)
                or not check.get("matched")
                or check.get("type") != "default_branch_ci"
                or check.get("skip_if_own_fix_open", check_id == "main_red") is not True
            ):
                continue
            items = check.get("items")
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                repository = item.get("repository")
                branch = _validated_git_ref(item.get("branch"))
                if (
                    item.get("state") == "failing"
                    and branch
                    and isinstance(repository, str)
                    and path.casefold().endswith("/" + repository.casefold())
                ):
                    failures = item.get("failing_checks")
                    first = (
                        failures[0] if isinstance(failures, list) and failures else None
                    )
                    name = (
                        str(first.get("name") or "") if isinstance(first, dict) else ""
                    )
                    name = " ".join(name.split())[:55]
                    prefix = pr_metadata.DEFAULT_BRANCH_FIX_TITLE_PREFIX
                    title = pr_metadata.bounded_text(prefix + name, title=True)
                    return branch, title if name and title else prefix + "required CI"
        return None

    def _ci_health_target(
        self, execution_context: Dict[str, Any], *, red: bool = False
    ) -> str | None:
        """Return the stable namespace for this flow's auto-generated CI branches."""
        config = execution_context.get("git_clone_config") or {}
        if (
            not config.get("default_branch_fix_label")
            or config.get("publication_mode", "legacy") != "legacy"
            or self._is_resume_execution(execution_context)
        ):
            return None
        try:
            prefix = pr_metadata.ci_health_branch_prefix(
                str(execution_context["flow_id"]), red=red
            )
            return prefix + uuid.UUID(str(execution_context["execution_id"])).hex[:8]
        except (KeyError, ValueError):
            return None

    def _resolve_git_branch_plan(
        self, execution_context: Dict[str, Any], git_config: Dict[str, Any]
    ) -> tuple[str, str, Optional[str], str, str]:
        """Resolve source/target branches, commit SHA, and git identity settings."""

        git_user_name = git_config.get("git_user_name", "Preloop")
        git_user_email = git_config.get("git_user_email", "git@preloop.ai")
        source_branch = git_config.get("source_branch") or None
        target_branch = git_config.get("target_branch") or None
        trigger_data = execution_context.get("trigger_event_data", {})
        resume = trigger_data.get("_resume") if isinstance(trigger_data, dict) else None
        resume_branch = None
        if isinstance(resume, dict):
            resume_branch = resume.get("source_branch") or None
        if "conversation_workspace_repositories" in execution_context:
            # Only bound_resume supplies these records, after authorizing the
            # conversation's paired workspace and native-session artifacts.
            repo_path = self._primary_workspace_path(execution_context, git_config)
            relative = str(Path(repo_path).relative_to("/workspace"))
            records = execution_context["conversation_workspace_repositories"]
            matches = [record for record in records if record.get("path") == relative]
            resume_branch = (
                _validated_git_ref(matches[0].get("branch"))
                if len(matches) == 1
                else None
            )
            if not resume_branch:
                raise ValueError(
                    "Conversation checkpoint repository branch is missing."
                )

        if resume_branch:
            # Clone and push the same PR branch so a comment restart continues
            # the existing review, not a new branch off main.
            source_branch = resume_branch
            target_branch = resume_branch
            execution_context["_git_explicit_source_branch"] = resume_branch
            if not execution_context.get("resume_from"):
                prior = resume.get("execution_id") if isinstance(resume, dict) else None
                execution_context["resume_from"] = (
                    str(prior) if prior else resume_branch
                )
            self.logger.info(
                "Resume clone: using existing PR branch %s as source and target",
                resume_branch,
            )
        else:
            if not source_branch:
                source_branch = self._extract_source_branch_from_trigger(trigger_data)
            # Only a configured or trigger-given branch applies to every
            # repository; a derived default belongs to the first one alone.
            execution_context["_git_explicit_source_branch"] = source_branch or ""
            if not source_branch:
                # The repository's own default branch, never a literal
                # ``main``. Empty means it is not known before the clone, so
                # the clone follows the remote HEAD instead.
                source_branch = self._resolve_default_branch(
                    trigger_data,
                    self._resolve_git_clone_repositories(execution_context, git_config),
                )

            if not target_branch:
                execution_id = execution_context.get("execution_id", "exec")
                issue_number = extract_issue_number_from_trigger(
                    trigger_data
                ) or extract_jira_issue_key_from_trigger(trigger_data)
                if issue_number:
                    target_branch = f"preloop/issue-{issue_number}-{execution_id[:8]}"
                else:
                    safe_flow_name = branch_slug(
                        execution_context.get("flow_name", "flow")
                    )
                    target_branch = self._ci_health_target(execution_context) or (
                        f"preloop/{safe_flow_name}-{execution_id[:8]}"
                    )

        commit_sha = self._extract_commit_sha_from_trigger(trigger_data)
        if commit_sha:
            self.logger.info(
                f"Extracted commit SHA from trigger event: {commit_sha[:8]}"
            )

        return source_branch, target_branch, commit_sha, git_user_name, git_user_email

    def _is_resume_execution(self, execution_context: Dict[str, Any]) -> bool:
        """True when this run continues a prior PR-comment execution."""

        if execution_context.get("resume_from"):
            return True
        trigger_data = execution_context.get("trigger_event_data")
        if not isinstance(trigger_data, dict):
            return False
        resume = trigger_data.get("_resume")
        return isinstance(resume, dict) and bool(
            resume.get("execution_id") or resume.get("source_branch")
        )

    @staticmethod
    def _default_branch_from_trigger(trigger_data: Any) -> str:
        """The repository default branch a webhook payload reports, or empty.

        GitHub sends ``repository.default_branch``, GitLab
        ``project.default_branch``.
        """
        if not isinstance(trigger_data, dict):
            return ""
        payload = trigger_data.get("payload", trigger_data)
        if not isinstance(payload, dict):
            return ""
        for key in ("repository", "project"):
            holder = payload.get(key)
            if isinstance(holder, dict):
                branch = _validated_git_ref(holder.get("default_branch"))
                if branch:
                    return branch
        return ""

    def _resolve_default_branch(
        self, trigger_data: Any, repositories: Optional[list] = None
    ) -> str:
        """The default branch of the repository this run checks out, or empty.

        Prefers the ``default_branch`` the orchestrator copied from the synced
        project onto the first repository entry, then the trigger payload.
        Empty when neither knows it: the clone then follows the remote HEAD.
        """
        for repo in repositories or []:
            if isinstance(repo, dict):
                branch = _validated_git_ref(repo.get("default_branch"))
                if branch:
                    return branch
                break
        return self._default_branch_from_trigger(trigger_data)

    def _continued_branch(self, repo_config: Dict[str, Any], trigger_data: Any) -> str:
        """The published branch a repair of a pull request starts from, or empty.

        The entry's own ``branch`` is then only the base the pull request
        targets. Starting from it would drop the published commits, and the
        push of the result would be refused. An event that names a commit
        checks out that commit, and an entry with its own ``target_branch``
        does not follow the run's branch.

        Args:
            repo_config: The flow's only repository entry.
            trigger_data: The trigger event data.

        Returns:
            The branch name, or an empty string.
        """
        resume = trigger_data.get("_resume") if isinstance(trigger_data, dict) else None
        if (
            not isinstance(resume, dict)
            or repo_config.get("target_branch")
            or self._extract_commit_sha_from_trigger(trigger_data)
        ):
            return ""
        return str(resume.get("source_branch") or "")

    def _repository_source_branch(
        self,
        repo_config: Dict[str, Any],
        repo_index: int,
        explicit_source: Optional[str],
        trigger_data: Any,
        only_repository: bool = False,
    ) -> str:
        """The branch one repository entry is cloned from, or empty.

        A run that continues a published pull request starts from its branch
        (:meth:`_continued_branch`) when the flow has one repository.

        Otherwise the order is: the entry's ``source_branch``/``branch``, then a configured or
        trigger-given source branch, then the entry's own ``default_branch``,
        then (first entry only, the repository the event came from) the
        trigger payload's default branch. Empty means follow the remote HEAD.
        One repository's default never decides another's branch.

        Args:
            repo_config: The repository entry.
            repo_index: Position of the entry in the repository list.
            explicit_source: Source branch from configuration, trigger or
                resume; empty when none was given.
            trigger_data: The trigger event data.
            only_repository: The flow works on this repository alone.

        Returns:
            The branch name, or an empty string.
        """
        if only_repository and (
            published := self._continued_branch(repo_config, trigger_data)
        ):
            return published
        entry = str(repo_config.get("source_branch") or repo_config.get("branch") or "")
        if entry:
            return entry
        if explicit_source:
            return str(explicit_source)
        own_default = _validated_git_ref(repo_config.get("default_branch"))
        if own_default:
            return own_default
        if repo_index == 0:
            return self._default_branch_from_trigger(trigger_data)
        return ""

    def _resolve_resume_base_branch(
        self,
        git_config: Dict[str, Any],
        repo_config: Optional[Dict[str, Any]] = None,
        trigger_data: Any = None,
        repo_index: int = 0,
    ) -> str:
        """Return the flow base branch a resume rebase should land on.

        Prefers ``repositories[].branch``, then top-level ``git_clone_config.branch``,
        then ``source_branch``, then (for the first repository) the trigger's
        PR/MR target branch, then the repository's default branch, then the
        trigger's default branch.
        ``main`` is the last resort only when no default branch is known at all.

        Args:
            git_config: The flow's ``git_clone_config``.
            repo_config: The repository entry, when resolving for one.
            trigger_data: The trigger event data.
            repo_index: Position of the entry; trigger branches apply to 0.

        Returns:
            The base branch name.
        """

        if repo_config:
            repo_branch = repo_config.get("branch")
            if repo_branch:
                return str(repo_branch)
        configured = git_config.get("branch") or git_config.get("source_branch")
        if configured:
            return str(configured)
        event_repo = repo_index == 0 and isinstance(trigger_data, dict)
        if event_repo:
            # The PR/MR the event is about targets this base, which may not
            # be the repository default.
            target = _validated_git_ref(
                self._extract_target_branch_from_trigger(trigger_data)
            )
            if target:
                return target
        if repo_config and _validated_git_ref(repo_config.get("default_branch")):
            return str(repo_config["default_branch"])
        if event_repo:
            default = self._default_branch_from_trigger(trigger_data)
            if default:
                return default
        return "main"

    def _build_git_global_setup_commands(
        self, git_user_name: str, git_user_email: str
    ) -> list[str]:
        """Build one-time git identity and workspace setup commands."""

        return [
            "mkdir -p /workspace",
            *_git_identity_commands(git_user_name, git_user_email),
        ]

    def _resolve_repository_clone_url(
        self,
        repo_config: Dict[str, Any],
        repo_index: int,
        execution_context: Dict[str, Any],
        trigger_data: Dict[str, Any],
    ) -> Optional[str]:
        """Resolve a clone URL from repo config, project metadata, or trigger data."""

        repo_url = repo_config.get("repository_url")
        if repo_url:
            return repo_url

        project_id = repo_config.get("project_id")
        if not project_id:
            project_id = execution_context.get("trigger_project_id")
            if project_id:
                self.logger.info(
                    f"Using trigger project {project_id} for repository #{repo_index + 1}"
                )

        if project_id:
            repo_url = self._get_repo_url_from_project(
                project_id, execution_context.get("account_id")
            )
            if repo_url:
                self.logger.info(f"Resolved repository URL from project {project_id}")
            else:
                self.logger.warning(
                    f"Could not construct repository URL from project {project_id}"
                )

        if not repo_url:
            repo_url = self._extract_repo_url_from_trigger(trigger_data)
            if repo_url:
                self.logger.info("Extracted repository URL from trigger event data")

        return repo_url

    def _resolve_repository_token(
        self,
        repo_config: Dict[str, Any],
        execution_context: Dict[str, Any],
    ) -> tuple[Optional[str], Optional[str], Optional[str]]:
        """Return ``(token, tracker_type, git_username)`` for one repository.

        Sources, in order:

        1. the repository's own tracker, as resolved by the orchestrator,
        2. the triggering project's tracker, also resolved by the orchestrator
           (the only source that works for a GitHub App tracker, whose token is
           a short-lived installation token that cannot be read from the
           database),
        3. a direct database lookup of the triggering project's stored key.

        An entry with an empty token does not stop the search: the orchestrator
        records a tracker it could not get a key for, and falling through gives
        the remaining sources a chance instead of running with no credential.
        """

        if (
            execution_context.get("read_only_review")
            or (execution_context.get("git_clone_config") or {}).get("publication_mode")
            == "read_only"
        ):
            repo_url = repo_config.get("repository_url")
            credential = (execution_context.get("git_credentials_map") or {}).get(
                repo_url
            ) or {}
            if (
                not execution_context.get("read_only_review")
                or credential.get("permission") != "read"
                or not credential.get("token")
            ):
                raise ValueError(
                    "Read-only review requires its exact repository-scoped lease"
                )
            return credential["token"], "github", "x-access-token"

        if (execution_context.get("git_clone_config") or {}).get(
            "publication_mode"
        ) == "isolated":
            credentials = execution_context.get("git_credentials_map") or {}
            repo_url = repo_config.get("repository_url")
            credential = {}
            if isinstance(repo_url, str) and repo_url:
                from preloop.services.product_provenance import (
                    ProductProvenanceError,
                    normalize_repository_url,
                )

                try:
                    credential = (
                        credentials.get(normalize_repository_url(repo_url)) or {}
                    )
                except ProductProvenanceError:
                    credential = credentials.get(repo_url) or {}
            if not credential:
                tracker_id = str(
                    repo_config.get("tracker_id")
                    or execution_context.get("trigger_tracker_id")
                    or ""
                )
                credential = credentials.get(tracker_id) or {}
            if credential.get("permission") != "read":
                raise ValueError(
                    "Isolated agent clone requires a controller-issued read-only credential"
                )
            return (
                credential.get("token"),
                credential.get("tracker_type"),
                credential.get("username"),
            )

        git_credentials_map = execution_context.get("git_credentials_map") or {}

        if execution_context.get("repository_binding"):
            # A bound execution was triggered by an issue tracker (Jira). Its
            # token is not a git credential, and sending it to the code host
            # would leak it, so only the bound code-host tracker counts.
            tracker_id = repo_config.get("tracker_id")
            tracker_creds = (
                (git_credentials_map.get(tracker_id) or {}) if tracker_id else {}
            )
            return (
                tracker_creds.get("token") or None,
                tracker_creds.get("tracker_type"),
                tracker_creds.get("username"),
            )

        candidate_ids = [
            repo_config.get("tracker_id"),
            execution_context.get("trigger_tracker_id"),
        ]
        for tracker_id in candidate_ids:
            if not tracker_id:
                continue
            tracker_creds = git_credentials_map.get(tracker_id) or {}
            if tracker_creds.get("token"):
                return (
                    tracker_creds.get("token"),
                    tracker_creds.get("tracker_type"),
                    tracker_creds.get("username"),
                )

        trigger_project_id = execution_context.get("trigger_project_id")
        if trigger_project_id:
            token, tracker_type, username = self._get_token_from_project(
                trigger_project_id, execution_context.get("account_id")
            )
            if token:
                return token, tracker_type, username

        # Nothing usable: return the tracker type when known, so the caller can
        # still log which host kind was expected.
        for tracker_id in candidate_ids:
            tracker_creds = (
                (git_credentials_map.get(tracker_id) or {}) if tracker_id else {}
            )
            if tracker_creds.get("tracker_type"):
                return None, tracker_creds.get("tracker_type"), None

        return None, None, None

    def _resolve_git_username(
        self,
        repo_config: Dict[str, Any],
        execution_context: Dict[str, Any],
        host_kind: Optional[str],
        tracker_type: Optional[str],
        resolved_username: Optional[str] = None,
    ) -> str:
        """Return the git username to pair with this repository's token.

        Most providers accept a fixed placeholder username. Bitbucket needs a
        username that matches the kind of token (the account's Bitbucket
        username or ``x-bitbucket-api-token-auth`` for an API token,
        ``x-token-auth`` for access and OAuth tokens), so the orchestrator
        resolves it per tracker and ships it in ``git_credentials_map``, and
        the database fallback derives it from the tracker row
        (``resolved_username``, from :meth:`_resolve_repository_token`).
        """
        if resolved_username:
            return str(resolved_username)
        git_credentials_map = execution_context.get("git_credentials_map") or {}
        for tracker_id in (
            repo_config.get("tracker_id"),
            execution_context.get("trigger_tracker_id"),
        ):
            if not tracker_id:
                continue
            creds = git_credentials_map.get(tracker_id) or {}
            if creds.get("token") and creds.get("username"):
                return str(creds["username"])
        return credential_username(host_kind, tracker_type)

    def _build_git_credential(
        self,
        repo_url: str,
        repo_config: Dict[str, Any],
        execution_context: Dict[str, Any],
    ) -> Optional[GitCredential]:
        """Resolve the credential for a repository without touching its URL.

        The returned credential is written to a git credential store inside the
        container. The clone URL itself stays credential-free, so ``git remote
        -v`` in the workspace cannot leak the token (issue #173).
        """

        safe_url = strip_url_credentials(repo_url)

        token, tracker_type, resolved_username = self._resolve_repository_token(
            repo_config, execution_context
        )
        if not token:
            self.logger.warning(
                "No token available for %s. "
                "Clone may fail if the repository is private.",
                repo_url_log_location(safe_url),
            )
            return None

        host_kind = tracker_host_kind(safe_url)
        if host_kind is None and tracker_type not in {"github", "gitlab"}:
            # Still authenticate: an unrecognized host is usually a self-hosted
            # instance, and refusing here would break clones that work today.
            # Only the username convention is uncertain, not the token itself.
            self.logger.warning(
                "Could not determine tracker type for %s (tracker_type=%s); "
                "using the generic credential username",
                repo_url_log_location(safe_url),
                tracker_type,
            )

        username = self._resolve_git_username(
            repo_config, execution_context, host_kind, tracker_type, resolved_username
        )
        self.logger.info(
            "Prepared git credential for %s (user=%s, token not in URL)",
            repo_url_log_location(safe_url),
            username,
        )
        return GitCredential(repo_url=safe_url, username=username, token=token)

    def _resolve_repository_clone_path(
        self, repo_config: Dict[str, Any], repo_index: int
    ) -> str:
        """Resolve absolute clone path for a repository entry."""

        clone_path = repo_config.get("clone_path", f"/workspace-{repo_index + 1}")
        if clone_path.startswith("/"):
            return clone_path
        return f"/workspace/{clone_path}"

    def _resolve_repository_clone_branch(
        self,
        repo_config: Dict[str, Any],
        *,
        commit_sha: Optional[str],
        source_branch: str,
        trigger_data: Dict[str, Any],
        only_repository: bool = False,
    ) -> str:
        """Choose the branch passed to ``git clone -b`` for one repository."""

        if only_repository and self._continued_branch(repo_config, trigger_data):
            return source_branch
        if repo_config.get("use_remote_default"):
            return ""
        repo_branch = repo_config.get("branch")
        if repo_branch:
            return str(repo_branch)
        if commit_sha:
            clone_branch = (
                self._extract_target_branch_from_trigger(trigger_data) or source_branch
            )
            self.logger.info(
                "Commit SHA %s available; cloning branch '%s' "
                "instead of source branch '%s'",
                commit_sha[:8],
                clone_branch,
                source_branch,
            )
            return clone_branch
        return source_branch

    def _repository_pin_sha(self, repo_config: Dict[str, Any]) -> Optional[str]:
        """Controller-resolved immutable commit for one isolated checkout."""
        from preloop.services.product_provenance import is_git_sha

        for key in ("commit", "pin_sha"):
            value = repo_config.get(key)
            if is_git_sha(value):
                return str(value).lower()
        return None

    def _build_pinned_clone_shell(
        self, repo_url: str, full_path: str, pin_sha: str, target_branch: str
    ) -> str:
        """Clone the exact pin. A moving branch tip is never the checkout."""

        q_url = shlex.quote(repo_url)
        q_path = shlex.quote(full_path)
        q_pin = shlex.quote(pin_sha)
        q_pin_short = shlex.quote(pin_sha[:8])
        q_target = shlex.quote(target_branch)
        return f"""
echo "Cloning pinned commit {q_pin_short} to {q_path}..."
if ! git clone --no-checkout {q_url} {q_path}; then
    echo "========================================="
    echo "FATAL ERROR: Git clone failed!"
    echo "Could not clone repository to {q_path}"
    echo "========================================="
    exit 1
fi
cd {q_path}
if ! git fetch --filter=blob:none origin {q_pin}; then
    echo "========================================="
    echo "FATAL ERROR: Could not fetch pinned commit {q_pin_short}"
    echo "A moving branch tip is not a verified checkout."
    echo "========================================="
    exit 1
fi
if ! git checkout --force {q_pin}; then
    echo "========================================="
    echo "FATAL ERROR: Could not checkout pinned commit {q_pin_short}"
    echo "========================================="
    exit 1
fi
if [ "$(git rev-parse HEAD)" != {q_pin} ]; then
    echo "========================================="
    echo "FATAL ERROR: Checkout HEAD is not the pinned commit {q_pin_short}"
    echo "========================================="
    exit 1
fi
echo Creating agent target branch {q_target} from pinned commit {q_pin_short}
if git show-ref --verify --quiet refs/heads/{q_target}; then
    git checkout {q_target}
    if [ "$(git rev-parse HEAD)" != {q_pin} ]; then
        git reset --hard {q_pin}
    fi
elif ! git checkout -B {q_target} {q_pin}; then
    echo "========================================="
    echo "FATAL ERROR: Could not create target branch {q_target}"
    echo "========================================="
    exit 1
fi
cd /workspace
""".strip()

    def _build_review_base_fetch_shell(
        self, full_path: str, base: str, head: str
    ) -> str:
        """Keep the admitted base and its history available after lease revocation."""
        from preloop.services.product_provenance import is_git_sha

        if not is_git_sha(base) or not is_git_sha(head):
            raise ValueError("Read-only review requires valid bound revisions")
        root = shlex.quote(full_path)
        return f"""
if ! git -C {root} cat-file -e {base}^{{commit}} 2>/dev/null; then
    git -C {root} fetch origin {base} || exit 1
fi
git -C {root} diff --no-ext-diff --no-textconv {base}...{head} -- >/dev/null || {{
    echo 'FATAL ERROR: The admitted review diff is unavailable'
    exit 1
}}
""".strip()

    def _build_git_pre_clone_shell(self, full_path: str) -> str:
        """Build shell that prepares the clone target directory."""

        q_path = shlex.quote(full_path)
        return f"""
echo "Preparing clone directory:" {q_path}
if [ -d {q_path} ] && [ ! -w {q_path} ]; then
    echo "WARNING:" {q_path} "exists but is not writable; replacing it"
    rm -rf {q_path}
fi
if [ -d {q_path} ]; then
    if [ -d {q_path}/.git ]; then
        echo "WARNING:" {q_path} "already contains a git repository, will reset it"
        rm -rf {q_path}
    elif [ "$(ls -A {q_path} 2>/dev/null)" ]; then
        echo "WARNING:" {q_path} "is not empty, cleaning up non-essential files..."
        # Move any existing files to a backup location, preserving only reports if they exist
        mkdir -p /tmp/workspace-backup
        mv {q_path}/* /tmp/workspace-backup/ 2>/dev/null || true
        mv {q_path}/.[!.]* /tmp/workspace-backup/ 2>/dev/null || true
        echo "Backed up existing files to /tmp/workspace-backup"
    fi
fi
""".strip()

    def _build_git_clone_shell(
        self, repo_url: str, full_path: str, clone_branch: str
    ) -> str:
        """Build the guarded ``git clone`` shell command."""

        branch_arg = f" -b {shlex.quote(clone_branch)}" if clone_branch else ""
        tried = shlex.quote(clone_branch or "remote default (HEAD)")
        q_url = shlex.quote(repo_url)
        return f"""
echo "Cloning repository to {full_path}..."
if ! git clone{branch_arg} {q_url} {shlex.quote(full_path)}; then
    _pl_default=$(git ls-remote --symref {q_url} HEAD 2>/dev/null \\
        | sed -n 's|^ref: refs/heads/\\(.*\\)[[:space:]]HEAD$|\\1|p' | head -n 1)
    echo "========================================="
    echo "FATAL ERROR: Git clone failed!"
    echo "Could not clone repository to {full_path}"
    echo "Tried branch:" {tried}
    echo "Repository default branch: ${{_pl_default:-unknown}}"
    echo "Set the Source branch in the flow's Git workspace settings if the"
    echo "branch above does not exist, or check the repository URL,"
    echo "credentials, and network connectivity."
    echo "========================================="
    exit 1
fi
""".strip()

    def _build_git_branch_setup_shell(
        self,
        *,
        full_path: str,
        commit_sha: Optional[str],
        source_branch: str,
        target_branch: str,
        trigger_data: Dict[str, Any],
        use_remote_default: bool = False,
        execution_context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Build post-clone branch and commit checkout commands."""

        q_path = shlex.quote(full_path)
        q_source = shlex.quote(source_branch)
        q_target = shlex.quote(target_branch)

        if commit_sha:
            q_commit = shlex.quote(commit_sha)
            q_commit_short = shlex.quote(commit_sha[:8])
            mr_fetch_ref = self._extract_merge_request_ref_from_trigger(
                trigger_data, execution_context
            )
            mr_fetch_line = ""
            if mr_fetch_ref:
                q_mr_ref = shlex.quote(mr_fetch_ref)
                mr_fetch_line = (
                    f"echo Fetching merge request ref {q_mr_ref}...\n"
                    f"git fetch origin {q_mr_ref}:preloop-mr-head "
                    f"2>/dev/null || true"
                )
            return f"""
cd {q_path}
echo "========================================="
echo Checking out specific commit: {q_commit}
echo "========================================="
if ! git checkout {q_commit} 2>/dev/null; then
    echo "Direct checkout failed, fetching commit..."
    git fetch origin {q_commit} 2>/dev/null || true
fi
if ! git checkout {q_commit} 2>/dev/null; then
    echo "Commit fetch failed, trying source branch {q_source}..."
    git fetch origin {q_source}:preloop-source-head 2>/dev/null || true
fi
if ! git checkout {q_commit} 2>/dev/null; then
{mr_fetch_line}
    if ! git checkout {q_commit} 2>/dev/null; then
        echo "========================================="
        echo "FATAL ERROR: Could not checkout commit {q_commit_short}"
        echo "Tried direct checkout, commit fetch, source branch, and MR ref."
        echo "--- diagnostics ---"
        # Every attempt above hides stderr so the fallback chain stays quiet on
        # the happy path. Once we have actually failed, re-run the fetch and
        # checkout WITH stderr so the real cause (auth failure, unknown ref,
        # commit force-pushed away) reaches the execution log instead of a
        # generic "could not checkout".
        echo "$ git fetch origin {q_commit}"
        git fetch origin {q_commit} 2>&1 | tail -n 5 || true
        echo "$ git checkout {q_commit}"
        git checkout {q_commit} 2>&1 | tail -n 5 || true
        echo "$ git remote -v"
        git remote -v 2>&1 | sed -n '1,2p' || true
        echo "available refs:"
        git for-each-ref --format='%(refname)' --count=20 2>&1 || true
        echo "========================================="
        exit 1
    fi
fi
echo Creating agent target branch {q_target} from commit {q_commit_short}
if ! git checkout -b {q_target}; then
    echo "========================================="
    echo "FATAL ERROR: Could not create target branch {q_target}"
    echo "========================================="
    exit 1
fi
cd /workspace
""".strip()

        if use_remote_default:
            return f"""
cd {q_path} || exit 1
if git rev-parse --verify --quiet HEAD >/dev/null; then
    echo "Following the repository default branch $(git rev-parse --abbrev-ref HEAD)"
else
    _pl_ref=$(git for-each-ref --count=1 --format='%(refname)') || exit 1
    if [ -n "$_pl_ref" ]; then
        echo "FATAL ERROR: Repository" {q_path} "has refs but no valid default checkout"
        exit 1
    fi
    echo "Empty repository at" {q_path} ": no commits to inspect"
fi
echo Creating agent target branch {q_target} from remote default HEAD
if ! git checkout -b {q_target}; then
    echo "FATAL ERROR: Could not create target branch {q_target}"
    exit 1
fi
cd /workspace
""".strip()

        if source_branch == target_branch and self._is_resume_execution(
            execution_context or {"trigger_event_data": trigger_data}
        ):
            # clone -b already created the tracking branch. Never manufacture
            # a missing PR branch from whatever HEAD happens to be checked out.
            return f"""
cd {q_path} || exit 1
if [ "$(git symbolic-ref --quiet HEAD)" != refs/heads/{q_target} ] ||
   [ "$(git rev-parse HEAD)" != "$(git rev-parse --verify refs/remotes/origin/{q_target})" ]; then
    echo "FATAL ERROR: Expected published PR branch" {q_target}
    exit 1
fi
echo Reusing published PR branch {q_target}
cd /workspace
""".strip()

        return f"""
cd {q_path}
echo Setting up branches: source={q_source}, target={q_target}
# Checkout source branch (create if it doesn't exist remotely)
if ! git checkout {q_source} 2>/dev/null; then
    echo Source branch {q_source} not found, creating from current HEAD
    git checkout -b {q_source}
fi
# Create and checkout target branch for commits
if ! git checkout -b {q_target}; then
    echo "========================================="
    echo "FATAL ERROR: Could not create target branch {q_target}"
    echo "========================================="
    exit 1
fi
cd /workspace
""".strip()

    def _build_git_clone_validation_shell(
        self,
        *,
        full_path: str,
        source_branch: str,
        target_branch: str,
        commit_sha: Optional[str],
    ) -> str:
        """Build shell that verifies the clone succeeded."""

        q_path = shlex.quote(full_path)
        q_git_dir = shlex.quote(f"{full_path}/.git")
        q_source = shlex.quote(source_branch)
        q_target = shlex.quote(target_branch)
        sha_display = (
            f'\necho "  Commit: {shlex.quote(commit_sha)}"' if commit_sha else ""
        )
        return f"""
if [ ! -d {q_path} ] || [ ! -d {q_git_dir} ]; then
    echo "========================================="
    echo "FATAL ERROR: Git clone validation failed!"
    echo "Repository directory {q_path} does not exist or is not a git repository."
    echo "Flow execution cannot continue without repository access."
    echo "========================================="
    exit 1
fi
echo "========================================="
echo "✓ Repository successfully cloned to {q_path}"
echo "  Branch: {q_target} (from {q_source})"{sha_display}
echo "========================================="
if [ -f /tmp/preloop-checkpoint-client.py ]; then
  python3 /tmp/preloop-checkpoint-client.py record-head {q_path} || true
fi
""".strip()

    @staticmethod
    def _resume_repo_evidence(repo_index: int) -> tuple[str, str]:
        """Marker and refusal log for one repository in a resume.

        Several checkouts share ``EVIDENCE_DIR_PATH`` and one shell. A
        single marker would let a later no-op rebase clear an earlier
        rewrite, or let a repository whose rebase was skipped inherit
        another repository's force-push.
        """

        if isinstance(repo_index, bool) or not isinstance(repo_index, int):
            raise ValueError("repo_index must be a non-negative int")
        if repo_index < 0:
            raise ValueError("repo_index must be a non-negative int")
        marker = f"{EVIDENCE_DIR_PATH}/resume-rebased-{repo_index}"
        refused = f"{EVIDENCE_DIR_PATH}/push-refused-{repo_index}.txt"
        return marker, refused

    def _build_git_resume_rebase_shell(
        self, *, full_path: str, base_branch: str, repo_index: int = 0
    ) -> str:
        """Fetch the flow base branch and rebase the cloned PR branch onto it.

        On conflict the rebase is aborted (not auto-resolved). Conflicting
        paths are written to ``/workspace/evidence/rebase-conflict.txt``
        (prefixed with an instruction to resolve them). Resume prompts tell
        the agent to inspect that file if it exists. ``PRELOOP_RESUME_REBASE_CONFLICT=1``
        is exported in the container for in-container processes. The block
        always exits 0 so a conflict does not abort init.

        ``evidence/resume-rebased-<repo_index>`` and
        ``PRELOOP_RESUME_REBASED_<repo_index>=1`` are recorded only when
        ``HEAD`` changes. A no-op rebase leaves the same commit, so that
        repository's marker stays unset and its later push cannot
        force-with-lease over the reviewed pull request. Each repository
        has its own marker, so one checkout cannot clear or inherit
        another's.
        """

        safe_base = _validated_git_ref(base_branch)
        if not safe_base:
            self.logger.warning(
                "Skipping resume rebase: unsafe base branch %r", base_branch
            )
            return ""

        q_path = shlex.quote(full_path)
        conflict_file = f"{EVIDENCE_DIR_PATH}/rebase-conflict.txt"
        rebased_marker, _refused_log = self._resume_repo_evidence(repo_index)
        rebased_env = f"PRELOOP_RESUME_REBASED_{repo_index}"
        return f"""
cd {q_path}
echo "Resume rebase: fetching origin/{safe_base} and rebasing the PR branch onto it"
if git fetch origin {safe_base}; then
    _preloop_head_before=$(git rev-parse HEAD)
    if git rebase origin/{safe_base}; then
        _preloop_head_after=$(git rev-parse HEAD)
        if [ "$_preloop_head_before" != "$_preloop_head_after" ]; then
            echo "Resume rebase onto origin/{safe_base} moved HEAD"
            mkdir -p {EVIDENCE_DIR_PATH}
            touch {rebased_marker}
            export {rebased_env}=1
        else
            echo "Resume rebase onto origin/{safe_base} left HEAD unchanged"
            rm -f {rebased_marker}
            unset {rebased_env}
        fi
    else
        echo "Resume rebase onto origin/{safe_base} conflicted; leaving rebase aborted"
        mkdir -p {EVIDENCE_DIR_PATH}
        {{
            echo "git rebase onto the flow base branch conflicted and was aborted."
            echo "Resolve these paths before continuing:"
            git diff --name-only --diff-filter=U 2>/dev/null || true
        }} > {conflict_file}
        git rebase --abort || true
        rm -f {rebased_marker}
        unset {rebased_env}
        export PRELOOP_RESUME_REBASE_CONFLICT=1
        echo "Wrote conflicting files to {conflict_file}"
    fi
else
    echo "Resume rebase: could not fetch origin/{safe_base}; skipping rebase"
    rm -f {rebased_marker}
    unset {rebased_env}
fi
cd /workspace
true
""".strip()

    @staticmethod
    def _classified_push(push: str, indent: str) -> str:
        """Run ``push`` and name a refusal the control plane can explain.

        git's stderr is still printed. A rejected push additionally prints
        ``PUBLICATION_FAILED_MARKER reason=<reason>`` so the execution
        reports why publication failed instead of a log line. The push's
        exit status is preserved, so ``set -e`` and a caller's status checks
        behave exactly as for a bare ``git push``.

        Args:
            push: The complete ``git push ...`` command.
            indent: Leading whitespace for each emitted line.

        Returns:
            The shell lines, joined by newlines.
        """
        lines = [
            '_pl_push_err="$(mktemp)"',
            f'if {push} 2>"$_pl_push_err"; then _pl_push_rc=0; else _pl_push_rc=$?; fi',
            'cat "$_pl_push_err" >&2',
            'if [ "$_pl_push_rc" -ne 0 ]; then',
            "  if grep -q 'without .workflows. permission' \"$_pl_push_err\"; then",
            f'    echo "{PUBLICATION_FAILED_MARKER} reason={PUSH_REASON_APP_WORKFLOWS}"',
            "  elif grep -q 'without .workflow. scope' \"$_pl_push_err\"; then",
            f'    echo "{PUBLICATION_FAILED_MARKER} reason={PUSH_REASON_TOKEN_WORKFLOW}"',
            "  else",
            f'    echo "{PUBLICATION_FAILED_MARKER} reason={PUSH_REASON_REJECTED}"',
            "  fi",
            "fi",
            'rm -f "$_pl_push_err"',
            '[ "$_pl_push_rc" -eq 0 ] || (exit "$_pl_push_rc")',
        ]
        return "\n".join(indent + line for line in lines)

    def _build_git_push_shell(
        self, safe_target: str, *, resume_rebase: bool, repo_index: int = 0
    ) -> str:
        """Build the post-exec push.

        ``--force-with-lease`` runs only after this repository's resume
        rebase moved HEAD. A no-op rebase pushes fast-forward only. An
        amended or squashed tip is refused, and the reason is written to
        ``evidence/push-refused-<repo_index>.txt``.
        """

        if not resume_rebase:
            return self._classified_push(f"git push origin {safe_target}", "  ")
        rebased_marker, refused_log = self._resume_repo_evidence(repo_index)
        rebased_env = f"PRELOOP_RESUME_REBASED_{repo_index}"
        remote_ref = f"origin/{safe_target}"
        return "\n".join(
            [
                (
                    f"  if [ -f {rebased_marker} ] || "
                    f'[ "${{{rebased_env}:-}}" = "1" ]; then'
                ),
                self._classified_push(
                    f"git push --force-with-lease origin {safe_target}", "    "
                ),
                f"  elif git merge-base --is-ancestor {remote_ref} HEAD; then",
                self._classified_push(f"git push origin {safe_target}", "    "),
                "  else",
                f"    mkdir -p {EVIDENCE_DIR_PATH}",
                "    {",
                (f'      echo "Refusing non-fast-forward push of {safe_target}."'),
                ('      echo "The resume rebase did not move HEAD, so an amended"'),
                (
                    '      echo "or squashed commit cannot replace the '
                    'reviewed history."'
                ),
                (
                    f'      echo "remote $(git rev-parse {remote_ref} '
                    f'2>/dev/null || echo missing)"'
                ),
                '      echo "local $(git rev-parse HEAD)"',
                f"    }} > {refused_log}",
                (f'    echo "Refusing non-fast-forward push; wrote {refused_log}"'),
                "    exit 1",
                "  fi",
            ]
        )

    def _build_repository_clone_command_block(
        self,
        *,
        repo_config: Dict[str, Any],
        repo_index: int,
        execution_context: Dict[str, Any],
        source_branch: str,
        target_branch: str,
        commit_sha: Optional[str],
        trigger_data: Dict[str, Any],
        credentials: Optional[Dict[int, GitCredential]] = None,
        only_repository: bool = False,
        cloned: Optional[list[Dict[str, Any]]] = None,
    ) -> Optional[list[str]]:
        """Build shell command blocks for one repository.

        Any resolved credential is recorded in ``credentials`` rather than
        written into the clone URL, so the remote stored in ``.git/config``
        never contains a secret (issue #173). The checkout itself is recorded
        in ``cloned`` for the submodule step.
        """

        repo_url = self._resolve_repository_clone_url(
            repo_config, repo_index, execution_context, trigger_data
        )
        if not repo_url:
            self.logger.error(
                "No repository URL: repository_index=%s config_keys=%s",
                repo_index + 1,
                sorted(repo_config),
            )
            return None

        credential = self._build_git_credential(
            repo_url, repo_config, execution_context
        )
        if credential is not None and credentials is not None:
            credentials[repo_index] = credential

        # The URL that reaches `git clone` is always credential-free.
        repo_url = strip_url_credentials(repo_url)
        full_path = self._resolve_repository_clone_path(repo_config, repo_index)
        if cloned is not None:
            cloned.append({"index": repo_index, "path": full_path, "url": repo_url})
        explicit = execution_context.get("_git_explicit_source_branch", source_branch)
        repo_source = self._repository_source_branch(
            repo_config,
            repo_index,
            explicit,
            trigger_data,
            only_repository=only_repository,
        )
        # No branch known before the clone: follow the remote HEAD, which is
        # the repository's default branch whatever its name.
        follow_remote_head = not repo_source or bool(
            repo_config.get("use_remote_default")
            and not (
                only_repository and self._continued_branch(repo_config, trigger_data)
            )
        )
        repo_target = str(repo_config.get("target_branch") or "") or target_branch
        fix = self._default_branch_fix(execution_context, repo_url)
        if fix and (red_target := self._ci_health_target(execution_context, red=True)):
            repo_source = fix[0]
            repo_target = red_target
        pin_sha = self._repository_pin_sha(repo_config)
        if pin_sha:
            commands = [
                self._build_git_pre_clone_shell(full_path),
                self._build_pinned_clone_shell(
                    repo_url, full_path, pin_sha, repo_target
                ),
                self._build_git_clone_validation_shell(
                    full_path=full_path,
                    source_branch=pin_sha,
                    target_branch=repo_target,
                    commit_sha=pin_sha,
                ),
            ]
        else:
            clone_branch = self._resolve_repository_clone_branch(
                repo_config,
                commit_sha=commit_sha,
                source_branch=repo_source,
                trigger_data=trigger_data,
                only_repository=only_repository,
            )
            commands = [
                self._build_git_pre_clone_shell(full_path),
                self._build_git_clone_shell(repo_url, full_path, clone_branch),
                self._build_git_branch_setup_shell(
                    full_path=full_path,
                    commit_sha=commit_sha,
                    source_branch=repo_source,
                    target_branch=repo_target,
                    trigger_data=trigger_data,
                    use_remote_default=follow_remote_head,
                    execution_context=execution_context,
                ),
                self._build_git_clone_validation_shell(
                    full_path=full_path,
                    source_branch=(
                        "remote HEAD"
                        if follow_remote_head and not commit_sha
                        else repo_source
                    ),
                    target_branch=repo_target,
                    commit_sha=commit_sha,
                ),
            ]
            if self._is_resume_execution(execution_context):
                git_config = execution_context.get("git_clone_config") or {}
                if not isinstance(git_config, dict):
                    git_config = {}
                base_branch = self._resolve_resume_base_branch(
                    git_config, repo_config, trigger_data, repo_index
                )
                rebase_shell = self._build_git_resume_rebase_shell(
                    full_path=full_path,
                    base_branch=base_branch,
                    repo_index=repo_index,
                )
                if rebase_shell:
                    commands.append(rebase_shell)
                    execution_context["_git_resume_rebase"] = True
        if execution_context.get("read_only_review") and execution_context.get(
            "read_only_base_sha"
        ):
            commands.append(
                self._build_review_base_fetch_shell(
                    full_path, execution_context["read_only_base_sha"], pin_sha
                )
            )
        return commands

    def _build_submodule_shell(
        self,
        cloned: list[Dict[str, Any]],
        credentials: Dict[int, GitCredential],
        execution_context: Dict[str, Any],
    ) -> str:
        """Build the submodule step and register its credentials.

        Args:
            cloned: ``index``, ``path`` and ``url`` of every cloned repository.
            credentials: Resolved credentials by repository index.
            execution_context: Execution context, extended in place.

        Returns:
            Shell that runs after every clone, rebase and base fetch.
        """
        base = execution_context.get("read_only_base_sha")
        if not base:
            target = _validated_git_ref(
                self._extract_target_branch_from_trigger(
                    execution_context.get("trigger_event_data") or {}
                )
            )
            base = f"refs/remotes/origin/{target}" if target else None
        execution_context[self.SUBMODULE_ENV_CONTEXT_KEY] = access_env(
            [(item["url"], credentials.get(item["index"])) for item in cloned],
            execution_context,
        )
        return checkout_shell(
            [
                {"path": item["path"], "url": item["url"], "base": base}
                for item in cloned
            ],
            execution_context,
            store=GIT_CREDENTIALS_FILE,
        )

    def _evidence_exclude_commands(self, execution_context: Dict[str, Any]) -> list:
        """Evidence exclude for every checkout the clone step produced."""
        git_config = execution_context.get("git_clone_config") or {}
        if not isinstance(git_config, dict):
            return []
        try:
            repositories = self._resolve_git_clone_repositories(
                execution_context, git_config
            )
        except Exception:  # pragma: no cover - best effort, never fails a run
            return []
        shells = []
        for idx, repo_config in enumerate(repositories or []):
            if not isinstance(repo_config, dict):
                continue
            path = self._resolve_repository_clone_path(repo_config, idx)
            shell = self._build_evidence_exclude_shell(path)
            # Delivery reports never publish Git changes and can have
            # hundreds of checkouts within a single launch payload.
            if (execution_context.get("agent_config") or {}).get(
                "report_kind"
            ) == "delivery_report":
                if shell:
                    shells.append(f"( {shell} )")
                continue
            # Ignore only new Python bytecode. Tracked files remain stageable.
            cache = (
                f"( cd {shlex.quote(path)} "
                "&& [ -e .git ] && file=$(git rev-parse --git-path info/exclude) "
                '&& mkdir -p "$(dirname "$file")" '
                """&& { grep -qxF '**/__pycache__/*.pyc' "$file" 2>/dev/null """
                """|| printf '\\n%s\\n' '**/__pycache__/*.pyc' >> "$file"; } ) || true"""
            )
            # Scope best-effort failures to the excludes. The caller chains
            # this after clone with && and must still see clone failures.
            excludes = f"{shell} && {cache}" if shell else cache
            shells.append(f"( {excludes} )")
        return shells

    @staticmethod
    def _build_evidence_exclude_shell(full_path: str) -> str:
        """Keep platform evidence out of the agent's commits.

        ``EVIDENCE_DIR_PATH`` sits inside a checkout cloned at ``/workspace``.
        A resume writes markers there (``resume-rebased``, the PR template)
        before the agent runs, and an agent that commits with ``git add -A``
        then publishes them; the verification gate matches no rule for
        ``evidence/`` and refuses the repair. A local exclude keeps them
        untracked without touching the repository's own ``.gitignore``.
        """
        root = full_path.rstrip("/")
        if not EVIDENCE_DIR_PATH.startswith(root + "/"):
            return ""
        relative = EVIDENCE_DIR_PATH[len(root) :].rstrip("/") + "/"
        q_path = shlex.quote(full_path)
        q_entry = shlex.quote(relative)
        q_dir = shlex.quote(relative.strip("/"))
        return (
            f"( cd {q_path} 2>/dev/null "
            # A repository that tracks its own top-level evidence/ keeps it:
            # excluding it would silently drop new agent files there.
            f"&& ! git ls-files --error-unmatch {q_dir} >/dev/null 2>&1 "
            "&& _pl_exclude=$(git rev-parse --git-path info/exclude 2>/dev/null) "
            '&& mkdir -p "$(dirname "$_pl_exclude")" '
            f'&& {{ grep -qxF {q_entry} "$_pl_exclude" 2>/dev/null '
            f"|| printf '%s\\n' {q_entry} >> \"$_pl_exclude\"; }} ) || true"
        )

    def _prepare_git_clone_command(self, execution_context: Dict[str, Any]) -> str:
        """
        Prepare git clone commands for multiple repositories with branch management.

        Args:
            execution_context: Execution context

        Returns:
            Git clone commands string (multiple commands joined with &&) or empty string
        """
        try:
            git_config = execution_context.get("git_clone_config", {})
            repositories = self._resolve_git_clone_repositories(
                execution_context, git_config
            )
            if not repositories:
                if (
                    execution_context.get("read_only_review") is True
                    or git_config.get("publication_mode") == "read_only"
                ):
                    raise ValueError(
                        "Read-only review requires its admitted repository"
                    )
                return ""

            (
                source_branch,
                target_branch,
                commit_sha,
                git_user_name,
                git_user_email,
            ) = self._resolve_git_branch_plan(execution_context, git_config)
            trigger_data = execution_context.get("trigger_event_data", {})
            git_setup_commands = self._build_git_global_setup_commands(
                git_user_name, git_user_email
            )

            clone_commands: list[str] = []
            cloned: list[Dict[str, Any]] = []
            credentials: Dict[int, GitCredential] = {}
            configured_repos_count = 0
            for idx, repo_config in enumerate(repositories):
                command_block = self._build_repository_clone_command_block(
                    repo_config=repo_config,
                    repo_index=idx,
                    execution_context=execution_context,
                    source_branch=source_branch,
                    target_branch=target_branch,
                    commit_sha=commit_sha,
                    trigger_data=trigger_data,
                    credentials=credentials,
                    only_repository=len(repositories) == 1,
                    cloned=cloned,
                )
                if command_block is None:
                    continue

                clone_commands.extend(command_block)
                configured_repos_count += 1
                full_path = self._resolve_repository_clone_path(repo_config, idx)
                self.logger.info(
                    f"Prepared git clone for {full_path}: "
                    f"source={source_branch}, target={target_branch}"
                )

            if configured_repos_count == 0:
                error_msg = (
                    f"FATAL: Git clone configured with {len(repositories)} repositories "
                    f"but could not resolve repository URLs for any of them. "
                    f"Please ensure 'repository_url' is set in git_clone_config.repositories, "
                    f"or that the flow is triggered by a webhook with repository information."
                )
                self.logger.error(error_msg)
                return f'echo "{error_msg}" && exit 1'

            clone_commands.append(
                self._build_submodule_shell(cloned, credentials, execution_context)
            )

            # Stash the credentials on the context so the agent can pass them
            # to the container as environment variables. They must never be
            # rendered into the script itself, which is echoed by some images
            # and can end up in `kubectl describe`.
            self._register_git_credentials(execution_context, credentials)

            credential_setup = build_credential_setup_shell(
                use_http_path=needs_http_path_scoping(credentials.values())
            )

            execution_context["_git_target_branch"] = target_branch
            execution_context["_git_source_branch"] = source_branch
            script = " && ".join(
                git_setup_commands + [credential_setup] + clone_commands
            )
            if (execution_context.get("agent_config") or {}).get(
                "report_kind"
            ) == "delivery_report":
                from preloop.utils.git_credentials import (
                    build_credentials_file_content,
                )

                # The mounted seed already installed the credential store. Keep
                # its contents out of argv/env even for distinct tracker tokens.
                credential_setup = (
                    "export GIT_TERMINAL_PROMPT=0; "
                    "git config --global credential.helper "
                    f"'store --file={GIT_CREDENTIALS_FILE}'"
                )
                if needs_http_path_scoping(credentials.values()):
                    credential_setup += (
                        " && git config --global credential.useHttpPath true"
                    )
                script = " && ".join(
                    git_setup_commands + [credential_setup] + clone_commands
                )
                execution_context[SETUP_CONTEXT_KEY] = encode_setup(
                    script,
                    build_credentials_file_content(credentials.values()),
                    len(repositories),
                )
                return setup_shell()
            return script

        except LaunchPayloadTooLargeError:
            raise
        except Exception as e:
            self.logger.error(f"Error preparing git clone command: {type(e).__name__}")
            if (
                "conversation_workspace_repositories" in execution_context
                or execution_context.get("read_only_review") is True
                or (execution_context.get("git_clone_config") or {}).get(
                    "publication_mode"
                )
                == "read_only"
            ):
                raise
            return ""

    def _resolve_bitbucket_api_email(
        self,
        repo_config: Dict[str, Any],
        execution_context: Dict[str, Any],
    ) -> str:
        """The Basic-auth email for a Bitbucket API token, or empty.

        Shipped in ``git_credentials_map`` by the orchestrator only when the
        tracker authenticates with a personal API token, the one credential
        kind whose Bearer form Bitbucket can refuse. Constrained to safe
        characters because it is interpolated into the post-execution shell.
        """
        git_credentials_map = execution_context.get("git_credentials_map") or {}
        for tracker_id in (
            (repo_config or {}).get("tracker_id"),
            execution_context.get("trigger_tracker_id"),
        ):
            if not tracker_id:
                continue
            creds = git_credentials_map.get(tracker_id) or {}
            if not (creds.get("token") and creds.get("email")):
                continue
            if str(creds.get("auth_type") or "").lower() == MANAGED_AUTH_TYPE:
                # A managed access token is Bearer-only. Mirror the client's
                # rule here so the generated shell never retries with Basic,
                # whatever metadata the credential entry happens to carry.
                return ""
            email = str(creds["email"])
            if re.fullmatch(r"[A-Za-z0-9._%+@-]+", email):
                return email
            self.logger.warning(
                "Ignoring a Bitbucket Basic-auth email with unexpected characters"
            )
            return ""
        return ""

    def _build_pr_or_mr_create_shell(
        self,
        *,
        execution_context: Dict[str, Any],
        git_config: Dict[str, Any],
        token_ref: str,
        tracker_type: Optional[str],
        host_kind: Optional[str],
        repo_url: Optional[str],
        safe_target: str,
        safe_source: str,
        repo_config: Optional[Dict[str, Any]] = None,
        repo_index: int = 0,
    ) -> str:
        """Build post-push PR/MR creation. JSON is encoded by python in-container."""

        supported = {"github", "gitlab", "bitbucket"}
        effective_type = tracker_type if tracker_type in supported else host_kind
        if effective_type not in supported or not token_ref or not repo_url:
            if git_config.get("create_pull_request"):
                self.logger.warning(
                    "create_pull_request is enabled but PR/MR creation was skipped "
                    "(tracker_type=%r host_kind=%r repo_url=%s)",
                    tracker_type,
                    host_kind,
                    repo_url_log_location(repo_url) if repo_url else "missing",
                )
            return ""

        trigger_data = execution_context.get("trigger_event_data") or {}
        flow_title = interpolate_git_config_text(
            git_config.get("pull_request_title"), trigger_data
        )
        flow_body = interpolate_git_config_text(
            git_config.get("pull_request_description"), trigger_data
        )
        issue_number = extract_issue_number_from_trigger(trigger_data) or ""
        flow_name = execution_context.get("flow_name") or "Automated changes"
        preloop_url = os.getenv("PRELOOP_URL", "http://localhost:8000").rstrip("/")
        execution_id = str(execution_context.get("execution_id") or "")
        execution_link = (
            f"{preloop_url}/console/flows/executions/{execution_id}"
            if execution_id
            else ""
        )

        fix = self._default_branch_fix(execution_context, repo_url)
        fix_title = fix[1] if fix and fix[0] == safe_source else ""
        default_base = (repo_config or {}).get("default_branch")
        uses_default_base = (
            safe_source == default_base
            if default_base
            else not (
                (repo_config or {}).get("source_branch")
                or git_config.get("source_branch")
            )
        )
        fix_label = (
            str(git_config.get("default_branch_fix_label") or "")
            if fix_title or uses_default_base
            else ""
        )
        prepare = (
            build_flow_pr_text_files_shell(title=flow_title, body=flow_body)
            + build_commit_pr_text_files_shell(source_branch=safe_source)
            + build_write_pr_payload_shell(
                head=safe_target,
                base=safe_source,
                kind=effective_type,
                issue_number=issue_number,
                flow_name=flow_name,
                execution_link=execution_link,
                fix_title=fix_title,
                fix_label=fix_label,
            )
        )
        if effective_type == "github":
            repo_parts = strip_url_credentials(repo_url).rstrip("/").split("/")
            if len(repo_parts) < 2:
                return ""
            owner = repo_parts[-2]
            repo = repo_parts[-1].replace(".git", "")
            curl_cmd = f"""
    echo "Creating pull request on GitHub..."
    if [ ! -s {PR_PAYLOAD_FILE} ]; then
      echo "PR payload was not written; skipping create"
    else
      HTTP_CODE=$(curl -sS -o {PR_RESPONSE_FILE} -w "%{{http_code}}" \\
        -X POST \\
        -H "Authorization: token {token_ref}" \\
        -H "Accept: application/vnd.github.v3+json" \\
        -H "Content-Type: application/json" \\
        --data-binary @{PR_PAYLOAD_FILE} \\
        https://api.github.com/repos/{owner}/{repo}/pulls \\
        || echo "000")
      echo "PR create HTTP $HTTP_CODE"
      if [ "$HTTP_CODE" != "201" ]; then
        echo "PR create response:"
        cat {PR_RESPONSE_FILE} 2>/dev/null || true
      fi
    fi
"""
            return (
                prepare
                + curl_cmd
                + (
                    _github_fix_label_shell(
                        token_ref=token_ref,
                        api_url=f"https://api.github.com/repos/{owner}/{repo}",
                        label=fix_label,
                    )
                    if fix_label
                    else ""
                )
                + build_github_pr_capture_shell(
                    token_ref=token_ref,
                    owner=owner,
                    repo=repo,
                    branch=safe_target,
                    execution_link=execution_link,
                )
            )

        if effective_type == "bitbucket":
            from urllib.parse import urlparse as _urlparse

            parsed = _urlparse(strip_url_credentials(repo_url))
            repo_path = (parsed.path or "").lstrip("/").removesuffix(".git")
            repo_path = repo_path.rstrip("/")
            if len([part for part in repo_path.split("/") if part]) != 2:
                return ""
            api_url = (
                f"https://api.bitbucket.org/2.0/repositories/{repo_path}/pullrequests"
            )
            api_email = self._resolve_bitbucket_api_email(
                repo_config or {}, execution_context
            )
            create_curl = f"""curl -sS -o {PR_RESPONSE_FILE} -w "%{{http_code}}" \\
        -X POST \\
        -H "$PRELOOP_BB_AUTH" \\
        -H "Content-Type: application/json" \\
        --data-binary @{PR_PAYLOAD_FILE} \\
        "{api_url}" \\
        || echo "000\""""
            basic_retry = ""
            if api_email:
                # A personal API token can be refused as Bearer; the tracker
                # client falls back to Basic <email>:<token> and so does this
                # shell. PRELOOP_BB_AUTH carries the surviving scheme into the
                # capture shell's lookup and body update.
                basic_retry = f"""
      if [ "$HTTP_CODE" = "401" ]; then
        echo "Bearer auth was refused; retrying with Basic auth"
        PRELOOP_BB_AUTH="Authorization: Basic $(printf '%s' "{api_email}:{token_ref}" | python3 -c 'import base64,sys;sys.stdout.write(base64.b64encode(sys.stdin.buffer.read()).decode())')"
        HTTP_CODE=$({create_curl})
      fi
"""
            curl_cmd = f"""
    echo "Creating pull request on Bitbucket..."
    PRELOOP_BB_AUTH="Authorization: Bearer {token_ref}"
    if [ ! -s {PR_PAYLOAD_FILE} ]; then
      echo "PR payload was not written; skipping create"
    else
      HTTP_CODE=$({create_curl})
{basic_retry}      echo "PR create HTTP $HTTP_CODE"
      if [ "$HTTP_CODE" != "201" ]; then
        echo "PR create response:"
        cat {PR_RESPONSE_FILE} 2>/dev/null || true
      fi
    fi
"""
            return (
                prepare
                + curl_cmd
                + build_bitbucket_pr_capture_shell(
                    repo_path=repo_path,
                    branch=safe_target,
                    execution_link=execution_link,
                )
            )

        from urllib.parse import quote, urlparse

        parsed_url = urlparse(strip_url_credentials(repo_url))
        scheme = parsed_url.scheme
        if scheme not in {"http", "https"}:
            self.logger.warning(
                "create_pull_request is enabled but GitLab MR creation was "
                "skipped: unsupported repository URL scheme %s",
                scheme,
            )
            return ""
        gitlab_host = parsed_url.netloc
        if "@" in gitlab_host:
            gitlab_host = gitlab_host.split("@")[-1]
        repo_path = (parsed_url.path or "").strip("/").removesuffix(".git")
        if not gitlab_host or not repo_path:
            return ""
        encoded_path = quote(repo_path, safe="")
        self.logger.info("Creating GitLab MR (create_pr=%s)", True)
        rejected = f"{EVIDENCE_DIR_PATH}/mr-rejected-{repo_index}"
        curl_cmd = f"""
    echo "Creating Merge Request on {gitlab_host}..."
    MR_CREATE_HTTP=000
    if [ ! -s {PR_PAYLOAD_FILE} ]; then
      echo "MR payload was not written; skipping create"
    else
      # Retry only an explicit missing-ref rejection, never an ambiguous POST.
      # Allow 63 seconds for a newly pushed ref to become visible to GitLab.
      attempt=0
      for delay in 0 1 2 4 8 16 32; do
        if [ "$delay" -gt 0 ]; then
          echo "GitLab cannot see the pushed source branch yet, retrying in ${{delay}}s"
          mv {PR_RESPONSE_FILE} {rejected}-$attempt.json || break
          sleep "$delay" || break
        fi
        attempt=$((attempt + 1))
        MR_CREATE_HTTP=$(curl -sS --connect-timeout 5 --max-time 15 \\
          -o {PR_RESPONSE_FILE} -w "%{{http_code}}" \\
          -X POST \\
          -H "PRIVATE-TOKEN: {token_ref}" \\
          -H "Content-Type: application/json" \\
          --data-binary @{PR_PAYLOAD_FILE} \\
          "{scheme}://{gitlab_host}/api/v4/projects/{encoded_path}/merge_requests" \\
          || echo "000")
        echo "MR create HTTP $MR_CREATE_HTTP"
        [ "$MR_CREATE_HTTP" = 400 ] || break
        python3 - {PR_RESPONSE_FILE} <<'PRELOOP_MR_RETRY' || break
import json, sys
from pathlib import Path
try:
    with Path(sys.argv[1]).open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        sys.exit(1)
    # Both expected objects have one field. Reject duplicate keys as ambiguous.
    response = json.loads(
        raw, object_pairs_hook=lambda pairs: dict(pairs) if len(pairs) == 1 else None
    )
except (ValueError, OSError, RecursionError):
    sys.exit(1)
sys.exit(response != {{"message": {{"source_branch": ["does not exist"]}}}})
PRELOOP_MR_RETRY
      done
    fi
"""
        expected_url = execution_context.get("feedback_pr_url") or ""
        return (
            prepare
            + f"\n    rm -f {rejected}-[0-9].json\n"
            + ("" if expected_url else curl_cmd)
            + build_gitlab_mr_capture_shell(
                token_ref=token_ref,
                gitlab_host=gitlab_host,
                expected_url=expected_url,
                scheme=scheme,
                encoded_path=encoded_path,
                branch=safe_target,
                target=safe_source,
                execution_link=execution_link,
            )
        )

    def _build_report_publication_commands(
        self,
        *,
        execution_context: Dict[str, Any],
        git_config: Dict[str, Any],
        repositories: list[Dict[str, Any]],
    ) -> str:
        """Post-execution block that lands the run's report as a pull request.

        Runs for flows whose agent has no write tools at all (issue #648): the
        agent produced a document in the workspace, and the platform, after the
        container's agent has exited, offers it to the repository through the
        flow's own pull request configuration. Every refusal still prints the
        marker, so the run reports what happened instead of silently skipping.
        """
        from preloop.services.report_publication import (
            ReportPublicationError,
            build_failed_report_publication_shell,
            build_report_publication_shell,
            resolve_report_publication,
        )

        try:
            plan = resolve_report_publication(git_config)
        except ReportPublicationError as error:
            self.logger.warning("Report publication refused: %s", type(error).__name__)
            return build_failed_report_publication_shell(error.reason)
        if plan is None:
            return ""

        fields = plan.as_marker_fields()
        if not git_config.get("create_pull_request"):
            self.logger.warning(
                "report_publication is enabled but create_pull_request is not"
            )
            return build_failed_report_publication_shell(
                "pull_request_disabled", fields
            )
        # Multi repository publishing is out of scope: with more than one
        # checkout there is no single repository the document belongs to, and
        # guessing one would write into a repository nobody nominated.
        if len(repositories) != 1:
            self.logger.warning(
                "report_publication needs exactly one repository, found %s",
                len(repositories),
            )
            return build_failed_report_publication_shell(
                "repository_missing" if not repositories else "repository_ambiguous",
                fields,
            )

        repo_config = repositories[0]
        clone_path = self._resolve_repository_clone_path(repo_config, 0)
        token, tracker_type, _ = self._resolve_repository_token(
            repo_config, execution_context
        )
        trigger_data = execution_context.get("trigger_event_data", {})
        repo_url = self._resolve_repository_clone_url(
            repo_config, 0, execution_context, trigger_data
        )
        host_kind = (
            tracker_host_kind(strip_url_credentials(repo_url)) if repo_url else None
        )
        token_ref = ""
        if token:
            token_ref = "${%s}" % self._register_git_api_token(
                execution_context, 0, token
            )
        base_branch = _validated_git_ref(
            str(
                execution_context.get("_git_source_branch")
                or git_config.get("source_branch")
                or "main"
            )
        )
        if base_branch is None:
            self.logger.warning("Report publication has no usable base branch")
            return build_failed_report_publication_shell(
                "base_branch_unavailable", fields
            )
        if plan.branch == base_branch:
            # Known only at runtime: an override of `main` with source_branch
            # `main` would push HEAD to the default branch.
            self.logger.warning(
                "report_publication.branch equals the base branch %s",
                base_branch,
            )
            return build_failed_report_publication_shell(
                "invalid_configuration", fields
            )
        pull_request_shell = self._build_pr_or_mr_create_shell(
            execution_context=execution_context,
            git_config=git_config,
            token_ref=token_ref,
            tracker_type=tracker_type,
            host_kind=host_kind,
            repo_url=repo_url,
            safe_target=plan.branch,
            safe_source=base_branch,
            repo_config=repo_config,
        )
        if not pull_request_shell:
            # No token, or a provider with no pull request API here: pushing a
            # branch nobody can review is not the promised outcome.
            return build_failed_report_publication_shell("provider_unsupported", fields)

        return build_report_publication_shell(
            plan,
            clone_path=clone_path,
            base_branch=base_branch,
            git_user_name=str(git_config.get("git_user_name") or "Preloop"),
            git_user_email=str(git_config.get("git_user_email") or "hello@preloop.ai"),
            push_auth_shell=build_push_auth_setup_shell(
                token_ref=token_ref,
                username=self._resolve_git_username(
                    repo_config, execution_context, host_kind, tracker_type
                ),
            ),
            pull_request_shell=pull_request_shell,
            publication_guard=git_output_guard(execution_context),
        )

    def _wants_readonly_checkout_evidence(
        self, execution_context: Dict[str, Any]
    ) -> bool:
        """True for opted-in maintenance/product audits that must freeze HEAD.

        Isolated publication keeps its own exporter. Write-enabled flows
        (``create_pull_request``) keep the existing push/PR path.
        """
        git_config = execution_context.get("git_clone_config") or {}
        if git_config.get("publication_mode") == "isolated":
            return False
        if git_config.get("create_pull_request"):
            return False
        trigger = execution_context.get("trigger_event_data") or {}
        payload = trigger.get("payload") if isinstance(trigger, dict) else trigger
        if not isinstance(payload, dict):
            payload = {}
        envelope = payload.get("security_maintenance")
        if isinstance(envelope, dict) and str(envelope.get("kind") or "") in {
            "baseline",
            "recheck",
            "audit",
        }:
            return True
        if isinstance(payload.get("product_provenance"), dict):
            return True
        return git_config.get("checkout_evidence") in {True, "required", "readonly"}

    def _readonly_checkout_evidence_commands(
        self, repositories: list[Dict[str, Any]], execution_context: Dict[str, Any]
    ) -> str:
        """Export frozen HEAD bundles without commit, push, PR, or write creds."""
        from preloop.services.product_provenance import (
            ProductProvenanceError,
            clone_path_slug,
        )

        parts = [f"mkdir -p {EVIDENCE_DIR_PATH}\n"]
        if len(repositories) == 1:
            path = self._resolve_repository_clone_path(repositories[0], 0)
            dest = EVIDENCE_DIR_PATH
            parts.append(
                f"cd {shlex.quote(path)} || exit 1\n"
                f"{git_output_guard(execution_context)}"
                f"mkdir -p {shlex.quote(dest)}\n"
                f"git bundle create {shlex.quote(dest)}/branch.bundle HEAD || exit 1\n"
                f"git rev-parse HEAD > {shlex.quote(dest)}/HEAD.txt || exit 1\n"
                "cd /workspace\n"
            )
            return "".join(parts)
        for idx, repo_config in enumerate(repositories):
            path = self._resolve_repository_clone_path(repo_config, idx)
            try:
                slug = clone_path_slug(str(repo_config.get("clone_path") or path))
            except ProductProvenanceError:
                return (
                    "echo 'Checkout-evidence clone_path is not a safe "
                    "repository slug' >&2; exit 1"
                )
            dest = f"{EVIDENCE_DIR_PATH}/repos/{slug}"
            parts.append(
                f"cd {shlex.quote(path)} || exit 1\n"
                f"{git_output_guard(execution_context)}"
                f"mkdir -p {shlex.quote(dest)}\n"
                f"git bundle create {shlex.quote(dest)}/branch.bundle HEAD || exit 1\n"
                f"git rev-parse HEAD > {shlex.quote(dest)}/HEAD.txt || exit 1\n"
            )
        parts.append("cd /workspace\n")
        return "".join(parts)

    def _report_publication_refusal_prefix(
        self, git_config: Dict[str, Any], reason: str
    ) -> str:
        """Marker-only prefix so a refused publication is never silent."""
        from preloop.services.report_publication import (
            ReportPublicationError,
            build_failed_report_publication_shell,
            resolve_report_publication,
        )

        fields: Dict[str, str] = {}
        try:
            plan = resolve_report_publication(git_config)
            if plan is not None:
                fields = plan.as_marker_fields()
        except ReportPublicationError as error:
            # Invalid leftover config: still print a marker with empty fields
            # so a refused publication is never silent.
            self.logger.warning(
                "Report publication plan unavailable for refusal marker: %s",
                type(error).__name__,
            )
        return build_failed_report_publication_shell(reason, fields) + "\n"

    def _combine_report_publication_and_push(
        self,
        *,
        git_config: Dict[str, Any],
        repositories: list[Dict[str, Any]],
        publication_commands: str,
        push_commands: str,
        source_branch: str,
    ) -> str:
        """Refuse publication when the checkout already has agent commits.

        Report publication assumes a read-only agent. If the checkout is
        ahead of the base branch, those commits must take the normal push
        path instead of being dropped while a clean report receipt is stored.
        """
        from preloop.services.report_publication import (
            build_failed_report_publication_shell,
        )

        clone_path = "/workspace"
        if repositories:
            clone_path = self._resolve_repository_clone_path(repositories[0], 0)
        safe_base = _validated_git_ref(str(source_branch or "main")) or "main"
        fields: Dict[str, str] = {}
        try:
            from preloop.services.report_publication import (
                ReportPublicationError,
                resolve_report_publication,
            )

            plan = resolve_report_publication(git_config)
            if plan is not None:
                fields = plan.as_marker_fields()
        except ReportPublicationError as error:
            # Invalid leftover config: still print write_flow_conflict so
            # agent commits take the normal push path with a marker.
            self.logger.warning(
                "Report publication plan unavailable for write-flow conflict: %s",
                type(error).__name__,
            )
        refusal = build_failed_report_publication_shell("write_flow_conflict", fields)
        return (
            f"cd {shlex.quote(clone_path)} 2>/dev/null || true\n"
            f"COMMIT_COUNT=$(git rev-list --count origin/{safe_base}..HEAD "
            f"2>/dev/null || git rev-list --count {safe_base}..HEAD "
            f'2>/dev/null || echo "0")\n'
            f'if [ "$COMMIT_COUNT" -gt "0" ]; then\n'
            f'  echo "Report publication refused: checkout has commits '
            f'ahead of {safe_base}"\n'
            f"  {refusal}\n"
            f"{push_commands}\n"
            "else\n"
            f"{publication_commands}\n"
            "fi\n"
        )

    def _prepare_git_post_execution_commands(
        self, execution_context: Dict[str, Any]
    ) -> str:
        """
        Prepare git commands to run after agent execution (push, PR/MR creation).

        Args:
            execution_context: Execution context

        Returns:
            Shell command string for post-execution git operations
        """
        # Delivery reports inspect repository history and may propose tracker
        # updates, but never publish repository changes. Older presets have
        # legacy clone config: create_pull_request=False alone still enables
        # pushes and embeds a credential-refresh client for every repository.
        # Keep those scripts and publication capabilities out of report runs.
        if (execution_context.get("agent_config") or {}).get(
            "report_kind"
        ) == "delivery_report":
            return ""
        if (
            execution_context.get("read_only_review")
            or (execution_context.get("git_clone_config") or {}).get("publication_mode")
            == "read_only"
        ):
            return ""
        # Invalid configured gates must fail before the legacy broad exception
        # handler, which otherwise turns a policy failure into no post commands.
        verification_policy = resolve_verification_policy(
            execution_context.get("git_clone_config") or {}
        )
        try:
            git_config = execution_context.get("git_clone_config", {})

            if not git_config:
                self.logger.debug("No git_clone_config in execution context")
                return ""

            # Match clone: empty repositories still falls back to the trigger
            # project, otherwise post-exec would skip a repo that was cloned.
            repositories = self._resolve_git_clone_repositories(
                execution_context, git_config
            )
            report_block = git_config.get("report_publication")
            publishes_report = isinstance(report_block, dict) and report_block.get(
                "enabled"
            )
            if not repositories:
                if publishes_report:
                    # A publishing flow with nothing to publish into still
                    # discloses why, instead of skipping in silence.
                    return self._build_report_publication_commands(
                        execution_context=execution_context,
                        git_config=git_config,
                        repositories=repositories,
                    )
                self.logger.debug("No repositories in git_clone_config")
                return ""

            target_branch = execution_context.get("_git_target_branch")
            source_branch = execution_context.get("_git_source_branch", "main")
            create_pr = git_config.get("create_pull_request", False)

            if git_config.get("publication_mode") == "isolated":
                # No publishing credentials or provider calls enter the agent.
                # Export complete history; the trusted publisher imports only
                # objects in a fresh bare repo, never this checkout's config.
                checkpoint = (
                    "_preloop_checkpoint || { echo PRELOOP_CHECKPOINT prepublication_failed; exit 1; }\n"
                    if execution_context.get("checkpoint_env")
                    else ""
                )

                resume_trigger = execution_context.get("trigger_event_data") or {}

                def repair_shell(
                    path: str, repo_config: Dict[str, Any], idx: int = 0
                ) -> str:
                    profile = verification_policy.profile
                    if verification_policy.mode != "gate" or profile is None:
                        return ""
                    return build_whitespace_repair_shell(
                        profile=profile.model_dump(),
                        working_dir=path,
                        base_branch=str(
                            repo_config.get("pin_sha")
                            or "origin/"
                            + self._resolve_resume_base_branch(
                                git_config, repo_config, resume_trigger, idx
                            )
                        ),
                    )

                isolated_prefix = ""
                if publishes_report:
                    # Isolated mode never emits the report-publication block.
                    # Disclose the refusal so the run is not silent.
                    isolated_prefix = self._report_publication_refusal_prefix(
                        git_config, "invalid_configuration"
                    )
                if len(repositories) == 1:
                    path = self._resolve_repository_clone_path(repositories[0], 0)
                    return (
                        isolated_prefix
                        + checkpoint
                        + repair_shell(path, repositories[0])
                        + f"cd {shlex.quote(path)} || exit 1\n"
                        f"{git_output_guard(execution_context)}"
                        f"mkdir -p {EVIDENCE_DIR_PATH}\n"
                        f"git bundle create {EVIDENCE_DIR_PATH}/branch.bundle HEAD || exit 1\n"
                        f"git rev-parse HEAD > {EVIDENCE_DIR_PATH}/HEAD.txt || exit 1\n"
                        "if [ -d /preloop-publication-output ]; then\n"
                        f"  cp {EVIDENCE_DIR_PATH}/branch.bundle /preloop-publication-output/branch.bundle || exit 1\n"
                        "  if [ -f /workspace/result.json ] && [ $(wc -c < /workspace/result.json) -le 262144 ]; then\n"
                        "    cp /workspace/result.json /preloop-publication-output/result.json || exit 1\n"
                        "  fi\n"
                        "fi\n"
                        "cd /workspace\n"
                    )
                from preloop.services.product_provenance import (
                    ProductProvenanceError,
                    clone_path_slug,
                )

                parts = [checkpoint, f"mkdir -p {EVIDENCE_DIR_PATH}\n"]
                for idx, repo_config in enumerate(repositories):
                    path = self._resolve_repository_clone_path(repo_config, idx)
                    try:
                        slug = clone_path_slug(
                            str(repo_config.get("clone_path") or path)
                        )
                    except ProductProvenanceError:
                        return isolated_prefix + (
                            "echo 'Isolated publication clone_path is not a safe "
                            "repository slug' >&2; exit 1"
                        )
                    dest = f"{EVIDENCE_DIR_PATH}/repos/{slug}"
                    parts.append(
                        repair_shell(path, repo_config, idx)
                        + f"cd {shlex.quote(path)} || exit 1\n"
                        f"{git_output_guard(execution_context)}"
                        f"mkdir -p {shlex.quote(dest)}\n"
                        f"git bundle create {shlex.quote(dest)}/branch.bundle HEAD || exit 1\n"
                        f"git rev-parse HEAD > {shlex.quote(dest)}/HEAD.txt || exit 1\n"
                        "if [ -d /preloop-publication-output ]; then\n"
                        f"  mkdir -p /preloop-publication-output/repos/{slug}\n"
                        f"  cp {shlex.quote(dest)}/branch.bundle "
                        f"/preloop-publication-output/repos/{slug}/branch.bundle || exit 1\n"
                        "fi\n"
                    )
                parts.append(
                    "if [ -d /preloop-publication-output ]; then\n"
                    "  if [ -f /workspace/result.json ] && [ $(wc -c < /workspace/result.json) -le 262144 ]; then\n"
                    "    cp /workspace/result.json /preloop-publication-output/result.json || exit 1\n"
                    "  fi\n"
                    "fi\n"
                    "cd /workspace\n"
                )
                return isolated_prefix + "".join(parts)

            if self._wants_readonly_checkout_evidence(execution_context):
                evidence_commands = self._readonly_checkout_evidence_commands(
                    repositories, execution_context
                )
                if publishes_report:
                    # Leftover config: an enabled report block with
                    # create_pull_request off still prints a marker instead of
                    # skipping into evidence-only silence.
                    return (
                        self._report_publication_refusal_prefix(
                            git_config, "pull_request_disabled"
                        )
                        + evidence_commands
                    )
                return evidence_commands

            # Report publication (issue #648): the agent holds no write tools,
            # so there are no agent commits to push. The document it produced
            # is published here instead, on a stable branch, as a pull request.
            # If the checkout is already ahead of the base (a write-enabled
            # flow that also set this block), refuse publication and keep
            # the normal push path so those commits are not dropped.
            publication_commands = ""
            if publishes_report:
                publication_commands = self._build_report_publication_commands(
                    execution_context=execution_context,
                    git_config=git_config,
                    repositories=repositories,
                )

            self.logger.info(
                f"Preparing post-execution git commands: "
                f"target_branch={target_branch}, source_branch={source_branch}, "
                f"create_pr={create_pr}, repos={len(repositories)}"
            )

            if not target_branch:
                if publishes_report:
                    combined = self._combine_report_publication_and_push(
                        git_config=git_config,
                        repositories=repositories,
                        publication_commands=publication_commands,
                        push_commands="",
                        source_branch=str(source_branch or "main"),
                    )
                    if combined and execution_context.get("checkpoint_env"):
                        combined = (
                            "_preloop_checkpoint || { echo PRELOOP_CHECKPOINT "
                            "prepublication_failed; exit 1; }\n" + combined
                        )
                    return combined
                return ""

            safe_target = _validated_git_ref(target_branch)
            if not safe_target:
                self.logger.warning(
                    "Skipping post-execution git: unsafe target branch %r",
                    target_branch,
                )
                marker = (
                    'echo "PRELOOP_PUBLICATION_SKIPPED: unsafe target '
                    'branch name; nothing was pushed"'
                )
                if create_pr:
                    # A flow that must open a pull request cannot report
                    # success when nothing was pushed.
                    return f"{marker}\nexit 1"
                # Without create_pull_request the flow may never intend to
                # push (a reviewer clones read-only), so failing it would
                # break reviews; the skip is disclosed in the log instead.
                return marker
            safe_source = _validated_git_ref(source_branch)
            if source_branch and safe_source is None:
                self.logger.warning(
                    "Skipping post-execution git: unsafe source branch %r",
                    source_branch,
                )
                return ""
            if safe_source is None:
                safe_source = "main"

            post_commands = []

            publication_trigger = execution_context.get("trigger_event_data") or {}
            explicit_source = execution_context.get(
                "_git_explicit_source_branch", source_branch
            )
            default_target = safe_target
            for idx, repo_config in enumerate(repositories):
                safe_target = default_target
                repo_url = self._resolve_repository_clone_url(
                    repo_config, idx, execution_context, publication_trigger
                )
                # Each repository's PR targets its own base, not the first's.
                publication_base = (
                    _validated_git_ref(
                        self._repository_source_branch(
                            repo_config,
                            idx,
                            explicit_source,
                            publication_trigger,
                            only_repository=len(repositories) == 1,
                        )
                    )
                    or safe_source
                )
                fix = self._default_branch_fix(execution_context, repo_url)
                if fix and (
                    red_target := self._ci_health_target(execution_context, red=True)
                ):
                    publication_base, safe_target = fix[0], red_target
                resumed_on_target = publication_base == safe_target
                if resumed_on_target:
                    publication_base = _validated_git_ref(
                        self._resolve_resume_base_branch(
                            git_config, repo_config, publication_trigger, idx
                        )
                    )
                    if not publication_base or publication_base == safe_target:
                        self.logger.warning("Cannot identify a distinct PR base branch")
                        continue
                # Get clone path - handle absolute vs relative paths
                clone_path = repo_config.get("clone_path", f"/workspace-{idx + 1}")
                if clone_path.startswith("/"):
                    # Absolute path
                    full_path = clone_path
                else:
                    # Relative path - prepend /workspace/
                    full_path = f"/workspace/{clone_path}"

                # Resolve the tracker token the same way clone does, so a
                # missing tracker_id still finds the trigger-project token.
                token, tracker_type, resolved_username = self._resolve_repository_token(
                    repo_config, execution_context
                )

                # The REST API token is passed through the environment rather
                # than interpolated into the script, so it cannot leak via the
                # container command line, `kubectl describe`, or a shell trace
                # (issue #173). `token_ref` is the shell expansion to use.
                token_ref = ""
                if token:
                    token_ref = "${%s}" % self._register_git_api_token(
                        execution_context, idx, token
                    )

                host_kind = (
                    tracker_host_kind(strip_url_credentials(repo_url))
                    if repo_url
                    else None
                )
                username = self._resolve_git_username(
                    repo_config,
                    execution_context,
                    host_kind,
                    tracker_type,
                    resolved_username,
                )
                refresh_auth = ""
                repo_url = strip_url_credentials(repo_url)
                credential_map = execution_context.get("git_credentials_map") or {}
                candidate_ids = [repo_config.get("tracker_id")]
                if not execution_context.get("repository_binding"):
                    candidate_ids.append(execution_context.get("trigger_tracker_id"))
                tracker_id = next(
                    (
                        candidate
                        for candidate in candidate_ids
                        if (credential_map.get(candidate) or {}).get("token")
                    ),
                    None,
                )
                credentials = credential_map.get(tracker_id) or {}
                credential_auth = str(credentials.get("auth_type") or "").lower()
                managed_bitbucket = (
                    credential_auth == MANAGED_AUTH_TYPE
                    and str(tracker_type or "").lower() == "bitbucket"
                )
                if (
                    credential_auth in APP_AUTH_TYPES
                    and str(tracker_type or "").lower() == "github"
                ) or managed_bitbucket:
                    # Hosted legacy publication reacquires credentials from the
                    # controller right before push and PR REST calls: GitHub
                    # App installation tokens and managed Bitbucket Cloud
                    # access tokens both outlive their launch copy only on the
                    # control plane. The runner receives an access token and
                    # its git username, never a refresh token.
                    from preloop.api.endpoints.publication_credentials import (
                        mint_publication_capability,
                    )
                    from preloop.config import settings
                    from preloop.agents import publication_auth_client

                    capability_var = f"PRELOOP_PUBLICATION_CAPABILITY_{idx}"
                    execution_context.setdefault("_publication_refresh_env", {})[
                        capability_var
                    ] = mint_publication_capability(
                        account_id=str(execution_context["account_id"]),
                        execution_id=str(execution_context["execution_id"]),
                        tracker_id=str(tracker_id),
                        repository_url=repo_url,
                    )
                    token_var = self._register_git_api_token(
                        execution_context, idx, token or ""
                    )
                    token_ref = "${%s}" % token_var
                    client_source = Path(publication_auth_client.__file__).read_text()
                    refresh_url = (
                        settings.preloop_url.rstrip("/")
                        + f"/api/v1/flows/executions/{execution_context['execution_id']}/publication-credential"
                    )
                    refresh_auth = f"""set +x
export PRELOOP_PUBLICATION_REFRESH_URL={shlex.quote(refresh_url)}
export PRELOOP_PUBLICATION_REFRESH_CAPABILITY="${{{capability_var}}}"
export PRELOOP_PUBLICATION_REPOSITORY={shlex.quote(repo_url)}
{token_var}=$(python3 <<'PRELOOP_PUBLICATION_CLIENT'
{client_source}
PRELOOP_PUBLICATION_CLIENT
) || exit 1
export {token_var}
unset PRELOOP_GIT_CREDENTIALS PRELOOP_PUBLICATION_REFRESH_CAPABILITY
export GIT_TERMINAL_PROMPT=0"""
                push_auth = refresh_auth or build_push_auth_setup_shell(
                    token_ref=token_ref, username=username
                )

                # Commands to check for commits and push. Persist a bundle
                # under /workspace/evidence *before* push so a failed push
                # still leaves a recoverable artifact in the log stream.
                # Note: Directory is guaranteed to exist because git clone validation would have failed earlier
                recovery_base = (
                    f"origin/{publication_base}"
                    if resumed_on_target
                    else publication_base
                )
                repo_post_commands = [
                    build_whitespace_repair_shell(
                        profile=(
                            verification_policy.profile.model_dump()
                            if verification_policy.mode == "gate"
                            and verification_policy.profile is not None
                            else {}
                        ),
                        working_dir=full_path,
                        # This repository's own base, never the first one's.
                        base_branch=(
                            f"origin/{publication_base}"
                            if resumed_on_target
                            else publication_base
                        ),
                    ),
                    f"cd {shlex.quote(full_path)} || exit 1",
                    # Resume clones source==target, so origin/<branch>..HEAD
                    # still counts local commits the branch-vs-branch range
                    # would miss. Branch names are validated above; do not
                    # shlex.quote mid-token (that yields origin/'feat/x').
                    f'COMMIT_COUNT=$(git rev-list --count origin/{safe_target}..HEAD 2>/dev/null || git rev-list --count {publication_base}..{safe_target} 2>/dev/null || echo "0")',
                    "PUSH_COMMIT_COUNT=$COMMIT_COUNT",
                    # Already-pushed commits still need a review surface.
                    f'BRANCH_COMMIT_COUNT=$(git rev-list --count {publication_base}..HEAD 2>/dev/null || git rev-list --count origin/{publication_base}..HEAD 2>/dev/null || echo "0")',
                    'if [ "$BRANCH_COMMIT_COUNT" -gt "$COMMIT_COUNT" ]; then COMMIT_COUNT=$BRANCH_COMMIT_COUNT; fi',
                    'if [ "$COMMIT_COUNT" -gt "0" ]; then',
                    git_output_guard(execution_context, safe_target),
                    f'  echo "Found $COMMIT_COUNT commits on {safe_target}, pushing..."',
                    f"  mkdir -p {EVIDENCE_DIR_PATH}",
                    f"  git rev-parse HEAD > {EVIDENCE_DIR_PATH}/HEAD.txt 2>/dev/null || true",
                    f"  git log -1 --format='%H %s' >> {EVIDENCE_DIR_PATH}/HEAD.txt 2>/dev/null || true",
                    # Recovery artifacts diff against this repository's base.
                    f"  git format-patch --stdout {recovery_base}..HEAD > {EVIDENCE_DIR_PATH}/branch.patch 2>/dev/null || true",
                    (
                        f"  git bundle create {EVIDENCE_DIR_PATH}/branch.bundle "
                        f"{recovery_base}..HEAD 2>/dev/null "
                        f"|| git bundle create {EVIDENCE_DIR_PATH}/branch.bundle HEAD "
                        f"2>/dev/null || true"
                    ),
                    f'  echo "Wrote git recovery artifacts under {EVIDENCE_DIR_PATH}"',
                    # A verifier authorizes a new push. Already-published work
                    # still needs its PR and failure disclosure without a push.
                    'if [ "$PUSH_COMMIT_COUNT" -gt "0" ]; then',
                ]

                # Publication gate (issue #428): before anything leaves the
                # workspace, the runner-controlled verifier re-derives the
                # required checks from the trusted profile, executes them,
                # and binds the evidence to the exact commit and tree. A
                # denial exits non-zero, which fails the execution instead
                # of publishing unverified work.
                if verification_policy.mode == "gate" and (
                    verification_policy.profile is not None
                ):
                    repo_post_commands.append(
                        build_verification_gate_shell(
                            profile=verification_policy.profile.model_dump(),
                            working_dir=full_path,
                            # A resume clones the PR branch as both source
                            # and target; diffing against it sees no change
                            # and the gate falls through to the profile's
                            # unknown_default. Verify against the PR base the
                            # resume rebase just fetched.
                            base_branch=(
                                f"origin/{publication_base}"
                                if resumed_on_target
                                else publication_base
                            ),
                            evidence_dir=EVIDENCE_DIR_PATH,
                            gate_budget_seconds=(
                                verification_policy.gate_budget_seconds
                            ),
                        )
                    )

                repo_post_commands.extend(
                    [
                        push_auth,
                        # A verifier may have changed the named push source.
                        f'[ "$(git rev-parse --verify refs/heads/{safe_target} '
                        '2>/dev/null)" = "$_pl_checked_head" ] || exit 1',
                        self._build_git_push_shell(
                            safe_target,
                            resume_rebase=bool(
                                execution_context.get("_git_resume_rebase")
                                or self._is_resume_execution(execution_context)
                            ),
                            repo_index=idx,
                        ),
                    ]
                )

                repo_post_commands.append("fi")

                # Add PR/MR creation if enabled, including already-pushed work.
                if create_pr and token:
                    if refresh_auth:
                        repo_post_commands.append(
                            'if [ "$PUSH_COMMIT_COUNT" -eq "0" ]; then\n'
                            + refresh_auth
                            + "\nfi"
                        )
                    pr_create_cmd = self._build_pr_or_mr_create_shell(
                        execution_context=execution_context,
                        git_config=git_config,
                        token_ref=token_ref,
                        tracker_type=tracker_type,
                        host_kind=host_kind,
                        repo_url=repo_url,
                        safe_target=safe_target,
                        safe_source=publication_base,
                        repo_config=repo_config,
                        repo_index=idx,
                    )
                    if pr_create_cmd:
                        if refresh_auth:
                            # Bash process substitution supplies curl config via
                            # a descriptor. The fresh token never enters argv.
                            pr_create_cmd = pr_create_cmd.replace(
                                f'-H "Authorization: token {token_ref}"',
                                "--config <(printf 'header = \"Authorization: token %s\"\\n' "
                                + f'"{token_ref}")',
                            ).replace(
                                '-H "$PRELOOP_BB_AUTH"',
                                "--config <(printf 'header = \"%s\"\\n' "
                                '"$PRELOOP_BB_AUTH")',
                            )
                        repo_post_commands.append(pr_create_cmd)
                        repo_post_commands.append(provenance_failure_exit_shell())

                repo_post_commands.extend(
                    [
                        "else",
                        f'  echo "No commits on {target_branch}, skipping push"',
                        # Machine-readable twin of the sentence above: the
                        # orchestrator classifies a failed run that produced
                        # no commit as agent_no_progress (#851), and matching
                        # prose would break the first time the wording moves.
                        f'  echo "{NO_COMMITS_MARKER} {target_branch}"',
                        "fi",
                        "cd /workspace",
                    ]
                )

                if refresh_auth:
                    # A child publication scope owns its EXIT cleanup; the
                    # harness's checkpoint/finalization trap remains intact.
                    cleanup_shell = f"""(
set -e
export PRELOOP_PUBLICATION_CLEANUP_REPOSITORY={shlex.quote(full_path)}
_preloop_publication_cleanup() {{
    python3 - cleanup <<'PRELOOP_PUBLICATION_CLEANUP_CLIENT'
{client_source}
PRELOOP_PUBLICATION_CLEANUP_CLIENT
}}
trap _preloop_publication_cleanup EXIT
"""
                    post_commands.append(cleanup_shell)
                    post_commands.extend(repo_post_commands)
                    post_commands.extend(
                        [
                            ")",
                            "PRELOOP_PUBLICATION_RC=$?",
                            '[ "$PRELOOP_PUBLICATION_RC" -eq 0 ] || exit "$PRELOOP_PUBLICATION_RC"',
                        ]
                    )
                else:
                    post_commands.extend(repo_post_commands)

            push_script = "\n".join(post_commands) if post_commands else ""
            if publishes_report:
                combined = self._combine_report_publication_and_push(
                    git_config=git_config,
                    repositories=repositories,
                    publication_commands=publication_commands,
                    push_commands=push_script,
                    source_branch=str(source_branch or "main"),
                )
                if combined and execution_context.get("checkpoint_env"):
                    combined = (
                        "_preloop_checkpoint || { echo PRELOOP_CHECKPOINT "
                        "prepublication_failed; exit 1; }\n" + combined
                    )
                return combined
            if not post_commands:
                return ""

            # Join commands with newlines instead of && to properly handle if-else-fi blocks
            if execution_context.get("checkpoint_env"):
                post_commands.insert(
                    0,
                    "_preloop_checkpoint || { echo PRELOOP_CHECKPOINT prepublication_failed; exit 1; }",
                )
            return "\n".join(post_commands)

        except Exception as e:
            self.logger.error(
                f"Error preparing git post-execution commands: {type(e).__name__}"
            )
            return ""

    def _get_repo_url_from_project(
        self, project_id: str, account_id: str
    ) -> Optional[str]:
        """Construct repository URL from project and tracker information.

        Uses the tracker URL and project slug to construct a clone URL in the
        format:
        - GitLab: {tracker_scheme}://{host}/{slug}.git
        - GitHub: https://github.com/{slug}.git

        The URL is deliberately credential-free (issue #173). The tracker token
        is still required for the lookup to succeed, because a project whose
        tracker has no key configured cannot be cloned at all, but the token is
        delivered separately through the git credential helper.

        Args:
            project_id: Project ID
            account_id: Account ID

        Returns:
            Credential-free repository clone URL, or None if not found
        """
        self.logger.info(
            f"Looking up repo URL for project_id={project_id}, account_id={account_id}"
        )
        try:
            from preloop.models.crud import crud_project, crud_tracker
            from preloop.models.db.session import get_db_session

            if not account_id:
                self.logger.warning(
                    f"No account for project {project_id}; refusing repo lookup"
                )
                return None
            db = next(get_db_session())
            try:
                # Scoped through organization -> tracker -> account.
                project = crud_project.get(
                    db, id=str(project_id), account_id=str(account_id)
                )
                if not project:
                    self.logger.info(
                        f"Project {project_id} not found by ID, trying slug/identifier"
                    )
                    # Also try looking up by slug or identifier
                    project = crud_project.get_by_slug_or_identifier(
                        db,
                        slug_or_identifier=str(project_id),
                        account_id=str(account_id),
                    )

                if not project:
                    self.logger.error(
                        f"Project {project_id} not found in database by ID or slug. "
                        f"Account: {account_id}"
                    )
                    return None

                self.logger.info(
                    f"Found project: id={project.id}, slug={project.slug}, "
                    f"org_id={project.organization_id}"
                )

                if not project.slug:
                    self.logger.warning(
                        f"Project {project_id} has no slug, cannot construct repository URL"
                    )
                    return None

                # Get the organization to find the tracker
                organization = project.organization
                if not organization:
                    self.logger.warning(
                        f"Project {project_id} has no organization, cannot get tracker"
                    )
                    return None

                # Get the tracker
                tracker = crud_tracker.get(
                    db, id=organization.tracker_id, account_id=account_id
                )
                if not tracker:
                    self.logger.warning(
                        f"Tracker {organization.tracker_id} not found for account {account_id}"
                    )
                    return None

                # A tracker with no usable credential cannot clone a private
                # repository, so refusing here gives a clearer error than a
                # failed clone. App and managed OAuth trackers store no key:
                # the orchestrator resolves their fresh credential and delivers
                # it through the execution context.
                if not tracker.resolved_api_key and (
                    tracker.auth_type or ""
                ).lower() not in APP_AUTH_TYPES | {MANAGED_AUTH_TYPE}:
                    self.logger.warning(
                        f"Tracker {tracker.id} has no API key configured"
                    )
                    return None

                clone_url = tracker_clone_url(tracker, project.slug)
                if clone_url is None:
                    self.logger.warning(
                        "Cannot construct a clone URL for project %s on a "
                        "%s tracker: the tracker type, its URL or the project "
                        "slug is not usable",
                        project_id,
                        tracker.tracker_type,
                    )
                return clone_url

            finally:
                db.close()

        except Exception as e:
            self.logger.error(
                f"Error constructing repository URL from project {project_id}: {type(e).__name__}"
            )
            return None

    def _get_token_from_project(
        self, project_id: str, account_id: str
    ) -> tuple[Optional[str], Optional[str], Optional[str]]:
        """Get the API token, tracker type and git username from a project.

        Args:
            project_id: Project ID
            account_id: Account ID

        Returns:
            Tuple of (token, tracker_type, git_username), all None if not
            found. The username is only set for trackers whose token must be
            paired with a specific git user (Bitbucket).
        """
        try:
            from preloop.models.crud import crud_project, crud_tracker
            from preloop.models.db.session import get_db_session
            from preloop.services.tracker_git_token import resolve_tracker_git_username

            if not account_id:
                return None, None, None
            db = next(get_db_session())
            try:
                project = crud_project.get(
                    db, id=str(project_id), account_id=str(account_id)
                )
                if not project:
                    return None, None, None

                organization = project.organization
                if not organization:
                    return None, None, None

                tracker = crud_tracker.get(
                    db, id=organization.tracker_id, account_id=str(account_id)
                )
                if tracker and (tracker.auth_type or "").lower() == MANAGED_AUTH_TYPE:
                    # A managed grant is resolved asynchronously by the
                    # orchestrator, which fails the run when it cannot and
                    # otherwise ships the token in ``git_credentials_map``.
                    # This synchronous fallback never reads a stale key.
                    self.logger.warning(
                        "Tracker %s uses a managed connection; its credential "
                        "must arrive through the execution context",
                        tracker.id,
                    )
                    return None, tracker.tracker_type.lower(), None
                resolved_token = tracker.resolved_api_key if tracker else ""
                if not tracker or not resolved_token:
                    if tracker and (tracker.auth_type or "").lower() in APP_AUTH_TYPES:
                        # App trackers store no key: their credential is an
                        # installation token minted asynchronously by the
                        # orchestrator and delivered through
                        # `git_credentials_map` / `trigger_tracker_id`.
                        self.logger.warning(
                            "Tracker %s authenticates through an app installation, "
                            "so no token can be read here; expected the execution "
                            "context to carry it",
                            tracker.id,
                        )
                    return None, None, None

                return (
                    resolved_token,
                    tracker.tracker_type.lower(),
                    resolve_tracker_git_username(tracker),
                )

            finally:
                db.close()

        except Exception as e:
            self.logger.warning(
                f"Error getting token from project {project_id}: {type(e).__name__}"
            )
            return None, None, None

    def _extract_merge_request_ref_from_trigger(
        self,
        trigger_data: Dict[str, Any],
        execution_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """Extract a git fetch ref for the MR/PR head commit.

        An event review puts ``read_only_fetch_ref`` on the context, and
        that ref wins. A restricted CI run has no such ref, so the trigger
        payload is still the source.

        Supports:
        - GitLab: refs/merge-requests/{iid}/head
        - GitHub: pull/{number}/head
        """
        context = execution_context or {}
        if context.get("read_only_review"):
            ref = context.get("read_only_fetch_ref")
            if isinstance(ref, str) and ref:
                return ref
        try:
            payload = trigger_data.get("payload", trigger_data)
            if not isinstance(payload, dict):
                return None

            obj_attrs = payload.get("object_attributes")
            if isinstance(obj_attrs, dict) and obj_attrs.get("iid") is not None:
                ref = f"refs/merge-requests/{obj_attrs['iid']}/head"
                self.logger.info(f"Extracted GitLab MR fetch ref: {ref}")
                return ref

            pr = payload.get("pull_request")
            if isinstance(pr, dict) and pr.get("number") is not None:
                ref = f"pull/{pr['number']}/head"
                self.logger.info(f"Extracted GitHub PR fetch ref: {ref}")
                return ref

            issue = payload.get("issue")
            if (
                isinstance(issue, dict)
                and isinstance(issue.get("pull_request"), dict)
                and issue.get("number") is not None
            ):
                ref = f"pull/{issue['number']}/head"
                self.logger.info(f"Extracted GitHub PR comment fetch ref: {ref}")
                return ref

            mr = payload.get("merge_request")
            if isinstance(mr, dict) and mr.get("iid") is not None:
                ref = f"refs/merge-requests/{mr['iid']}/head"
                self.logger.info(f"Extracted GitLab MR note fetch ref: {ref}")
                return ref

            return None
        except Exception as e:
            self.logger.debug(f"Error extracting merge request ref from trigger: {e}")
            return None

    def _extract_target_branch_from_trigger(
        self, trigger_data: Dict[str, Any]
    ) -> Optional[str]:
        """Extract the PR/MR target/base branch name from trigger event data.

        Supports:
        - GitHub: payload.pull_request.base.ref
        - GitLab: payload.object_attributes.target_branch
        """
        try:
            payload = trigger_data.get("payload", trigger_data)
            if not isinstance(payload, dict):
                return None

            pr = payload.get("pull_request")
            if isinstance(pr, dict):
                base = pr.get("base")
                if isinstance(base, dict) and base.get("ref"):
                    branch = base["ref"]
                    self.logger.info(
                        f"Extracted target branch from GitHub PR: {branch}"
                    )
                    return branch

            obj_attrs = payload.get("object_attributes")
            if isinstance(obj_attrs, dict) and obj_attrs.get("target_branch"):
                branch = obj_attrs["target_branch"]
                self.logger.info(f"Extracted target branch from GitLab MR: {branch}")
                return branch

            # GitLab MR note: the MR rides alongside the note attributes.
            mr = payload.get("merge_request")
            if isinstance(mr, dict) and mr.get("target_branch"):
                branch = mr["target_branch"]
                self.logger.info(
                    f"Extracted target branch from GitLab MR note: {branch}"
                )
                return branch

            # Bitbucket Cloud PR - pullrequest.destination.branch.name
            branch = bitbucket_pr_target_branch(payload)
            if branch:
                self.logger.info(f"Extracted target branch from Bitbucket PR: {branch}")
                return branch

            project = payload.get("project")
            if isinstance(project, dict) and project.get("default_branch"):
                return project["default_branch"]

            return None
        except Exception as e:
            self.logger.debug(f"Error extracting target branch from trigger: {e}")
            return None

    def _extract_source_branch_from_trigger(
        self, trigger_data: Dict[str, Any]
    ) -> Optional[str]:
        """Extract the PR/MR source branch name from trigger event data.

        Supports:
        - GitHub: payload.pull_request.head.ref
        - GitLab: payload.object_attributes.source_branch
        """
        try:
            payload = trigger_data.get("payload", trigger_data)
            if not isinstance(payload, dict):
                return None

            # GitHub PR - head.ref is the source branch
            pr = payload.get("pull_request")
            if isinstance(pr, dict):
                head = pr.get("head")
                if isinstance(head, dict) and head.get("ref"):
                    branch = head["ref"]
                    self.logger.info(
                        f"Extracted source branch from GitHub PR: {branch}"
                    )
                    return branch

            # GitLab MR - object_attributes.source_branch
            obj_attrs = payload.get("object_attributes")
            if isinstance(obj_attrs, dict) and obj_attrs.get("source_branch"):
                branch = obj_attrs["source_branch"]
                self.logger.info(f"Extracted source branch from GitLab MR: {branch}")
                return branch

            # GitLab note on an MR
            mr = payload.get("merge_request")
            if isinstance(mr, dict) and mr.get("source_branch"):
                branch = mr["source_branch"]
                self.logger.info(
                    f"Extracted source branch from GitLab MR note: {branch}"
                )
                return branch

            # Bitbucket Cloud PR (and PR comment) - pullrequest.source.branch
            branch = bitbucket_pr_source_branch(payload)
            if branch:
                self.logger.info(f"Extracted source branch from Bitbucket PR: {branch}")
                return branch

            return None
        except Exception as e:
            self.logger.debug(f"Error extracting source branch from trigger: {e}")
            return None

    def _extract_commit_sha_from_trigger(
        self, trigger_data: Dict[str, Any]
    ) -> Optional[str]:
        """Extract the commit SHA from trigger event data.

        Supports:
        - GitHub push: payload.head_commit.id or payload.after
        - GitHub PR: payload.pull_request.head.sha
        - GitLab MR: payload.object_attributes.last_commit.id or .sha
        - GitLab MR note: payload.merge_request.last_commit.id or .sha

        A review follow-up names no commit. Its payload repeats the event of
        the first run, whose head is older than the published branch.
        """
        try:
            if trigger_data.get("type") == "implementation_feedback":
                return None
            payload = trigger_data.get("payload", trigger_data)
            if not isinstance(payload, dict):
                return None

            # GitHub push event
            if "head_commit" in payload:
                sha = payload["head_commit"].get("id")
                if sha:
                    return sha

            # MR hooks carry the head under object_attributes; note hooks
            # carry it under merge_request. A nullable last_commit must not
            # prevent the explicit sha fallback from being considered.
            for mr in (payload.get("merge_request"), payload.get("object_attributes")):
                if not isinstance(mr, dict):
                    continue
                last_commit = mr.get("last_commit")
                if isinstance(last_commit, dict) and last_commit.get("id"):
                    return last_commit["id"]
                if mr.get("sha"):
                    return mr["sha"]

            # GitHub PR
            pr = payload.get("pull_request")
            if isinstance(pr, dict):
                head = pr.get("head")
                if isinstance(head, dict) and head.get("sha"):
                    return head["sha"]

            # Bitbucket Cloud PR or repo:push
            sha = bitbucket_payload_commit_hash(payload)
            if sha:
                return sha

            # Direct references
            if "sha" in payload:
                return payload["sha"]
            if "after" in payload:
                return payload["after"]

            return None
        except Exception as e:
            self.logger.debug(f"Error extracting commit SHA from trigger: {e}")
            return None

    def _extract_repo_url_from_trigger(self, trigger_data: Dict[str, Any]) -> str:
        """Extract repository URL from trigger event data.

        The trigger_data structure can be:
        - {"payload": {"repository": {...}}} for GitHub webhooks
        - {"payload": {"project": {...}}} for GitLab webhooks
        - {"repository": {...}} if payload is at top level
        """
        try:
            # Check if the actual payload is nested under "payload" key
            payload = trigger_data.get("payload", trigger_data)
            if not isinstance(payload, dict):
                self.logger.debug(f"Payload is not a dict: {type(payload)}")
                return ""

            # GitHub structure
            if "repository" in payload:
                repo = payload["repository"]
                if isinstance(repo, dict):
                    url = repo.get("clone_url") or repo.get("html_url") or ""
                    if url:
                        self.logger.info(
                            "Found GitHub repository in trigger: %s",
                            repo_url_log_location(url),
                        )
                        return url
                    # Bitbucket Cloud: repository.links.html.href
                    html = (repo.get("links") or {}).get("html") or {}
                    href = html.get("href") if isinstance(html, dict) else None
                    if href:
                        url = f"{href.rstrip('/')}.git"
                        self.logger.info(
                            "Found Bitbucket repository in trigger: %s",
                            repo_url_log_location(url),
                        )
                    return url

            # GitLab structure
            if "project" in payload:
                project = payload["project"]
                if isinstance(project, dict):
                    url = (
                        project.get("http_url_to_repo") or project.get("web_url") or ""
                    )
                    if url:
                        self.logger.info(
                            "Found GitLab repository in trigger: %s",
                            repo_url_log_location(url),
                        )
                    return url

            self.logger.debug(
                f"No repository/project found in trigger data. "
                f"Top-level keys: {list(trigger_data.keys())}, "
                f"Payload keys: {list(payload.keys()) if isinstance(payload, dict) else 'N/A'}"
            )
            return ""
        except Exception as e:
            self.logger.error(
                f"Error extracting repo URL from trigger: {type(e).__name__}"
            )
            return ""

    async def cleanup(self) -> None:
        """Release dependency services, networks and executor client handles."""
        await self.aclose()
