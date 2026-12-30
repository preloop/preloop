import logging
import uuid
import json
import asyncio
import shlex
import time
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple
import re

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from nats.aio.client import Client

from preloop.agents.docker_lifecycle import retire_successful_agent
from preloop.services.review_publication import (
    github_review_prompt,
    reactionless_review_prompt,
    reactionless_reviewer,
    managed_github_reviewer,
)
from preloop.services.flow_handoff import wait_for_poll
from preloop.models import models, schemas
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_api_key,
    crud_api_usage,
    crud_flow,
    crud_flow_execution,
    crud_flow_execution_log,
    crud_runtime_session,
    crud_user,
)
from preloop.models.models.flow import Flow
from preloop.models.models.flow_execution import (
    MATRIX_OVERRIDES_KEY,
    ROUTING_RECORD_KEY,
    resolve_execution_agent_selection,
)
from preloop.models.models.ai_model import AIModel
from preloop.models.models.runtime_session import RuntimeSession
from preloop.models.db.session import release_transaction
from preloop.utils.execution_credentials import CredentialMasker
from preloop.agents import (
    create_executor_for_execution,
    AgentStatus,
)
from preloop.agents.container import (
    AGENT_SESSION_SUFFIX_KEY,
    ContainerAgentExecutor,
    RUN_DEADLINE_EPOCH_CONTEXT_KEY,
    RUNTIME_DEADLINE_CONTEXT_KEY,
)
from preloop.agents.kubernetes import detect_kubernetes_environment
from preloop.agents.cli_session import (
    AGENT_SESSION_MARKER,
    extract_session_pack,
    parse_agent_session_marker,
)
from preloop.agents.completion_nudge import (
    COMPLETION_NUDGE_MARKER,
    COMPLETION_NUDGE_RESULT_MARKER,
    COMPLETION_NUDGE_UNSUPPORTED_MARKER,
    build_no_progress_nudge_prompt,
)
from preloop.agents.failure_analysis import analyze_agent_failure
from preloop.agents.verification import (
    VERIFICATION_DENIED_MARKER,
    VERIFICATION_MARKER,
)
from preloop.services.flow_failure_messages import (
    agent_reported_failure_message,
    AGENT_TOOL_LOOP,
)
from preloop.services.flow_failure_category import (
    FAILURE_CATEGORY_AGENT_NO_PROGRESS,
    FAILURE_CATEGORY_AGENT_TOOL_LOOP,
    FAILURE_CATEGORY_PUBLICATION_MISSING,
    FAILURE_CATEGORY_RESULT_SCHEMA_INVALID,
    FAILURE_CATEGORY_REVIEW_NOT_POSTED,
    FAILURE_CATEGORY_RESULT_SELECTION_FAILED,
    FAILURE_CATEGORY_MODEL_STREAM_IDLE,
    FAILURE_CATEGORY_MODEL_TRANSIENT,
    FAILURE_CATEGORY_TIMEOUT,
    FAILURE_CATEGORY_UNKNOWN,
    FAILURE_CATEGORY_EXECUTION_ERROR,
    FAILURE_CATEGORY_ORCHESTRATOR_ERROR,
    derive_failure_category,
    is_out_of_memory,
)
from preloop.services.stream_stall import (
    STREAM_IDLE_TIMEOUT_CONFIG_KEY,
    STREAM_STALL_RESULT_KEY,
    detect_stream_stall,
    resolve_stream_idle_timeout_seconds,
)
from preloop.services.no_progress_guard import (
    NO_COMMITS_MARKER,
    NoProgressGuardConfig,
    parse_guard_config,
    parse_retry_config,
)
from preloop.services.flow_execution_notifications import (
    PUBLICATION_MISSING_RESULT_KEY,
    needs_tracker_comment,
    notify_terminal_execution,
)
from preloop.config import settings
from preloop.services.flow_pr_binding import (
    DECISION_MARKER,
    PR_OPENED_MARKER,
    MAX_PUBLISHED_PRS,
    find_bound_execution,
    max_resumes_per_pr,
    merge_result_with_brief,
    note_resume_started,
    parse_decision_marker,
    parse_pr_opened_marker,
    record_cli_session,
    record_decision,
    record_opened_pr,
    record_published_pr,
    resume_cli_session_of,
    resume_count,
    take_pending_followup,
)
from preloop.services.prompt_resolvers import (
    resolver_registry,
    ResolverContext,
    TriggerEventResolver,
    ProjectResolver,
    AccountResolver,
    ExecutionResolver,
    FlowResolver,
)
from preloop.services.prompt_resolvers.execution import resume_prompt_hints
from preloop.services.flow_execution_logger import FlowExecutionLogger
from preloop.services.host_exec import HARNESS_FALLBACK_CONTEXT_KEY
from preloop.services.flow_runtime_token import (
    create_flow_runtime_token,
    revoke_flow_runtime_tokens,
)
from preloop.services.flow_timeout_budget import (  # noqa: F401 (bounds re-exported)
    FLOW_TIMEOUT_SECONDS_MAX,
    FLOW_TIMEOUT_SECONDS_MIN,
    RUNTIME_DEADLINE_GRACE_SECONDS,
    confirmation_nudge_timeout_seconds,
    resolve_flow_timeout_seconds,
)
from preloop.services.follow_up_filing import (
    FOLLOW_UP_FILING_RESULT_KEY,
    FilingContext,
    FollowUpFilingError,
    PlatformFollowUpGate,
    apply_filing_to_result,
    approved_follow_ups,
    blocked_outcome,
    file_follow_ups,
    filing_blocked_reason,
    follow_up_gate_request_id,
    is_follow_up_gate_schema,
    load_filed_follow_ups,
    parse_platform_follow_up_gate,
    resolve_follow_up_filing,
)
from preloop.services.delivery_report import (
    finalize_for_execution as finalize_delivery_report_for_execution,
)
from preloop.services.delivery_report import is_delivery_report_flow
from preloop.services.report_publication import (
    REPORT_PUBLICATION_MARKER,
    REPORT_PUBLICATION_OUTCOMES,
    REPORT_PUBLICATION_REASONS,
    REPORT_PUBLICATION_RESULT_KEY,
    closed_vocabulary_member,
    parse_report_publication_marker,
)
from preloop.utils.bitbucket import (
    payload_commit_hash as bitbucket_payload_commit_hash,
    pr_source_branch as bitbucket_pr_source_branch,
    pr_target_branch as bitbucket_pr_target_branch,
)
from preloop.services.tracker_git_token import (
    resolve_tracker_git_token,
    resolve_tracker_git_username,
)
from preloop.services.managed_credentials import (
    ManagedCredentialError,
)
from preloop.sync.event_normalizer import attach_trigger_subject
from preloop.services.fleet_flow_context import build_fleet_flow_context
from preloop.sync.trackers.base import BaseTracker
from preloop.services.model_runtime_resolver import resolve_ai_model_runtime
from preloop.utils.git_credentials import (
    GitCredential,
    credential_username,
    strip_url_credentials,
    temporary_credential_file,
)
from preloop.utils.prompt_data import (
    TRIGGER_PREFIXES,
    field_reference,
    is_free_text_field,
    render_data_block,
)
from preloop.utils.prompt_filters import (
    PLACEHOLDER_RE,
    Placeholder,
    parse_placeholders,
    truncate_value,
)
from preloop.utils.repo_urls import repo_url_log_location, tracker_host_kind
from preloop.utils.workspace_seed import (
    attach_workspace_file_paths,
    parse_workspace_files,
    workspace_seed_payload,
)
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_AUDIT,
    ACCOUNT_TOPIC_RUNTIME_SESSIONS,
    build_account_event,
    emit_account_event,
)

if TYPE_CHECKING:
    from preloop.services.backport import BackportPlan
    from preloop.services.delivery_report import PolicyRun

logger = logging.getLogger(__name__)

#: Byte cap of the ``webhook_payload`` data field of a mapped webhook flow.
WEBHOOK_PAYLOAD_MAX_BYTES = 16384

# Retries of a failed park resume that still count as that resume.
_MAX_PARK_RESUME_RETRY_HOPS = 5

# How often a park checks whether its stopped runtime has exited.
PARK_CHECKPOINT_POLL_SECONDS = 1.0

# Log lines the post-execution block prints once it has started publishing.
# ``PRELOOP_EVIDENCE committed`` is deliberately absent: the evidence upload
# runs from an EXIT trap, so it also prints on a pre-push transient failure.
_PUBLICATION_SIDE_EFFECT_PATTERNS = (
    ("commits being pushed", re.compile(r"Found \d+ commits on \S+, pushing")),
    ("a pull request create response", re.compile(r"\b(?:PR|MR) create HTTP 2\d\d\b")),
    ("the pull request marker", re.compile(re.escape(PR_OPENED_MARKER) + r"\s+\{")),
)

# Statuses after which no agent of this execution can still be running, so its
# runtime credentials can be retired. Anything else means the agent may still
# be live (an interrupted run is resumed by a peer worker), and its gateway
# token must keep working.
TERMINAL_EXECUTION_STATUSES = frozenset({"SUCCEEDED", "FAILED", "STOPPED", "CANCELLED"})

# A parked run is not terminal (it will resume) but it is over for THIS
# worker: the container is gone, the runner is released and the runtime token
# must be retired, because the resume mints its own. Two things a run can be
# parked on, one handshake: a human decision (approval_park.py) or the child
# executions it started (flow_child_wait.py, #633).
WAITING_FOR_HUMAN_STATUS = "WAITING_FOR_HUMAN"
WAITING_FOR_CHILDREN_STATUS = "WAITING_FOR_CHILDREN"
PARKED_STATUSES = frozenset({WAITING_FOR_HUMAN_STATUS, WAITING_FOR_CHILDREN_STATUS})

# How long the orchestrator waits for a runtime it created after losing the
# launch race to a stop to be verified gone before it leaves confirmation to
# the recovery pass (the row keeps the reference and the stop request).
LAUNCH_RACE_STOP_CONFIRM_ATTEMPTS = 12
LAUNCH_RACE_STOP_CONFIRM_INTERVAL_SECONDS = 5


class ExecutionStoppedError(RuntimeError):
    """The execution was stopped while this orchestrator was launching it.

    Raised by a launch status write (``INITIALIZING``/``STARTING``/
    ``RUNNING``) that found the row already terminal, and by a refused
    admission on a stopped row. The stop path already wrote the row; the
    orchestrator only has to release what it holds and not overwrite it.
    """


# Terminal outcomes that leave a pending approval with nowhere to land.
# SUCCEEDED ran the tool after a decision. STOPPED is an operator halt and
# is left to the stop path. TIMEOUT is the spelling some monitors write;
# the agent monitor itself reports a timeout as FAILED.
_APPROVAL_CANCEL_ON_TERMINAL = frozenset(
    {"FAILED", "CANCELLED", "CANCELED", "TIMEOUT", "TIMED_OUT"}
)

# Sentinel string that agents print when completing successfully.
FLOW_SUCCESS_SENTINEL = "FLOW_EXECUTION_SUCCESS"

# Cleanup only: preserve artifacts before Kubernetes stop deletes the Job.
# This does not change the execution deadline or turn a timeout into success.
TIMEOUT_ARTIFACT_CAPTURE_SECONDS = 10

# Marker printed by the agent script immediately before the agent command runs.
# Sentinel detection is suppressed until this marker is seen in the logs,
# preventing false positives from the prompt echo that contains the sentinel
# instruction text.
AGENT_EXEC_START_MARKER = "PRELOOP_AGENT_EXEC_START"
MCP_TOOL_LOOP_PATTERN_MAX_LENGTH = 3
MCP_TOOL_LOOP_MIN_REPETITIONS = 3
MCP_TOOL_LOOP_SINGLE_CALL_REPETITIONS = 4
MCP_TOOL_LOOP_DUPLICATE_WINDOW_SECONDS = 0.5

# Instruction appended to prompts to have agents signal success.
# IMPORTANT: The sentinel is kept INLINE (not on its own line) so that when
# the prompt text is echoed in logs, it cannot trigger the exact-line detector.
FLOW_SUCCESS_INSTRUCTION = f"""

---
IMPORTANT: When you have successfully completed your task, you MUST confirm success in one of two ways: print the following marker on a line by itself (no other text on that line): {FLOW_SUCCESS_SENTINEL}
or write /workspace/result.json with a recognized completion status. Statuses such as "success", "pass", and "fail" confirm completion. Preserve any richer structured report instead of replacing it with a bare status object. Without one of these confirmations the run is marked FAILED.
---"""

FLOW_EVAL_SUCCESS_INSTRUCTION = """

---
IMPORTANT: Your existing structured /workspace/result.json report is the flow confirmation channel. Preserve its schema and all rich report fields; do not overwrite it with a bare status object. The `pass` and `fail` verdicts confirm that the flow completed. An `error` verdict means the evaluation could not complete. Do not print sentinel markers.
---"""

# Instruction for audit flows (CRA/RSA preset family) whose result contract
# uses a top-level "verdict" instead of "status". Mirrors the eval precedent:
# the structured result.json IS the confirmation channel, and a failing audit
# is a completed flow. Unlike the eval instruction, the sentinel is not
# forbidden — printing it additionally is harmless, and it stays REQUIRED for
# contracts without a top-level "verdict" AND without a top-level "status"
# field, which otherwise have no result.json confirmation at all.
# (preloop.cra.vulnscan/v1 carries a top-level "status" completion field
# since preset revision #283, so it uses the generic instruction, whose
# result.json-status branch matches its contract.)
# NOTE: the sentinel is kept INLINE (see FLOW_SUCCESS_INSTRUCTION) so the
# prompt echo cannot trigger the exact-line detector.
FLOW_AUDIT_SUCCESS_INSTRUCTION = f"""

---
IMPORTANT: Your structured /workspace/result.json report is the flow confirmation channel: a top-level "verdict" of "pass", "pass_with_findings", or "fail" confirms that the flow ran to completion (a failing audit is still a completed audit); a verdict of "error" means the audit itself could not complete. Preserve the exact result schema your instructions require and all rich report fields; never overwrite the file with a bare status object. Additionally printing the success marker on a line by itself (no other text on that line) after writing the file is allowed and harmless: {FLOW_SUCCESS_SENTINEL}
If your required result shape has NO top-level "verdict" field, you MUST print that marker after writing the file — without it the run is marked FAILED.
---"""

# Schema ids of the audit result contracts (presets 004-006) whose top-level
# "verdict" vocabulary is pass | pass_with_findings | fail (+ error). The
# due-diligence contract (preloop.cra.duediligence/v1, verdict
# "recorded" | "error") is deliberately NOT listed: its verdict vocabulary is
# not a recognized completion confirmation, so those flows keep the generic
# sentinel instruction.
AUDIT_RESULT_SCHEMA_MARKERS = (
    "preloop.cra.sbomaudit/v1",
    "preloop.cra.releaseaudit/v1",
)


def _success_instruction_for_prompt(prompt: str, *, native_result: bool = False) -> str:
    """Select the completion instruction matching the prompt's result contract."""
    if native_result:
        return (
            "\n\n---\nComplete the task, then return your final answer in the required "
            "result format. That final answer ends the run. Include the full review "
            "and evidence in that answer.\n---"
        )
    normalized_prompt = prompt.lower()
    if (
        "preloop.eval.result/v1" in normalized_prompt
        or "do not print sentinel markers" in normalized_prompt
    ):
        return FLOW_EVAL_SUCCESS_INSTRUCTION
    if any(marker in normalized_prompt for marker in AUDIT_RESULT_SCHEMA_MARKERS):
        return FLOW_AUDIT_SUCCESS_INSTRUCTION
    return FLOW_SUCCESS_INSTRUCTION


# result.json "status" values that count as an explicit success confirmation
# (channel 2 — equal in standing to the printed sentinel) or an explicit
# flow-failure report. Eval vocabulary (preloop.eval.result/v1): "pass" and
# "fail" are completed-run verdicts (the subject's checks passed or failed);
# only "error" means the eval itself could not complete. "fail" is therefore
# a success confirmation for the flow, not a flow-failure signal.
RESULT_ARTIFACT_SUCCESS_STATUSES = frozenset(
    {"success", "succeeded", "pass", "passed", "fail"}
)
RESULT_ARTIFACT_FAILURE_STATUSES = frozenset({"failure", "failed", "error"})

# Statuses that mean the work did not finish. On the widened-signal path
# (runtimes that cannot be resumed) these must not count as success: a
# report that says "timeout" is the agent saying it ran out of time.
RESULT_ARTIFACT_INCOMPLETE_STATUSES = frozenset(
    {
        "timeout",
        "timed_out",
        "cancelled",
        "canceled",
        "partial",
        "in_progress",
        "running",
        "pending",
    }
)

# Audit vocabulary (preloop.cra.sbomaudit/v1, preloop.cra.releaseaudit/v1):
# the top-level field is "verdict", never "status". As with eval, "fail" and
# "pass_with_findings" are completed-run verdicts — the audit ran to
# completion and reported its outcome — so they confirm the FLOW succeeded;
# only "error" means the audit itself could not complete.
RESULT_ARTIFACT_VERDICT_SUCCESSES = frozenset(
    {"pass", "passed", "pass_with_findings", "fail"}
)
RESULT_ARTIFACT_VERDICT_FAILURES = frozenset({"error"})


def extract_verification_evidence(lines: List[str]) -> Optional[Dict[str, Any]]:
    """Return the LAST publication-gate evidence reported in log lines.

    The gate (``preloop.agents.verification``) prints one
    ``PRELOOP_VERIFICATION {json}`` line per run. The marker is parsed by the
    runner, not written by it — anything the agent prints during its own
    execution is superseded because the gate always runs afterwards
    (post-execution), so the last marker is the authoritative one. Returns
    ``None`` when no well-formed marker exists (the normal case for flows
    without a verification policy).
    """
    for line in reversed(lines):
        stripped = str(line).strip()
        if not stripped.startswith(VERIFICATION_MARKER + " "):
            continue
        raw = stripped[len(VERIFICATION_MARKER) + 1 :]
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            logger.warning("Ignoring malformed %s marker", VERIFICATION_MARKER)
            continue
        if not isinstance(payload, dict) or "allowed" not in payload:
            logger.warning(
                "Ignoring %s marker without an allowed flag",
                VERIFICATION_MARKER,
            )
            continue
        return payload
    return None


def separate_agent_verification_claim(
    artifact: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Rename an agent-authored ``verification`` key to ``verification_reported``.

    Report fields distinguish implemented status from verification status
    (issue #428): whatever the agent writes under ``verification`` in its
    result.json is a claim. The runner-captured gate evidence takes the
    ``verification`` key; the claim survives renamed, clearly not evidence.
    """
    if not isinstance(artifact, dict):
        return artifact
    if "verification" not in artifact:
        return artifact
    claim = artifact.pop("verification")
    artifact.setdefault("verification_reported", claim)
    return artifact


REVIEW_PUBLICATION_KEYS = ("review_posted", "review_posted_to_github")


def _unposted_review_field(artifact: Dict[str, Any]) -> Optional[str]:
    """Return the publication field that reports an undelivered review.

    EE #202: a reviewer that could not post its review must not finish
    green. ``review_posted`` (preset spelling) or ``review_posted_to_github``
    (seen in production) set to false fails the run, unless it is the
    preset's deliberate skip: ``review_action`` null and no ``blocker``.
    A false alias next to a true one still fails.
    """
    unposted = [key for key in REVIEW_PUBLICATION_KEYS if artifact.get(key) is False]
    if not unposted:
        return None
    contradictory = any(artifact.get(key) is True for key in REVIEW_PUBLICATION_KEYS)
    # The skip must say review_action: null explicitly; a missing key is
    # not a deliberate decision.
    deliberate_skip = (
        "review_action" in artifact
        and artifact["review_action"] is None
        and not artifact.get("blocker")
    )
    if deliberate_skip and not contradictory:
        return None
    return unposted[0]


def _result_artifact_confirmation(artifact: Optional[Dict[str, Any]]) -> Optional[str]:
    """Classify a result.json artifact as an explicit completion verdict.

    Returns ``"success"`` or ``"failure"`` when the artifact carries an
    explicit ``status`` verdict, else ``None`` (no artifact, no status field,
    or an unrecognised value — none of which is a confirmation).

    A failure in ``status`` or ``verdict`` wins over any success signal.
    Otherwise the audit contracts' top-level ``verdict`` is
    consulted as a fallback so audit runs that honour their result schema are
    recognized as completed (channel 2) instead of being overridden to FAILED
    for a missing success confirmation.

    A review that reports it was not posted is a failure whatever ``status``
    says (EE #202, see ``_unposted_review_field``).
    """
    if not isinstance(artifact, dict):
        return None
    if _unposted_review_field(artifact) is not None:
        return "failure"
    from preloop.services.flow_execution_outcome import result_failure_signal

    if result_failure_signal(artifact) is not None:
        return "failure"
    status = artifact.get("status")
    if isinstance(status, str):
        normalized = status.strip().lower()
        if normalized in RESULT_ARTIFACT_SUCCESS_STATUSES:
            return "success"
        if normalized in RESULT_ARTIFACT_FAILURE_STATUSES:
            return "failure"
    verdict = artifact.get("verdict")
    if isinstance(verdict, str):
        normalized = verdict.strip().lower()
        if normalized in RESULT_ARTIFACT_VERDICT_SUCCESSES:
            return "success"
        if normalized in RESULT_ARTIFACT_VERDICT_FAILURES:
            return "failure"
    return None


def _result_completion_confirmation(
    artifact: Any, *, native_valid: bool
) -> Optional[str]:
    """Apply explicit confirmation and the schema-valid native fallback.

    Native schemas define the verdict shape. A completed request-changes
    review needs no additional status field or printed success marker.
    Explicit failures and incomplete statuses never receive this fallback.
    """
    confirmation = _result_artifact_confirmation(artifact)
    if (
        confirmation is None
        and native_valid
        and isinstance(artifact, dict)
        and str(artifact.get("status", "")).strip().lower()
        not in RESULT_ARTIFACT_INCOMPLETE_STATUSES
    ):
        return "success"
    return confirmation


def _artifact_failure_signal(artifact: Optional[Dict[str, Any]]) -> tuple[str, Any]:
    """Name the field that classified an artifact as an explicit failure.

    The override message used to read ``status=None`` whenever a CRA
    incompletion envelope (#512) failed the run, because it always printed
    ``status`` even though the envelope has no ``status`` key and the field
    that actually decided was ``verdict``. Staging execution
    e42c6086-f637-4d18-be09-2395c4d488ca is the example: an operator reading
    "status=None" has no way to find the ``verdict: error`` that caused it.
    """
    if not isinstance(artifact, dict):
        return "status", None
    unposted = _unposted_review_field(artifact)
    if unposted is not None:
        return unposted, artifact.get(unposted)
    status = artifact.get("status")
    if (
        isinstance(status, str)
        and status.strip().lower() in RESULT_ARTIFACT_FAILURE_STATUSES
    ):
        return "status", status
    verdict = artifact.get("verdict")
    if (
        isinstance(verdict, str)
        and verdict.strip().lower() in RESULT_ARTIFACT_VERDICT_FAILURES
    ):
        return "verdict", verdict
    return "status", status


# Line-start prefix an agent can print during the one-shot confirmation round
# to state plainly that the ORIGINAL task did not complete. Everything after
# the prefix is surfaced verbatim as the failure reason.
FLOW_FAILURE_REPORT_PREFIX = "FLOW_EXECUTION_FAILED:"

# Rough chars-per-token ratio used to convert the configured nudge token
# ceiling into a character budget for the prior-context excerpt.
CONFIRMATION_NUDGE_TOKEN_CHAR_RATIO = 4

# How many trailing lines of the previous run's output are quoted into the
# nudge prompt (before the character budget is applied).
CONFIRMATION_NUDGE_LOG_TAIL_LINES = 200

# The agent status loop polls every 5 seconds; the no-progress probe is an
# exec in the live container and does not need that resolution. One probe a
# minute resolves a 15 minute deadline to within 2% and costs one `git status`
# per minute on the runs whose flow enabled the guard.
NO_PROGRESS_PROBE_INTERVAL_SECONDS = 60


def _armed_log_lines(lines: List[str]) -> List[str]:
    """Return stripped log lines armed at the agent-exec-start marker.

    Mirrors the live-stream detector: lines before AGENT_EXEC_START_MARKER
    are prompt echo and are discarded. When the marker itself is missing from
    the refetched logs (e.g. runtime-side truncation), all lines are scanned:
    that is safe because every completion instruction embeds the sentinel
    INLINE, so a prompt echo can never occupy a full line by itself.
    """
    stripped = [str(line).strip() for line in lines]
    try:
        start = stripped.index(AGENT_EXEC_START_MARKER) + 1
    except ValueError:
        start = 0
    return stripped[start:]


def _sentinel_in_log_lines(lines: List[str]) -> bool:
    """Exact-line success-sentinel scan over complete (refetched) logs."""
    return FLOW_SUCCESS_SENTINEL in _armed_log_lines(lines)


def _failure_report_in_log_lines(lines: List[str]) -> Optional[str]:
    """Return the reason from an explicit FLOW_EXECUTION_FAILED: line, if any."""
    for line in _armed_log_lines(lines):
        if line.startswith(FLOW_FAILURE_REPORT_PREFIX):
            return line[len(FLOW_FAILURE_REPORT_PREFIX) :].strip() or "no reason given"
    return None


def _build_confirmation_nudge_prompt(
    original_prompt: str, prior_log_lines: List[str], max_tokens: int
) -> str:
    """Build the minimal follow-up prompt for the confirmation round.

    The prompt carries prior context (head of the original prompt + tail of
    the previous run's output) bounded by the configured token ceiling
    (~4 chars/token, split evenly between the two excerpts). Every embedded
    log line is quoted with "> " so that when the runtime echoes the prompt
    into its own logs, no embedded line can satisfy the exact-line sentinel
    detector or the line-start failure prefix.
    """
    budget_chars = max(2000, max_tokens * CONFIRMATION_NUDGE_TOKEN_CHAR_RATIO)
    prompt_excerpt = original_prompt[: budget_chars // 2]
    quoted_tail = "\n".join(
        "> " + str(line)
        for line in prior_log_lines[-CONFIRMATION_NUDGE_LOG_TAIL_LINES:]
    )[-(budget_chars // 2) :]
    return f"""This is a one-shot completion-confirmation round, NOT a new task.

Your previous invocation for the task below exited without confirming whether it completed. Do NOT redo, continue, or extend the task, and do not perform any new side effects (no pushes, comments, or API writes).

Decide from the context below whether the ORIGINAL task ran to completion.

If and only if it completed, confirm it through the originally-instructed channel: prefer writing /workspace/result.json with the completion status or verdict the original instructions require (for example {{"status": "success"}}); printing this marker on a line by itself (no other text on that line) is also accepted: {FLOW_SUCCESS_SENTINEL}

If it did not complete, state that plainly: write /workspace/result.json as {{"status": "failure", "reason": "<one short sentence>"}} or print a single line that starts with {FLOW_FAILURE_REPORT_PREFIX} followed by the reason.

--- ORIGINAL TASK PROMPT (truncated, context only) ---
{prompt_excerpt}
--- END ORIGINAL TASK PROMPT ---

--- OUTPUT TAIL OF PREVIOUS RUN (each line quoted with "> ") ---
{quoted_tail}
--- END OUTPUT TAIL ---"""


#: A retry needs at least this much of the deadline left after its backoff
#: to be worth starting: less than this cannot cover a container start.
RETRY_MIN_REMAINING_SECONDS = 30


def _utcnow() -> datetime:
    """Wall clock for execution deadlines, in one place so tests can fake it."""
    return datetime.now(timezone.utc)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


class ExecutionDeadline:
    """One wall-clock deadline for a whole execution: startup, attempts, retries.

    Anchored at ``launch_requested_at`` (when admission let the runtime
    start), falling back to the execution's ``start_time``. Read once per
    execution and shared by every attempt, so a retry never restarts the
    budget, and a worker that resumes monitoring after a handoff reads the
    same anchor from the row.

    ``elapsed_seconds`` is the real time since the anchor. Seconds the
    monitor slept are credited as a lower bound (in production they took at
    least that long on the wall clock, so the real clock always wins); this
    keeps a monitor driven by a no-op sleep from spinning forever.
    """

    def __init__(self, *, anchor: datetime, budget_seconds: int):
        self.anchor = anchor
        self.budget_seconds = int(budget_seconds)
        self.deadline = anchor + timedelta(seconds=self.budget_seconds)
        self._credited_seconds = 0.0
        self._credit_base = max(0.0, (_utcnow() - anchor).total_seconds())

    def credit_sleep(self, seconds: float) -> None:
        """Count a completed sleep (a lower bound on wall clock spent)."""
        self._credited_seconds += max(0.0, float(seconds))

    def elapsed_seconds(self) -> int:
        """Whole seconds spent since launch."""
        real = (_utcnow() - self.anchor).total_seconds()
        return int(max(real, self._credit_base + self._credited_seconds))

    def remaining_seconds(self) -> int:
        """Whole seconds left before the deadline (never negative)."""
        return max(0, self.budget_seconds - self.elapsed_seconds())

    def expired(self) -> bool:
        return self.elapsed_seconds() >= self.budget_seconds


@dataclass(frozen=True)
class TimeoutBudget:
    """The wall-clock budget one flow execution is allowed to spend.

    Measured from launch (see :class:`ExecutionDeadline`): startup, every
    monitoring attempt, the time spent inside status and log calls, and the
    backoff between retries all count against the same deadline.

    ``source`` is ``"flow"`` when the flow carries its own
    ``timeout_seconds`` and ``"default"`` when the global setting applies. It
    exists so the failure message can name the budget an operator has to
    change, which the flat "Execution timed out after 3600 seconds" could
    not: on staging every one of the 7 timeouts sat exactly on the global
    ceiling, which told nobody whether the run was stuck or simply long.
    """

    seconds: int
    source: str
    #: Agent wall clock already spent by this execution's park chain. Time
    #: spent waiting for a human is never in here: the budget pauses while
    #: parked, so a 2 hour flow gets 2 hours of agent time however many days
    #: the approval took.
    consumed_seconds: int = 0

    def label(self) -> str:
        """Which budget this is, for a sentence about it expiring."""
        if self.consumed_seconds:
            return "the remainder of this flow's timeout budget"
        if self.source == "flow":
            return "this flow's timeout budget"
        return "the default timeout budget"

    def timeout_message(
        self, elapsed_seconds: Optional[int] = None, *, advice: Optional[str] = None
    ) -> str:
        """Operator-facing failure message naming the budget that expired.

        The budget is named by ``label()``, the same words the stream stall
        message uses, so the two cannot describe one budget differently.

        Args:
            elapsed_seconds: Real seconds spent since launch, when known. The
                message reports them, and names the budget when they differ.
            advice: Operator guidance when the cause is known.
        """
        label = self.label()
        head = f"Execution timed out after {self.seconds} seconds"
        if elapsed_seconds is not None and int(elapsed_seconds) != self.seconds:
            head = (
                f"Execution timed out after {int(elapsed_seconds)} seconds "
                f"(budget {self.seconds} seconds from launch)"
            )
        context = f"{head} ({label})."
        if self.consumed_seconds:
            context = (
                f"{head}, {label} "
                f"after {self.consumed_seconds} seconds already spent before "
                "it was parked for a human decision (waiting for the human "
                "did not count)."
            )
        if advice is None:
            advice = (
                "Raise timeout_seconds on the flow if the work genuinely needs longer."
                if self.consumed_seconds or self.source == "flow"
                else "Set timeout_seconds on the flow to give it a budget of its own."
            )
        return f"{context} {advice}"


def _make_json_serializable(obj: Any) -> Any:
    """Recursively convert non-JSON-serializable types to serializable ones."""
    if isinstance(obj, uuid.UUID):
        return str(obj)
    elif isinstance(obj, datetime):
        return obj.isoformat()
    elif isinstance(obj, dict):
        return {k: _make_json_serializable(v) for k, v in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [_make_json_serializable(item) for item in obj]
    return obj


def _first_line(detail: Any) -> str:
    """Return the headline of an error, for a one-line commit status."""
    return next(iter(str(detail).strip().splitlines()), "")


def _exception_message(exc: BaseException) -> str:
    """Return a useful message for exceptions whose str() is empty."""
    return str(exc) or exc.__class__.__name__


def _exception_location(exc: BaseException) -> Optional[str]:
    """Return ``path:line in func`` for the frame that raised ``exc``.

    Args:
        exc: A caught exception.

    Returns:
        The innermost Preloop frame with its path trimmed to the package
        root; else the last two path parts of the innermost frame; None when
        the exception carries no traceback.
    """
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return None
    marker = "/preloop/"
    paths = [frame.filename.replace("\\", "/") for frame in frames]
    # Name the innermost Preloop frame: it is the caller worth fixing, and a
    # third-party absolute path would expose the server layout to users.
    for frame, path in reversed(list(zip(frames, paths, strict=True))):
        if marker in path:
            path = "preloop/" + path.rsplit(marker, 1)[1]
            return f"{path}:{frame.lineno} in {frame.name}"
    frame = frames[-1]
    tail = "/".join(paths[-1].split("/")[-2:])
    return f"{tail}:{frame.lineno} in {frame.name}"


def _report_monitor_exception(exc: BaseException) -> None:
    """Send a monitor failure's stack, and nothing else, to error tracking.

    Application logs stay metadata only (no exception payloads). The event
    sent here keeps the exception type and each frame's file, line and
    function, and leaves out frame local variables and the exception message,
    either of which can hold prompts, tokens or other user data.

    Args:
        exc: The exception that failed the monitor.
    """
    try:
        import sentry_sdk
        from sentry_sdk.utils import event_from_exception

        options = {
            **sentry_sdk.get_client().options,
            "include_local_variables": False,
            "include_source_context": False,
        }
        event, hint = event_from_exception(
            exc,
            client_options=options,
            mechanism={"type": "flow_monitor", "handled": True},
        )
        for entry in event.get("exception", {}).get("values", []):
            entry.pop("value", None)
            for frame in (entry.get("stacktrace") or {}).get("frames", []):
                frame.pop("vars", None)
        sentry_sdk.capture_event(event, hint=hint)
    except Exception:  # noqa: BLE001 - reporting must never fail the flow
        logger.debug("Could not report the monitor error", exc_info=False)


def _monitoring_error_message(exc: BaseException) -> str:
    """Name the monitor failure and where it was raised."""
    location = _exception_location(exc)
    message = f"Monitoring error: {type(exc).__name__}: {_exception_message(exc)}"
    return f"{message} (at {location})" if location else message


def repository_path_from_git_url(url: str) -> Optional[str]:
    """Return the ``group/repo`` path from a clone or web URL.

    Args:
        url: A git or browser URL, with or without a trailing ``.git``.

    Returns:
        The repository path, or None when the URL has no path.
    """
    raw = url.strip()
    if not raw:
        return None
    if raw.endswith(".git"):
        raw = raw[: -len(".git")]
    if "://" in raw:
        rest = raw.split("://", 1)[1]
        path = rest.split("/", 1)[1] if "/" in rest else ""
    elif raw.startswith("git@") and ":" in raw:
        path = raw.split(":", 1)[1]
    else:
        return None
    path = path.strip("/")
    return path or None


def _normalize_repository_path(path: str) -> str:
    """Compare repository paths without case or a trailing ``.git``."""
    value = path.strip().strip("/")
    if value.lower().endswith(".git"):
        value = value[: -len(".git")]
    return value.lower()


def payload_repository_identity(event: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Read the repository a trigger payload names.

    A GitLab merge request carries ``project.path_with_namespace`` and the
    numeric project id. A GitHub or Bitbucket event carries ``repository``.
    CI triggers send the same shapes and often omit ``tracker_id``.

    Args:
        event: Trigger event, with the provider body under ``payload``.

    Returns:
        ``source``, ``path``, ``external_id`` and ``clone_url`` when the
        payload names a repository, otherwise None.
    """
    if not isinstance(event, Mapping):
        return None
    source = str(event.get("source") or "").lower()
    payload = event.get("payload")
    body = payload if isinstance(payload, dict) else event
    if not isinstance(body, dict):
        return None
    project = body.get("project") if isinstance(body.get("project"), dict) else {}
    repository = (
        body.get("repository") if isinstance(body.get("repository"), dict) else {}
    )

    path: Optional[str] = None
    external_id: Optional[str] = None
    clone_url: Optional[str] = None
    if source == "bitbucket" or (source not in {"gitlab", "github"} and repository):
        path = repository.get("full_name") or repository.get("name")
        from preloop.utils.bitbucket import normalize_uuid as normalize_bitbucket_uuid

        external_id = normalize_bitbucket_uuid(repository.get("uuid")) or None
        if external_id is None and repository.get("id") is not None:
            external_id = str(repository.get("id"))
        clone_url = repository.get("clone_url") or _link_href(repository)
    if source == "github" or (source != "gitlab" and repository.get("full_name")):
        path = repository.get("full_name") or repository.get("name") or path
        if repository.get("id") is not None and source != "bitbucket":
            external_id = str(repository.get("id"))
        clone_url = (
            repository.get("clone_url")
            or repository.get("git_url")
            or repository.get("ssh_url")
            or clone_url
        )
    if source == "gitlab" or project.get("path_with_namespace") or project.get("id"):
        path = project.get("path_with_namespace") or project.get("path") or path
        if project.get("id") is not None:
            external_id = str(project.get("id"))
        clone_url = (
            project.get("git_http_url")
            or project.get("http_url_to_repo")
            or project.get("ssh_url")
            or clone_url
        )
    if path is not None:
        path = str(path).strip() or None
    if not path and clone_url:
        path = repository_path_from_git_url(str(clone_url))
    if not path and not external_id:
        return None
    return {
        "source": source,
        "path": path,
        "external_id": external_id,
        "clone_url": str(clone_url) if clone_url else None,
    }


def _project_identity_rank(
    project: Any, tracker_type: str, identity: Mapping[str, Any]
) -> int:
    """Rank how well a project matches a payload repository.

    A tracker of a different host cannot match: GitLab project 21 and GitHub
    repository 21 are not the same repository. Slug equality outranks a
    numeric identifier, which can collide across hosts when the tracker type
    is unknown.

    Args:
        project: Project row with ``slug`` and ``identifier``.
        tracker_type: Owning tracker type, or empty when unknown.
        identity: Parsed payload repository.

    Returns:
        3 for a path match, 2 for an identifier match, 0 for no match.
    """
    source = str(identity.get("source") or "")
    if source in {"github", "gitlab", "bitbucket", "azure_devops"} and tracker_type:
        if tracker_type != source:
            return 0
    slug = _normalize_repository_path(str(project.slug or ""))
    identifier = str(project.identifier or "")
    path = identity.get("path")
    normalized_path = _normalize_repository_path(str(path)) if path else ""
    if normalized_path and slug and slug == normalized_path:
        return 3
    external_id = identity.get("external_id")
    if external_id and identifier == str(external_id):
        return 2
    if normalized_path and _normalize_repository_path(identifier) == normalized_path:
        return 2
    return 0


def _first_repository_default_branch(git_clone_config: Any) -> Optional[str]:
    """``default_branch`` of the first clone entry, as the orchestrator set it."""

    if not isinstance(git_clone_config, dict):
        return None
    repositories = git_clone_config.get("repositories")
    if not isinstance(repositories, list) or not repositories:
        return None
    first = repositories[0]
    branch = first.get("default_branch") if isinstance(first, dict) else None
    return str(branch) if branch else None


def _repository_entry_matches(
    repo: Mapping[str, Any],
    identity: Mapping[str, Any],
    project_id: Optional[str],
) -> bool:
    """Whether a clone entry is the repository the payload named."""
    if project_id and str(repo.get("project_id") or "") == project_id:
        return True
    raw_url = repo.get("repository_url")
    if not raw_url:
        return False
    entry_path = repository_path_from_git_url(str(raw_url))
    payload_path = identity.get("path")
    if (
        entry_path
        and payload_path
        and _normalize_repository_path(entry_path)
        == _normalize_repository_path(str(payload_path))
    ):
        return True
    clone_url = identity.get("clone_url")
    if clone_url and str(raw_url).rstrip("/") == str(clone_url).rstrip("/"):
        return True
    return False


def _link_href(repository: Mapping[str, Any]) -> Optional[str]:
    """Return a Bitbucket repository's HTML link, when that is all it has."""
    links = repository.get("links")
    if not isinstance(links, dict):
        return None
    html = links.get("html")
    if isinstance(html, dict) and html.get("href"):
        return str(html["href"])
    return None


_UNSET = object()


class _NamedTriggerProject:
    """Payload project resolution before the first-project fallback.

    Attributes:
        project_id: Matched project, or None.
        forbid_fallback: The payload named a repository the flow did not
            select, so ``trigger_project_ids[0]`` must not be used.
    """

    def __init__(self, project_id: Optional[str], forbid_fallback: bool) -> None:
        self.project_id = project_id
        self.forbid_fallback = forbid_fallback


RUNNER_LOG_PAGE_SIZE = 500
RUNNER_LOG_SUMMARY_LINES = 1000


class FlowExecutionOrchestrator:
    """Manages the end-to-end lifecycle of a single Flow invocation."""

    def __init__(
        self,
        db: Session,
        flow_id: uuid.UUID,
        trigger_event_data: Dict[str, Any],
        nats_client: Client,
    ):
        self.db = db
        self.flow_id = flow_id
        self.trigger_event_data = trigger_event_data
        self.flow: Optional[Flow] = None
        self.ai_model: Optional[AIModel] = None
        # Effective agent type: flow.agent_type unless overridden by a matrix
        # cell (see MATRIX_OVERRIDES_KEY); resolved in _get_flow_details.
        self.agent_type: Optional[str] = None
        self.execution_log = None
        self.runtime_session: Optional[RuntimeSession] = None
        self.nats_client: Client = nats_client
        self.execution_logger = FlowExecutionLogger()
        self._tool_history_restored = False
        self._runtime_attempt_id: uuid.UUID | None = uuid.uuid4()
        self.temporary_api_key_id: Optional[uuid.UUID] = None
        self._log_streaming_task: Optional[asyncio.Task] = None
        self._runner_log_cursor: Optional[tuple[datetime, uuid.UUID]] = None
        self._runner_log_previous_line = ""
        self._runner_log_count = 0
        self._command_subscription: Optional[Any] = None
        self._stop_requested = asyncio.Event()
        self._success_sentinel_seen = asyncio.Event()
        # PR/MR the container wrapper opened in its post-execution step, read
        # from the PRELOOP_PR_OPENED log line and bound at terminal status.
        self._opened_pr: Optional[Dict[str, str]] = None
        self._published_pr_urls: set[str] = set()
        self._published_prs_overflow_noted = False
        # True after this orchestrator has already persisted ``_opened_pr``.
        # Live log frames bind immediately; terminal rescan must not bind twice.
        self._opened_pr_bound = False
        # Repository binding applied to a Jira-triggered execution (see
        # preloop.services.repository_binding); None when the flow clones
        # its own repositories or no binding applies.
        self._repository_binding: Optional[Any] = None
        # True when ``_opened_pr`` came from the tracker lookup by head
        # branch rather than from the wrapper's marker line.
        self._opened_pr_by_lookup = False
        # Set by the retry boundary: this run's fresh branch is on the remote.
        self._remote_branch_published = False
        # Native CLI agent session (opencode/codex) reported by the container
        # via the PRELOOP_AGENT_SESSION marker, persisted on the execution so
        # a correlated PR-comment resume can invoke the CLI resume flag.
        self._agent_session: Optional[Dict[str, str]] = None
        self._agent_exec_started = (
            False  # Set when AGENT_EXEC_START_MARKER seen in logs
        )
        # Hosted read-only review startup receipt: the admitted commit the
        # container pins to, whether its startup line was seen before the
        # agent started, and the receipt persisted from that observation.
        self._read_only_admitted_commit: Optional[str] = None
        self._read_only_startup_seen = False
        self._read_only_setup_failed = False
        self._startup_receipt: Optional[Dict[str, Any]] = None
        # CLI name and version from the harness version line, observed
        # before the agent started (never taken from the pinned constant).
        self._agent_cli: Optional[Dict[str, str]] = None
        # One-shot completion-confirmation round (layer 2): at most one nudge
        # per execution, across all attempts. Set the moment a nudge is
        # considered, so even an errored nudge is never repeated.
        self._confirmation_nudge_attempted = False
        # In-place completion nudge (the cheap layer): the agent script itself
        # re-invoked the harness in this container when it exited without
        # confirming. Observed from the marker lines it prints, so the
        # orchestrator never nudges a second time for the same session.
        self._inplace_nudge_seen = False
        self._inplace_nudge_logged = False
        self._inplace_nudge_unsupported = False
        # No-progress guard (#851). ``_post_exec_no_commits`` is set from the
        # container's own PRELOOP_NO_COMMITS line, so a failed run that never
        # produced a commit can be named instead of filed as ``unknown``.
        # The other three are the live guard's memory across poll iterations.
        self._post_exec_no_commits = False
        self._workspace_change_seen = False
        self._no_progress_nudged_at: Optional[int] = None
        self._no_progress_last_probe_at: Optional[int] = None
        # Execution context of the current attempt, kept so the confirmation
        # nudge can re-invoke the agent with prior context.
        self._execution_context: Optional[Dict[str, Any]] = None
        self._user_messages: asyncio.Queue = asyncio.Queue()
        # Evidence pack (tar.gz bytes) captured alongside the result artifact
        # before executor cleanup; persisted at finalize time. Kept out of
        # the agent_result dict so it never travels through NATS updates.
        self._evidence_archive: Optional[bytes] = None
        self._evidence_receipt: Optional[Dict[str, Any]] = None
        self._evidence_artifact_id: Optional[str] = None
        # (provenance, publication) the last dossier was built from, so the
        # terminal path can rebuild it after the evidence receipt is attached.
        self._product_dossier_inputs: Optional[tuple[Any, Optional[Dict[str, Any]]]] = (
            None
        )
        # tar.gz of /workspace captured before the runtime is torn down, so a
        # run that failed before pushing can be downloaded or resumed.
        self._workspace_snapshot: Optional[bytes] = None
        # Publication-gate evidence (issue #428) captured from the
        # PRELOOP_VERIFICATION marker the runner-controlled verifier prints
        # in its post-execution block. Kept on the orchestrator (not the
        # agent_result) so every terminal path reports it the same way, and
        # merged into the stored result with ``source: runner`` — the
        # agent's own verification claim in result.json is preserved under
        # verification_reported instead.
        self._verification_evidence: Optional[Dict[str, Any]] = None
        # Report publication outcome (issue #648) captured from the
        # PRELOOP_REPORT_PUBLICATION marker the post-execution block prints
        # after the agent has exited. Owned by the control plane: a flow whose
        # agent has no write tools cannot author its own publication receipt.
        self._report_publication: Optional[Dict[str, Any]] = None
        # CRA persist-boundary decision from the last result.json capture.
        self._cra_persist_decision: Optional[Any] = None
        self._result_schema_validation: Optional[Dict[str, Any]] = None

        # Execution metrics tracked during execution
        self.total_tokens: int = 0
        self.tool_calls_count: int = 0
        # None means "not priced yet / could not be priced". Defaulting this to
        # 0.0 made unpriced executions display a confident $0.00 in the UI.
        self.estimated_cost: Optional[float] = None

        # Commit status tracking
        self._tracker_client = None
        self._commit_sha: Optional[str] = None
        self._status_context: str = "preloop"
        self._is_recovered: bool = False  # Set to True during execution recovery
        # Settlement sweep only: take over a final-status claim this old.
        self._final_status_stale_after: Optional[timedelta] = None
        # Warning messages already surfaced on the execution timeline, so a
        # repeated condition (e.g. status posted at pending and again at
        # success) does not spam the same line.
        self._emitted_warnings: set[str] = set()
        # Set when a sync worker owns this orchestrator (claim lease heartbeat).
        self._orchestrator_worker_id: Optional[str] = None
        self._verified_launch_reference: Optional[str] = None

    def _extract_commit_sha(self) -> Optional[str]:
        """Extract the commit SHA from the trigger event data.

        Looks for commit SHA in common locations for different event types.
        """
        payload = self.trigger_event_data.get("payload", {})

        # Ensure payload is a dict (could be a string in edge cases)
        if not isinstance(payload, dict):
            logger.debug(f"Payload is not a dict: {type(payload)}")
            return None

        # Try common locations for commit SHA
        # GitHub push event
        if "head_commit" in payload:
            sha = payload["head_commit"].get("id")
            if sha:
                logger.debug(f"Found commit SHA in head_commit.id: {sha[:8]}")
                return sha

        # GitHub/GitLab pull request / merge request events
        object_attrs = payload.get("object_attributes", {})
        if object_attrs:
            # GitLab MR
            if "last_commit" in object_attrs:
                sha = object_attrs["last_commit"].get("id")
                if sha:
                    logger.debug(
                        f"Found commit SHA in object_attributes.last_commit.id: {sha[:8]}"
                    )
                    return sha
            # GitLab may also have sha directly
            if "sha" in object_attrs:
                sha = object_attrs["sha"]
                if sha:
                    logger.debug(
                        f"Found commit SHA in object_attributes.sha: {sha[:8]}"
                    )
                    return sha

        # GitHub PR event - check for head sha
        if "pull_request" in payload:
            pr = payload["pull_request"]
            if "head" in pr:
                sha = pr["head"].get("sha")
                if sha:
                    logger.debug(
                        f"Found commit SHA in pull_request.head.sha: {sha[:8]}"
                    )
                    return sha

        # Bitbucket Cloud PR (pullrequest.source.commit.hash) or repo:push
        sha = bitbucket_payload_commit_hash(payload)
        if sha:
            logger.debug(f"Found Bitbucket commit SHA: {sha[:8]}")
            return sha

        # Direct commit reference
        if "commit" in payload:
            commit = payload["commit"]
            if isinstance(commit, dict):
                sha = commit.get("sha") or commit.get("id")
                if sha:
                    logger.debug(f"Found commit SHA in commit: {sha[:8]}")
                    return sha

        # Check for sha at top level
        if "sha" in payload:
            logger.debug(f"Found commit SHA at top level: {payload['sha'][:8]}")
            return payload["sha"]

        # Check in after (for push events)
        if "after" in payload:
            logger.debug(f"Found commit SHA in after: {payload['after'][:8]}")
            return payload["after"]

        logger.debug(f"No commit SHA found in payload. Keys: {list(payload.keys())}")
        return None

    def _extract_trigger_repository_identifier(self) -> Optional[str]:
        """Return the repository identifier carried by the trigger payload.

        GitHub sends ``repository.full_name`` and GitLab sends
        ``project.path_with_namespace``. Used to tell "the webhook named a repo
        we could not map to a project" (a real misconfiguration) apart from
        "this execution has no repository context at all" (manual runs).
        """
        payload = self.trigger_event_data.get("payload", {})
        if not isinstance(payload, dict):
            return None

        repo = payload.get("repository")
        if isinstance(repo, dict):
            identifier = repo.get("full_name") or repo.get("name")
            if identifier:
                return str(identifier)

        project = payload.get("project")
        if isinstance(project, dict):
            identifier = project.get("path_with_namespace") or project.get("name")
            if identifier:
                return str(identifier)

        return None

    async def _resolve_commit_status_project_id(self) -> Optional[str]:
        """Resolve the project the commit status must be posted to.

        The status has to land on the repository that actually triggered this
        execution. Posting to ``flow.trigger_project_ids[0]`` means every repo
        other than the first one a multi-repo flow watches gets a
        ``422 No commit found for SHA`` instead of a check (issue #175).
        """
        resolved = self._resolve_trigger_project_id(
            allow_first_project_fallback=False,
        )
        if resolved:
            return resolved

        repo_identifier = self._extract_trigger_repository_identifier()
        if repo_identifier:
            # The webhook told us which repo it came from and we could not map
            # it to a project. Falling back to the first trigger project would
            # post the status to the wrong repository, so refuse and say so.
            await self._emit_execution_warning(
                "Commit status skipped: could not match the triggering repository "
                f"'{repo_identifier}' to a Preloop project. Add it as a project on "
                "the tracker so checks can be posted to the right repository.",
                details={
                    "repository": repo_identifier,
                    "flow_trigger_project_ids": [
                        str(pid) for pid in (self.flow.trigger_project_ids or [])
                    ]
                    if self.flow
                    else [],
                },
            )
            return None

        trigger_project_ids = (
            [str(pid) for pid in self.flow.trigger_project_ids]
            if self.flow and self.flow.trigger_project_ids
            else []
        )
        if not trigger_project_ids:
            return None

        if len(trigger_project_ids) > 1:
            # No repository context and several candidates: any choice is a
            # guess, so make the guess visible instead of silently picking one.
            await self._emit_execution_warning(
                "Commit status target is ambiguous: the trigger event carries no "
                f"repository, and this flow watches {len(trigger_project_ids)} "
                "projects. Using the first one, which may be the wrong repository.",
                details={"flow_trigger_project_ids": trigger_project_ids},
            )

        return trigger_project_ids[0]

    async def _emit_execution_warning(
        self,
        message: str,
        *,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Surface a non-fatal problem on the execution timeline, not just in logs.

        Server-side ``logger.warning`` calls are invisible to the user whose
        flow silently did half its job. This publishes an ``execution_warning``
        entry, which is persisted with the execution logs and rendered in the
        console.

        Identical messages are emitted once per execution: commit status runs
        two or three times per execution (pending, then success or failure),
        and a misconfiguration would otherwise repeat verbatim each time.
        """
        if message in self._emitted_warnings:
            logger.debug(f"Suppressing repeated execution warning: {message}")
            return
        self._emitted_warnings.add(message)

        logger.warning(
            "Execution warning: execution_id=%s message_chars=%s",
            getattr(self.execution_log, "id", None),
            len(message),
        )
        payload: Dict[str, Any] = {"message": message, "level": "warning"}
        if details:
            payload["details"] = _make_json_serializable(details)
        try:
            await self._publish_update("execution_warning", payload)
        except Exception as publish_error:
            logger.warning(
                f"Failed to publish execution warning: {type(publish_error).__name__}"
            )

    def _note_read_only_startup_line(self, line: str) -> None:
        """Track the hosted read-only startup line and setup failures.

        The startup line counts only before the agent starts; anything the
        agent prints later cannot author it. A setup failure line at any
        time withdraws the receipt (it can only make the receipt weaker).
        The first harness version line seen before the agent starts names
        the CLI recorded on the receipt.
        """
        commit = getattr(self, "_read_only_admitted_commit", None)
        if not commit:
            return
        from preloop.services.read_only_review import read_only_startup_line
        from preloop.utils.workspace_snapshot import SETUP_FAILED_MARKER

        if not self._agent_exec_started and getattr(self, "_agent_cli", None) is None:
            from preloop.services.read_only_review import harness_cli_from_line

            cli = harness_cli_from_line(line)
            if cli is not None:
                self._agent_cli = cli
                return
        if line.startswith(SETUP_FAILED_MARKER):
            if not self._read_only_setup_failed:
                self._read_only_setup_failed = True
                if self._startup_receipt is not None:
                    self._persist_startup_receipt(
                        checkout_verified=False, setup_completed=False
                    )
            return
        if not self._agent_exec_started and line == read_only_startup_line(commit):
            self._read_only_startup_seen = True
        if not self._agent_exec_started:
            from preloop.services.review_diff import DiffReader

            binding = getattr(self.execution_log, "ci_review_binding", None)
            base = binding.get("base_sha") if isinstance(binding, dict) else None
            if not hasattr(self, "_review_diff"):
                if not hasattr(self, "_diff_reader"):
                    self._diff_reader = DiffReader()
                diff = self._diff_reader.read(line, base, commit)
                if diff is not None:
                    self._review_diff = diff
                    del self._diff_reader
            phase = line.removeprefix("PRELOOP_REVIEW_PHASE ")
            if line.startswith("PRELOOP_REVIEW_PHASE ") and phase in {
                "clone_started",
                "clone_finished",
                "setup_started",
                "setup_finished",
            }:
                phases = getattr(self, "_review_phases", {})
                phases.setdefault(phase, datetime.now(timezone.utc).isoformat())
                self._review_phases = phases
                if self.execution_log is not None:
                    try:
                        crud_flow_execution.record_startup_receipt(
                            self.db,
                            execution_id=self.execution_log.id,
                            receipt={"_phases": phases},
                        )
                    except Exception:
                        self.db.rollback()
                        logger.warning("Could not store startup phase boundary")

    def _record_read_only_startup(self) -> None:
        """Persist the startup receipt once the agent start is observed."""
        if (
            not getattr(self, "_read_only_admitted_commit", None)
            or not self._read_only_startup_seen
            or self._read_only_setup_failed
            or self._startup_receipt is not None
        ):
            return
        from preloop.services.read_only_review import hosted_startup_receipt

        self._startup_receipt = hosted_startup_receipt(
            str(self._read_only_admitted_commit),
            setup_completed=True,
            agent_started_at=datetime.now(timezone.utc).isoformat(),
            agent_cli=getattr(self, "_agent_cli", None),
        )
        self._startup_receipt.update(
            getattr(
                self,
                "_review_diff",
                {
                    "diff": None,
                    "diff_unavailable_reason": "not_recorded",
                },
            )
        )
        self._startup_receipt["_phases"] = getattr(self, "_review_phases", {})
        self._persist_startup_receipt()

    def _persist_startup_receipt(self, **changes: Any) -> None:
        """Write the startup receipt; a storage failure never fails the run."""
        if self._startup_receipt is None or self.execution_log is None:
            return
        self._startup_receipt = {**self._startup_receipt, **changes}
        try:
            crud_flow_execution.record_startup_receipt(
                self.db,
                execution_id=self.execution_log.id,
                receipt=self._startup_receipt,
            )
        except Exception:
            self.db.rollback()
            logger.warning("Failed to persist the read-only startup receipt")

    async def _revoke_read_only_review_leases(self) -> None:
        """Revoke read-only review leases once the execution is terminal.

        Covers leases this orchestrator minted for the hosted executor and
        leases this process delivered to a private runner. A lease that is
        not revoked here still expires at GitHub's deadline.
        """
        leases = getattr(self, "_read_only_review_leases", [])
        if (
            getattr(self, "_read_only_review_execution", False)
            and self.execution_log is not None
            and self._execution_reached_terminal_state()
        ):
            from preloop.services.read_only_review import (
                revoke_delivered_read_leases,
            )

            await revoke_delivered_read_leases(self.execution_log.id)
        if leases and self._execution_reached_terminal_state():
            import httpx
            from preloop.services.publication_credentials import (
                revoke_repository_lease,
            )
            from preloop.services.trusted_publisher import PublicationError

            revoked = 0
            async with httpx.AsyncClient() as client:
                for lease in leases:
                    try:
                        await revoke_repository_lease(lease, client)
                        revoked += 1
                    except PublicationError:
                        self._record_post_result_failure("lease_revocation")
                        logger.warning(
                            "Read-only review lease revocation failed; expiry remains enforced"
                        )
            if getattr(self, "_startup_receipt", None) is not None:
                self._persist_startup_receipt(lease_revoked=revoked == len(leases))

    def _flow_preset_slug(self) -> Optional[str]:
        """Catalog slug of the preset this flow is (or was cloned from)."""
        from preloop.flow_presets import PRESET_SLUGS_BY_NAME

        flow = getattr(self, "flow", None)
        if flow is None:
            return None
        if getattr(flow, "is_preset", False):
            return PRESET_SLUGS_BY_NAME.get(getattr(flow, "name", None) or "")
        source_id = getattr(flow, "source_preset_id", None)
        if not source_id:
            return None
        try:
            from preloop.models.crud import crud_flow

            preset = crud_flow.get(self.db, id=source_id)
        except Exception:  # noqa: BLE001 - a lookup never fails a run
            logger.debug("Could not read source preset %s", source_id, exc_info=True)
            return None
        if preset is None:
            return None
        return PRESET_SLUGS_BY_NAME.get(getattr(preset, "name", None) or "")

    def _resolve_native_result(self) -> bool:
        """Decide native structured results for this run and record the choice.

        The flow's explicit ``agent_config.native_result`` wins; otherwise the
        review default applies (see :mod:`preloop.services.native_result`).
        The value and its source are written to the execution's
        ``trigger_event_details`` under the reserved ``_native_result`` key, so
        an operator can see which setting a run actually used.

        Returns:
            Whether this run uses native structured results.
        """
        from preloop.services.native_result import (
            NATIVE_RESULT_RECORD_KEY,
            resolve_native_result,
        )

        enabled, source = resolve_native_result(
            self.flow, preset_slug=self._flow_preset_slug()
        )
        self._native_result_effective = enabled
        self._native_result_source = source
        execution = getattr(self, "execution_log", None)
        if execution is not None:
            details = dict(getattr(execution, "trigger_event_details", None) or {})
            record = {"value": enabled, "source": source}
            if details.get(NATIVE_RESULT_RECORD_KEY) != record:
                details[NATIVE_RESULT_RECORD_KEY] = record
                try:
                    from preloop.models.crud import crud_flow_execution

                    self.execution_log = crud_flow_execution.update(
                        self.db,
                        db_obj=execution,
                        obj_in={"trigger_event_details": details},
                    )
                except Exception:  # noqa: BLE001 - the record never fails a run
                    logger.warning(
                        "Could not record native_result on execution %s",
                        getattr(execution, "id", None),
                    )
        return enabled

    def _restore_native_result(self) -> bool:
        """Take this run's native-result decision from its stored record.

        A run can be finished by a process that did not start it (a deploy
        drain hands it to a peer worker as ``resume_flow_execution``). That
        process must use the decision the run started with, which
        :meth:`_resolve_native_result` wrote to the execution under
        ``_native_result``. A row without the record (written before the
        record existed) resolves from the flow, as the start would have.

        Returns:
            Whether this run uses native structured results.
        """
        from preloop.services.native_result import NATIVE_RESULT_RECORD_KEY

        execution = getattr(self, "execution_log", None)
        details = getattr(execution, "trigger_event_details", None)
        record = (
            details.get(NATIVE_RESULT_RECORD_KEY) if isinstance(details, dict) else None
        )
        if isinstance(record, dict) and isinstance(record.get("value"), bool):
            self._native_result_effective = record["value"]
            self._native_result_source = record.get("source")
            return record["value"]
        return self._resolve_native_result()

    def _run_agent_config(self) -> Any:
        """The flow's ``agent_config`` with the effective native_result applied."""
        from preloop.services.native_result import apply_native_result_default

        config = self.flow.agent_config
        if (self.trigger_event_data or {}).get("_conversation_id"):
            config = {**(config or {}), "workspace_snapshots": "always"}
        enabled = getattr(self, "_native_result_effective", None)
        if enabled is None:
            return config
        return apply_native_result_default(config, enabled)

    def _read_only_review_mode(self) -> bool:
        """Retain the startup capability even if the flow is edited later."""
        from preloop.services.read_only_review import read_only_review

        return bool(
            getattr(self, "_read_only_review_execution", False)
        ) or read_only_review(self._effective_git_clone_config())

    async def _get_tracker_client_for_status(self):
        """Get a tracker client for updating commit status.

        Returns None if we can't get a valid client (e.g., no project configured).
        """
        if self._read_only_review_mode() or self._jira_audit():
            return None
        if self._tracker_client is not None:
            logger.debug("[CommitStatus] Using cached tracker client")
            return self._tracker_client

        try:
            if not self.flow:
                logger.warning("[CommitStatus] No flow object available")
                return None

            # Resolve the project from the repository that ACTUALLY triggered
            # this execution, not from flow.trigger_project_ids[0].
            trigger_project_id = await self._resolve_commit_status_project_id()

            if not trigger_project_id:
                # Expected for flows not tied to a specific project; the
                # misconfigured cases already emitted a warning above.
                logger.debug(
                    "[CommitStatus] No trigger project resolved - skipping status update"
                )
                return None

            from preloop.models.crud import crud_project
            from preloop.api.common import get_tracker_client

            account_id = self._flow_account_id()
            if account_id is None:
                await self._emit_execution_warning(
                    "Commit status skipped: the flow has no account, so the "
                    f"triggering project {trigger_project_id} cannot be resolved.",
                )
                return None
            project = crud_project.get(
                self.db, id=trigger_project_id, account_id=account_id
            )
            if not project:
                await self._emit_execution_warning(
                    "Commit status skipped: the triggering project "
                    f"{trigger_project_id} no longer exists.",
                )
                return None

            if not project.organization_id:
                await self._emit_execution_warning(
                    f"Commit status skipped: project {project.name} is not linked "
                    "to an organization, so the target repository is unknown.",
                )
                return None

            # Create a minimal user context for auth
            account = crud_account.get(self.db, id=self.flow.account_id)
            if not account:
                logger.warning(
                    f"[CommitStatus] Account not found: {self.flow.account_id}"
                )
                return None

            # Get the account owner or first admin
            users = crud_user.get_by_account(self.db, account_id=account.id, limit=1)
            if not users:
                logger.warning(
                    f"[CommitStatus] No users found for account: {account.id}"
                )
                return None

            logger.info(
                f"[CommitStatus] Getting tracker client for project {project.id}, "
                f"org {project.organization_id}, user {users[0].username}"
            )

            self._tracker_client = await get_tracker_client(
                organization_id=project.organization_id,
                project_id=project.id,
                db=self.db,
                current_user=users[0],
            )
            return self._tracker_client

        except Exception as e:
            logger.error(
                f"[CommitStatus] Exception getting tracker client: {type(e).__name__}"
            )
            return None

    @staticmethod
    def _describe_status_target(tracker_client: Any) -> str:
        """Human-readable description of where a commit status is being posted."""
        details = getattr(tracker_client, "connection_details", None)
        if not isinstance(details, dict):
            return "the triggering repository"

        owner = details.get("owner")
        repo = details.get("repo")
        if owner and repo:
            return f"{owner}/{repo}"

        project_path = details.get("project_path") or details.get("project_id")
        if project_path:
            return str(project_path)

        return "the triggering repository"

    def _describe_incomplete_review(
        self, stored_status: str, merged_result: Any
    ) -> Optional[tuple[str, str]]:
        """Describe a review this run submitted before ending unsuccessfully.

        A run that submitted its review and completed every post-review step
        (description, reaction, confirmed result) did the review's whole job:
        a stop that lands after that (a CI job cancelled for an unrelated
        reason) does not make the review a failure, so the state is
        ``success``. A remaining step, or an end other than a stop, keeps it
        ``failure`` (#1683).

        Args:
            stored_status: The execution's terminal status.
            merged_result: The result document the run stored.

        Returns:
            The commit status state and description, or None when the run
            submitted no review (or its tool calls cannot be read).
        """
        if not self.execution_log or not self.flow:
            return None
        try:
            from preloop.services.review_completion import (
                describe_incomplete_review,
                summarize_review_progress,
            )

            activities = self._chain_tool_calls(self.flow.account_id)
            confirmed = (
                isinstance(merged_result, dict)
                and str(merged_result.get("status") or "").lower() == "success"
            )
            event = getattr(self, "trigger_event_data", None)
            progress = summarize_review_progress(
                activities,
                result_confirmed=confirmed,
                managed_reaction=managed_github_reviewer(self.flow, event)
                or reactionless_reviewer(self.flow, event),
            )
        except Exception:
            logger.warning(
                "Could not read the review progress of execution %s",
                self.execution_log.id,
            )
            return None
        if progress is None:
            return None
        logger.info(
            "Execution %s ended %s after submitting a review (%s); remaining: %s",
            self.execution_log.id,
            stored_status,
            progress.review_state,
            ", ".join(progress.remaining) or "none",
        )
        # Only a stop is overridden: a FAILED run may have failed a gate on
        # the review itself (integrity, publication), which still counts.
        # A stop can also win the status write over a gate's FAILED, so a
        # gate verdict recorded on the result keeps the status red too.
        completed = (
            stored_status == "STOPPED"
            and not progress.remaining
            and not self._review_gate_failed(merged_result)
        )
        state = "success" if completed else "failure"
        return state, describe_incomplete_review(progress, stored_status)

    @staticmethod
    def _review_gate_failed(merged_result: Any) -> bool:
        """Whether the stored result records a failed review gate.

        Args:
            merged_result: The result document the run stored.

        Returns:
            True when the publication gate recorded anything but a delivered
            review (``unverified`` is a delivered review whose receipt is
            unavailable, which the gate does not fail), or the integrity gate recorded a verdict at all (it only
            writes one when it rejects the review).
        """
        from preloop.services.review_publication import (
            REVIEW_PUBLICATION_RESULT_KEY,
            STATUS_ALREADY_REVIEWED,
            STATUS_PUBLISHED,
            STATUS_UNVERIFIED,
        )

        if not isinstance(merged_result, dict):
            return False
        publication = merged_result.get(REVIEW_PUBLICATION_RESULT_KEY)
        if isinstance(publication, dict) and publication.get("status") not in {
            STATUS_PUBLISHED,
            STATUS_ALREADY_REVIEWED,
            STATUS_UNVERIFIED,
        }:
            return True
        return merged_result.get("_review_integrity") is not None

    async def _review_reaction(
        self, client: Any, *, pending: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Best-effort indicator, scoped to the status client's triggering PR."""
        try:
            if self._tracker_kind(client) != "github":
                return None
            details = client.connection_details
            repo = f"{details['owner']}/{details['repo']}".lower()
            async with asyncio.timeout(6):
                if pending is not None:
                    eyes = pending.get("eyes")
                    if isinstance(eyes, dict) and eyes.get("repo") == repo:
                        await client.delete_issue_reaction_by_id(
                            eyes["number"], eyes["id"]
                        )
                    return None
                if not managed_github_reviewer(self.flow, self.trigger_event_data):
                    return None
                tools = self.flow.allowed_mcp_tools or []
                if not any(
                    (
                        tool.get("name") or tool.get("tool_name")
                        if isinstance(tool, dict)
                        else tool
                    )
                    == "update_pull_request"
                    for tool in tools
                ):
                    return None
                payload = self.trigger_event_data.get("payload") or {}
                number = str((payload.get("pull_request") or {}).get("number"))
                if (
                    not re.fullmatch(r"[1-9][0-9]*", number)
                    or (payload.get("repository") or {}).get("full_name", "").lower()
                    != repo
                ):
                    return None
                reaction = await client.add_issue_reaction(number, "eyes")
                # HTTP 200 means the identity already had a reaction. Only
                # take ownership of one this execution actually created.
                if reaction.get("created") and isinstance(reaction.get("id"), int):
                    return {"repo": repo, "number": number, "id": reaction["id"]}
        except Exception as exc:
            logger.warning("GitHub review reaction unavailable: %s", type(exc).__name__)
        return None

    def _preserve_review_status(self, state: str, context: str) -> bool:
        """Leave the prior GitHub status alone during an opted-in delivery retry.

        Only the status write is suppressed. Never manufacture a successful
        check, accept a summary as a receipt or change an execution outcome.
        """
        from preloop.services.review_publication import (
            REASON_NO_RECEIPT,
            REVIEW_PUBLICATION_INCOMPLETE,
            STATUS_NOT_PUBLISHED,
            trigger_pull_request,
        )

        current = getattr(self, "execution_log", None)
        original_id = getattr(current, "retry_of_execution_id", None)
        if not original_id or not self._review_publication_required():
            return False
        config = self.flow.git_clone_config
        if (
            config["review_publication"].get("preserve_success_on_retry") is not True
            or config.get("publication_mode") == "read_only"
            or self.trigger_event_data.get("source") != "github"
        ):
            return False
        if state != "pending":
            result = current.result
            if (
                state != "failure"
                or current.status != "FAILED"
                or current.error_message
                != f"{REVIEW_PUBLICATION_INCOMPLETE}: {REASON_NO_RECEIPT}"
                or not isinstance(result, dict)
                or result.get("blocker")
                or result.get("findings_count")
                or result.get("findings")
                or result.get("review_action") not in (None, "approve")
                or result.get("status") not in (None, "success")
                or result.get("_review_integrity") is not None
                or result.get("review_publication")
                != {"status": STATUS_NOT_PUBLISHED, "reason": REASON_NO_RECEIPT}
            ):
                return False
            review = result.get("review")
            if review is not None and (
                not isinstance(review, dict)
                or review.get("findings")
                or review.get("action") not in (None, "approve")
            ):
                return False
        target = trigger_pull_request(self.trigger_event_data)
        if not all(target):
            return False
        try:
            original = crud_flow_execution.get_without_workspace(
                self.db, id=original_id, account_id=self.flow.account_id
            )
        except SQLAlchemyError:
            self.db.rollback()
            logger.warning("Cannot verify the original review status")
            return False
        if (
            original is None
            or original.flow_id != current.flow_id
            or original.status != "SUCCEEDED"
            or not isinstance(original.trigger_event_details, dict)
            or original.trigger_event_details.get("source") != "github"
            or trigger_pull_request(original.trigger_event_details) != target
        ):
            return False
        record = crud_flow_execution.commit_status_record(original)
        started = record.get("pending")
        finished = record.get("final")
        return (
            isinstance(started, dict)
            and started.get("sha") == self._commit_sha
            and started.get("context") == context
            and isinstance(finished, dict)
            and finished.get("state") == "success"
            and bool(finished.get("posted_at"))
        )

    async def _update_commit_status(
        self,
        state: str,
        description: Optional[str] = None,
    ):
        """Update the commit status on the PR/MR.

        Args:
            state: Status state (pending, success, failure, error)
            description: Optional description text
        """
        # Only log at debug level initially - upgrade to info if we actually update
        logger.debug(
            f"[CommitStatus] Checking if status update needed (state='{state}')"
        )

        terminal = state != "pending"
        pending = self._recorded_pending_status() if terminal else None
        # Skip commit status updates during execution recovery to avoid
        # external API calls for old/stale executions, unless this run set a
        # pending status that must not be left pending.
        if self._is_recovered and pending is None:
            logger.info("[CommitStatus] Skipping - execution is recovered")
            return
        status_context = self._status_context
        refname: Optional[str] = None
        if pending is not None:
            # The final status replaces the pending one: same commit, same
            # context, even if the trigger data would now resolve another.
            self._commit_sha = str(pending["sha"])
            status_context = str(pending.get("context") or status_context)
            refname = pending.get("refname")

        if not self._commit_sha:
            self._commit_sha = self._extract_commit_sha()
            if self._commit_sha:
                logger.info(
                    f"[CommitStatus] Extracted commit SHA: {self._commit_sha[:8]}"
                )
            else:
                # Log more details about what's in trigger_event_data
                payload = self.trigger_event_data.get("payload", {})
                logger.info(
                    f"[CommitStatus] No commit SHA found. "
                    f"trigger_event_data keys: {list(self.trigger_event_data.keys())}, "
                    f"payload type: {type(payload).__name__}, "
                    f"payload keys: {list(payload.keys()) if isinstance(payload, dict) else 'N/A'}"
                )

        if not self._commit_sha:
            # This is expected for flows not triggered by commit/PR events
            logger.debug(
                "[CommitStatus] No commit SHA available - skipping status update"
            )
            return

        status_target = "the triggering repository"
        claimed_final = False
        try:
            # A pending status already posted by this run must always settle.
            if pending is None and self._preserve_review_status(state, status_context):
                logger.info(
                    "[CommitStatus] Preserving the previous review status on retry"
                )
                return
            logger.info(
                f"[CommitStatus] Getting tracker client. "
                f"Flow ID: {self.flow_id}, "
                f"trigger_project_ids: {self.flow.trigger_project_ids if self.flow else None}"
            )

            tracker_client = await self._get_tracker_client_for_status()
            if not tracker_client:
                logger.warning(
                    f"[CommitStatus] Could not get tracker client. "
                    f"Flow trigger_project_ids: {self.flow.trigger_project_ids if self.flow else None}, "
                    f"account_id: {self.flow.account_id if self.flow else None}"
                )
                return

            status_target = self._describe_status_target(tracker_client)

            logger.info(
                f"[CommitStatus] Got tracker client: {type(tracker_client).__name__}, "
                f"connection_details: {list(tracker_client.connection_details.keys()) if hasattr(tracker_client, 'connection_details') else 'N/A'}"
            )

            # Check if the tracker supports commit status
            if not hasattr(tracker_client, "create_commit_status"):
                logger.info(
                    f"[CommitStatus] Tracker {type(tracker_client).__name__} doesn't support commit status"
                )
                return

            # Build the target URL for the execution
            target_url = None
            if self.execution_log:
                # Construct absolute URL to the execution details page
                # GitHub/GitLab require absolute URLs for commit status links
                base_url = getattr(settings, "preloop_url", None) or getattr(
                    settings, "PRELOOP_URL", None
                )
                if base_url:
                    # Remove trailing slash if present
                    base_url = base_url.rstrip("/")
                    target_url = (
                        f"{base_url}/console/flows/executions/{self.execution_log.id}"
                    )
                else:
                    # Fallback to relative path if no base URL configured
                    logger.warning(
                        "[CommitStatus] PRELOOP_URL not configured, using relative URL"
                    )
                    target_url = f"/console/flows/executions/{self.execution_log.id}"

            if pending is None:
                refname = self._extract_pr_branch_from_trigger()
            if terminal and not self._claim_final_commit_status(state):
                logger.info(
                    "[CommitStatus] Final status already set for this execution"
                )
                return
            claimed_final = terminal
            if pending and pending.get("eyes"):
                await self._review_reaction(tracker_client, pending=pending)

            # Log the API call we're about to make
            logger.info(
                "[CommitStatus] Calling create_commit_status: sha=%s state=%s context=%s",
                self._commit_sha[:8],
                state,
                status_context,
            )

            await tracker_client.create_commit_status(
                sha=self._commit_sha,
                state=state,
                context=status_context,
                description=description,
                target_url=target_url,
                # Bitbucket attaches a build status to a pull request only
                # when refname names its source branch.
                refname=refname,
            )

            logger.info(
                f"[CommitStatus] SUCCESS - Updated to '{state}' on {self._commit_sha[:8]}"
            )
            if terminal:
                self._record_final_commit_status(posted=True)
            else:
                eyes = await self._review_reaction(tracker_client)
                self._record_pending_commit_status(status_context, refname, eyes)

        except Exception as e:
            if claimed_final:
                self._record_final_commit_status(posted=False)
            # Don't fail the execution if status update fails, but do not hide
            # it either: a swallowed 422 used to leave the flow looking green
            # while GitHub showed no check at all (issue #175).
            logger.error(f"[CommitStatus] FAILED to update: {type(e).__name__}")
            sha_label = self._commit_sha[:8] if self._commit_sha else "unknown"
            await self._emit_execution_warning(
                f"Commit status '{state}' could not be posted to {status_target} "
                f"for commit {sha_label}: {_exception_message(e)}",
                details={
                    "state": state,
                    "commit_sha": self._commit_sha,
                    "target": status_target,
                },
            )

    def _recorded_pending_status(self) -> Optional[Dict[str, Any]]:
        """The pending commit status this execution recorded, read fresh."""
        execution = getattr(self, "execution_log", None)
        if execution is None or getattr(execution, "id", None) is None:
            return None
        try:
            fresh = crud_flow_execution.get(self.db, id=execution.id)
            record = crud_flow_execution.commit_status_record(fresh)
        except Exception:
            logger.debug("Could not read the commit status record", exc_info=True)
            return None
        pending = record.get("pending")
        if not isinstance(pending, dict) or not isinstance(pending.get("sha"), str):
            return None
        return pending

    def _record_pending_commit_status(
        self,
        context: str,
        refname: Optional[str],
        eyes: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Remember the pending status so a terminal path can replace it."""
        execution = getattr(self, "execution_log", None)
        if execution is None or not self._commit_sha:
            return
        try:
            crud_flow_execution.record_pending_commit_status(
                self.db,
                execution_id=execution.id,
                sha=self._commit_sha,
                context=context,
                refname=refname,
                eyes=eyes,
            )
        except Exception:
            self.db.rollback()
            logger.warning("[CommitStatus] Could not record the pending status")

    def _claim_final_commit_status(self, state: str) -> bool:
        """Take the single right to set the final status; True to post.

        A storage error does not stop the post: a repeated final status is
        better than a pending one left forever.
        """
        execution = getattr(self, "execution_log", None)
        if execution is None:
            return True
        try:
            return crud_flow_execution.claim_final_commit_status(
                self.db,
                execution_id=execution.id,
                state=state,
                stale_after=getattr(self, "_final_status_stale_after", None),
            )
        except Exception:
            self.db.rollback()
            logger.warning("[CommitStatus] Could not claim the final status")
            return True

    def _record_final_commit_status(self, *, posted: bool) -> None:
        """Record whether the claimed final status reached the provider."""
        execution = getattr(self, "execution_log", None)
        if execution is None:
            return
        try:
            crud_flow_execution.record_final_commit_status(
                self.db, execution_id=execution.id, posted=posted
            )
        except Exception:
            self.db.rollback()
            logger.warning("[CommitStatus] Could not record the final status")

    def _explain_schema_rejection(self, agent_result: Dict[str, Any]) -> Dict[str, Any]:
        """Word a provider's result schema refusal like the save-time check.

        Args:
            agent_result: The monitored attempt's result.

        Returns:
            The result, with ``error_message`` replaced when the provider
            refused the flow's result schema for a reason the save-time check
            names.
        """
        from preloop.services.flow_result_schema import (
            explain_provider_schema_rejection,
        )

        try:
            explained = explain_provider_schema_rejection(
                agent_result.get("error_message"),
                getattr(self.flow, "result_schema", None),
            )
        except Exception:
            return agent_result
        if explained is None:
            return agent_result
        return {**agent_result, "error_message": explained}

    async def settle_commit_status(
        self,
        stored_status: str,
        *,
        error_message: Optional[str] = None,
        result: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Set the final commit status for a terminal execution.

        Used by every terminal path that is not the main run (resume after a
        worker restart, the settlement sweep), with the same wording as the
        main run. Posts at most once per execution.

        Args:
            stored_status: The execution's stored terminal status.
            error_message: Why a failed run failed, for the description.
            result: The stored result, to describe an incomplete review.
        """
        state = "success" if stored_status == "SUCCEEDED" else "failure"
        description = (
            f"Preloop review completed: {self.flow.name}"
            if self.flow
            else "Preloop review completed"
        )
        if stored_status == "STOPPED":
            description = "Preloop execution was stopped"
        elif stored_status != "SUCCEEDED":
            detail = error_message or "Unknown error"
            description = f"Preloop review failed: {_first_line(detail)[:80]}"
        if stored_status != "SUCCEEDED":
            incomplete = self._describe_incomplete_review(stored_status, result)
            if incomplete:
                state, description = incomplete
        await self._update_commit_status(state=state, description=description)

    @staticmethod
    async def send_command(
        execution_id: str,
        command: str,
        payload: Optional[Dict[str, Any]] = None,
        nats_client: Optional[Client] = None,
    ):
        """
        Send a command to a running flow execution via NATS.

        Args:
            execution_id: ID of the flow execution
            command: Command to send (e.g., 'stop', 'send_message')
            payload: Optional command payload
            nats_client: Optional NATS client (if not provided, will try to get from app state)

        Raises:
            RuntimeError: If NATS client is not available
        """
        # If nats_client not provided, try to get it from app state
        if nats_client is None:
            try:
                import inspect

                # Try to find the app instance in the call stack
                for frame_info in inspect.stack():
                    frame_locals = frame_info.frame.f_locals
                    if "request" in frame_locals:
                        request = frame_locals["request"]
                        if hasattr(request, "app") and hasattr(request.app, "state"):
                            nats_client = getattr(request.app.state, "nats", None)
                            break
            except Exception:
                # NATS may be unavailable when send_command is invoked outside a request.
                pass

        if nats_client is None:
            raise RuntimeError("NATS client not available or not connected")

        try:
            command_subject = f"flow-commands.{execution_id}"
            command_data = {"command": command, "payload": payload or {}}

            await nats_client.publish(
                command_subject, json.dumps(command_data).encode()
            )
            logger.info(
                f"Sent command '{command}' to execution {execution_id} via NATS"
            )
        except Exception as e:
            logger.error(f"Failed to send command via NATS: {type(e).__name__}")
            raise

    # NATS max payload is typically 1MB; use 900KB to leave headroom
    NATS_MAX_PAYLOAD_BYTES = 900 * 1024

    def _event_flow(self) -> models.Flow | None:
        """Return the matching execution snapshot, independent of trigger fields."""
        flow, run = self.flow, self.execution_log
        if (
            not flow
            or not run
            or not flow.account_id
            or not getattr(flow, "id", None)
            or not run.id
            or str(flow.id) != str(self.flow_id)
            or str(getattr(run, "flow_id", None)) != str(flow.id)
        ):
            return None
        return flow

    async def _publish_update(
        self,
        message_type: str,
        payload: Dict[str, Any],
        *,
        credential_masker: CredentialMasker | None = None,
        stored_log_id: str | None = None,
        log_id: str | None = None,
        at: datetime | None = None,
    ) -> None:
        """
        Publishes a structured message to the NATS stream for real-time updates.
        Includes account_id for proper filtering to prevent cross-account data leaks.
        Automatically truncates large payloads to avoid NATS MaxPayloadError.

        ``log_id`` and ``at`` are the identity and the time a log line has in
        its runtime, so that a later read of the same line is recognized.
        """
        line_id = {"log_id": log_id} if log_id else {}
        if not self.execution_log:
            logger.warning("Execution log not created yet, skipping update publish.")
            return

        try:
            flow = self._event_flow()
            if flow is None:
                return
            if flow.builtin_agent is not False:
                # Legacy subscribers hear every execution subject. Keep the
                # same scrubbed storage path without putting a frame on it.
                if not stored_log_id and flow.builtin_agent is True:
                    from preloop.services.db_executor import run_db_async
                    from preloop.services.execution_realtime import persistence_entry

                    entry = persistence_entry(
                        str(self.execution_log.id),
                        {"type": message_type, "payload": payload, **line_id},
                    )
                    await run_db_async(
                        lambda db: crud_flow_execution_log.append_logs(db, [entry])
                    )
                return
            if not self.nats_client or not self.nats_client.is_connected:
                logger.warning("NATS client not available, skipping update publish.")
                return

            if message_type in {"execution_started", "status_update"}:
                payload = {
                    **payload,
                    "fleet_context": build_fleet_flow_context(
                        flow_name=self.flow.name if self.flow else None,
                        trigger_details=self.execution_log.trigger_event_details,
                        trigger_event_id=self.execution_log.trigger_event_id,
                        parent_execution_id=self.execution_log.parent_execution_id,
                        root_execution_id=self.execution_log.root_execution_id,
                        retry_of_execution_id=self.execution_log.retry_of_execution_id,
                        resume_execution_id=self.execution_log.resume_execution_id,
                    ),
                }
            message = {
                "execution_id": str(self.execution_log.id),
                "flow_id": str(self.flow_id),
                "account_id": str(flow.account_id),
                "timestamp": (at or datetime.now(timezone.utc)).isoformat(),
                "type": message_type,
                "payload": payload,
                **line_id,
            }
            from preloop.services.execution_realtime import stamp_execution_event_async

            message = await stamp_execution_event_async(
                message, credential_masker=credential_masker
            )
            if stored_log_id:
                from preloop.sync.services.realtime_publisher import PERSISTED_FLAG

                message.update({PERSISTED_FLAG: True, "log_id": stored_log_id})
            subject = f"flow-updates.{self.execution_log.id}"
            encoded_message = json.dumps(message).encode()

            # Check if message exceeds NATS max payload
            if len(encoded_message) > self.NATS_MAX_PAYLOAD_BYTES:
                # Truncate the payload - specifically handle "line" field for log lines
                truncated_payload = dict(message.get("payload", {}))
                if "line" in truncated_payload and isinstance(
                    truncated_payload["line"], str
                ):
                    # Calculate how much we need to truncate
                    excess = len(encoded_message) - self.NATS_MAX_PAYLOAD_BYTES
                    line = truncated_payload["line"]
                    # Truncate line with some extra margin
                    max_line_len = max(1000, len(line) - excess - 1000)
                    truncated_payload["line"] = (
                        line[:max_line_len]
                        + f"\n... [truncated {len(line) - max_line_len} chars]"
                    )
                    truncated_payload["truncated"] = True
                    message["payload"] = truncated_payload
                    encoded_message = json.dumps(message).encode()
                    logger.warning(
                        f"Truncated large log line ({len(line)} -> {max_line_len} chars) "
                        f"to fit NATS max payload"
                    )
                else:
                    # For other payload types, skip publishing this message
                    logger.warning(
                        f"Skipping {message_type} update: payload too large "
                        f"({len(encoded_message)} bytes > {self.NATS_MAX_PAYLOAD_BYTES})"
                    )
                    return

            from preloop.services.realtime_visibility import event_visible

            if not await event_visible(message, message.get("account_id")):
                # The shared subject also feeds the log persister. When
                # withholding the live copy, keep that write local instead.
                if not stored_log_id:
                    from preloop.services.db_executor import run_db_async
                    from preloop.services.execution_realtime import persistence_entry

                    entry = persistence_entry(str(self.execution_log.id), message)
                    await run_db_async(
                        lambda db: crud_flow_execution_log.append_logs(db, [entry])
                    )
                return
            await self.nats_client.publish(subject, encoded_message)
            logger.debug(f"Published {message_type} to NATS subject '{subject}'")
        except Exception as e:
            logger.error("Execution update failed: %s", type(e).__name__)

    def _get_flow_details(
        self, *, refresh: bool = False, selected_flow: Optional[models.Flow] = None
    ) -> None:
        """Retrieve the Flow definition and associated AIModel."""
        logger.info(f"Retrieving flow details for flow_id: {self.flow_id}")

        # Get flow - convert UUID to string for comparison
        flow_id_str = (
            str(self.flow_id) if isinstance(self.flow_id, uuid.UUID) else self.flow_id
        )
        # Use CRUD layer without account filtering since this is an internal service
        # and we don't have the account_id yet (it's a property of the flow itself)
        self.flow = selected_flow or crud_flow.get(
            self.db, id=flow_id_str, refresh=refresh, for_execution=True
        )
        if not self.flow:
            raise ValueError(f"Flow with id {self.flow_id} not found")

        # Apply per-cell matrix overrides or a controller-written routing
        # record without mutating the shared flow row.
        matrix_overrides = (self.trigger_event_data or {}).get(
            MATRIX_OVERRIDES_KEY
        ) or {}
        self.agent_type, effective_ai_model_id = resolve_execution_agent_selection(
            self.trigger_event_data,
            flow_agent_type=self.flow.agent_type,
            flow_ai_model_id=self.flow.ai_model_id,
        )
        if self.flow.agent_type == "mcp_code" or self.agent_type == "mcp_code":
            if (
                self.flow.agent_type != self.agent_type
                or effective_ai_model_id
                or MATRIX_OVERRIDES_KEY in (self.trigger_event_data or {})
            ):
                raise PermissionError(
                    "Code flows cannot use model or matrix overrides."
                )
        if matrix_overrides:
            logger.info(
                "Matrix overrides for execution (batch %s, cell %s): "
                "agent_type=%s, ai_model_id=%s",
                matrix_overrides.get("batch_id"),
                matrix_overrides.get("index"),
                matrix_overrides.get("agent_type"),
                matrix_overrides.get("ai_model_id"),
            )
        routing_record = (self.trigger_event_data or {}).get(ROUTING_RECORD_KEY) or {}
        if routing_record:
            logger.info(
                "Model routing for execution: source=%s rule_id=%s label=%s "
                "agent_type=%s ai_model_id=%s reasoning_effort=%s",
                routing_record.get("source"),
                routing_record.get("rule_id"),
                routing_record.get("matched_label"),
                routing_record.get("agent_type"),
                routing_record.get("ai_model_id"),
                routing_record.get("reasoning_effort"),
            )

        logger.info(f"Found flow: {self.flow.name} (agent_type: {self.agent_type})")

        # Get AI model if specified
        if effective_ai_model_id:
            ai_model_id_str = (
                str(effective_ai_model_id)
                if isinstance(effective_ai_model_id, uuid.UUID)
                else effective_ai_model_id
            )
            self.ai_model = crud_ai_model.get(self.db, id=ai_model_id_str)
            if (
                not self.ai_model
                and self.flow.ai_model_id
                and str(self.flow.ai_model_id) != ai_model_id_str
            ):
                self.ai_model = crud_ai_model.get(
                    self.db, id=str(self.flow.ai_model_id)
                )
                if self.ai_model:
                    logger.warning(
                        f"Recorded routing model {effective_ai_model_id} is not available; falling back to flow model {self.flow.ai_model_id}."
                    )
            if self.ai_model and (
                self.ai_model.account_id is not None
                and str(self.ai_model.account_id) != str(self.flow.account_id)
            ):
                unavailable_model_id = self.ai_model.id
                self.ai_model = None
                logger.warning(
                    "AI model %s is not available to flow account %s; refusing to start",
                    unavailable_model_id,
                    self.flow.account_id,
                )
                raise ValueError("AI model is not available to this flow account")
            if not self.ai_model:
                routing_record = (self.trigger_event_data or {}).get(
                    ROUTING_RECORD_KEY
                ) or {}
                if routing_record:
                    raise ValueError(
                        f"Recorded routing model {effective_ai_model_id} is "
                        "not available; refusing to start without a fallback."
                    )
                logger.warning(
                    f"AI model {effective_ai_model_id} not found for flow {self.flow_id}"
                )
            else:
                logger.info(
                    f"Loaded AI model: {self.ai_model.name} ({self.ai_model.model_identifier})"
                )
        else:
            logger.info("No AI model specified for this flow")

    def _resolve_execution_model_runtime(self):
        """Resolve model runtime for the selected flow model."""
        if not self.ai_model:
            return None

        return resolve_ai_model_runtime(self.ai_model, allow_gateway=True)

    def _apply_routed_reasoning_effort(
        self, execution_context: Dict[str, Any]
    ) -> Optional[str]:
        """Carry the routed label choice into the run (#851).

        A label rule may ask for more thinking rather than a different model,
        so the effort is layered over the model row's own parameters for this
        run only. The effort comes from the controller-written routing
        record, never from the event body. The milestone says which label
        decided, so the execution page can show why this run is on this model
        while the flow default says something else.

        Args:
            execution_context: Context being assembled for the agent.

        Returns:
            The effort applied, or None when the record asked for none.
        """
        record = (self.trigger_event_data or {}).get(ROUTING_RECORD_KEY) or {}
        raw_effort = record.get("reasoning_effort")
        effort = (
            raw_effort.strip().lower()
            if isinstance(raw_effort, str) and raw_effort.strip()
            else None
        )
        if effort:
            parameters = dict(execution_context.get("model_parameters") or {})
            parameters["reasoning_effort"] = effort
            execution_context["model_parameters"] = parameters
        if record.get("source") == "label":
            self.execution_logger.log_milestone(
                "model_by_label",
                {
                    "label": record.get("matched_label"),
                    "rule_id": record.get("rule_id"),
                    "ai_model_id": record.get("ai_model_id"),
                    "agent_type": record.get("agent_type"),
                    "reasoning_effort": effort,
                },
            )
        if effort:
            logger.info(
                "Reasoning effort %s applied by routing (%s, label %s)",
                effort,
                record.get("source"),
                record.get("matched_label") or "none",
            )
        return effort

    @staticmethod
    def _stage_placeholder(
        item: Placeholder,
        value: Any,
        *,
        trigger_sourced: bool,
        replacements: Dict[str, str],
        data_fields: List[Tuple[str, str]],
        mapped_input: bool = False,
    ) -> None:
        """Record how one resolved placeholder enters the prompt.

        Trigger-payload prose goes to the data block and leaves a reference
        in the template; anything else is substituted in place. A whole
        object or list from the trigger event (``{{trigger_event.payload.issue}}``)
        carries the same prose in its fields, so it goes to the block too,
        as JSON. The ``truncate`` filter applies to the text either way.

        Args:
            item: The parsed placeholder.
            value: Its resolved value, not yet stringified.
            trigger_sourced: Whether the value was read from the trigger event.
            replacements: Raw placeholder text to replacement, updated.
            data_fields: Data block entries, appended to.
            mapped_input: True for a value from the ``inputs`` resolver.
        """
        container = isinstance(value, (Mapping, list, tuple))
        if item.name.startswith("inputs.") and mapped_input:
            # A mapped webhook input is sender-written: only a short token
            # with no whitespace or markup is substituted inline (#1415).
            from preloop.services.prompt_resolvers.inputs import is_inline_input

            text = truncate_value(
                json.dumps(value, indent=2, ensure_ascii=False, default=str)
                if container
                else str(value),
                item.limit,
            )
            if is_inline_input(value):
                replacements[item.raw] = text
            else:
                replacements[item.raw] = field_reference(item.name)
                if (item.name, text) not in data_fields:
                    data_fields.append((item.name, text))
            return
        if trigger_sourced and container:
            text = truncate_value(
                json.dumps(value, indent=2, ensure_ascii=False, default=str),
                item.limit,
            )
        else:
            text = truncate_value(str(value), item.limit)
        if (trigger_sourced and container) or is_free_text_field(
            item.name, trigger_sourced=trigger_sourced
        ):
            replacements[item.raw] = field_reference(item.name)
            # Two caps on one field are two entries; same name and value once.
            if (item.name, text) not in data_fields:
                data_fields.append((item.name, text))
        else:
            replacements[item.raw] = text

    async def _resolve_prompt(self) -> str:
        """
        Resolve dynamic placeholders in the prompt template using registered resolvers.

        Supports placeholders like:
        - {{trigger_event.payload.issue.title}}
        - {{project.name}}
        - {{account.email}}

        A placeholder may bound what it injects with the ``truncate`` filter,
        ``{{trigger_event.payload.object_attributes.description|truncate(16384)}}``,
        which caps the value at a byte count and marks it as cut. See
        :mod:`preloop.utils.prompt_filters`: a webhook field is as large as
        its sender made it, and an unbounded one is paid for in context
        window, in launch-payload size and in the agent's attention.
        """
        logger.info("Resolving prompt template")

        prompt_event = self._prompt_event()
        # Ensure resolvers are registered
        self._ensure_resolvers_registered()

        prompt_template = self.flow.prompt_template
        managed_reviewer = managed_github_reviewer(self.flow, self.trigger_event_data)
        if managed_reviewer:
            prompt_template = github_review_prompt(prompt_template)
        without_reactions = reactionless_reviewer(self.flow, self.trigger_event_data)
        if without_reactions:
            prompt_template = reactionless_review_prompt(self.flow)
        from preloop.services.review_context import requires_context_evidence

        if requires_context_evidence(getattr(self, "execution_log", None)):
            prompt_template += (
                "\nA separate controller check compares this patch with selected pinned "
                "dependency files. Review the primary repository. Do not claim to have "
                "read external files. Report any remaining required checks you cannot complete."
            )
        # Raw placeholder text -> what replaces it. Applied in one pass at the
        # end, so a resolved value is never itself scanned for placeholders.
        replacements: Dict[str, str] = {}
        # Trigger-payload prose, carried in a data block after the template
        # rather than spliced into it (see preloop.utils.prompt_data).
        data_fields: List[Tuple[str, str]] = []

        # Create resolver context
        from preloop.services.persistent_workspace import workspace_mode

        resolver_context = ResolverContext(
            db=self.db,
            trigger_event_data=prompt_event,
            flow_id=(str(self.flow.id) if getattr(self.flow, "id", None) else None),
            execution_id=str(self.execution_log.id) if self.execution_log else "",
            account_id=self._flow_account_id(),
            workspace_mode=workspace_mode(
                agent_config=getattr(self.flow, "agent_config", None),
                git_clone_config=getattr(self.flow, "git_clone_config", None),
                trigger_event_data=self.trigger_event_data,
            ),
        )

        # Extract all {{placeholder}} patterns, filters included. Dedup on
        # the raw text: a string replace already rewrites every occurrence,
        # and the same field with two different truncation caps is two
        # different replacements.
        seen_raw: set[str] = set()
        placeholders = [
            item
            for item in parse_placeholders(prompt_template)
            if not (item.raw in seen_raw or seen_raw.add(item.raw))
        ]

        for item in placeholders:
            placeholder = item.name
            # Split prefix and path (e.g., "trigger_event.payload.title" -> "trigger_event" + "payload.title")
            parts = placeholder.split(".", 1)
            prefix = parts[0]
            path = parts[1] if len(parts) > 1 else ""

            # Get resolver for this prefix
            resolver = resolver_registry.get(prefix)

            if resolver:
                try:
                    # Resolve the placeholder
                    value = await resolver.resolve(path, resolver_context)

                    if value is not None:
                        self._stage_placeholder(
                            item,
                            value,
                            trigger_sourced=prefix in TRIGGER_PREFIXES,
                            replacements=replacements,
                            data_fields=data_fields,
                            mapped_input=prefix == "inputs",
                        )
                        logger.debug(f"Resolved {item.raw}: {value}")
                    else:
                        logger.warning(
                            f"Placeholder {item.raw} resolved to None, leaving as-is"
                        )
                except Exception as e:
                    logger.error(
                        f"Error resolving placeholder {item.raw}: {type(e).__name__}"
                    )
            else:
                # Try simple replacement from trigger_event_data for backwards compatibility
                value = self._simple_resolve(placeholder, prompt_event)
                if value is not None:
                    self._stage_placeholder(
                        item,
                        value,
                        trigger_sourced=True,
                        replacements=replacements,
                        data_fields=data_fields,
                    )
                    logger.debug(f"Simple resolved {item.raw}: {value}")
                else:
                    logger.warning(
                        f"No resolver found for prefix '{prefix}' and simple resolution failed for {item.raw}"
                    )

        resolved_prompt = PLACEHOLDER_RE.sub(
            lambda m: replacements.get(m.group(0), m.group(0)), prompt_template
        )
        from preloop.services.review_dismissals import (
            PROMPT_FIELD,
            prepare_review_dismissals,
        )

        if PROMPT_FIELD in prompt_template and self.flow.account_id:
            from preloop.schemas.ci_execution import parse_stored_review_binding

            binding = parse_stored_review_binding(
                getattr(getattr(self, "execution_log", None), "ci_review_binding", None)
            )
            evidence = await prepare_review_dismissals(
                account_id=self.flow.account_id,
                project_id=(
                    binding.project_id
                    if binding is not None
                    else self._resolve_trigger_project_id(
                        allow_first_project_fallback=False
                    )
                ),
                trigger=self.trigger_event_data,
                binding=binding,
            )
            data_fields.append((PROMPT_FIELD, evidence))
        payload_field = self._webhook_payload_field(placeholders)
        if payload_field is not None:
            data_fields.append(payload_field)
        data_block = render_data_block(data_fields)
        if data_block:
            resolved_prompt += "\n\n" + data_block

        from preloop.services.verification import verification_prompt_instructions

        resolved_prompt += verification_prompt_instructions(
            self._effective_git_clone_config()
        )

        # Existing reviewer clones can still carry an earlier preset prompt.
        # Apply the tool contract at runtime without editing the saved template.
        if (
            not managed_reviewer
            and self._review_publication_required()
            and not getattr(self.flow, "prompt_customized", False)
            and "<!-- preloop-review:flow-id:pr-reviewer -->" in prompt_template
        ):
            resolved_prompt += "\n\n" + (
                "Skip progress comments. Start with get_pull_request. "
                if without_reactions
                else "For the initial eyes reaction, call "
                'update_pull_request once with just pull_request and add_reaction="eyes". '
                "Skip progress comments. Continue with get_pull_request even if the reaction fails. "
            )
            resolved_prompt += (
                "Omit title, state and unused fields. Never send null placeholders. "
                "Submit findings with review_action. If a call returns unchanged or fails, "
                "do not repeat identical arguments. Metadata edits never publish a review."
            )

        feedback_prompt = (self.trigger_event_data or {}).get("_feedback_prompt")
        if isinstance(feedback_prompt, str):
            resolved_prompt += "\n\n" + feedback_prompt

        # A run resumed after a human decision reads the answer here. No
        # harness lets us inject a value as the return of a tool call in a
        # session that was killed, so the answer arrives as the next turn,
        # naming the request it answers. Bounded, and framed as data.
        answers_prompt = (self.trigger_event_data or {}).get("_answers_prompt")
        if isinstance(answers_prompt, str) and answers_prompt.strip():
            resolved_prompt += "\n\n" + answers_prompt[:12000]

        # Same shape, same honest limitation, for a run resumed because the
        # flows it started with run_flow have finished: one row per child with
        # its final state and where its result lives (see flow_child_wait.py).
        children_prompt = (self.trigger_event_data or {}).get("_children_prompt")
        if isinstance(children_prompt, str) and children_prompt.strip():
            resolved_prompt += "\n\n" + children_prompt[:8000]

        # Resume runs always learn to add commits on top of published
        # history and to inspect rebase-conflict.txt, because the rebase
        # happens after this prompt is resolved. Keep this before the
        # success-confirmation instruction, which must stay last.
        resolved_prompt = resolved_prompt + resume_prompt_hints(self.trigger_event_data)

        # Publication preflight: a GitHub App installation without
        # workflows: write refuses any push touching .github/workflows/, so
        # say so before the agent starts rather than lose its commit at push.
        resolved_prompt = resolved_prompt + self._workflow_restriction_prompt()

        if (self.trigger_event_data or {}).get("_conversation_id"):
            message = str(self.trigger_event_data.get("_conversation_message") or "")
            if self.trigger_event_data.get("_resume"):
                return message
            if "{{conversation.message}}" in resolved_prompt:
                return resolved_prompt.replace("{{conversation.message}}", message)
            return resolved_prompt + ("\n\n" + message if message else "")

        # A run with a turn or token ceiling is told so, before the
        # confirmation instruction that has to stay last.
        from preloop.services.flow_execution_limits import (
            execution_budget_note,
            resolve_execution_limits,
        )

        native_result = getattr(self, "_native_result_effective", False) is True
        resolved_prompt = resolved_prompt + execution_budget_note(
            resolve_execution_limits(getattr(self.flow, "agent_config", None)),
            result_file=not native_result,
        )

        # Append the success-confirmation instruction so the agent can signal
        # completion. MUST stay at the very END of the prompt (recency): after
        # multi-million-token runs the model is far more likely to honor the
        # last instruction it saw (see execution ff1294e1 — work done, marker
        # forgotten). Nothing may be appended after this.
        resolved_prompt = resolved_prompt + _success_instruction_for_prompt(
            resolved_prompt, native_result=native_result
        )

        from preloop.services.approval_park import continuation_lead

        lead = continuation_lead(self.trigger_event_data)
        if lead:
            resolved_prompt = f"{lead}\n\n{resolved_prompt}"

        logger.info("Prompt resolution complete")
        return resolved_prompt

    def _prompt_event(self) -> Any:
        """The trigger event as the prompt template reads it.

        A review follow-up of a run without a tracker event keeps the first
        trigger's payload apart from its own, because the checkout reads the
        event's payload. The template was written for the first one.
        """
        event = self.trigger_event_data
        if (
            not isinstance(event, Mapping)
            or not event.get("_thread_id")
            or "_trigger_payload" not in event
        ):
            return event
        original, own = event["_trigger_payload"], event.get("payload")
        if isinstance(original, Mapping) and isinstance(own, Mapping):
            original = {**own, **original}
        return {**event, "payload": original}

    def _webhook_payload_field(
        self, placeholders: List[Placeholder]
    ) -> Optional[Tuple[str, str]]:
        """Return the ``webhook_payload`` data field for a mapped webhook flow.

        Present only when the flow maps ``inputs`` and ``pass_payload`` is not
        false, and the template does not already embed the whole event or
        payload. Flows without a mapping get nothing, so their prompt is
        unchanged.

        Args:
            placeholders: The template's parsed placeholders.

        Returns:
            ``("webhook_payload", <JSON, at most 16384 bytes plus marker>)``
            or None.
        """
        config = getattr(self.flow, "webhook_config", None)
        if not isinstance(config, Mapping) or not config.get("inputs"):
            return None
        if config.get("pass_payload") is False:
            return None
        event = self._prompt_event()
        if not isinstance(event, Mapping) or "payload" not in event:
            return None
        if any(
            item.name in ("trigger_event", "trigger_event.payload")
            for item in placeholders
        ):
            return None
        redacted = TriggerEventResolver._redact_workspace_files(dict(event))
        text = json.dumps(
            redacted.get("payload"), indent=2, ensure_ascii=False, default=str
        )
        return ("webhook_payload", truncate_value(text, WEBHOOK_PAYLOAD_MAX_BYTES))

    def _ensure_resolvers_registered(self):
        """Ensure all built-in resolvers are registered."""
        # Register built-in resolvers if not already registered
        if not resolver_registry.get("trigger_event"):
            resolver_registry.register(TriggerEventResolver())
        if not resolver_registry.get("project"):
            resolver_registry.register(ProjectResolver())
        if not resolver_registry.get("account"):
            resolver_registry.register(AccountResolver())
        if not resolver_registry.get("execution"):
            resolver_registry.register(ExecutionResolver())
        if not resolver_registry.get("flow"):
            resolver_registry.register(FlowResolver())
        if not resolver_registry.get("inputs"):
            from preloop.services.prompt_resolvers.inputs import InputsResolver

            resolver_registry.register(InputsResolver())
        if not resolver_registry.get("workspace"):
            from preloop.services.prompt_resolvers.workspace import WorkspaceResolver

            resolver_registry.register(WorkspaceResolver())

    def _sync_runtime_session(
        self,
        *,
        session_reference: Optional[str] = None,
        ended_at: Optional[datetime] = None,
    ) -> Optional[RuntimeSession]:
        """Create or update the shared runtime session for this flow execution."""
        if not self.flow or not self.execution_log or not self.flow.account_id:
            return None
        if self._event_flow() is None:
            raise ValueError("Runtime source unavailable")

        now = datetime.now(timezone.utc)
        execution_started_at = getattr(self.execution_log, "start_time", None) or now
        with self.db.no_autoflush:
            previous_runtime_session = crud_runtime_session.get_by_source(
                self.db,
                account_id=self.flow.account_id,
                session_source_type="flow_execution",
                for_execution=True,
                session_source_id=str(self.execution_log.id),
            )
        self.runtime_session = crud_runtime_session.upsert_by_source(
            self.db,
            account_id=self.flow.account_id,
            session_source_type="flow_execution",
            for_execution=True,
            execution_flow_id=self.flow_id,
            session_source_id=str(self.execution_log.id),
            session_reference=session_reference,
            runtime_principal_type="flow_execution",
            runtime_principal_id=str(self.execution_log.id),
            runtime_principal_name=self.flow.name,
            started_at=execution_started_at,
            last_activity_at=ended_at or now,
            ended_at=ended_at,
        )
        self.db.commit()
        self.db.refresh(self.runtime_session)

        event_type = None
        if previous_runtime_session is None:
            event_type = "created"
        elif ended_at is not None and previous_runtime_session.ended_at != ended_at:
            event_type = "ended"
        elif (
            session_reference is not None
            and previous_runtime_session.session_reference != session_reference
        ):
            event_type = "updated"

        if event_type:
            try:
                from preloop.plugins.base import get_plugin_manager

                plugin_manager = get_plugin_manager()
                audit_service = plugin_manager.get_service("audit_service")
                if audit_service:
                    audit_service.log_runtime_session_event(
                        db=self.db,
                        account_id=self.flow.account_id,
                        runtime_session_id=self.runtime_session.id,
                        event=event_type,
                        session_source_type=self.runtime_session.session_source_type,
                        session_source_id=self.runtime_session.session_source_id,
                        session_reference=self.runtime_session.session_reference,
                        runtime_principal_type=self.runtime_session.runtime_principal_type,
                        runtime_principal_id=self.runtime_session.runtime_principal_id,
                        runtime_principal_name=self.runtime_session.runtime_principal_name,
                        flow_execution_id=self.execution_log.id,
                    )
            except Exception:
                logger.debug("Failed to audit runtime session lifecycle")
            flow = self._event_flow()
            if flow is None or getattr(flow, "builtin_agent", None) is not False:
                return self.runtime_session
            emit_account_event(
                build_account_event(
                    account_id=str(self.flow.account_id),
                    topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
                    event_type=f"runtime_session_{event_type}",
                    payload={
                        "runtime_session_id": str(self.runtime_session.id),
                        "session_source_type": self.runtime_session.session_source_type,
                        "session_source_id": self.runtime_session.session_source_id,
                        "session_reference": self.runtime_session.session_reference,
                        "runtime_principal_type": self.runtime_session.runtime_principal_type,
                        "runtime_principal_id": self.runtime_session.runtime_principal_id,
                        "runtime_principal_name": self.runtime_session.runtime_principal_name,
                        "started_at": self.runtime_session.started_at.isoformat()
                        if self.runtime_session.started_at
                        else None,
                        "last_activity_at": self.runtime_session.last_activity_at.isoformat()
                        if self.runtime_session.last_activity_at
                        else None,
                        "ended_at": self.runtime_session.ended_at.isoformat()
                        if self.runtime_session.ended_at
                        else None,
                    },
                    runtime_session_id=str(self.runtime_session.id),
                    flow_id=(
                        str(self.flow.id) if getattr(self.flow, "id", None) else None
                    ),
                    execution_id=str(self.execution_log.id),
                )
            )
            emit_account_event(
                build_account_event(
                    account_id=str(self.flow.account_id),
                    topic=ACCOUNT_TOPIC_AUDIT,
                    event_type="audit_event",
                    payload={
                        "action": f"runtime_session_{event_type}",
                        "runtime_session_id": str(self.runtime_session.id),
                        "session_source_type": self.runtime_session.session_source_type,
                        "session_source_id": self.runtime_session.session_source_id,
                        "session_reference": self.runtime_session.session_reference,
                        "runtime_principal_type": self.runtime_session.runtime_principal_type,
                        "runtime_principal_id": self.runtime_session.runtime_principal_id,
                        "runtime_principal_name": self.runtime_session.runtime_principal_name,
                        "flow_execution_id": str(self.execution_log.id),
                        "flow_id": str(self.flow.id),
                    },
                    runtime_session_id=str(self.runtime_session.id),
                    flow_id=(
                        str(self.flow.id) if getattr(self.flow, "id", None) else None
                    ),
                    execution_id=str(self.execution_log.id),
                )
            )
        return self.runtime_session

    def _record_runtime_attempt(self, *, launch_name: str | None = None) -> None:
        """Record the same launch scope at preparation and container start."""
        flow = self._event_flow()
        if flow is None or not self.execution_log or self._runtime_attempt_id is None:
            raise ValueError("Runtime source unavailable")
        crud_flow_execution.record_runtime_attempt(
            self.db,
            account_id=str(flow.account_id),
            flow_id=self.flow_id,
            execution_id=self.execution_log.id,
            attempt_id=self._runtime_attempt_id,
            launch_name=launch_name,
        )

    def _create_temporary_api_token(self) -> tuple[Optional[str], Optional[uuid.UUID]]:
        """
        Create a temporary API token for this flow execution.

        Returns:
            Tuple of (token_key, token_id) or (None, None) if creation failed
        """
        try:
            runtime_session = self._sync_runtime_session()
            if runtime_session is None or not self.execution_log:
                return None, None
            self._record_runtime_attempt()
            return create_flow_runtime_token(
                self.db,
                flow=self.flow,
                attempt_id=self._runtime_attempt_id,
                execution_id=self.execution_log.id,
                runtime_session_id=runtime_session.id,
                # The model this execution actually runs, after overrides,
                # routing and the unavailable-routing fallback.
                ai_model_id=getattr(getattr(self, "ai_model", None), "id", None),
                owner_user_id=(self.trigger_event_data or {}).get(
                    "_conversation_owner_user_id"
                ),
            )
        except Exception as exc:
            logger.error(
                "Failed to create temporary API key record: %s", type(exc).__name__
            )
            self.db.rollback()
            return None, None

    def _execution_reached_terminal_state(self, *, for_attempt: bool = False) -> bool:
        """Check committed state after refreshing the original execution.

        Args:
            for_attempt: Also recognize a released park owned by this attempt
                if a continuation already claimed it.

        Returns:
            Whether the original execution finished or parked for this scope.
        """
        if self.execution_log is None:
            return False
        execution_id = None
        try:
            execution_id = self.execution_log.id
            row = crud_flow_execution.get(self.db, id=execution_id)
            if row is None:
                return False
            # The identity map may still contain the pre-claim status.
            self.db.refresh(row)
            status = str(row.status).upper()
            if status in TERMINAL_EXECUTION_STATUSES or status in PARKED_STATUSES:
                return True
            if not for_attempt or status != crud_flow_execution.RESUMING_STATUS:
                return False

            # Both claims leave the release stamp on the original execution.
            # The continuation gets a separate execution and may not be linked yet.
            attempt_id = self._runtime_attempt_id
            return (
                isinstance(execution_id, uuid.UUID)
                and row.id == execution_id
                and isinstance(attempt_id, uuid.UUID)
                and row.runtime_attempt_id == attempt_id
                and isinstance(row.parked_at, datetime)
                and isinstance(row.park_request_id, uuid.UUID)
                # A null kind identifies a human park predating the column.
                and (
                    row.park_kind is None
                    or row.park_kind in crud_flow_execution.PARKED_STATUS_BY_KIND
                )
                and row.resume_execution_id != execution_id
            )
        except Exception as exc:
            logger.warning(
                "Could not read execution status for %s: %s",
                execution_id,
                type(exc).__name__,
            )
            return False

    def _revoke_execution_runtime_tokens(self) -> int:
        """Retire the credentials of the runtime attempt this monitor owns."""
        account_id = getattr(self.flow, "account_id", None)
        execution_id = self.execution_log.id if self.execution_log else None
        revoked = revoke_flow_runtime_tokens(
            self.db,
            account_id=account_id,
            attempt_id=self._runtime_attempt_id,
            execution_id=execution_id,
        )
        if revoked == 0 and self.temporary_api_key_id:
            # Fall back to the key this orchestrator minted (account or
            # execution unknown, e.g. a flow row that never loaded).
            try:
                if crud_api_key.deactivate(self.db, key_id=self.temporary_api_key_id):
                    revoked = 1
            except Exception as exc:
                logger.error(
                    "Failed to cleanup temporary API key record: %s", type(exc).__name__
                )
                self.db.rollback()
        return revoked

    def _cleanup_temporary_api_token(self):
        """Retire this execution's runtime token once the execution is terminal.

        The agent outlives its orchestrator. A deploy drain cancels the
        in-flight handler, releases the claim and re-dispatches the execution
        so a peer worker resumes monitoring the *same* agent Job (see
        ``flow_execution_runner.claim_and_run_execution``). Revoking the token
        on the way out of an interrupted run leaves that still-running agent
        holding a credential the gateway rejects, and the run dies mid-stream
        with "Invalid authentication credentials".

        So the token is retired only when the execution itself has reached a
        terminal state; whichever worker finishes the run revokes it.
        """
        if not self.temporary_api_key_id and self.execution_log is None:
            return

        if not self._execution_reached_terminal_state(for_attempt=True):
            # A failed refresh can leave even the execution ID expired.
            logger.info("No confirmed terminal state or release for this attempt")
            return

        self._revoke_execution_runtime_tokens()

    def _simple_resolve(self, placeholder: str, data: Dict[str, Any]) -> Any:
        """
        Simple fallback resolver for backwards compatibility.

        Args:
            placeholder: Placeholder string (e.g., "payload.issue.title")
            data: Dictionary to resolve from

        Returns:
            Resolved value or None. An object or list is returned as is, so
            the caller can keep its fields out of the template; anything
            else as a string.
        """
        keys = placeholder.split(".")
        value = data

        try:
            for key in keys:
                if isinstance(value, dict):
                    value = value.get(key)
                else:
                    return None

            if value is None or isinstance(value, (dict, list)):
                return value
            return str(value)
        except Exception:
            return None

    async def _perform_git_clone(self, work_dir: str) -> Optional[str]:
        """
        Perform git clone operation if configured.

        Args:
            work_dir: Working directory where the clone should happen

        Returns:
            Path to cloned repository or None if not configured/failed
        """
        if not self.flow.git_clone_config:
            logger.debug("Git clone not configured for this flow")
            return None

        git_config = self.flow.git_clone_config
        if not git_config.get("enabled", False):
            logger.debug("Git clone is disabled")
            return None

        logger.info("Performing git clone operation")

        try:
            # Get repository URL
            repo_url = git_config.get("repository_url")
            if not repo_url:
                # Try to get from trigger event (GitHub/GitLab)
                repo_url = self._resolve_repository_url_from_trigger()

            if not repo_url:
                logger.error("No repository URL configured or found in trigger event")
                return None

            # Get clone path
            clone_path = git_config.get("clone_path", "./workspace")
            full_clone_path = f"{work_dir}/{clone_path}"

            # Get branch from config or trigger event. When a commit SHA is available,
            # clone the MR/PR target branch — the source ref may not exist yet.
            branch = git_config.get("branch")
            commit_sha = self._extract_commit_sha()
            if not branch:
                if commit_sha:
                    branch = self._extract_pr_target_branch_from_trigger() or "main"
                    logger.info(
                        "Commit SHA %s available; cloning branch '%s' "
                        "instead of source branch",
                        commit_sha[:8],
                        branch,
                    )
                else:
                    branch = self._extract_pr_branch_from_trigger()

            branch_arg = f" -b {shlex.quote(branch)}" if branch else ""

            # Resolve tracker credentials. The token is written to a
            # short-lived credential file rather than into the clone URL, so
            # the resulting remote carries no secret (issue #173).
            credential: Optional[GitCredential] = None
            use_tracker_creds = git_config.get("use_tracker_credentials", True)
            if use_tracker_creds:
                credentials = await self._get_tracker_credentials()
                if credentials:
                    credential = self._build_clone_credential(repo_url, credentials)

            repo_url = strip_url_credentials(repo_url)
            clone_cmd = (
                f"git clone --recursive{branch_arg} "
                f"{shlex.quote(repo_url)} {shlex.quote(full_clone_path)}"
            )

            logger.info(f"Executing git clone to {full_clone_path}")

            with temporary_credential_file(credential) as clone_env:
                # Execute git clone
                process = await asyncio.create_subprocess_shell(
                    clone_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=work_dir,
                    env=clone_env,
                )

                stdout, stderr = await process.communicate()

            if process.returncode != 0:
                logger.error(
                    "Git clone failed: exit_code=%s stderr_bytes=%s",
                    process.returncode,
                    len(stderr),
                )
                return None

            logger.info("Git clone succeeded: stdout_bytes=%s", len(stdout))

            # Checkout the specific commit SHA from trigger event if available
            # This ensures we're reviewing the exact code from the PR/push event
            if commit_sha:
                logger.info(
                    f"Checking out specific commit SHA from trigger event: {commit_sha[:8]}"
                )
                checkout_process = await asyncio.create_subprocess_shell(
                    f"git checkout {commit_sha}",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=full_clone_path,
                )
                checkout_stdout, checkout_stderr = await checkout_process.communicate()

                if checkout_process.returncode != 0:
                    # If checkout fails, try fetching commit, source branch, then MR ref
                    logger.warning(
                        f"Direct checkout failed, trying fetch first: {checkout_stderr.decode()}"
                    )
                    source_branch = self._extract_pr_branch_from_trigger()
                    mr_ref = self._extract_merge_request_ref_from_trigger()
                    fetch_cmds = [f"git fetch origin {commit_sha}"]
                    if source_branch:
                        fetch_cmds.append(
                            f"git fetch origin {source_branch}:preloop-source-head"
                        )
                    if mr_ref:
                        fetch_cmds.append(f"git fetch origin {mr_ref}:preloop-mr-head")
                    for fetch_cmd in fetch_cmds:
                        fetch_process = await asyncio.create_subprocess_shell(
                            fetch_cmd,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                            cwd=full_clone_path,
                        )
                        await fetch_process.communicate()

                    checkout_process = await asyncio.create_subprocess_shell(
                        f"git checkout {commit_sha}",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        cwd=full_clone_path,
                    )
                    (
                        checkout_stdout,
                        checkout_stderr,
                    ) = await checkout_process.communicate()

                    if checkout_process.returncode != 0:
                        logger.error(
                            f"Failed to checkout commit {commit_sha[:8]}: {checkout_stderr.decode()}"
                        )
                    else:
                        logger.info(
                            f"Successfully checked out commit {commit_sha[:8]} after fetch"
                        )
                else:
                    logger.info(f"Successfully checked out commit {commit_sha[:8]}")
            else:
                logger.debug(
                    "No commit SHA in trigger event - using default branch HEAD"
                )

            return full_clone_path

        except Exception as e:
            logger.error(f"Error during git clone: {type(e).__name__}")
            return None

    def _extract_merge_request_ref_from_trigger(self) -> Optional[str]:
        """Extract a git fetch ref for the MR/PR head commit.

        An event review sets ``_read_only_fetch_ref`` and that ref wins. A
        restricted CI run leaves it unset, so the trigger payload is used.
        """
        if getattr(self, "_read_only_review_execution", False):
            ref = getattr(self, "_read_only_fetch_ref", None)
            if isinstance(ref, str) and ref:
                return ref
        try:
            payload = self.trigger_event_data.get("payload", {})

            if not isinstance(payload, dict):
                return None

            object_attrs = payload.get("object_attributes", {})
            if object_attrs and object_attrs.get("iid") is not None:
                return f"refs/merge-requests/{object_attrs['iid']}/head"

            if "pull_request" in payload:
                pr = payload["pull_request"]
                if pr.get("number") is not None:
                    return f"pull/{pr['number']}/head"

            return None
        except Exception as e:
            logger.debug(f"Error extracting merge request ref: {e}")
            return None

    def _extract_pr_target_branch_from_trigger(self) -> Optional[str]:
        """Extract the PR/MR target/base branch name from the trigger event."""
        try:
            payload = self.trigger_event_data.get("payload", {})

            if not isinstance(payload, dict):
                return None

            if "pull_request" in payload:
                pr = payload["pull_request"]
                if "base" in pr and "ref" in pr["base"]:
                    branch = pr["base"]["ref"]
                    logger.debug(f"Extracted PR base branch: {branch}")
                    return branch

            object_attrs = payload.get("object_attributes", {})
            if object_attrs and "target_branch" in object_attrs:
                branch = object_attrs["target_branch"]
                logger.debug(f"Extracted MR target branch: {branch}")
                return branch

            branch = bitbucket_pr_target_branch(payload)
            if branch:
                logger.debug(f"Extracted Bitbucket PR destination branch: {branch}")
                return branch

            project = payload.get("project")
            if isinstance(project, dict) and project.get("default_branch"):
                return project["default_branch"]

            return None
        except Exception as e:
            logger.debug(f"Error extracting PR target branch: {e}")
            return None

    def _extract_pr_branch_from_trigger(self) -> Optional[str]:
        """Extract the PR/MR source branch name from the trigger event.

        For pull requests, we want to clone the head/source branch so we have
        all the commits from the PR available for checkout.
        """
        try:
            payload = self.trigger_event_data.get("payload", {})

            if not isinstance(payload, dict):
                return None

            # GitHub PR - get the head branch (source branch of PR)
            if "pull_request" in payload:
                pr = payload["pull_request"]
                if "head" in pr and "ref" in pr["head"]:
                    branch = pr["head"]["ref"]
                    logger.debug(f"Extracted PR head branch: {branch}")
                    return branch

            # GitLab MR - get the source branch
            object_attrs = payload.get("object_attributes", {})
            if object_attrs and "source_branch" in object_attrs:
                branch = object_attrs["source_branch"]
                logger.debug(f"Extracted MR source branch: {branch}")
                return branch

            branch = bitbucket_pr_source_branch(payload)
            if branch:
                logger.debug(f"Extracted Bitbucket PR source branch: {branch}")
                return branch

            return None
        except Exception as e:
            logger.debug(f"Error extracting PR branch: {e}")
            return None

    def _workflow_restriction_prompt(self) -> str:
        """Prompt paragraph for repositories whose App cannot push workflows.

        Returns:
            The paragraph from
            :func:`preloop.services.publication_preflight.workflow_restriction_prompt`,
            or ``""`` when it does not apply or the check itself failed (the
            preflight is advice and must never stop a run).
        """
        from preloop.services.publication_preflight import (
            workflow_restriction_prompt,
        )

        try:
            return workflow_restriction_prompt(
                self.db,
                self._effective_git_clone_config(),
                (self.trigger_event_data or {}).get("tracker_id"),
            )
        except Exception as exc:
            logger.warning(
                "Workflow permission preflight skipped: %s", type(exc).__name__
            )
            return ""

    def _effective_git_clone_config(self) -> Any:
        """Clone config this execution runs with.

        The flow's stored ``git_clone_config``, or, when a repository binding
        was applied, the copy the binding filled with the bound repository.
        The flow row itself is never modified.
        """
        binding = getattr(self, "_repository_binding", None)
        if binding is not None:
            return binding.git_clone_config
        flow = getattr(self, "flow", None)
        return getattr(flow, "git_clone_config", None) if flow is not None else None

    def _jira_audit(self) -> Optional[Dict[str, Any]]:
        """Identify the read-only, controller-pinned Jira audit envelope."""
        trigger = self.trigger_event_data or {}
        payload = trigger.get("payload")
        audit = payload.get("lifecycle") if isinstance(payload, dict) else None
        if (
            trigger.get("source") == "jira"
            and isinstance(audit, dict)
            and audit.get("provider") == "jira_bitbucket"
        ):
            return audit
        return None

    def _apply_repository_binding(self) -> None:
        """Resolve the repository binding for this execution, if any.

        Sets ``self._repository_binding`` (None when no binding applies).

        Raises:
            RepositoryBindingError: A binding exists but cannot be applied.
        """
        from preloop.services.repository_binding import resolve_repository_binding

        trigger = self.trigger_event_data or {}
        self._repository_binding = resolve_repository_binding(
            self.db,
            account_id=str(self.flow.account_id) if self.flow.account_id else None,
            git_clone_config=self.flow.git_clone_config,
            trigger_tracker_id=trigger.get("tracker_id"),
            trigger_source=trigger.get("source"),
            trigger_project_id=self._resolve_trigger_project_id(),
        )
        audit = self._jira_audit()
        if audit:
            binding = self._repository_binding
            if (
                not binding
                or binding.tracker_type != "bitbucket"
                or binding.project_id != audit.get("bound_project_id")
                or binding.repository != audit.get("repository")
                or binding.git_clone_config.get("create_pull_request")
            ):
                raise ValueError("audit_repository_mismatch")
            binding.git_clone_config["repositories"][0]["pin_sha"] = audit["merge_sha"]

    def _resolve_trigger_project_id(
        self, *, allow_first_project_fallback: bool = True
    ) -> Optional[str]:
        """Resolve the project that triggered this execution.

        The payload repository is used when it is one of the flow's selected
        projects or clone repositories. A flow that selects none is not
        limited, so the payload is matched against the account's projects.
        The first selected project is only a fallback when the payload does
        not name a repository. A CI trigger often has no ``tracker_id``, and
        taking ``trigger_project_ids[0]`` then clones a different repo than
        the merge request.

        Args:
            allow_first_project_fallback: When False, return None instead of
                falling back to ``flow.trigger_project_ids[0]``. Callers that
                address a specific repository (commit statuses) need this,
                because a wrong repo is worse than no repo.

        Returns:
            The internal project id, or None when the payload names a
            repository this flow is not allowed to use.
        """
        # The preset runner calls this on a stand-in that only has
        # trigger_event_data and flow.trigger_project_ids. Do not call
        # another method before that case has returned.
        event = getattr(self, "trigger_event_data", None) or {}
        explicit = event.get("project_id") if isinstance(event, dict) else None
        flow = getattr(self, "flow", None)
        selected = getattr(flow, "trigger_project_ids", None) or []
        git_config = (
            getattr(flow, "git_clone_config", None) if flow is not None else None
        )
        repositories = (
            git_config.get("repositories") if isinstance(git_config, dict) else None
        )
        has_repositories = isinstance(repositories, list) and bool(repositories)
        if explicit and not selected and not has_repositories:
            return str(explicit)
        named = self._named_trigger_project()
        if named.project_id is not None:
            return named.project_id
        if named.forbid_fallback or not allow_first_project_fallback:
            return None

        if self.flow.trigger_project_ids:
            fallback = str(self.flow.trigger_project_ids[0])
            logger.info(
                "No project in trigger event; using first flow trigger_project_id: "
                f"{fallback}"
            )
            return fallback

        return None

    def _cached_payload_identity(self) -> Optional[Dict[str, Any]]:
        """Parse the payload repository once per orchestrator."""
        cached = getattr(self, "_payload_identity_cached", _UNSET)
        if cached is _UNSET:
            cached = payload_repository_identity(self.trigger_event_data or {})
            self._payload_identity_cached = cached
        return cached

    def _named_trigger_project(self) -> "_NamedTriggerProject":
        """Resolve the payload's project once, without the first-project fallback.

        ``_prepare_execution_context`` asks for this from repository binding,
        clone narrowing, and the execution context. The payload cannot change
        after construction, so the identity parse and the project query run once.
        """
        cached = getattr(self, "_named_trigger_project_cached", None)
        if cached is not None:
            return cached

        identity = self._cached_payload_identity()
        project_id = (self.trigger_event_data or {}).get("project_id")
        resolved_id: Optional[str] = None
        if project_id and self._project_is_selected(str(project_id)):
            resolved_id = str(project_id)
        else:
            from preloop.services.flow_trigger_service import FlowTriggerService

            extracted = FlowTriggerService(self.db)._extract_project_id(
                self.trigger_event_data or {}
            )
            if extracted and self._project_is_selected(str(extracted)):
                logger.info(
                    "Resolved trigger project from event payload: %s", extracted
                )
                resolved_id = str(extracted)
            elif identity:
                matched = self._match_payload_project(identity)
                if matched:
                    logger.info(
                        "Matched trigger payload repository %s to project %s",
                        identity.get("path") or identity.get("external_id"),
                        matched,
                    )
                    resolved_id = matched

        forbid_fallback = bool(
            identity and resolved_id is None and self._flow_limits_repositories()
        )
        if forbid_fallback and identity is not None:
            logger.info(
                "Trigger repository %s is not one of this flow's selected repositories",
                identity.get("path") or identity.get("external_id"),
            )
        cached = _NamedTriggerProject(resolved_id, forbid_fallback)
        self._named_trigger_project_cached = cached
        return cached

    def _flow_limits_repositories(self) -> bool:
        """Whether this flow names the repositories it is allowed to use."""
        if self.flow.trigger_project_ids:
            return True
        config = self._effective_git_clone_config()
        if not isinstance(config, dict):
            return False
        repositories = config.get("repositories")
        return isinstance(repositories, list) and bool(repositories)

    def _selected_project_ids(self) -> set[str]:
        """Project ids the flow has selected, from triggers and clone entries."""
        selected: set[str] = set()
        for raw in self.flow.trigger_project_ids or []:
            if raw:
                selected.add(str(raw))
        config = self._effective_git_clone_config()
        repositories = config.get("repositories") if isinstance(config, dict) else None
        if isinstance(repositories, list):
            for repo in repositories:
                if isinstance(repo, dict) and repo.get("project_id"):
                    selected.add(str(repo["project_id"]))
        return selected

    def _project_is_selected(self, project_id: str) -> bool:
        """Return whether ``project_id`` is allowed for this flow.

        A flow that does not select repositories or projects allows any
        project that belongs to its account.
        """
        if not self._flow_limits_repositories():
            return True
        return project_id in self._selected_project_ids()

    def _match_payload_project(self, identity: Mapping[str, Any]) -> Optional[str]:
        """Find the selected project the payload repository refers to.

        Args:
            identity: Result of ``payload_repository_identity``.

        Returns:
            One matching project id. None when nothing matches, or when more
            than one selected project matches equally well.
        """
        limited = self._flow_limits_repositories()
        selected = self._selected_project_ids() if limited else None
        if limited and not selected:
            return None
        projects = self._projects_matching_identity(identity, selected)
        ranked: List[tuple[int, str]] = []
        for project, tracker_type in projects:
            rank = _project_identity_rank(project, tracker_type, identity)
            if rank:
                ranked.append((rank, str(project.id)))
        if not ranked:
            return None
        best = max(rank for rank, _project_id in ranked)
        winners = [project_id for rank, project_id in ranked if rank == best]
        if len(set(winners)) != 1:
            logger.info(
                "Trigger repository %s matches %s projects; not guessing",
                identity.get("path") or identity.get("external_id"),
                len(set(winners)),
            )
            return None
        return winners[0]

    def _projects_matching_identity(
        self,
        identity: Mapping[str, Any],
        selected_ids: Optional[set[str]],
    ) -> List[tuple[Any, str]]:
        """Load account projects that could be the payload repository.

        Args:
            identity: Parsed payload repository.
            selected_ids: When set, only these project ids are eligible.
                None means the flow did not limit repositories.

        Returns:
            ``(project, tracker_type)`` pairs. Tracker type is empty when
            the project has no tracker.
        """
        from sqlalchemy import func, or_
        from sqlalchemy.orm import joinedload

        from preloop.models.models.organization import Organization
        from preloop.models.models.project import Project
        from preloop.models.models.tracker import Tracker

        clauses = []
        path = identity.get("path")
        external_id = identity.get("external_id")
        if path:
            lowered = _normalize_repository_path(str(path))
            clauses.append(func.lower(Project.slug) == lowered)
            clauses.append(func.lower(Project.identifier) == lowered)
        if external_id:
            clauses.append(Project.identifier == str(external_id))
        if not clauses:
            return []

        query = (
            self.db.query(Project)
            .options(joinedload(Project.organization).joinedload(Organization.tracker))
            .join(Organization)
            .join(Tracker)
            .filter(Tracker.account_id == self.flow.account_id)
            .filter(Project.is_active.is_(True))
            .filter(or_(*clauses))
        )
        if selected_ids is not None:
            parsed_ids = []
            for raw in selected_ids:
                try:
                    parsed_ids.append(uuid.UUID(str(raw)))
                except ValueError:
                    continue
            if not parsed_ids:
                return []
            query = query.filter(Project.id.in_(parsed_ids))

        found: List[tuple[Any, str]] = []
        for project in query.all():
            organization = project.organization
            tracker = organization.tracker if organization is not None else None
            tracker_type = str(tracker.tracker_type or "").lower() if tracker else ""
            found.append((project, tracker_type))
        return found

    def _git_clone_config_for_trigger(self) -> Any:
        """Clone config for this run, each entry with its default branch.

        See :meth:`_select_git_clone_repositories` for which repositories are
        chosen. Every chosen entry tied to a synced project also gets the
        project's ``default_branch``, so a run that configures no branch
        clones that branch rather than assuming ``main``.
        """
        config = self._select_git_clone_repositories()
        if not isinstance(config, dict):
            return config
        repositories = config.get("repositories")
        if not isinstance(repositories, list) or not repositories:
            return config
        annotated = []
        for repo in repositories:
            if (
                isinstance(repo, dict)
                and repo.get("project_id")
                and not repo.get("default_branch")
                and not repo.get("use_remote_default")
            ):
                branch = self._project_default_branch(repo["project_id"])
                if branch:
                    repo = {**repo, "default_branch": branch}
            annotated.append(repo)
        return {**config, "repositories": annotated}

    def _project_default_branch(self, project_id: Any) -> Optional[str]:
        """The synced project's default branch, or None when sync never stored it."""

        try:
            from preloop.models.crud import crud_project

            account_id = self._flow_account_id()
            if account_id is None:
                return None
            project = crud_project.get(
                self.db, id=str(project_id), account_id=account_id
            )
        except Exception:
            logger.debug("Could not read project %s default branch", project_id)
            return None
        if project is None:
            return None
        for source in (
            getattr(project, "settings", None),
            getattr(project, "meta_data", None),
        ):
            if isinstance(source, dict):
                branch = source.get("default_branch")
                if isinstance(branch, str) and branch.strip():
                    return branch.strip()
        return None

    def _select_git_clone_repositories(self) -> Any:
        """Clone config for the triggered repository or a scheduled report.

        The stored config is not modified. Clone entries are a hard selection:
        the payload repository is cloned only when it is one of them (or one
        of the flow's projects). A payload that names something else clears
        the list, so a fixed clone of a different repository is not checked
        out under the payload's commit. That empty checkout is logged. A
        scheduled assessed report with no explicit repositories gets the
        account's active code-host projects under its policy scope.
        """
        config = self._effective_git_clone_config()
        if not isinstance(config, dict):
            return config
        identity = self._cached_payload_identity()
        if not identity:
            if (
                config.get("enabled") is True
                and is_delivery_report_flow(getattr(self, "flow", None))
                and not config.get("repositories")
            ):
                from preloop.models.crud import crud_delivery_report_policy

                run = self._plan_delivery_report_run()
                if run is not None and run.calls_model:
                    assert self.flow is not None
                    from preloop.services.delivery_report import (
                        report_window,
                        _parse_time,
                    )

                    window = report_window(
                        (self.trigger_event_data or {}).get("payload"),
                        now=getattr(self.execution_log, "start_time", None),
                    )
                    start, end = (
                        _parse_time(window.get("from")),
                        _parse_time(window.get("to")),
                    )
                    active_projects = None
                    if start is not None and end is not None:
                        try:
                            active_projects = (
                                crud_delivery_report_policy.active_report_projects(
                                    self.db,
                                    account_id=self.flow.account_id,
                                    start=start,
                                    end=end,
                                )
                            )
                        except Exception:
                            # Missing synced evidence must preserve the former scope.
                            logger.warning(
                                "Could not read repository activity for the report"
                            )
                    scope = {name.lower() for name in run.policy.projects}
                    repositories = []
                    for (
                        name,
                        project_id,
                        tracker_id,
                        _branch,
                    ) in crud_delivery_report_policy.code_repositories(
                        self.db, account_id=self.flow.account_id
                    ):
                        if scope and name not in scope:
                            continue
                        if (
                            active_projects is not None
                            and project_id not in active_projects
                        ):
                            continue
                        project_policy = run.project_policies.get(name)
                        if project_policy is not None and not project_policy.enabled:
                            continue
                        entry: Dict[str, Any] = {
                            "project_id": project_id,
                            "tracker_id": tracker_id,
                        }
                        # A provider may name a default before the first commit,
                        # or the branch may have changed since the last sync.
                        if not config.get("source_branch"):
                            entry["use_remote_default"] = True
                        repositories.append(entry)
                    return {
                        **config,
                        "enabled": bool(repositories),
                        "repositories": repositories,
                    }
            return config

        project_id = self._resolve_trigger_project_id(
            allow_first_project_fallback=False
        )
        repositories = [
            repo
            for repo in (config.get("repositories") or [])
            if isinstance(repo, dict)
        ]
        matching = [
            repo
            for repo in repositories
            if _repository_entry_matches(repo, identity, project_id)
        ]
        if len(matching) > 1:
            logger.info(
                "Trigger repository %s matches %s clone entries; using the first",
                identity.get("path") or identity.get("external_id"),
                len(matching),
            )
        if matching:
            chosen = dict(matching[0])
            if project_id and not chosen.get("project_id"):
                chosen["project_id"] = project_id
            if identity.get("clone_url") and not chosen.get("repository_url"):
                chosen["repository_url"] = identity["clone_url"]
            narrowed = dict(config)
            narrowed["repositories"] = [chosen]
            return narrowed

        if project_id and config.get("enabled") is True:
            # Only an enabled Git workspace clones the trigger repository:
            # "Enable git workspace cloning: off" means no checkout.
            # A tracker-only entry configures auto-detected clones. Preserve its
            # credentials and checkout options, but only after the payload has
            # resolved to a permitted project. Explicit repository matches above
            # take precedence; entries for other repositories are never defaults.
            auto_detect = next(
                (
                    repo
                    for repo in repositories
                    if not repo.get("project_id") and not repo.get("repository_url")
                ),
                {},
            )
            entry: Dict[str, Any] = {"clone_path": "/workspace", **auto_detect}
            entry["project_id"] = project_id
            if identity.get("clone_url"):
                entry["repository_url"] = identity["clone_url"]
            narrowed = dict(config)
            narrowed["repositories"] = [entry]
            return narrowed

        if self._flow_limits_repositories() and repositories:
            logger.warning(
                "Trigger repository %s matches no clone entry; "
                "no repository will be cloned",
                identity.get("path") or identity.get("external_id"),
            )
            narrowed = dict(config)
            narrowed["repositories"] = []
            return narrowed
        return config

    def _resolve_repository_url_from_trigger(self) -> Optional[str]:
        """Extract repository URL from trigger event data.

        Trigger events nest the provider payload under ``payload`` (see
        ``FlowTriggerService.process_event``), so the repository is looked up
        there first. The top level is still checked for callers that pass a
        bare provider payload.
        """
        try:
            payload = self.trigger_event_data.get("payload")
            candidates = [payload, self.trigger_event_data]
            for data in candidates:
                if not isinstance(data, dict):
                    continue

                # GitHub and Bitbucket structure
                repo = data.get("repository")
                if isinstance(repo, dict):
                    url = repo.get("clone_url") or repo.get("git_http_url")
                    if not url:
                        # Bitbucket webhooks carry only the HTML link.
                        html = repo.get("html_url") or (
                            (repo.get("links") or {}).get("html") or {}
                        ).get("href")
                        url = html
                    if url:
                        return url

                # GitLab structure
                project = data.get("project")
                if isinstance(project, dict):
                    url = project.get("http_url_to_repo") or project.get("web_url")
                    if url:
                        return url

            return None
        except Exception as e:
            logger.error(
                f"Error extracting repository URL from trigger: {type(e).__name__}"
            )
            return None

    async def _get_tracker_credentials(self) -> Optional[Dict[str, str]]:
        """Get tracker credentials from the database (deprecated - use _get_tracker_credentials_by_id)."""
        try:
            # Get tracker_id from trigger event or flow config
            tracker_id = self.trigger_event_data.get("tracker_id")
            if not tracker_id:
                logger.warning("No tracker_id in trigger event data")
                return None

            return await self._get_tracker_credentials_by_id(tracker_id)

        except Exception as e:
            logger.error(f"Error getting tracker credentials: {type(e).__name__}")
            return None

    async def _get_tracker_credentials_by_id(
        self, tracker_id: str
    ) -> Optional[Dict[str, str]]:
        """Get tracker credentials by tracker ID."""
        try:
            from preloop.models.crud import crud_tracker

            tracker = crud_tracker.get(self.db, id=tracker_id)
            if not tracker:
                logger.warning(f"Tracker {tracker_id} not found")
                return None

            # Not `resolved_api_key`: a GitHub App tracker stores no key, its
            # credential is a short-lived installation token minted here. Using
            # the raw column left App-installed repositories with no git
            # credential at all, so the post-execution push failed with
            # "could not read Username for 'https://github.com'".
            #
            # A managed grant (auth_type managed_oauth) also stores no key and
            # additionally never degrades: when the provider resolver is
            # missing or the grant needs reconnect, the execution fails here
            # with that reason instead of cloning anonymously.
            try:
                token = await resolve_tracker_git_token(tracker)
            except ManagedCredentialError as exc:
                from preloop.agents.errors import AgentStartError

                raise AgentStartError(
                    f"Tracker {tracker.name or tracker_id}: {exc.actionable_message()}",
                    category="repository_access",
                ) from exc
            if not token:
                logger.warning(
                    "Tracker %s has no usable git token (auth_type=%s)",
                    tracker_id,
                    tracker.auth_type,
                )

            credentials = {
                "tracker_id": str(tracker_id),
                "token": token or "",
                "tracker_type": tracker.tracker_type,
                "auth_type": tracker.auth_type,
            }
            username = resolve_tracker_git_username(tracker)
            if username:
                credentials["username"] = username
            if str(tracker.tracker_type or "").lower() == "bitbucket":
                # The container's post-execution REST calls send Bearer and
                # retry HTTP Basic <email>:<token> on a 401, exactly like the
                # tracker client. Only a personal API token has that fallback;
                # access and OAuth tokens are Bearer-only. The email is not a
                # secret.
                details = tracker.connection_details or {}
                email = details.get("email")
                auth_type = str(
                    details.get("auth_type") or tracker.auth_type or "api_token"
                ).lower()
                token_kind = str(details.get("token_kind") or "api_token").lower()
                if email and auth_type == "api_token" and token_kind == "api_token":
                    credentials["email"] = str(email)
            return credentials

        except RuntimeError:
            raise
        except Exception as e:
            logger.error(
                f"Error getting tracker credentials for {tracker_id}: {type(e).__name__}"
            )
            return None

    def _flow_account_id(self) -> Optional[str]:
        """Return the flow's account as a string, or None when it has none.

        ``Flow.account_id`` is nullable and preset stand-ins may omit it.
        Project lookups scope on this value, so a missing account must not
        become the literal string ``"None"``.
        """
        account_id = getattr(getattr(self, "flow", None), "account_id", None)
        return str(account_id) if account_id else None

    def _resolve_project_tracker_id(self, project_id: Optional[str]) -> Optional[str]:
        """Return the tracker owning ``project_id``, or None."""

        if not project_id:
            return None
        try:
            from preloop.models.crud import crud_project

            account_id = self._flow_account_id()
            if account_id is None:
                return None
            project = crud_project.get(
                self.db, id=str(project_id), account_id=account_id
            )
            organization = project.organization if project else None
            tracker_id = getattr(organization, "tracker_id", None)
            return str(tracker_id) if tracker_id else None
        except Exception as e:
            logger.warning(
                "Could not resolve the tracker for project %s: %s",
                project_id,
                type(e).__name__,
            )
            return None

    async def _attach_trigger_tracker_credentials(
        self, execution_context: Dict[str, Any]
    ) -> None:
        """Add the triggering project's tracker credentials to the context.

        The agent container resolves a repository's token from
        ``git_credentials_map[tracker_id]`` and otherwise falls back to a
        database lookup that reads the stored key only. That fallback returns
        nothing for a GitHub App tracker, which has no stored key, so a flow
        whose repository entry carries no ``tracker_id`` ran with no git
        credential: the clone of a public repository still worked and the
        post-execution push then failed to authenticate.

        Minting an App installation token is async and must happen here, in
        the orchestrator, not in the synchronous container code path.

        GitHub App installation tokens expire within an hour. The launch
        token authenticates clone; hosted publication obtains fresh scoped
        credentials from the controller after verification, before push/PR.
        The recovery bundle is written before the push.
        """

        tracker_id = self._resolve_project_tracker_id(
            execution_context.get("trigger_project_id")
        ) or self.trigger_event_data.get("tracker_id")
        if not tracker_id:
            return

        tracker_id = str(tracker_id)
        credentials_map = execution_context.get("git_credentials_map") or {}
        if not (credentials_map.get(tracker_id) or {}).get("token"):
            creds = await self._get_tracker_credentials_by_id(tracker_id)
            if not creds or not creds.get("token"):
                logger.warning(
                    "No git token available for the triggering tracker %s; "
                    "the post-execution push will have no credentials",
                    tracker_id,
                )
                return
            credentials_map[tracker_id] = creds

        execution_context["git_credentials_map"] = credentials_map
        # Read by container.py when a repository entry declares no tracker.
        execution_context["trigger_tracker_id"] = tracker_id
        logger.info("Attached trigger tracker %s git credentials", tracker_id)

    def _build_clone_credential(
        self, repo_url: str, credentials: Dict[str, str]
    ) -> Optional[GitCredential]:
        """Build a credential for a repository without altering its URL.

        Replaces the previous ``_inject_credentials_into_url``. Embedding the
        token in the URL made it the repository's ``origin`` remote, so any
        later ``git remote -v`` leaked it into flow execution logs (issue
        #173). The token is now supplied through a short-lived credential file
        instead, leaving the remote clean.
        """
        try:
            token = credentials.get("token")
            tracker_type = credentials.get("tracker_type")

            if not token:
                return None

            host_kind = tracker_host_kind(repo_url)
            if host_kind is None and tracker_type not in {
                "github",
                "gitlab",
                "bitbucket",
                "azure_devops",
            }:
                logger.warning(
                    "Could not determine tracker type for %s; "
                    "using the generic credential username",
                    repo_url_log_location(repo_url),
                )

            return GitCredential(
                repo_url=strip_url_credentials(repo_url),
                username=credentials.get("username")
                or credential_username(host_kind, tracker_type),
                token=token,
            )

        except Exception as e:
            logger.error("Error building git credential: %s", type(e).__name__)
            return None

    async def _execute_custom_commands(self, work_dir: str) -> bool:
        """
        Execute custom commands if configured (admin-only feature).

        Args:
            work_dir: Working directory where commands should run

        Returns:
            True if successful or not configured, False if failed
        """
        if not self.flow.custom_commands:
            logger.debug("Custom commands not configured for this flow")
            return True

        custom_cmds = self.flow.custom_commands
        if not custom_cmds.get("enabled", False):
            logger.debug("Custom commands are disabled")
            return True

        # Security check: Verify the flow was created by a superuser
        # This prevents non-admin users from executing arbitrary commands
        try:
            from preloop.models.crud import crud_user

            # Get all users from the account
            users = crud_user.get_by_account(self.db, account_id=self.flow.account_id)

            # Check if ANY user with owner role exists in this account
            # (Flow creation/update should have been blocked if user wasn't admin)
            has_admin = any(user.is_superuser for user in users)
            if not has_admin:
                logger.error(
                    "Custom commands configured but no admin users found for account. "
                    "This is a security violation - skipping custom commands."
                )
                return False

        except Exception as e:
            logger.error(f"Error verifying admin status: {type(e).__name__}")
            return False

        commands = custom_cmds.get("commands", [])
        if not commands:
            logger.debug("No custom commands to execute")
            return True

        logger.info(f"Executing {len(commands)} custom command(s)")

        try:
            for idx, cmd in enumerate(commands):
                logger.info(
                    f"Executing custom command {idx + 1}/{len(commands)}: {cmd}"
                )

                process = await asyncio.create_subprocess_shell(
                    cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=work_dir,
                )

                stdout, stderr = await process.communicate()

                if process.returncode != 0:
                    logger.error(
                        "Custom command failed: exit_code=%s stderr_bytes=%s",
                        process.returncode,
                        len(stderr),
                    )
                    return False

                logger.info("Custom command completed: stdout_bytes=%s", len(stdout))

            logger.info("All custom commands executed successfully")
            return True

        except Exception as e:
            logger.error(f"Error executing custom commands: {type(e).__name__}")
            return False

    async def _attach_git_credentials(
        self,
        execution_context: Dict[str, Any],
        *,
        mint_read_lease: Optional[bool] = None,
    ) -> None:
        """Resolve clone credentials for the flow's repositories.

        Adds ``git_credentials_map`` (keyed by tracker id) for the effective
        clone config's repositories (the bound repository when a repository
        binding applies), then the triggering project's tracker credentials
        unless a binding applies.

        Args:
            execution_context: Context to extend in place.
            mint_read_lease: Read-only review only. None mints for the hosted
                executor and skips minting for a private-runner host profile,
                whose lease is minted with the delivered checkout plan.
        """
        from preloop.services.read_only_review import (
            prepare_read_only_review,
            read_only_private_runner,
        )

        if self._read_only_review_mode():
            self._read_only_review_execution = True
            if mint_read_lease is None:
                mint_read_lease = not read_only_private_runner(self.flow)
            lease = await prepare_read_only_review(
                self.db,
                self.flow,
                self.execution_log,
                execution_context,
                mint=mint_read_lease,
            )
            if mint_read_lease:
                repositories = (execution_context.get("git_clone_config") or {}).get(
                    "repositories"
                ) or [{}]
                self._read_only_admitted_commit = repositories[0].get("commit")
            if lease is not None:
                self._read_only_review_leases = [
                    *getattr(self, "_read_only_review_leases", []),
                    lease,
                    *execution_context.pop("_submodule_leases", []),
                ]
            fetch_ref = execution_context.get("read_only_fetch_ref")
            if isinstance(fetch_ref, str) and fetch_ref:
                self._read_only_fetch_ref = fetch_ref
            return
        clone_config = execution_context.get("git_clone_config")
        if clone_config is None:
            clone_config = self._effective_git_clone_config()
        repositories = (clone_config or {}).get("repositories", [])
        if repositories:
            logger.info(
                f"Preparing git credentials for {len(repositories)} configured repositories"
            )
            # Get unique tracker IDs from repositories
            tracker_ids = set(
                repo.get("tracker_id")
                for repo in repositories
                if repo.get("tracker_id")
            )

            # Fetch credentials for each tracker
            credentials_map = {}
            for tracker_id in tracker_ids:
                creds = await self._get_tracker_credentials_by_id(tracker_id)
                if creds:
                    credentials_map[tracker_id] = creds

            if credentials_map:
                execution_context["git_credentials_map"] = credentials_map
                logger.info(
                    f"Prepared git credentials for {len(credentials_map)} tracker(s)"
                )
            else:
                logger.warning(
                    "Git clone enabled but could not get tracker credentials"
                )

        # Repositories declared without a tracker_id (and the trigger-project
        # fallback used when none are declared at all) resolved their token
        # inside the agent container, which reads the stored key only and
        # therefore finds nothing for a GitHub App tracker. Resolve it here,
        # where minting an installation token is possible, and hand it over
        # with the rest of the credentials. A bound execution skips this: the
        # triggering tracker is the issue tracker, and its token must never
        # reach the code host.
        if getattr(self, "_repository_binding", None) is None:
            await self._attach_trigger_tracker_credentials(execution_context)
            await self._attach_submodule_access(execution_context)

    async def _attach_submodule_access(self, execution_context: Dict[str, Any]) -> None:
        """List repositories the run may fetch as submodules.

        The repositories the run clones are always allowed. This adds the rest
        of the flow's own list, from which a triggered run clones only one
        entry, or, for a flow that lists none and clones what triggered it, the
        account's active projects on the triggering tracker. A change from a
        fork gets neither: its author chose ``.gitmodules`` and need not have
        access to those repositories.

        Args:
            execution_context: Context to extend in place, never failed.
        """
        from preloop.models.crud import crud_project
        from preloop.services.submodule_access import (
            CONTEXT_KEY,
            MAX_CONNECTED_PROJECTS,
            is_fork_change,
        )
        from preloop.utils.repo_urls import tracker_clone_url

        access: Dict[str, Any] = {"advice": "list", "repositories": []}
        execution_context[CONTEXT_KEY] = access
        if is_fork_change(self.trigger_event_data):
            access["advice"] = "fork"
            return
        account_id = self._flow_account_id()
        config = self._effective_git_clone_config()
        if account_id is None or not isinstance(config, dict):
            return
        credentials = dict(execution_context.get("git_credentials_map") or {})

        async def allow(url: Optional[str], tracker_id: Any) -> None:
            if not url or not tracker_id:
                return
            key = str(tracker_id)
            if key not in credentials:
                credentials[key] = await self._get_tracker_credentials_by_id(key) or {}
            credential = self._build_clone_credential(url, credentials[key])
            access["repositories"].append(
                {
                    "url": strip_url_credentials(url),
                    "username": credential.username if credential else "",
                    "token": credential.token if credential else "",
                }
            )

        try:
            listed = [
                repo
                for repo in config.get("repositories") or []
                if isinstance(repo, dict)
                and (repo.get("project_id") or repo.get("repository_url"))
            ]
            for repo in listed:
                url, tracker_id = repo.get("repository_url"), repo.get("tracker_id")
                if not url:
                    project = crud_project.get(
                        self.db, id=str(repo["project_id"]), account_id=account_id
                    )
                    if project is None or not project.slug:
                        continue
                    tracker = project.organization.tracker
                    url, tracker_id = (
                        tracker_clone_url(tracker, project.slug),
                        (tracker.id),
                    )
                await allow(url, tracker_id)
            tracker_id = execution_context.get("trigger_tracker_id")
            if listed or not tracker_id:
                return
            projects = crud_project.list_active_for_tracker(
                self.db,
                tracker_id=str(tracker_id),
                account_id=account_id,
                limit=MAX_CONNECTED_PROJECTS + 1,
            )
            if len(projects) > MAX_CONNECTED_PROJECTS:
                access["advice"] = "many"
                return
            for project in projects:
                if project.slug:
                    tracker = project.organization.tracker
                    await allow(tracker_clone_url(tracker, project.slug), tracker.id)
        except Exception as exc:  # noqa: BLE001 - submodules never fail a run
            logger.warning(
                "Could not list repositories for submodules: %s", type(exc).__name__
            )

    async def prepare_host_exec_checkout_context(self) -> Optional[Dict[str, Any]]:
        """Build the clone inputs a host-exec runner needs, with credentials.

        Host profiles never receive the full execution context. This returns
        only what the checkout resolvers read, so the delivery path can turn
        it into a validated, per-repository checkout plan.

        A repository binding applies here exactly as on container runs: a
        Jira-triggered flow clones the bound code-host repository with that
        tracker's credential only.

        Returns:
            The checkout context, or None when the flow does not clone.

        Raises:
            RepositoryBindingError: A binding exists but cannot be applied.
        """
        stored = self.flow.git_clone_config
        if not isinstance(stored, dict) or not stored.get("enabled"):
            return None
        self._apply_repository_binding()
        clone = self._effective_git_clone_config()
        context: Dict[str, Any] = {
            "flow_id": str(self.flow_id),
            "flow_name": self.flow.name,
            "execution_id": str(self.execution_log.id),
            "account_id": self.flow.account_id,
            "git_clone_config": self._git_clone_config_for_trigger(),
            "agent_config": getattr(self.flow, "agent_config", None) or {},
            "trigger_event_data": self.trigger_event_data,
            "trigger_project_id": self._resolve_trigger_project_id(),
        }
        binding = getattr(self, "_repository_binding", None)
        if binding is not None:
            # Read by the shared clone resolvers: the git credential must come
            # from the bound code-host tracker only, never the issue tracker.
            context["repository_binding"] = binding.summary()
        await self._attach_git_credentials(context, mint_read_lease=True)
        return context

    def _apply_harness_routing_decision(self) -> None:
        """Apply ``harness_fallback=fallback_server`` before the run starts.

        Only for a harness-routed flow (``agent_config.harness``, no profile
        pin) whose fallback is ``fallback_server`` and for which no runner is
        eligible right now: the run switches to the hosted
        ``HARNESS_SERVER_FALLBACK_AGENT_TYPE`` harness with the flow's
        ``fallback_model_identifier`` and records ``fell_back_to_server``.
        ``queue`` and ``fail`` are decided at lease time.
        """
        from preloop.services.host_exec import (
            BILLING_MODE_METERED,
            HARNESS_FALLBACK_SERVER,
            HARNESS_SERVER_FALLBACK_AGENT_TYPE,
            ROUTING_FELL_BACK_TO_SERVER,
            harness_fallback_mode,
            harness_pinned_runner_id,
            host_exec_harness_selector,
            host_exec_model_identifier,
        )

        if getattr(self, "_harness_fell_back", False):
            return
        from preloop.services.runner_service import unwrap_agent_config

        kind = self.agent_type or self.flow.agent_type
        config = unwrap_agent_config(self.flow.agent_config)
        if not isinstance(config, dict):
            config = {}
        harness = host_exec_harness_selector(kind, config)
        if not harness or harness_fallback_mode(config) != HARNESS_FALLBACK_SERVER:
            return
        from preloop.services.host_exec import host_exec_workspace

        if host_exec_workspace(config) is not None:
            # Checked before any fallback can swap in the hosted agent type:
            # the authorized directory exists only on the runner host.
            raise ValueError(
                "a host flow that runs in an authorized directory cannot fall "
                "back to hosted compute, where the directory does not exist; "
                "use harness_fallback queue or fail"
            )
        from preloop.models.crud.flow_runner import crud_flow_runner
        from preloop.services.runner_service import (
            AUTO_RUNNER_POOL,
            harness_routing_reason,
            resolve_fallback_server_model,
            resolve_runner_pool,
        )

        pool = (
            resolve_runner_pool(
                self.flow,
                {"trigger_event_data": self.trigger_event_data},
                db=self.db,
            )
            or AUTO_RUNNER_POOL
        )
        everyone = crud_flow_runner.find_matching(
            self.db, account_id=self.flow.account_id, pool=pool, online_only=False
        )
        runners = everyone
        pin = harness_pinned_runner_id(config)
        if pin is not None:
            runners = [row for row in runners if row.id == pin]
        flow_id = str(self.flow.id) if getattr(self.flow, "id", None) else None
        model_identifier = host_exec_model_identifier(kind, config)
        eligible, reason = harness_routing_reason(
            self.db,
            runners,
            account_id=self.flow.account_id,
            harness=harness,
            model=model_identifier,
            pool=pool,
            pinned_runner_id=pin,
            flow_id=flow_id,
        )
        if eligible:
            return
        if self._offline_reroute_available(
            everyone,
            config=config,
            pin=pin,
            pinned=runners[0] if runners else None,
            harness=harness,
            model=model_identifier,
            pool=pool,
            flow_id=flow_id,
        ):
            # offline_policy=reroute (#1508) to another authorized runner
            # beats the hosted fallback; the lease does the reroute.
            return
        wanted = str(config.get("fallback_model_identifier") or "").strip()
        model = resolve_fallback_server_model(
            self.db, account_id=self.flow.account_id, wanted=wanted
        )
        if model is None:
            raise ValueError(
                f"No runner can take this run on harness {harness} ({reason}) "
                f"and fallback model {wanted!r} is not available to the account"
            )
        logger.info(
            "Harness %s has no eligible runner (%s); falling back to %s on "
            "the server pool with model %s",
            harness,
            reason,
            HARNESS_SERVER_FALLBACK_AGENT_TYPE,
            model.model_identifier,
        )
        self.agent_type = HARNESS_SERVER_FALLBACK_AGENT_TYPE
        self.ai_model = model
        self._harness_fell_back = True
        if self.execution_log is not None:
            crud_flow_execution.record_runtime_selection(
                self.execution_log,
                agent_type=HARNESS_SERVER_FALLBACK_AGENT_TYPE,
                model_identifier=model.model_identifier,
                ai_model_id=model.id,
            )
            self.execution_log.routing_reason = ROUTING_FELL_BACK_TO_SERVER
            self.execution_log.billing_mode = BILLING_MODE_METERED
            self.db.add(self.execution_log)
            self.db.commit()

    def _offline_reroute_available(
        self,
        runners: List[Any],
        *,
        config: Dict[str, Any],
        pin: Any,
        pinned: Any,
        harness: str,
        model: Optional[str],
        pool: str,
        flow_id: Optional[str],
    ) -> bool:
        """Whether ``offline_policy=reroute`` has a runner to move the run to.

        Args:
            runners: Every runner in the pool, online or not.
            config: The flow's unwrapped agent_config.
            pin: ``agent_config.runner_id``, if any.
            pinned: The pinned runner row, if it is in the pool.
            harness: Harness of the run.
            model: Harness model, if pinned.
            pool: Resolved runner pool.
            flow_id: The flow id.

        Returns:
            True when the pinned runner is away and another authorized
            runner with the same harness, model and billing could take the
            lease now (free slot, not paused, consent, host profile and
            authorized directory), so the explicit hosted fallback is not
            skipped for a reroute that would then find nobody.
        """
        from preloop.services.host_exec import (
            OFFLINE_POLICY_REROUTE,
            host_exec_effective_profile,
            host_exec_workspace,
            offline_policy_mode,
        )
        from preloop.services.runner_service import (
            harness_entry_billing,
            harness_routing_reason,
            runner_away_reason,
            runner_can_take_lease_now,
            runner_harness_entry,
        )

        if pin is None or offline_policy_mode(config) != OFFLINE_POLICY_REROUTE:
            return False
        if runner_away_reason(pinned) is None:
            return False
        kind = self.agent_type or self.flow.agent_type
        workspace = host_exec_workspace(config)
        profile = host_exec_effective_profile(kind, config)
        takers = [
            runner
            for runner in runners
            if runner_can_take_lease_now(
                runner,
                profile=profile,
                agent_type=kind,
                workspace_id=workspace.get("id") if workspace else None,
                harness=harness,
            )
        ]
        eligible, _reason = harness_routing_reason(
            self.db,
            takers,
            account_id=self.flow.account_id,
            harness=harness,
            model=model,
            pool=pool,
            flow_id=flow_id,
            reroute_from=pin,
            required_billing=harness_entry_billing(
                runner_harness_entry(pinned, harness)
            ),
        )
        return eligible > 0

    def _register_execution_credentials(self, data: Any) -> None:
        """Commit masking fingerprints before credentials reach a runtime."""
        from preloop.models.crud.execution_credentials import register
        from preloop.utils.execution_credentials import credential_values

        register(self.db, self.execution_log.id, credential_values(data))

    async def _prepare_execution_context(
        self, *, resolved_prompt: Optional[str] = None
    ) -> Dict[str, Any]:
        """Prepare the full execution context for the agent."""
        # Every new context, including recovery, rechecks the immutable CI
        # principal snapshot before any token or broad clone credential exists.
        if (
            getattr(getattr(self, "execution_log", None), "ci_principal_id", None)
            is not None
        ):
            from preloop.models import crud

            crud.crud_ci_execution.authorize_dispatch(
                self.db, execution=self.execution_log
            )
        from preloop.services.flow_review_privacy import check_review_route

        strict_route = check_review_route(
            self.flow, self.trigger_event_data or {}, self.ai_model
        )
        self._apply_harness_routing_decision()
        effective_agent_type = self.agent_type or self.flow.agent_type
        logger.info(
            f"Preparing execution context for agent type: {effective_agent_type}"
        )

        if (self.trigger_event_data or {}).get("_resume"):
            from preloop.services.flow_conversations import restart_details

            anew = restart_details(
                self.db,
                self.flow,
                getattr(self.execution_log, "id", None),
                self.trigger_event_data,
            )
            if anew is not None:
                self.trigger_event_data = anew

        if resolved_prompt is None:
            resolved_prompt = await self._resolve_prompt()

        # Validate trigger-payload workspace seeds before any agent starts: a
        # bad `workspace_files` declaration (path traversal, oversized inline
        # content) must fail the execution here with a clear message rather
        # than inside the container. Raises WorkspaceSeedError -> run() marks
        # the execution FAILED with that message.
        workspace_files = parse_workspace_files(
            workspace_seed_payload(self.trigger_event_data)
        )
        if workspace_files:
            logger.info(
                "Trigger payload seeds %d workspace file(s): %s",
                len(workspace_files),
                [seed.path for seed in workspace_files],
            )

        # Native profiles use only the operator's local Cursor or Copilot
        # login/config. Do not mint model/MCP tokens or resolve cloud provider
        # secrets here.
        from preloop.services.host_exec import (
            HOST_EXEC_AGENT_TYPE,
            host_exec_effective_profile,
            host_exec_flow_error,
            host_exec_model_identifier,
            host_exec_unavailable_reason,
            is_host_exec_agent_type,
        )

        profile = host_exec_effective_profile(
            effective_agent_type, self.flow.agent_config
        )
        if is_host_exec_agent_type(effective_agent_type) or profile:
            if strict_route:
                raise ValueError("Strict review privacy forbids host credentials.")
            clone_config = self.flow.git_clone_config
            if isinstance(clone_config, dict):
                publication_mode = clone_config.get("publication_mode")
            else:
                publication_mode = getattr(clone_config, "publication_mode", None)
            error = host_exec_flow_error(
                agent_type=effective_agent_type,
                agent_config=self.flow.agent_config,
                runner_pool=self.flow.runner_pool,
                git_clone_config=clone_config,
                uses_mcp=bool(
                    getattr(self.flow, "allowed_mcp_tools", None)
                    or getattr(self.flow, "allowed_mcp_servers", None)
                ),
            ) or host_exec_unavailable_reason(
                git_clone_config=clone_config,
                custom_commands=self.flow.custom_commands,
                publication_mode=publication_mode,
                agent_type=effective_agent_type,
            )
            if error:
                raise ValueError(error)
            # Old runners never advertise host_publication: fail now rather
            # than queue a publishing lease no runner may take.
            from preloop.services.host_exec_publication import (
                account_has_publishing_runner,
                host_publication_requested,
            )

            if host_publication_requested(clone_config) and not (
                account_has_publishing_runner(
                    self.db,
                    account_id=self.flow.account_id,
                    runner_pool=self.flow.runner_pool,
                    profile=profile or "",
                    agent_type=effective_agent_type,
                )
            ):
                from preloop.services.host_exec import PULL_REQUEST_UNAVAILABLE

                raise ValueError(PULL_REQUEST_UNAVAILABLE)
            from preloop.services.host_exec import (
                NETWORK_UNAVAILABLE,
                account_has_network_runner,
                host_exec_network_conflict,
                host_exec_requires_network,
            )

            conflict = host_exec_network_conflict(self.flow.agent_config, clone_config)
            if conflict:
                raise ValueError(conflict)

            if host_exec_requires_network(
                self.flow.agent_config
            ) and not account_has_network_runner(
                self.db,
                account_id=self.flow.account_id,
                runner_pool=self.flow.runner_pool,
                profile=profile or "",
                agent_type=effective_agent_type,
            ):
                raise ValueError(NETWORK_UNAVAILABLE)
            host_agent_type = (
                effective_agent_type.strip().lower()
                if isinstance(effective_agent_type, str)
                else HOST_EXEC_AGENT_TYPE
            ) or HOST_EXEC_AGENT_TYPE
            host_model = host_exec_model_identifier(
                host_agent_type, self.flow.agent_config
            )
            # The lease (and so the recorded session) carries the alias or,
            # without one, the catalog model; continuation compares the same.
            lease_model = host_model or (
                self.ai_model.model_identifier if self.ai_model else None
            )
            resume = (self.trigger_event_data or {}).get("_resume")
            host_resume = None
            if (
                resume
                and not workspace_files
                and host_publication_requested(clone_config)
            ):
                # Feedback continuation (#1069): resume the originating
                # Copilot session on its runner, or fail resume_unavailable.
                from preloop.services.host_exec_continuation import (
                    resolve_host_continuation,
                )

                host_resume = resolve_host_continuation(
                    self.db,
                    flow=self.flow,
                    resume=resume,
                    profile=profile or "",
                    agent_type=effective_agent_type,
                    model_identifier=lease_model,
                )
            elif workspace_files or resume:
                raise ValueError(
                    "Host profiles do not support remote workspace seeds or native resume"
                )
            host_context = {
                "flow_id": str(self.flow_id),
                "flow_name": self.flow.name,
                "execution_id": str(self.execution_log.id),
                "prompt": resolved_prompt,
                "agent_type": host_agent_type,
                "agent_config": {"host_exec_profile": profile},
                "account_id": self.flow.account_id,
                # cursor_model / copilot_model is a local model alias. A
                # catalog model remains the fallback for a saved flow. Neither
                # value is the model the CLI reports, and an empty value leaves
                # --model unset (the CLI's own default).
                "model_identifier": lease_model,
            }
            if host_resume is not None:
                host_context["host_exec_resume"] = {
                    "session_id": host_resume["session_id"],
                    "execution_id": host_resume["execution_id"],
                }
            return host_context

        # A Jira-triggered flow has no repository of its own: the binding
        # names the code-host repository. Raises RepositoryBindingError (a
        # ValueError) when a binding exists but cannot be applied, so run()
        # fails the execution with that message instead of guessing.
        self._apply_repository_binding()

        # Create short-lived API token for this flow execution
        account_api_token = None
        if self.flow.account_id:
            account_api_token, self.temporary_api_key_id = (
                self._create_temporary_api_token()
            )
            if (
                not account_api_token
                and getattr(self.flow, "builtin_agent", False) is True
            ):
                raise ValueError(
                    "The Preloop agent requires an active owner credential."
                )
            if not account_api_token:
                logger.warning(
                    "Could not create temporary API key record for account %s",
                    self.flow.account_id,
                )

        if (self.trigger_event_data or {}).get(
            "_conversation_id"
        ) and effective_agent_type not in {"opencode", "deepseek"}:
            raise ValueError(
                "Interactive conversations require hosted OpenCode or DeepSeek Harness; model routing selected an unsupported harness."
            )

        execution_context = {
            "flow_id": str(self.flow_id),
            "flow_name": self.flow.name,  # Used for generating git branch names
            "execution_id": str(self.execution_log.id),
            "prompt": resolved_prompt,
            "agent_type": effective_agent_type,
            "agent_config": self._run_agent_config(),
            "result_schema": getattr(self.flow, "result_schema", None),
            "validate_result": getattr(self.flow, "validate_result", True),
            # The wall clock this run may spend. Harnesses keep their own
            # waits (the Codex stream idle timeout) inside it.
            "flow_timeout_seconds": self._execution_timeout_budget().seconds,
            "allowed_mcp_servers": self.flow.allowed_mcp_servers,
            "allowed_mcp_tools": self.flow.allowed_mcp_tools,
            "account_id": self.flow.account_id,
            "account_api_token": account_api_token,
            "git_clone_config": self._git_clone_config_for_trigger(),
            "custom_commands": self.flow.custom_commands,
            "trigger_event_data": self.trigger_event_data,
            HARNESS_FALLBACK_CONTEXT_KEY: getattr(self, "_harness_fell_back", False),
            "trigger_project_ids": [str(pid) for pid in self.flow.trigger_project_ids]
            if self.flow.trigger_project_ids
            else None,  # For git clone fallback
            # Singular form used by container.py for git clone and credential lookup
            "trigger_project_id": self._resolve_trigger_project_id(),
        }
        binding = getattr(self, "_repository_binding", None)
        if binding is not None:
            # Read by container.py: the git credential must come from the
            # bound code-host tracker only, never the issue tracker.
            execution_context["repository_binding"] = binding.summary()

        from preloop.services.mcp_config_service import attach_self_history

        attach_self_history(execution_context)

        # Resolve a previous run's stored result into this run's workspace
        # when the payload names one. Account-scoped, size-capped, and
        # degrading: an id that does not resolve leaves a mismatch marker
        # instead of failing the run. See preloop.utils.workspace_baseline.
        from preloop.services.workspace_baseline import resolve_baseline_delivery

        baseline = resolve_baseline_delivery(
            self.db,
            trigger_event_data=self.trigger_event_data,
            account_id=self.flow.account_id,
            flow_id=self.flow.id,
            exclude_execution_id=self.execution_log.id,
            seed_paths=[seed.path for seed in workspace_files],
        )
        if baseline is not None:
            execution_context["baseline_delivery"] = baseline.model_dump()

        if is_delivery_report_flow(self.flow):
            execution_context["trigger_event_data"] = self._delivery_report_inputs(
                execution_context.get("trigger_event_data")
            )

        from preloop.services.flow_feedback import resolve_native_checkpoint
        from preloop.services.model_routing import validate_native_resume_identity

        resume = (self.trigger_event_data or {}).get("_resume") or {}
        from preloop.services.flow_conversations import bound_resume

        native = bound_resume(self.db, execution_context) or (
            resolve_native_checkpoint(
                self.db,
                account_id=self.flow.account_id,
                flow_id=self.flow.id,
                execution_id=self.execution_log.id,
                resume=resume,
            )
            if resume.get("thread_id")
            else None
        )
        if resume.get("thread_id"):
            execution_context["checkpoint_resume_authorized"] = True
            execution_context["thread_id"] = resume["thread_id"]
        elif self._is_platform_park_resume(resume):
            # Approval-park and child-wait resumes are created by the
            # platform from a recorded decision. The parked row names this
            # execution as its resume, which a trigger payload cannot forge.
            execution_context["checkpoint_resume_authorized"] = True
            execution_context["platform_park_resume"] = True
        cold_handoff = bool(native and native.get("cold_handoff_authorized"))
        if cold_handoff:
            execution_context["published_branch_handoff_authorized"] = True
            resume.pop("cli_session", None)
            native = None
        if native or resume.get("cli_session"):
            validate_native_resume_identity(
                self.db, self.flow, self.trigger_event_data, resume
            )
        if native:
            resume["cli_session"] = native
            if isinstance(native.get("artifact_reference"), dict):
                execution_context["native_session_reference"] = native[
                    "artifact_reference"
                ]

        # Correlated resume: hand the runner the prior execution's workspace
        # so unpushed commits (and scratch state) survive into this run.
        restore_archive = (
            None
            if settings.flow_artifact_direct_upload or cold_handoff
            else self._resolve_workspace_restore_archive()
        )
        if restore_archive is not None:
            execution_context["workspace_restore_archive"] = restore_archive

        # Correlated resume: extract the prior execution's packed CLI session
        # from its workspace snapshot so the agent script can restore it into
        # runners that cannot seed the filesystem pre-start (Kubernetes).
        cli_session_archive = (
            None if cold_handoff else self._resolve_cli_session_restore_archive()
        )
        if cli_session_archive is not None:
            execution_context["cli_session_restore_archive"] = cli_session_archive

        from preloop.services.isolated_publication import (
            isolated_publication_enabled,
            prepare_isolated_publication,
        )

        self._isolated_publication_policy = None
        self._publication_verification = None
        self._publication_runtime_stopped = False
        if isolated_publication_enabled(self._effective_git_clone_config()):
            self._isolated_publication_policy = await prepare_isolated_publication(
                self.db, self.flow, execution_context
            )
            if self._isolated_publication_policy.private:
                from preloop.services.private_publication import (
                    persist_private_publication,
                )

                persist_private_publication(
                    self.db, self.flow, self._isolated_publication_policy
                )

        self._verify_product_provenance_record()

        # Isolated mode never resolves the existing broad tracker token.
        effective_git_config = self._effective_git_clone_config()
        if effective_git_config and self._isolated_publication_policy is None:
            await self._attach_git_credentials(execution_context)

        # Add AI model details if available
        if self.ai_model:
            logger.info(
                f"AI model loaded: id={self.ai_model.id}, "
                f"identifier={self.ai_model.model_identifier}, "
                f"provider={self.ai_model.provider_name}"
            )
            resolved_model_runtime = self._resolve_execution_model_runtime()
            execution_context.update(
                resolved_model_runtime.to_execution_context(
                    gateway_token=account_api_token
                    if resolved_model_runtime.model_gateway_enabled
                    else None
                )
            )
            self._apply_routed_reasoning_effort(execution_context)
            # Persistent Claude Code targets only take a Claude model.
            execution_context["model_provider_name"] = self.ai_model.provider_name
            execution_context["model_name"] = self.ai_model.name

            # Populate the authorized gateway model list so agent config
            # generators (e.g. OpenCode) can include every model the
            # principal is allowed to use, not just the primary one.  The
            # list must be scoped to the execution credential: this flow
            # principal is not authorized for subscription-OAuth models
            # bound to a managed agent, and offering them would only
            # produce a 400 at the gateway.
            if resolved_model_runtime.model_gateway_enabled and not strict_route:
                try:
                    from preloop.services.agent_model_list import (
                        list_authorized_gateway_models,
                    )
                    from preloop.services.model_gateway_auth import (
                        build_runtime_key_auth_context,
                    )

                    auth_context = (
                        build_runtime_key_auth_context(
                            self.db,
                            token=account_api_token,
                            api_key_id=str(self.temporary_api_key_id),
                        )
                        if account_api_token and self.temporary_api_key_id
                        else None
                    )
                    authorized = list_authorized_gateway_models(
                        self.db,
                        str(self.flow.account_id),
                        auth_context=auth_context,
                    )
                    execution_context["authorized_gateway_models"] = [
                        {
                            "alias": m.alias,
                            "display_name": m.display_name,
                            "api_protocol": m.api_protocol,
                        }
                        for m in authorized
                    ]
                except Exception:
                    logger.warning(
                        "Could not resolve authorized gateway models for flow %s; the agent config falls back to the primary model only",
                        self.flow.id,
                    )
        else:
            logger.warning(
                f"No AI model configured for flow {self.flow.id}, "
                f"ai_model_id={self.flow.ai_model_id if hasattr(self.flow, 'ai_model_id') else 'N/A'}, "
                "agent will need to use defaults"
            )

        if strict_route:
            from preloop.services.flow_review_privacy import validate_gateway_context

            validate_gateway_context(execution_context)
        logger.info("Execution context prepared successfully")
        from preloop.services.checkpoint_runtime import evidence_transport_env

        execution_context["evidence_env"] = evidence_transport_env(execution_context)
        self._register_execution_credentials(execution_context)
        execution_context["_register_credentials"] = (
            self._register_execution_credentials
        )
        return execution_context

    async def _stream_logs_to_nats(self, agent_executor, session_reference: str):
        """
        Background task to stream agent logs to NATS in real-time.

        Args:
            agent_executor: Agent executor instance
            session_reference: Container/Job reference
        """
        # Private runner WebSockets already persist and publish each line.
        # The main monitor consumes their stored markers with a keyset cursor.
        if getattr(agent_executor, "streams_logs_externally", False) is True:
            return
        logger.info(f"Starting log streaming for {session_reference}")
        log_count = 0

        # Track previous line for token parsing (tokens used pattern spans 2 lines)
        previous_line = ""

        try:
            async for log_line in agent_executor.stream_logs(session_reference):
                log_count += 1
                logger.debug(
                    "Streamed log line #%s (%s chars)",
                    log_count,
                    len(log_line),
                )

                await self._process_agent_log_line(
                    log_line,
                    session_reference=session_reference,
                    previous_line=previous_line,
                    log_count=log_count,
                )

                # Update previous line for next iteration
                previous_line = log_line

            logger.info(
                f"Log streaming completed. Total logs streamed: {log_count}, tokens: {self.total_tokens}, tool calls: {self.tool_calls_count}"
            )

        except asyncio.CancelledError:
            logger.info(f"Log streaming cancelled for {session_reference}")
        except Exception as e:
            logger.error(
                f"Error streaming logs for {session_reference}: {type(e).__name__}"
            )
            await self._publish_update(
                "agent_log_error", {"error": f"Log streaming error: {str(e)}"}
            )

    async def _process_agent_log_line(
        self,
        log_line: str,
        *,
        session_reference: str,
        previous_line: str,
        log_count: int,
        publish_raw: bool = True,
    ) -> None:
        """Interpret one runtime line independently of raw-log transport ownership."""
        from preloop.agents.log_lines import log_line_id
        from preloop.models.crud.execution_credentials import for_execution

        at = getattr(log_line, "at", None)
        log_id = log_line_id(self.execution_log.id, log_line)
        credential_masker = for_execution(self.db, self.execution_log.id)
        log_line = credential_masker.mask(log_line)
        # Store the log line for later summary
        self.execution_logger.log_agent_output(log_line)

        # Track the agent exec start marker — sentinel detection is
        # suppressed until this marker is seen, preventing false
        # positives from the prompt echo that contains the sentinel
        # instruction text.
        self._note_read_only_startup_line(log_line.strip())
        if not self._agent_exec_started and log_line.strip() == AGENT_EXEC_START_MARKER:
            self._agent_exec_started = True
            logger.info(f"Agent exec start marker seen at log line #{log_count}")
            self._record_read_only_startup()

        # Detect success sentinel — but ONLY after the agent exec
        # start marker has been seen (to ignore prompt echo).
        stripped_line = log_line.strip()
        if stripped_line == FLOW_SUCCESS_SENTINEL:
            if not self._agent_exec_started:
                logger.warning(
                    "[Sentinel] Ignoring sentinel match at line #%s "
                    "— agent exec start marker not yet seen (prompt echo?). "
                    "Previous line length: %s",
                    log_count,
                    len(previous_line),
                )
            elif self._success_sentinel_seen.is_set():
                logger.warning(
                    "[Sentinel] Duplicate sentinel match at line #%s "
                    "— already triggered. Previous line length: %s",
                    log_count,
                    len(previous_line),
                )
            else:
                logger.info(
                    "[Sentinel] Success sentinel detected for %s at line #%s. "
                    "Previous line length: %s",
                    session_reference,
                    log_count,
                    len(previous_line),
                )
                self._success_sentinel_seen.set()

        # PR/MR opened by the wrapper's post-execution curl. The
        # response never reaches Python, so the line is the binding
        # channel (MCP create_pull_request binds directly instead).
        if PR_OPENED_MARKER in stripped_line:
            self._note_opened_pr(stripped_line)

        # A non-trivial choice the agent reported about its own work.
        if DECISION_MARKER in stripped_line:
            self._note_decision(stripped_line)

        # Native CLI session id reported by the agent script, so a
        # later PR-comment resume can invoke the CLI resume flag.
        if any(
            marker in stripped_line
            for marker in (
                AGENT_SESSION_MARKER,
                "PRELOOP_NATIVE_SESSION_ARTIFACT ",
                "PRELOOP_NATIVE_RESUME ",
            )
        ):
            self._note_agent_session(stripped_line)

        # Publication-gate verdict printed by the post-execution
        # verifier. The gate always runs after the agent exits, so
        # the last marker wins over anything the agent printed.
        if stripped_line.startswith(VERIFICATION_MARKER + " "):
            self._note_verification_evidence(stripped_line)
        elif stripped_line.startswith(VERIFICATION_DENIED_MARKER):
            logger.warning("Publication gate denied publication")

        # Outcome of publishing this run's report through the pull request
        # path. Printed once, after the agent exited, whatever happened.
        # Capture is gated: a look-alike line on a flow that did not opt
        # in is not a platform receipt.
        if stripped_line.startswith(REPORT_PUBLICATION_MARKER + " "):
            self._note_report_publication(stripped_line)

        # The post-execution git block found nothing to push. Recorded (not
        # judged) here: a failed run that also produced no commit is
        # ``agent_no_progress``, and a run that never reached this block
        # keeps whatever category its own failure implies.
        if stripped_line.startswith(NO_COMMITS_MARKER):
            self._note_no_commits(stripped_line)

        # In-place completion nudge markers printed by the agent
        # script. Order matters: the result marker shares the start
        # marker's prefix, so the exact match is tested first.
        if stripped_line == COMPLETION_NUDGE_MARKER:
            self._note_inplace_nudge(source="live_stream")
        elif stripped_line.startswith(COMPLETION_NUDGE_RESULT_MARKER):
            self._note_inplace_nudge_result(stripped_line)
        elif stripped_line.startswith(COMPLETION_NUDGE_UNSUPPORTED_MARKER):
            self._inplace_nudge_unsupported = True
            logger.info(
                "Agent runtime could not resume its session in place "
                "for the completion contract (%s chars)",
                len(stripped_line),
            )

        if not self._tool_history_restored:
            stored_usage = getattr(self.execution_log, "mcp_usage_logs", None)
            if (
                isinstance(stored_usage, list)
                and not self.execution_logger.mcp_usage_logs
            ):
                self.execution_logger.mcp_usage_logs = [
                    dict(entry) for entry in stored_usage if isinstance(entry, dict)
                ]
                self.tool_calls_count = max(self.tool_calls_count, len(stored_usage))
            self._tool_history_restored = True

        previous_tool_calls_count = len(self.execution_logger.mcp_usage_logs)

        # Parse log line for structured data (includes tool call detection)
        self.execution_logger.parse_agent_logs([log_line])

        # Check for token usage pattern: "tokens used" followed by number on next line
        if "tokens used" in previous_line.lower():
            # Try to extract token count from current line
            # Pattern: number with optional commas (e.g., "1,234" or "1234")
            token_match = re.search(r"(\d{1,3}(?:,\d{3})*)", log_line.strip())
            if token_match:
                tokens = int(token_match.group(1).replace(",", ""))
                self.total_tokens += tokens

                logger.info(
                    "Detected token usage: %s tokens (total: %s). "
                    "Live cost remains unset until provider pricing is known.",
                    tokens,
                    self.total_tokens,
                )

                # Emit token usage update
                await self._publish_update(
                    "token_usage_update",
                    {
                        "total_tokens": self.total_tokens,
                        "pricing_available": False,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    },
                )
                await self._persist_live_metrics()

        # Check if this log line indicates a tool call was detected
        updated_tool_calls_count = len(self.execution_logger.mcp_usage_logs)
        if updated_tool_calls_count > self.tool_calls_count:
            new_tool_entries = self.execution_logger.mcp_usage_logs[
                previous_tool_calls_count:updated_tool_calls_count
            ]
            self.tool_calls_count = updated_tool_calls_count
            logger.info(f"Tool call detected (total: {self.tool_calls_count})")

            for tool_entry in new_tool_entries:
                await self._publish_update(
                    "mcp_call",
                    {
                        **tool_entry,
                        "timestamp": tool_entry.get("timestamp")
                        or datetime.now(timezone.utc).isoformat(),
                    },
                )

            # Emit tool call count update
            await self._publish_update(
                "tool_calls_update",
                {
                    "tool_calls": self.tool_calls_count,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
            await self._persist_live_metrics()

        # Runner WebSockets already persisted and published this line.
        if publish_raw:
            payload: dict[str, Any] = {
                "timestamp": (at or datetime.now(timezone.utc)).isoformat(),
                "line": log_line,
            }
            launch = getattr(self.execution_log, "runtime_launch_name", None)
            if isinstance(launch, str) and launch.startswith("docker:"):
                payload.update(
                    docker_container_id=session_reference, docker_log_ordinal=log_count
                )
            await self._publish_update(
                "agent_log_line",
                payload,
                credential_masker=credential_masker,
                log_id=log_id,
                at=at,
            )

    async def _consume_runner_log_page(self, session_reference: str) -> bool:
        """Consume a bounded stored-log page; True when caught up with the runner.

        The WebSocket owns persistence and raw log broadcast. This cursor only
        reconstructs controller markers, summaries and derived metrics. Terminal
        status is processed after all committed pages, because the runner flushes
        its final lines before reporting completion.
        """
        rows = crud_flow_execution_log.get_agent_log_page(
            self.db,
            self.execution_log.id,
            after=self._runner_log_cursor,
            limit=RUNNER_LOG_PAGE_SIZE,
        )
        # The parser may commit metric/binding updates. Materialize scalar
        # values first so an expired ORM page cannot cause a query per line.
        events = [(row.timestamp, row.id, row.message) for row in rows]
        for timestamp, event_id, message in events:
            if message is not None:
                self._runner_log_count += 1
                await self._process_agent_log_line(
                    message,
                    session_reference=session_reference,
                    previous_line=self._runner_log_previous_line,
                    log_count=self._runner_log_count,
                    publish_raw=False,
                )
                self._runner_log_previous_line = message
                # Raw history remains in the log table; retain only the bounded
                # tail used by summaries, completion checks and loop detection.
                del self.execution_logger.agent_output_lines[:-RUNNER_LOG_SUMMARY_LINES]
            self._runner_log_cursor = (timestamp, event_id)
        return len(events) < RUNNER_LOG_PAGE_SIZE

    async def _persist_live_metrics(self):
        """Persist live execution counters so reloads can rehydrate them."""
        if not self.execution_log:
            return

        self.execution_log.tool_calls_count = self.tool_calls_count
        self.execution_log.total_tokens = self.total_tokens
        self.execution_log.estimated_cost = self.estimated_cost
        self.execution_log.mcp_usage_logs = self.execution_logger.get_mcp_usage_logs()
        self.db.add(self.execution_log)
        self.db.commit()
        self.db.refresh(self.execution_log)

    def _get_runtime_tool_activity_count(self) -> int:
        """Return the persisted tool-call count for this execution."""
        if not self.execution_log:
            return self.tool_calls_count

        from preloop.models.crud import crud_runtime_session_activity

        return crud_runtime_session_activity.get_tool_call_count_by_flow_execution(
            self.db, flow_execution_id=self.execution_log.id
        )

    def _get_recent_runtime_tool_activity_signatures(
        self, limit: int = 32
    ) -> list[str]:
        """Return recent tool-call signatures, including failures, for loop detection."""
        if not self.execution_log:
            return []

        from preloop.models.crud import crud_runtime_session_activity

        activities = (
            crud_runtime_session_activity.get_recent_tool_calls_by_flow_execution(
                self.db, flow_execution_id=self.execution_log.id, limit=limit
            )
        )

        signatures: list[str] = []
        timestamps: list[datetime] = []
        for activity in reversed(activities):
            metadata = activity.metadata_ or {}
            signature_payload: Dict[str, Any] = {
                "server_name": activity.server_name,
                "tool_name": activity.tool_name,
                # Key names and sizes only; the payload is never
                # persisted on the activity row (issue #793).
                "arguments_summary": metadata.get("arguments_summary"),
                "command_name": metadata.get("command_name"),
            }
            # Prefer arguments_hash so same-shape/different-value calls
            # (get_pr(123) vs get_pr(124)) do not share a signature.
            # Legacy rows without a hash fall back to the redacted arguments
            # value so they do not all collapse onto one summary-only key.
            arguments_hash = metadata.get("arguments_hash")
            if arguments_hash is not None:
                signature_payload["arguments_hash"] = arguments_hash
            elif "arguments" in metadata:
                signature_payload["arguments"] = metadata.get("arguments")
            signatures.append(
                json.dumps(
                    signature_payload,
                    sort_keys=True,
                    default=str,
                )
            )
            timestamps.append(activity.timestamp)
        return self._dedupe_rapid_duplicate_signatures(signatures, timestamps)

    @staticmethod
    def _dedupe_rapid_duplicate_signatures(
        signatures: list[str],
        timestamps: list[datetime],
        *,
        max_delta_seconds: float = MCP_TOOL_LOOP_DUPLICATE_WINDOW_SECONDS,
    ) -> list[str]:
        """Drop paired duplicate signatures that arrive within a short window."""
        if not signatures:
            return []

        deduped_signatures: list[str] = [signatures[0]]
        last_kept_timestamp = timestamps[0] if timestamps else None
        for signature, timestamp in zip(signatures[1:], timestamps[1:], strict=False):
            if (
                signature == deduped_signatures[-1]
                and last_kept_timestamp is not None
                and timestamp is not None
                and abs((timestamp - last_kept_timestamp).total_seconds())
                <= max_delta_seconds
            ):
                continue
            deduped_signatures.append(signature)
            last_kept_timestamp = timestamp
        return deduped_signatures

    @staticmethod
    def _detect_repeated_tool_cycle(signatures: list[str]) -> Optional[Dict[str, Any]]:
        """Detect tight loops where the same tool+arguments repeat without progress.

        Legitimate flows (for example PR review) may call the same tool name several
        times with different arguments. Only identical consecutive signatures count
        toward a loop after rapid duplicate invocations are deduplicated.
        """
        if len(signatures) < MCP_TOOL_LOOP_MIN_REPETITIONS:
            return None

        for pattern_length in range(1, MCP_TOOL_LOOP_PATTERN_MAX_LENGTH + 1):
            repetitions = (
                MCP_TOOL_LOOP_SINGLE_CALL_REPETITIONS
                if pattern_length == 1
                else MCP_TOOL_LOOP_MIN_REPETITIONS
            )
            window_size = pattern_length * repetitions
            if len(signatures) < window_size:
                continue

            tail = signatures[-window_size:]
            pattern = tail[:pattern_length]
            if all(
                tail[index * pattern_length : (index + 1) * pattern_length] == pattern
                for index in range(repetitions)
            ):
                # The threshold proves a loop; report the whole observed streak.
                while len(signatures) >= (repetitions + 1) * pattern_length:
                    start = len(signatures) - (repetitions + 1) * pattern_length
                    if signatures[start : start + pattern_length] != pattern:
                        break
                    repetitions += 1
                decoded_pattern = [json.loads(item) for item in pattern]
                return {
                    "pattern_length": pattern_length,
                    "repetitions": repetitions,
                    "pattern": decoded_pattern,
                }

        return None

    async def _sync_runtime_tool_activity_metrics(self) -> Optional[Dict[str, Any]]:
        """Sync persisted MCP activity into live metrics and detect tight loops."""
        persisted_tool_calls = self._get_runtime_tool_activity_count()
        recent_signatures = self._get_recent_runtime_tool_activity_signatures()
        # Both reads are materialized into plain values above. End the
        # transaction before any await: this runs on every monitor poll, and
        # a session left idle in transaction across the publish, the k8s
        # status call and the poll sleep keeps an AccessShareLock on
        # flow_execution and runtime_session_activity, which makes schema
        # migrations time out on lock_timeout (see release_transaction).
        self._end_read_transaction()
        if persisted_tool_calls > self.tool_calls_count:
            self.tool_calls_count = persisted_tool_calls
            logger.info(
                f"Persisted tool call count detected (total: {self.tool_calls_count})"
            )
            await self._publish_update(
                "tool_calls_update",
                {
                    "tool_calls": self.tool_calls_count,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
            await self._persist_live_metrics()

        return self._detect_repeated_tool_cycle(recent_signatures)

    async def _listen_for_commands(self):
        """
        Subscribe to NATS commands for user intervention.

        Listens on subject: flow-commands.{execution_id}
        """
        if not self.nats_client or not self.nats_client.is_connected:
            logger.warning("NATS not connected, cannot listen for commands")
            return

        command_subject = f"flow-commands.{self.execution_log.id}"

        try:

            async def command_handler(msg):
                try:
                    command_data = json.loads(msg.data.decode())
                    command_type = command_data.get("command")

                    logger.info(
                        f"Received command: {command_type} for execution {self.execution_log.id}"
                    )

                    if command_type == "stop":
                        logger.info("User requested stop")
                        self._stop_requested.set()
                    elif command_type == "send_message":
                        message = command_data.get("message", "")
                        logger.info("User message received: chars=%s", len(message))
                        await self._user_messages.put(message)
                    elif command_type == "pause":
                        logger.info("User requested pause (not yet implemented)")
                        # TODO: Implement pause functionality
                    else:
                        logger.warning(f"Unknown command type: {command_type}")

                except Exception as e:
                    logger.error(f"Error handling command: {type(e).__name__}")

            # Subscribe to commands
            self._command_subscription = await self.nats_client.subscribe(
                command_subject, cb=command_handler
            )
            logger.info(f"Listening for commands on {command_subject}")

        except Exception as e:
            logger.error(f"Failed to setup command subscription: {type(e).__name__}")

    async def _cleanup_monitoring(self):
        """Cleanup monitoring resources (log streaming, command subscription)."""
        # Wait for log streaming task to complete naturally with a timeout
        # This ensures buffered logs are fully streamed before cleanup
        if self._log_streaming_task and not self._log_streaming_task.done():
            try:
                # Give the log streaming task time to finish naturally
                # (container may have buffered logs to yield)
                await asyncio.wait_for(self._log_streaming_task, timeout=30.0)
                logger.info("Log streaming task completed successfully")
            except asyncio.TimeoutError:
                logger.warning(
                    "Log streaming task did not complete within timeout, cancelling"
                )
                self._log_streaming_task.cancel()
                try:
                    await self._log_streaming_task
                except asyncio.CancelledError:
                    # Expected after cancelling the log streaming task on timeout.
                    pass
            except asyncio.CancelledError:
                # Suppress cancellation of the log task only, never a drain
                # or a lost execution claim on the monitor itself.
                owner = asyncio.current_task()
                if owner is not None and owner.cancelling():
                    raise
            except Exception as e:
                logger.warning(
                    f"Error waiting for log streaming task: {type(e).__name__}"
                )

        # Unsubscribe from commands
        if self._command_subscription:
            try:
                await self._command_subscription.unsubscribe()
            except Exception as e:
                logger.error(f"Error unsubscribing from commands: {type(e).__name__}")

    def _check_launch_claim(self) -> None:
        """Fence a delayed launch if a peer owns the execution after a DB outage."""
        if self._orchestrator_worker_id and not crud_flow_execution.touch_heartbeat(
            self.db,
            execution_id=self.execution_log.id,
            worker_id=self._orchestrator_worker_id,
        ):
            raise asyncio.CancelledError("Execution lease changed during launch")
        if crud_flow_execution.get_stop_request(
            self.db, execution_id=self.execution_log.id
        ):
            raise ExecutionStoppedError("Execution was stopped during launch")
        self._end_read_transaction()

    async def _record_pull_progress(self, seconds: int) -> None:
        """Store and stream cold-start progress to the execution log."""
        payload = {"line": f"Pulling agent image ({seconds}s elapsed)"}
        row = crud_flow_execution_log.append_log(
            self.db,
            str(self.execution_log.id),
            {"type": "agent_log_line", "payload": payload},
        )
        await self._publish_update("agent_log_line", payload, stored_log_id=str(row.id))
        self._end_read_transaction()

    async def _start_agent_session(
        self, execution_context: Dict[str, Any]
    ) -> tuple[str, Any]:
        """
        Launch an agent session via Agent Execution Infrastructure.

        Args:
            execution_context: Context for agent execution

        Returns:
            Tuple of (agent_session_reference, agent_executor)
            - agent_session_reference: Reference to the agent session (container ID, job ID, etc.)
            - agent_executor: The agent executor instance (caller must clean up)
        """
        from preloop.agents.codex import CodexAgent
        from preloop.services.flow_review_privacy import (
            check_review_route,
            validate_gateway_context,
        )

        strict_route = check_review_route(
            self.flow, self.trigger_event_data or {}, self.ai_model
        )
        if strict_route:
            validate_gateway_context(execution_context)
        agent_type = execution_context["agent_type"]
        agent_config = execution_context["agent_config"]

        logger.info(f"Starting {agent_type} agent session")

        agent_executor = None
        try:
            agent_executor = create_executor_for_execution(
                agent_type,
                agent_config,
                flow=self.flow,
                execution=self.execution_log,
                db=self.db,
                execution_context=execution_context,
            )

            if strict_route and not isinstance(agent_executor, CodexAgent):
                raise ValueError("Strict review privacy requires the hosted executor.")

            from preloop.services.execution_monitor_config import monitor_config

            handoff = {}
            if isinstance(self.execution_log, models.FlowExecution):
                self._monitor_budget = self._execution_timeout_budget()
                handoff = {
                    "monitor_config": monitor_config(
                        self, hosted=isinstance(agent_executor, ContainerAgentExecutor)
                    ),
                    "worker_id": self._orchestrator_worker_id,
                }

            # Admission and account activation share a row lock. If activation
            # wins, do not launch. If launch wins, activation persists stop intent.
            if not crud_flow_execution.admit_runtime_start(
                self.db,
                execution_id=self.execution_log.id,
                **handoff,
            ):
                crud_flow_execution.cancel_unstarted_stop(
                    self.db, execution_id=self.execution_log.id
                )
                stop_request = crud_flow_execution.get_stop_request(
                    self.db, execution_id=self.execution_log.id
                )
                stored_status = crud_flow_execution.current_status(
                    self.db, execution_id=self.execution_log.id
                )
                halted = (
                    stop_request is None
                    or stop_request.get("source")
                    == crud_flow_execution.STOP_SOURCE_ACCOUNT_HALT
                ) and (
                    stop_request is not None
                    or str(stored_status or "").upper()
                    not in crud_flow_execution.TERMINAL_EXECUTION_STATUSES
                )
                if not halted:
                    # Stopped (or otherwise ended) while it was being
                    # prepared: the stop path owns the row.
                    raise ExecutionStoppedError(
                        f"Execution {self.execution_log.id} was stopped before "
                        "its runtime was admitted"
                    )
                from preloop.services.kill_switch import FlowHaltActiveError

                raise FlowHaltActiveError("Account kill switch prevented agent launch")
            from preloop.agents.agent_control import AgentControlExecutor
            from preloop.agents.remote_runner import RemoteRunnerExecutor
            from preloop.services.checkpoint_runtime import checkpoint_context
            from preloop.services.read_only_review import state_review_deadline

            prompt_before_admission = execution_context.get("prompt")

            # Private state stays on its owning host. Persistent Agent Control
            # targets already have a workspace; do not mint hosted artifacts.
            execution_context["checkpoint_env"] = (
                {}
                if isinstance(
                    agent_executor, (RemoteRunnerExecutor, AgentControlExecutor)
                )
                else checkpoint_context(self.db, execution_context)
            )
            if execution_context.get("park_checkpoint_missing") is True:
                self._state_missing_park_checkpoint(execution_context)
            from preloop.services.flow_conversations import runtime_environment

            execution_context["conversation_env"] = runtime_environment(
                self.db, execution_context
            )
            if "evidence_env" not in execution_context:
                from preloop.services.checkpoint_runtime import (
                    evidence_transport_env,
                )

                try:
                    execution_context["evidence_env"] = evidence_transport_env(
                        execution_context
                    )
                except (KeyError, TypeError, ValueError):
                    execution_context["evidence_env"] = {}

            # Runtime-side backstop for the execution's deadline (admission
            # just fixed its anchor): a Kubernetes Job gets
            # activeDeadlineSeconds from this. Docker containers and private
            # runners have no equivalent here and rely on the monitor.
            # Best effort: a backstop that cannot be computed never blocks
            # the launch; the monitor still enforces the deadline.
            # The confirmation nudge re-enters this method on the same
            # orchestrator, so the cached deadline is still the main run's.
            # Its Job uses the nudge timeout plus grace. The main deadline
            # would cut a longer nudge short.
            try:
                if execution_context.get("confirmation_nudge") is True:
                    nudge_timeout = confirmation_nudge_timeout_seconds()
                    backstop = nudge_timeout + RUNTIME_DEADLINE_GRACE_SECONDS
                else:
                    run_deadline = self._execution_deadline(
                        self._execution_timeout_budget()
                    )
                    remaining = run_deadline.remaining_seconds()
                    backstop = remaining + RUNTIME_DEADLINE_GRACE_SECONDS
                    execution_context[RUN_DEADLINE_EPOCH_CONTEXT_KEY] = int(
                        time.time() + remaining
                    )
                    # A bound review is told the limit the monitor enforces.
                    state_review_deadline(
                        execution_context,
                        run_deadline.budget_seconds,
                        run_deadline.deadline,
                    )
                execution_context[RUNTIME_DEADLINE_CONTEXT_KEY] = backstop
            except Exception:
                logger.warning("Could not compute the runtime deadline backstop")
            # Never leave the placeholder: without a computable deadline the
            # reviewer still gets the guidance, with no time stated.
            state_review_deadline(execution_context, None, None)
            stated_prompt = execution_context.get("prompt")
            if stated_prompt != prompt_before_admission:
                # A queued private-runner job is leased later from the stored
                # prompt. Store the one stated at admission, so the limit it
                # names is the enforced one however late the lease is, and a
                # retry, which reuses this context, changes nothing.
                try:
                    await self._update_execution_log(
                        resolved_input_prompt=stated_prompt
                    )
                except Exception:
                    logger.warning("Could not store the prompt stated at admission")

            if not isinstance(
                agent_executor, (RemoteRunnerExecutor, AgentControlExecutor)
            ):
                self._refuse_hosted_approval_gap(execution_context)
                self._refuse_invalid_hook_binding(execution_context)

            if isinstance(agent_executor, ContainerAgentExecutor):
                launch = agent_executor.launch_name(execution_context)
                prior = self.execution_log.runtime_launch_name
                if prior and prior != launch:
                    await agent_executor.find_launch(
                        prior,
                        execution_id=str(self.execution_log.id),
                        flow_id=str(self.flow_id),
                        require_finished=True,
                    )
                self._record_runtime_attempt(launch_name=launch)
                agent_executor.launch_is_first = prior != launch
                agent_executor.pull_progress = self._record_pull_progress
                agent_executor.check_launch_claim = self._check_launch_claim

            # Start the agent
            session_reference = await agent_executor.start(execution_context)

            logger.info(f"Agent session started: {session_reference}")
            # Return both session reference and executor (caller is responsible for cleanup)
            return session_reference, agent_executor

        except Exception as e:
            logger.error(f"Failed to start {agent_type} agent: {type(e).__name__}")
            # Cleanup agent executor on failure
            if agent_executor:
                try:
                    await agent_executor.cleanup()
                except Exception as cleanup_error:
                    logger.warning(
                        f"Error during agent cleanup after failure: {type(cleanup_error).__name__}"
                    )
            raise

    def _resolve_workspace_restore_archive(self) -> Optional[bytes]:
        """Load the workspace snapshot of the execution this run resumes.

        Returns None when this is not a correlated resume, when the prior
        execution kept no snapshot (too large, or already reaped by the
        janitor), or when the lookup fails. In every one of those cases the
        runner falls back to the normal git clone.
        """
        resume = (self.trigger_event_data or {}).get("_resume")
        if not isinstance(resume, dict):
            return None
        prior_id = resume.get("execution_id")
        if not prior_id:
            return None
        try:
            prior = crud_flow_execution.get(db=self.db, id=prior_id)
        except Exception as e:
            logger.warning(
                f"Could not load prior execution {prior_id} for workspace restore: {type(e).__name__}"
            )
            return None
        if prior is None:
            return None
        if getattr(prior, "flow_id", None) != getattr(self.flow, "id", None):
            logger.warning(
                "Refusing workspace restore from execution %s: flow mismatch",
                prior_id,
            )
            return None
        snapshot = getattr(prior, "workspace_snapshot", None)
        if not snapshot:
            logger.info(
                "No workspace snapshot stored for prior execution %s; "
                "resume will re-clone",
                prior_id,
            )
            return None
        logger.info(
            "Restoring workspace snapshot from execution %s (%d bytes)",
            prior_id,
            len(snapshot),
        )
        return bytes(snapshot)

    def _needs_embedded_cli_session_archive(self) -> bool:
        """True when the runner cannot unpack the pack via volume restore.

        Hosted Docker ``put_archive``s the workspace snapshot before start, so
        ``.preloop-agent-session`` is already on disk. Kubernetes emptyDir
        cannot be seeded pre-start and needs the pack embedded in the script.
        """
        return detect_kubernetes_environment()

    def _resolve_cli_session_restore_archive(self) -> Optional[bytes]:
        """Extract the prior execution's packed CLI session from its snapshot.

        Returns a tar.gz of the ``.preloop-agent-session`` subtree (or None)
        for runs started from a PR comment on an execution that recorded a
        native CLI session. Built only for runners that cannot seed the
        filesystem pre-start (Kubernetes). Hosted Docker already unpacks the
        pack via workspace volume restore, so scanning the snapshot there is
        skipped.
        """
        if not self._needs_embedded_cli_session_archive():
            return None
        resume = (self.trigger_event_data or {}).get("_resume")
        if not isinstance(resume, dict):
            return None
        if not isinstance(resume.get("cli_session"), dict):
            return None
        prior_id = resume.get("execution_id")
        if not prior_id:
            return None
        try:
            prior = crud_flow_execution.get(db=self.db, id=prior_id)
        except Exception as e:
            logger.warning(
                f"Could not load prior execution {prior_id} for CLI session restore: {type(e).__name__}"
            )
            return None
        if prior is None:
            return None
        if getattr(prior, "flow_id", None) != getattr(self.flow, "id", None):
            logger.warning(
                "Refusing CLI session restore from execution %s: flow mismatch",
                prior_id,
            )
            return None
        snapshot = getattr(prior, "workspace_snapshot", None)
        if not snapshot:
            logger.info(
                "No workspace snapshot stored for prior execution %s; "
                "CLI session cannot be restored",
                prior_id,
            )
            return None
        archive = extract_session_pack(bytes(snapshot))
        if archive is None:
            logger.info(
                "Prior execution %s carries no usable CLI session pack",
                prior_id,
            )
            return None
        logger.info(
            "Extracted CLI session pack from execution %s (%d bytes)",
            prior_id,
            len(archive),
        )
        return archive

    def _native_candidate_valid(self, document: Any) -> bool:
        """Validate a native candidate against the schema and bound review facts."""
        from preloop.services.flow_result_schema import (
            flow_result_schema,
            validate_result_document,
        )
        from preloop.services import review_integrity
        from preloop.services.review_diff import review_diff_identity
        from preloop.models.crud.execution_tool_evidence import inspection_summary
        from types import SimpleNamespace

        if not isinstance(document, dict):
            return False
        schema = flow_result_schema(getattr(self, "flow", None))
        if not schema or not validate_result_document(document, schema)["valid"]:
            return False
        execution = getattr(self, "execution_log", None)
        if not review_integrity.applies(self.flow, execution):
            return True
        receipt = getattr(self, "_startup_receipt", None)
        diff = review_diff_identity(
            SimpleNamespace(
                startup_receipt=receipt
                if isinstance(receipt, dict)
                else getattr(execution, "startup_receipt", None),
                ci_review_binding=execution.ci_review_binding,
            )
        )
        try:
            inspection = inspection_summary(
                self.db,
                execution_id=execution.id,
                binding=execution.ci_review_binding,
                diff=diff,
                root=review_integrity.inspection_root(
                    self.flow, execution.ci_review_binding
                ),
            )
        except Exception:
            self.db.rollback()
            logger.warning("Could not verify native review candidate inspection")
            return False
        from preloop.services.review_finalization import evaluate_review_document

        outcome = evaluate_review_document(
            self.flow,
            document,
            binding=execution.ci_review_binding,
            diff=diff,
            inspection=inspection,
            execution=execution,
            db=self.db,
        )
        return outcome["integrity"]["status"] == review_integrity.STATUS_VERIFIED

    def _record_stop_before_exit(
        self, agent_executor: Any, error_message: str, category: str
    ) -> None:
        """Write why the controller stops a run before its runner reports exit.

        A runner answers a halt with ``STOPPED`` plus the agent's document. If
        that arrived on a live row it would become the outcome, and the reason
        for the stop would be lost. A native-result review may still be
        accepted after a loop, so its row stays open.

        Args:
            agent_executor: The executor of this run.
            error_message: Why the run is being stopped.
            category: The failure category for that reason.
        """
        if (
            getattr(agent_executor, "reports_result_on_exit", False) is not True
            or getattr(self, "_native_result_effective", False) is True
            or getattr(self, "execution_log", None) is None
        ):
            return
        crud_flow_execution.record_controller_failure(
            self.db,
            execution_id=self.execution_log.id,
            error_message=error_message,
            failure_category=category,
        )

    def _usable_native_review(self, document: Any) -> bool:
        """Allow a completed native review to survive a subsequent tool loop."""
        from preloop.services import review_integrity

        return (
            getattr(self, "_native_result_effective", False) is True
            and review_integrity.applies(
                getattr(self, "flow", None), getattr(self, "execution_log", None)
            )
            and _result_artifact_confirmation(document) != "failure"
            and self._native_candidate_valid(document)
        )

    def _select_native_result_candidate(self, document: Any) -> Any:
        """Prefer a usable native answer; otherwise use a verified file result.

        Explicit native failure reports remain authoritative. If neither
        candidate validates, retain the native answer (or file when absent)
        for ordinary schema/integrity diagnostics. Arrival order is irrelevant.
        """
        from preloop.services.native_result import NATIVE_CANDIDATES_KEY
        from preloop.services.review_finalization import select_native_candidate
        from preloop.services.flow_result_schema import (
            flow_result_schema,
            validate_result_document,
        )

        if (
            isinstance(document, dict)
            and NATIVE_CANDIDATES_KEY in document
            and (getattr(self, "_native_result_effective", None) is None)
        ):
            self._restore_native_result()
        candidates = (
            document.get(NATIVE_CANDIDATES_KEY) if isinstance(document, dict) else None
        )
        candidates = candidates if isinstance(candidates, dict) else {}
        native, file_result = candidates.get("native"), candidates.get("file")
        enabled = getattr(self, "_native_result_effective", False) is True
        schema = flow_result_schema(getattr(self, "flow", None))
        native_failure_valid = bool(
            enabled
            and schema
            and isinstance(native, dict)
            and validate_result_document(native, schema)["valid"]
            and _result_artifact_confirmation(native) == "failure"
        )
        native_valid = bool(
            enabled
            and candidates
            and not native_failure_valid
            and self._native_candidate_valid(native)
        )
        file_valid = bool(
            enabled
            and candidates
            and not native_failure_valid
            and not native_valid
            and self._native_candidate_valid(file_result)
        )
        selected = select_native_candidate(
            document,
            enabled=enabled,
            native_valid=native_valid,
            file_valid=file_valid,
            native_failure_valid=native_failure_valid,
        )
        self._native_answer_error = selected.error
        self._native_answer_unwrapped = selected.unwrapped
        logger_ = getattr(self, "execution_logger", None)
        if logger_ is not None:
            if selected.error == "selection_unavailable":
                logger_.log_milestone("native_result_selection_unavailable", {})
            elif selected.unwrapped:
                logger_.log_milestone(
                    "native_answer_unwrapped", {"wrapper": selected.unwrapped}
                )
        return selected.document

    async def _capture_result_artifact(
        self,
        agent_executor: Any,
        session_reference: str,
        *,
        timeout_seconds: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Capture the agent's structured result artifact, if any.

        Eval/observe flows write ``/workspace/result.json`` as their final
        report; executors that support first-class capture expose
        ``get_result_artifact``. Best-effort: a missing artifact or an
        executor without support simply yields None.

        Also captures the evidence pack (``/workspace/evidence`` as tar.gz
        bytes) as a side effect, stashed on ``self._evidence_archive`` for
        persistence at finalize time. It must happen here because both
        artifacts are only readable before the executor is cleaned up, and
        this method is called on every terminal path.

        Timeout cleanup supplies ``timeout_seconds`` to bound transfers and
        prioritize result.json over bulk captures. An already read result is
        retained and validated even when a later transfer exceeds that bound.
        """
        from preloop.services.flow_artifacts import (
            extract_result_json,
            sanitize_captured_result,
        )

        artifact: Optional[Dict[str, Any]] = None
        persisted: Optional[Dict[str, Any]] = None

        def accept(document: Any) -> None:
            nonlocal artifact, persisted
            document = self._select_native_result_candidate(document)
            artifact = sanitize_captured_result(document)
            if artifact is None:
                return
            if getattr(self, "_read_only_admitted_commit", None):
                from preloop.services.read_only_review import HOST_READ_ONLY_RESULT_KEY

                artifact.pop(HOST_READ_ONLY_RESULT_KEY, None)
            persisted = self._persist_cra_result_boundary(
                artifact, session_reference=session_reference
            )
            previous_validation = getattr(self, "_captured_validation", None)
            self._check_result_schema(artifact)
            if (
                isinstance(previous_validation, dict)
                and previous_validation.get("valid") is True
                and isinstance(self._result_schema_validation, dict)
                and self._result_schema_validation.get("valid") is False
            ):
                # A later failure envelope cannot replace completed findings.
                persisted = self._captured_result
                self._result_schema_validation = previous_validation
                self._record_post_result_failure("finalization")
                return
            if persisted is not None:
                self._store_captured_result(persisted)

        async def collect() -> None:
            getter = getattr(agent_executor, "get_result_artifact", None)
            if callable(getter):
                try:
                    captured = await getter(session_reference)
                except Exception:
                    self._record_post_result_failure("artifact_capture")
                    logger.warning("Failed to read result artifact")
                else:
                    # Commit before any bulk transfer, checkpoint or cleanup.
                    accept(captured)
            try:
                await self._capture_evidence_archive(agent_executor, session_reference)
            except Exception:
                if getattr(self, "db", None) is not None:
                    self.db.rollback()
                self._record_post_result_failure("artifact_capture")
                raise
            receipt = getattr(self, "_evidence_receipt", None)
            if isinstance(receipt, dict) and receipt.get("status") == "failed":
                error = receipt.get("error")
                self._record_post_result_failure(
                    "artifact_quota"
                    if isinstance(error, str) and "artifact_quota_exceeded" in error
                    else "artifact_capture"
                )
            if persisted is None:
                archive = await self._evidence_bytes_for_result_extract()
                if archive:
                    accept(extract_result_json(archive))
            try:
                await self._capture_workspace_snapshot(
                    agent_executor, session_reference
                )
            except Exception:
                if getattr(self, "db", None) is not None:
                    self.db.rollback()
                self._record_post_result_failure("checkpoint_upload")
                raise

        try:
            if timeout_seconds is None:
                await collect()
            else:
                await asyncio.wait_for(collect(), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            self._record_post_result_failure("artifact_capture")
            if timeout_seconds is None:
                raise
            logger.warning("Artifact capture exceeded cleanup bound")
        except Exception:
            if timeout_seconds is None:
                raise
            logger.warning("Timed-out execution artifact capture failed")
        # Cancellation and storage failures propagate. A completed durable
        # write nevertheless remains readable after the controller recovers.
        if persisted is None:
            validation = getattr(self, "_result_schema_validation", None)
            if isinstance(validation, dict) and validation.get("valid") is True:
                persisted = getattr(self, "_captured_result", None)
            if persisted is None:
                self._check_result_schema(None)
        return persisted

    def _record_published_destination(self, publication: dict[str, Any]) -> None:
        """Record only a publisher response obtained by the controller."""
        from preloop.services.execution_definition import published_destination

        destination = published_destination(publication)
        if destination:
            self._record_completion(published_pull_request=destination)

    def _record_completion(self, **facts: Any) -> None:
        """Persist controller facts without changing execution outcome."""
        if getattr(self, "execution_log", None) is None:
            return
        try:
            crud_flow_execution.record_completion_evidence(
                self.db, execution_id=self.execution_log.id, facts=facts
            )
        except Exception:
            self.db.rollback()
            logger.warning("Could not store completion evidence")

    def _store_captured_result(self, document: Dict[str, Any]) -> None:
        """Commit a captured document before optional transfers and publication."""
        from preloop.services.native_result import resolve_native_result

        self._captured_result = document
        self._captured_validation = getattr(self, "_result_schema_validation", None)
        if getattr(self, "execution_log", None) is None:
            return
        native = getattr(self, "_native_result_effective", None)
        if native is None:
            native, _ = resolve_native_result(getattr(self, "flow", None))
        try:
            crud_flow_execution.record_completion_evidence(
                self.db,
                execution_id=self.execution_log.id,
                facts={
                    "capture_state": "captured",
                    "result_source": "native_structured_result" if native else "file",
                    "result_captured_at": datetime.now(timezone.utc).isoformat(),
                    **(
                        {"answer_unwrapped": unwrapped}
                        if (
                            unwrapped := getattr(self, "_native_answer_unwrapped", None)
                        )
                        else {}
                    ),
                },
                result=document,
                validation=getattr(self, "_result_schema_validation", None),
            )
        except Exception:
            # Keep the in-memory document for the terminal write to retry.
            self.db.rollback()
            logger.warning("Could not persist captured result before finalization")

    def _record_post_result_failure(self, failure: str) -> None:
        """Name a later failure without copying exception text or losing a result."""
        from preloop.services.review_completion_evidence import POST_RESULT_FAILURES

        if failure not in POST_RESULT_FAILURES:
            raise ValueError("Unsupported post-result failure")
        result = getattr(self, "_captured_result", None)
        if result is None:
            result = getattr(getattr(self, "execution_log", None), "result", None)
        from preloop.models.crud.flow_execution import ARTIFACT_TRANSFER_FAILURES

        if failure in ARTIFACT_TRANSFER_FAILURES or isinstance(result, dict):
            self._record_completion(post_result_failures=[failure])

    def _persist_merged_artifact(
        self,
        artifact: Optional[Dict[str, Any]],
        session_reference: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Re-run the capture checks on a document assembled after capture.

        The confirmation round can complete result.json after the first
        capture. The stored document and its result schema outcome must
        describe the same document, so both checks run again here.
        """
        if isinstance(artifact, dict) and getattr(
            self, "_read_only_admitted_commit", None
        ):
            from preloop.services.read_only_review import HOST_READ_ONLY_RESULT_KEY

            artifact = {
                key: value
                for key, value in artifact.items()
                if key != HOST_READ_ONLY_RESULT_KEY
            }
        persisted = self._persist_cra_result_boundary(
            artifact, session_reference=session_reference
        )
        self._check_result_schema(artifact)
        if persisted is not None:
            self._store_captured_result(persisted)
        return persisted

    def _check_result_schema(self, document: Optional[Dict[str, Any]]) -> None:
        """Validate the captured result against the flow's schema (#868).

        Stores the outcome on ``self._result_schema_validation`` for the
        finalize step, which turns a SUCCEEDED run with an invalid document
        into FAILED. A flow without a schema (or with the check off) stores
        None, so nothing changes for it. A document the CRA validator claimed
        is exempt: that validator already ran and owns the outcome.
        """
        from preloop.services.flow_result_schema import (
            NATIVE_ANSWER_NOT_JSON,
            NATIVE_ANSWER_NOT_OBJECT,
            NO_NATIVE_ANSWER,
            NO_RESULT_CAPTURED,
            flow_result_schema,
            validate_result_document,
        )

        self._result_schema_validation = None
        schema = flow_result_schema(getattr(self, "flow", None))
        if schema is None:
            return
        decision = getattr(self, "_cra_persist_decision", None)
        validation = getattr(decision, "validation", None)
        if validation is not None and not getattr(validation, "skipped", True):
            return
        missing = NO_RESULT_CAPTURED
        if getattr(self, "_native_answer_error", None) == "selection_unavailable":
            from preloop.services.flow_result_schema import (
                NATIVE_SELECTION_UNAVAILABLE,
            )

            missing = NATIVE_SELECTION_UNAVAILABLE
        elif getattr(self, "_native_result_effective", False) is True:
            # A native-result run is asked for a final answer, not a file.
            missing = {
                "not_json": NATIVE_ANSWER_NOT_JSON,
                "not_object": NATIVE_ANSWER_NOT_OBJECT,
            }.get(str(getattr(self, "_native_answer_error", None)), NO_NATIVE_ANSWER)
        outcome = validate_result_document(document, schema, missing_message=missing)
        self._result_schema_validation = outcome
        logger_ = getattr(self, "execution_logger", None)
        if logger_ is not None:
            logger_.log_milestone(
                "result_schema_checked",
                {
                    "valid": outcome["valid"],
                    "error_count": outcome["error_count"],
                    "errors": outcome["errors"][:3],
                },
            )

    def _apply_result_schema_gate(
        self, final_status: str, agent_result: Dict[str, Any]
    ) -> tuple[str, Dict[str, Any]]:
        """Fail a SUCCEEDED run whose result does not match the flow schema.

        Success means a recognised status or verdict AND, when the flow sets
        a schema, a conforming document. Any other status is left alone: the
        run already did not succeed, and its own category is the better one.
        """
        from preloop.services.flow_result_schema import schema_failure_message

        self._name_failed_model_request(final_status, agent_result)
        validation = getattr(self, "_result_schema_validation", None)
        if (
            final_status != "SUCCEEDED"
            or not isinstance(validation, dict)
            or validation.get("valid") is not False
        ):
            return final_status, agent_result
        message = schema_failure_message(validation)
        self.execution_logger.log_milestone(
            "result_schema_invalid",
            {
                "error_count": validation.get("error_count"),
                "errors": (validation.get("errors") or [])[:3],
            },
        )
        return "FAILED", {
            **agent_result,
            "status": "FAILED",
            "error_message": message,
            "failure_category": FAILURE_CATEGORY_RESULT_SCHEMA_INVALID,
        }

    def _name_failed_model_request(
        self, final_status: str, agent_result: Dict[str, Any]
    ) -> None:
        """Say that the model request failed when that is why no answer exists.

        A native-result run whose provider rejected the request never gets a
        final answer. The recorded validation then read "No result.json was
        captured", which a user takes for a mistake in their flow. The
        outcome stays invalid; only its message names the cause and points
        at the provider error the execution already carries.

        Args:
            final_status: Status about to be written.
            agent_result: The monitored attempt's result.
        """
        from preloop.services.flow_failure_category import (
            FAILURE_CATEGORY_MODEL_AUTH,
            FAILURE_CATEGORY_MODEL_CONFIG,
            FAILURE_CATEGORY_MODEL_QUOTA,
            FAILURE_CATEGORY_MODEL_TRANSIENT,
            FAILURE_CATEGORY_PROVIDER_BILLING,
            FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE,
        )
        from preloop.services.flow_result_schema import (
            MODEL_REQUEST_FAILED,
            NO_NATIVE_ANSWER,
        )

        validation = getattr(self, "_result_schema_validation", None)
        if (
            final_status != "FAILED"
            or getattr(self, "_native_result_effective", False) is not True
            or not isinstance(validation, dict)
            or validation.get("errors") != [{"path": "$", "message": NO_NATIVE_ANSWER}]
        ):
            return
        category = derive_failure_category(
            status=final_status,
            error_message=agent_result.get("error_message"),
            explicit_category=agent_result.get("failure_category"),
            failure_analysis=agent_result.get("failure_analysis"),
        )
        if category not in {
            FAILURE_CATEGORY_MODEL_AUTH,
            FAILURE_CATEGORY_MODEL_CONFIG,
            FAILURE_CATEGORY_MODEL_QUOTA,
            FAILURE_CATEGORY_MODEL_TRANSIENT,
            FAILURE_CATEGORY_PROVIDER_BILLING,
            FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE,
        }:
            return
        self._result_schema_validation = {
            **validation,
            "errors": [{"path": "$", "message": MODEL_REQUEST_FAILED}],
        }

    def _apply_review_integrity_gate(
        self, final_status: str, agent_result: Dict[str, Any], merged_result: Any
    ) -> tuple[str, Dict[str, Any], Any]:
        """Fail a read-only review whose result does not review this change.

        Runs only for a restricted-CI read-only review that would otherwise
        succeed. The result must name the admitted revision wherever it names
        one, and the run must have inspected the repository (see
        :mod:`preloop.services.review_integrity`). A rejected run keeps its
        document; ``result._review_integrity`` records why, without values.

        Args:
            final_status: Status about to be written.
            agent_result: The monitored attempt's result.
            merged_result: The document about to be stored.

        Returns:
            The possibly overridden status, attempt result and document.
        """
        from preloop.services import review_integrity

        execution = getattr(self, "execution_log", None)
        flow = getattr(self, "flow", None)
        early_native_answer = (
            getattr(self, "_native_result_effective", False) is True
            and final_status == "FAILED"
            and agent_result.get("failure_category")
            in {
                "no_confirmation",
                "result_schema_invalid",
            }
        )
        if (
            (final_status != "SUCCEEDED" and not early_native_answer)
            or execution is None
            or not review_integrity.applies(flow, execution)
        ):
            return final_status, agent_result, merged_result
        from types import SimpleNamespace

        from preloop.models.crud.execution_tool_evidence import inspection_summary
        from preloop.services.review_diff import review_diff_identity

        receipt = getattr(self, "_startup_receipt", None)
        diff = review_diff_identity(
            SimpleNamespace(
                startup_receipt=receipt
                if isinstance(receipt, dict)
                else getattr(execution, "startup_receipt", None),
                ci_review_binding=execution.ci_review_binding,
            )
        )
        try:
            inspection = inspection_summary(
                self.db,
                execution_id=execution.id,
                binding=execution.ci_review_binding,
                diff=diff,
                root=review_integrity.inspection_root(
                    flow, execution.ci_review_binding
                ),
            )
        except Exception:
            self.db.rollback()
            logger.warning("Could not read tool evidence for the review floor")
            inspection = None
        if early_native_answer and (
            not review_integrity.inspection_required(flow)
            or (inspection or {}).get("diff_commands")
        ):
            return final_status, agent_result, merged_result
        from preloop.services.review_finalization import evaluate_review_document

        checked = evaluate_review_document(
            flow,
            None if early_native_answer else merged_result,
            binding=execution.ci_review_binding,
            diff=diff,
            inspection=inspection,
            execution=execution,
            db=self.db,
        )
        outcome = checked["integrity"]
        self._review_integrity = outcome
        self._record_completion(review_integrity=outcome)
        if outcome["status"] != review_integrity.STATUS_REJECTED:
            return final_status, agent_result, merged_result
        self.execution_logger.log_milestone(
            "review_integrity_rejected",
            {"category": outcome["category"], "reasons": outcome["reasons"]},
        )
        if isinstance(merged_result, dict):
            merged_result = {
                **merged_result,
                "_review_integrity": {
                    "status": outcome["status"],
                    "category": outcome["category"],
                    "reasons": outcome["reasons"],
                },
            }
        return (
            "FAILED",
            {
                **agent_result,
                "status": "FAILED",
                "error_message": review_integrity.failure_message(outcome),
                "failure_category": outcome["category"],
            },
            merged_result,
        )

    def _cra_prompt_text(self) -> Optional[str]:
        """Configured flow prompt used to detect an expected CRA result schema."""
        flow = getattr(self, "flow", None)
        template = getattr(flow, "prompt_template", None) if flow is not None else None
        if isinstance(template, str) and template.strip():
            return template
        execution_log = getattr(self, "execution_log", None)
        resolved = getattr(execution_log, "resolved_input_prompt", None)
        if isinstance(resolved, str) and resolved.strip():
            return resolved
        return None

    def _cra_execution_runner(
        self, session_reference: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Where this execution ran, derived from the row the same way the API does.

        The agent cannot know this, so the persist boundary stamps it into
        ``result.runner`` rather than storing the agent's null placeholder.
        Console reads treat a missing assignment as unknown. A live
        control-plane capture session that is not a private-runner lease is
        hosted, even when the row has not recorded that assignment yet.
        """
        from preloop.services.runner_service import derive_execution_runner

        execution = getattr(self, "execution_log", None)
        stored = (
            getattr(execution, "agent_session_reference", None)
            if execution is not None
            else None
        )
        if isinstance(stored, str) and stored.strip():
            reference: Optional[str] = stored
        elif isinstance(session_reference, str) and session_reference.strip():
            reference = session_reference
        else:
            reference = None
        return derive_execution_runner(
            runner_id=(
                getattr(execution, "runner_id", None) if execution is not None else None
            ),
            agent_session_reference=reference,
        )

    def _persist_cra_result_boundary(
        self,
        artifact: Optional[Dict[str, Any]],
        session_reference: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Validate CRA result.json after capture/sanitize."""
        from preloop.cra.persist import (
            apply_cra_persist_boundary,
            resolve_persist_authority,
        )

        execution = getattr(self, "execution_log", None)
        execution_id = getattr(execution, "id", None)
        prompt = self._cra_prompt_text()
        approvals, authority = resolve_persist_authority(
            artifact, getattr(self, "db", None), execution_id, prompt=prompt
        )
        decision = apply_cra_persist_boundary(
            artifact,
            prompt=prompt,
            trigger_payload=getattr(self, "trigger_event_data", None),
            platform_approvals=approvals,
            authority=authority,
            execution_runner=self._cra_execution_runner(session_reference),
        )
        self._cra_persist_decision = decision
        persisted = decision.artifact
        logger = getattr(self, "execution_logger", None)
        if isinstance(persisted, dict) and logger is not None:
            logger.log_milestone(
                "result_artifact_captured",
                {
                    "keys": sorted(persisted.keys())[:20],
                    "cra_invalid": decision.invalid,
                },
            )
        return persisted

    def _apply_cra_fail_closed(
        self, final_status: str, error_message: Optional[str]
    ) -> tuple[str, Optional[str]]:
        """Deny a successful release when CRA persist validation failed closed."""
        from preloop.cra.persist import apply_cra_fail_closed_completion

        if final_status in PARKED_STATUSES:
            # A parked run has not finished, so there is no release to deny.
            # The artifact captured at park time is a mid-flight snapshot;
            # the CRA verdict belongs to the resumed run that writes the real
            # one. Failing closed here would mark a live execution FAILED.
            return final_status, error_message
        decision = getattr(self, "_cra_persist_decision", None)
        if decision is None:
            return final_status, error_message
        return apply_cra_fail_closed_completion(final_status, error_message, decision)

    def _sync_evidence_artifact_identity(
        self, artifact_id: Any, archive: bytes | None = None
    ) -> None:
        """Drop cached pack bytes when the bound artifact identity changes."""
        new_id = str(artifact_id) if artifact_id is not None else None
        current = getattr(self, "_evidence_artifact_id", None)
        if new_id != current:
            self._evidence_archive = None
            self._evidence_artifact_id = new_id
        if archive is not None:
            self._evidence_archive = archive

    def _refresh_execution_for_evidence(self) -> Any:
        """Reload receipt/status committed by the runner completion handler."""
        execution = self.execution_log
        if execution is None:
            return None
        db = getattr(self, "db", None)
        refresh = getattr(db, "refresh", None)
        if callable(refresh):
            try:
                refresh(execution)
            except Exception as exc:
                # Keep the in-memory row. Refresh can fail on a detached or
                # already-expired identity; evidence bind then uses whatever
                # receipt that object still carries.
                logger.debug(
                    "Skipping execution refresh before evidence bind (%s)",
                    type(exc).__name__,
                )
        return execution

    def _terminal_bound_evidence_receipt(self) -> dict[str, Any] | None:
        """Trusted receipt written at completion; not agent JSON."""
        from preloop.services.flow_artifacts import execution_is_terminal

        execution = self._refresh_execution_for_evidence()
        if execution is None or not execution_is_terminal(execution):
            return None
        stored = getattr(execution, "evidence_receipt", None)
        if isinstance(stored, dict) and stored.get("status"):
            return stored
        return None

    async def _evidence_bytes_for_result_extract(self) -> Optional[bytes]:
        """Decrypt stored evidence once when result.json is only in the pack.

        Status polls never call this. Direct-path receipts stay metadata-only
        until the result getter misses and we need the packed JSON. Cached
        bytes are used only when they still match the bound artifact identity.
        """
        wanted = None
        bound = self._terminal_bound_evidence_receipt()
        receipt = (
            bound
            if isinstance(bound, dict)
            else (
                self._evidence_receipt
                if isinstance(self._evidence_receipt, dict)
                else {}
            )
        )
        status = str(receipt.get("status") or "")
        if status in {"failed", "missing", "expired"}:
            return None
        wanted = receipt.get("artifact_id")
        cached = getattr(self, "_evidence_archive", None)
        cached_id = getattr(self, "_evidence_artifact_id", None)
        if cached is not None and (not wanted or str(cached_id) == str(wanted)):
            return cached
        if wanted and str(cached_id) != str(wanted):
            self._evidence_archive = None
        if not settings.flow_artifact_direct_upload:
            return None
        execution = self.execution_log
        flow = self.flow
        if execution is None or flow is None:
            return None
        from preloop.models.crud import flow_artifact as crud_flow_artifact
        from preloop.services.flow_artifacts import (
            artifact_reference,
            artifact_thread_id,
            get_artifact,
        )

        thread_id = artifact_thread_id(execution.trigger_event_details, execution.id)
        stored = None
        if wanted:
            try:
                from uuid import UUID

                stored = crud_flow_artifact.get(
                    self.db,
                    artifact_id=UUID(str(wanted)),
                    account_id=flow.account_id,
                    flow_id=flow.id,
                    thread_id=thread_id,
                )
            except ValueError:
                stored = None
            if stored is not None and (
                stored.execution_id != execution.id
                or stored.kind != "evidence"
                or stored.ciphertext is None
            ):
                stored = None
            if stored is None:
                return None
        elif stored is None:
            stored = crud_flow_artifact.latest(
                self.db,
                account_id=flow.account_id,
                flow_id=flow.id,
                thread_id=thread_id,
                execution_id=execution.id,
                kind="evidence",
            )
        if stored is None or stored.ciphertext is None:
            return None
        try:
            archive = get_artifact(
                self.db,
                account_id=flow.account_id,
                flow_id=flow.id,
                thread_id=thread_id,
                reference=artifact_reference(stored),
            )
        except ValueError:
            return None
        self._sync_evidence_artifact_identity(stored.id, archive)
        return archive

    def _describe_evidence_pack(self, archive: bytes) -> bytes:
        """Add manifest.json to a pack that arrived without one.

        The archive digest in the receipt proves the pack was not altered in
        transit, but it says nothing about what is inside. Without a member
        index a reader cannot tell a complete pack from one whose report was
        truncated, and cannot reconstruct which inputs and which commit were
        audited without the execution record (dogfood report 5.3).

        This runs before the archive is stored and before its receipt is
        minted, so the digest that is published is the digest of the bytes
        that are kept. Packs uploaded directly by the container already
        carry a manifest and are returned unchanged.
        """
        from preloop.cra.evidence_pack import (
            ensure_pack_manifest,
            evidence_manifest_context,
        )

        try:
            context = evidence_manifest_context(
                getattr(self, "trigger_event_data", None),
                execution_id=getattr(getattr(self, "execution_log", None), "id", None),
            )
            return ensure_pack_manifest(archive, context=context)
        except Exception:
            logger.warning("Could not add manifest.json to the evidence pack")
            return archive

    def _ingest_legacy_evidence(self, flow: Any, execution: Any, archive: bytes) -> Any:
        """Store and sign a legacy-transport pack; None falls back to the column.

        A pack that cannot be stored this way (over the durable cap, quota,
        no encryption key) is still kept in the legacy column, unsigned, and
        the status endpoint says so. Losing the bytes would be worse.
        """
        from preloop.models.crud import flow_artifact as crud_flow_artifact
        from preloop.services.flow_artifacts import artifact_thread_id, put_artifact

        thread_id = artifact_thread_id(execution.trigger_event_details, execution.id)
        try:
            reference = put_artifact(
                self.db,
                account_id=flow.account_id,
                flow_id=flow.id,
                thread_id=thread_id,
                execution_id=execution.id,
                kind="evidence",
                archive=archive,
                require_execution_open=False,
            )
            return crud_flow_artifact.get(
                self.db,
                artifact_id=reference.artifact_id,
                account_id=flow.account_id,
                flow_id=flow.id,
                thread_id=thread_id,
            )
        except ValueError as exc:
            # Rejected before any write (size, shape, quota): nothing to undo.
            logger.warning(
                "Legacy evidence pack kept unsigned in the execution row: %s",
                type(exc).__name__,
            )
            return None
        except Exception as exc:
            logger.warning(
                "Legacy evidence pack kept unsigned in the execution row: %s",
                type(exc).__name__,
            )
            # A failed write leaves the session unusable until rolled back.
            rollback = getattr(self.db, "rollback", None)
            if callable(rollback):
                rollback()
            return None

    async def _capture_evidence_archive(
        self, agent_executor: Any, session_reference: str
    ) -> None:
        """Capture the evidence pack archive, if the executor supports it.

        Direct upload stores an encrypted artifact and an honest availability
        receipt. A later capture (wrapper after postprocessing) refreshes
        ``latest()`` so an EXIT-trap upload cannot freeze outdated evidence.
        Getter ``None`` after cleanup must not wipe a prior successful pack.
        Final transport failure is ``failed``, even if an earlier PUT exists.
        """
        from preloop.models.crud import flow_artifact as crud_flow_artifact
        from preloop.services.flow_artifacts import (
            artifact_thread_id,
            evidence_receipt,
            put_artifact,
        )

        execution = self._refresh_execution_for_evidence()
        flow = self.flow
        direct = bool(settings.flow_artifact_direct_upload) and execution is not None

        bound = self._terminal_bound_evidence_receipt()
        if bound is not None:
            status = str(bound.get("status") or "")
            if status in {"failed", "missing", "expired"}:
                self._evidence_receipt = bound
                self._evidence_archive = None
                self._evidence_artifact_id = None
                return
            if status == "available" and bound.get("artifact_id"):
                self._evidence_receipt = bound
                self._sync_evidence_artifact_identity(bound.get("artifact_id"))
                return

        getter = getattr(agent_executor, "get_evidence_archive", None)
        archive: bytes | None = None
        if callable(getter):
            try:
                captured = await getter(session_reference)
            except Exception as e:
                logger.warning(
                    f"Failed to capture evidence archive: {type(e).__name__}"
                )
                captured = None
            if isinstance(captured, (bytes, bytearray)) and captured:
                archive = self._describe_evidence_pack(bytes(captured))

        raw_transport_error = getattr(agent_executor, "evidence_transport_error", None)
        # Production sets a string; mocks (AsyncMock) auto-create truthy
        # attributes that must not be treated as a real upload failure.
        transport_error = (
            raw_transport_error
            if isinstance(raw_transport_error, str) and raw_transport_error
            else None
        )
        if transport_error:
            self._evidence_receipt = evidence_receipt(
                status="failed",
                execution_id=(
                    execution.id if execution is not None else session_reference
                ),
                transport="direct" if direct else "legacy",
                error=str(transport_error),
            )
            return

        if (
            archive is not None
            and direct
            and flow is not None
            and execution is not None
        ):
            try:
                reference = put_artifact(
                    self.db,
                    account_id=flow.account_id,
                    flow_id=flow.id,
                    thread_id=artifact_thread_id(
                        execution.trigger_event_details, execution.id
                    ),
                    execution_id=execution.id,
                    kind="evidence",
                    archive=archive,
                    require_execution_open=False,
                )
            except ValueError as exc:
                self._evidence_receipt = evidence_receipt(
                    status="failed",
                    execution_id=execution.id,
                    transport="direct",
                    archive=archive,
                    error=str(exc),
                )
                logger.warning(
                    "Failed to persist durable evidence: %s", type(exc).__name__
                )
                return
            stored = crud_flow_artifact.get(
                self.db,
                artifact_id=reference.artifact_id,
                account_id=flow.account_id,
                flow_id=flow.id,
                thread_id=artifact_thread_id(
                    execution.trigger_event_details, execution.id
                ),
            )
            self._sync_evidence_artifact_identity(
                stored.id if stored is not None else None, archive
            )
            self._evidence_receipt = evidence_receipt(
                status="available",
                execution_id=execution.id,
                transport="direct",
                artifact=stored,
                archive=archive,
            )
            self.execution_logger.log_milestone(
                "evidence_archive_captured",
                {"size_bytes": len(archive), "transport": "direct"},
            )
            return

        if archive is not None and flow is not None and execution is not None:
            # Legacy transport (#2190): the pack came over the Docker archive
            # API or the pod log, not a worker PUT. Store it in the same
            # encrypted artifact store and sign it with the account key, so a
            # default install produces packs ``preloop evidence verify`` can
            # check. The receipt keeps transport="legacy" because that is how
            # the bytes travelled; the artifact_id is what makes it signed.
            ingested = self._ingest_legacy_evidence(flow, execution, archive)
            if ingested is not None:
                self._sync_evidence_artifact_identity(ingested.id, archive)
                self._evidence_receipt = evidence_receipt(
                    status="available",
                    execution_id=execution.id,
                    transport="legacy",
                    artifact=ingested,
                    archive=archive,
                )
                self.execution_logger.log_milestone(
                    "evidence_archive_captured",
                    {"size_bytes": len(archive), "transport": "legacy"},
                )
                return

        if archive is not None:
            self._sync_evidence_artifact_identity(None, archive)
            if execution is not None:
                self._evidence_receipt = evidence_receipt(
                    status="available",
                    execution_id=execution.id,
                    transport="legacy",
                    archive=archive,
                )
            self.execution_logger.log_milestone(
                "evidence_archive_captured",
                {"size_bytes": len(archive)},
            )
            return

        if direct and flow is not None and execution is not None:
            stored = crud_flow_artifact.latest(
                self.db,
                account_id=flow.account_id,
                flow_id=flow.id,
                thread_id=artifact_thread_id(
                    execution.trigger_event_details, execution.id
                ),
                execution_id=execution.id,
                kind="evidence",
            )
            if stored is not None and stored.ciphertext is not None:
                self._sync_evidence_artifact_identity(stored.id)
                self._evidence_receipt = evidence_receipt(
                    status="available",
                    execution_id=execution.id,
                    transport="direct",
                    artifact=stored,
                )
                self.execution_logger.log_milestone(
                    "evidence_archive_captured",
                    {
                        "size_bytes": (stored.manifest or {}).get("size_bytes"),
                        "transport": "direct",
                    },
                )
                return

        if self._evidence_archive is not None or self._evidence_receipt is not None:
            return

    async def _capture_workspace_snapshot(
        self, agent_executor: Any, session_reference: str
    ) -> None:
        """Capture the workspace snapshot, if the executor supports it.

        Same contract as the evidence pack: best effort, at most once per
        execution, and only readable before the executor is cleaned up.
        """
        if self._workspace_snapshot is not None:
            return
        getter = getattr(agent_executor, "get_workspace_snapshot", None)
        if not callable(getter):
            return
        try:
            snapshot = await getter(session_reference)
        except Exception as e:
            logger.warning(f"Failed to capture workspace snapshot: {type(e).__name__}")
            self._record_post_result_failure("checkpoint_upload")
            return
        if not isinstance(snapshot, (bytes, bytearray)) or not snapshot:
            return
        self._workspace_snapshot = bytes(snapshot)
        self.execution_logger.log_milestone(
            "workspace_snapshot_captured",
            {"size_bytes": len(self._workspace_snapshot)},
        )

    async def _refetch_exited_session_logs(
        self, agent_executor: Any, session_reference: str
    ) -> List[str]:
        """Refetch the COMPLETE runtime logs after agent exit (layer 3).

        The live stream is best-effort: a late reconnect can silently lose
        the tail, taking the success sentinel with it. Batch log reads
        (docker logs / K8s pod logs) return the full buffer, so a post-exit
        refetch is the authoritative view. Best-effort: any error yields an
        empty list and the decision ladder simply moves on.
        """
        getter = getattr(agent_executor, "get_logs", None)
        if not callable(getter):
            return []
        try:
            logs = await getter(session_reference, tail=None)
        except Exception as e:
            logger.warning(f"Post-exit log refetch failed: {type(e).__name__}")
            self._record_post_result_failure("log_shipping")
            return []
        if not isinstance(logs, list):
            return []
        return [line for line in logs if isinstance(line, str)]

    def _note_decision(self, line: str) -> None:
        """Record an agent decision marker on this execution's result once."""
        decision = parse_decision_marker(line)
        if decision is None or self.execution_log is None:
            return
        seen = getattr(self, "_recorded_decisions", None)
        if seen is None:
            seen = []
            self._recorded_decisions = seen
        if decision in seen:
            return
        # Remember only stored decisions, so the rescan retries a failed write.
        if record_decision(self.db, self.execution_log.id, decision):
            seen.append(decision)

    def _note_opened_pr(self, line: str) -> None:
        """Remember each wrapper publication; retain the first as the follow-up binding."""
        if getattr(self, "_isolated_publication_policy", None) is not None:
            return  # Only the trusted publisher can bind an isolated execution.
        parsed = parse_pr_opened_marker(line)
        if not parsed:
            return
        seen = getattr(self, "_published_pr_urls", None)
        if seen is None:
            seen = set()
            self._published_pr_urls = seen
        from preloop.services.flow_pr_binding import normalize_pr_url

        key = normalize_pr_url(parsed["url"]) or parsed["url"]
        if key in seen:
            return
        if len(seen) >= MAX_PUBLISHED_PRS:
            if not getattr(self, "_published_prs_overflow_noted", False):
                if self.execution_log is not None:
                    record_published_pr(self.db, self.execution_log.id, parsed)
                self._published_prs_overflow_noted = True
            return
        seen.add(key)
        is_primary = self._opened_pr is None
        if is_primary:
            self._opened_pr = parsed
        if self.execution_log is not None:
            if is_primary:
                # Keep existing follow-up semantics tied to the first PR.
                record_opened_pr(
                    self.db,
                    self.execution_log.id,
                    parsed["url"],
                    source_branch=parsed.get("branch"),
                )
                self._opened_pr_bound = True
            record_published_pr(self.db, self.execution_log.id, parsed)
        logger.info("Wrapper opened a pull request for this execution")
        self.execution_logger.log_milestone(
            "pull_request_opened",
            {
                "pr_url": parsed.get("url"),
                "branch": parsed.get("branch"),
                "provider": parsed.get("provider"),
            },
        )

    def _note_agent_session(self, line: str) -> None:
        """Remember the CLI session the agent reported (first per attempt).

        Persisted the moment it is seen so a later crash still leaves the
        session id on the row; a retried attempt resets ``_agent_session``
        and overwrites the record with the new session.
        """
        from preloop.agents.session_runtime import parse_native_artifact_marker

        if "PRELOOP_NATIVE_RESUME " in line and self.execution_log is not None:
            try:
                outcome = json.loads(line.split("PRELOOP_NATIVE_RESUME ", 1)[1])
                if isinstance(outcome, dict) and outcome.get("mode") in {
                    "native_resume",
                    "cold_handoff",
                    "resume_failed",
                }:
                    crud_flow_execution.record_native_resume(
                        self.db, execution_id=self.execution_log.id, outcome=outcome
                    )
                    self.execution_logger.log_milestone("native_resume", outcome)
            except ValueError:
                # Malformed PRELOOP_NATIVE_RESUME JSON is not a session record.
                pass
            return
        artifact = parse_native_artifact_marker(line)
        if artifact and self.execution_log is not None:
            expected_thread = (self.trigger_event_data or {}).get("_session_thread_id")
            if artifact.get("thread_id") == expected_thread:
                self._agent_session = artifact
                record_cli_session(self.db, self.execution_log.id, artifact)
            return
        parsed = parse_agent_session_marker(line)
        if not parsed:
            return
        if self._agent_session is not None:
            return
        self._agent_session = parsed
        logger.info("Agent reported a CLI session")
        self.execution_logger.log_milestone("cli_session_captured", dict(parsed))
        if self.execution_log is not None:
            record_cli_session(self.db, self.execution_log.id, parsed)

    def _note_verification_evidence(self, line: str) -> None:
        """Remember the last publication-gate evidence seen in the stream.

        Only the runner-controlled verifier prints this marker after the
        agent has exited, so it supersedes both earlier gate runs (e.g. from
        a previous attempt) and any look-alike line an agent printed.
        """
        parsed = extract_verification_evidence([line])
        if parsed is None:
            return
        self._verification_evidence = parsed
        logger.info("Publication gate evidence captured")

    def _report_publication_enabled(self) -> bool:
        """True only when this run opted into report publication.

        The marker is a platform receipt. An agent (or a prompt-injected
        repository) printing a look-alike line on any other flow must not
        become ``result.report_publication``.
        """
        git_config: Any = None
        flow = getattr(self, "flow", None)
        if flow is not None:
            git_config = getattr(flow, "git_clone_config", None)
        context = getattr(self, "_execution_context", None)
        if not isinstance(git_config, dict) and isinstance(context, dict):
            git_config = context.get("git_clone_config")
        if not isinstance(git_config, dict):
            return False
        block = git_config.get("report_publication")
        return isinstance(block, dict) and bool(block.get("enabled"))

    def _note_report_publication(self, line: str) -> None:
        """Remember how the report publication ended (last marker wins).

        The block prints exactly one line per run; a retried attempt prints
        its own, and the later one describes the state the repository is
        actually in. Capture is refused unless this execution enabled
        report publication, so a forged marker on a normal flow is noise.
        """
        if not self._report_publication_enabled():
            return
        parsed = parse_report_publication_marker(line)
        if parsed is None:
            return
        self._report_publication = parsed
        outcome = closed_vocabulary_member(
            parsed.get("outcome"), REPORT_PUBLICATION_OUTCOMES
        )
        if outcome is None:
            return
        reason = (
            closed_vocabulary_member(parsed.get("reason"), REPORT_PUBLICATION_REASONS)
            or ""
        )
        logger.info("Report publication outcome: %s", outcome)
        self.execution_logger.log_milestone(
            "report_publication", {"outcome": outcome, "reason": reason}
        )

    def _resolve_report_publication(self) -> Optional[Dict[str, Any]]:
        """The publication outcome, from the live stream or the stored logs.

        Same recovery pattern as the publication gate evidence: a dropped
        stream reconnect must not turn a recorded failure into silence.
        Recovery is also gated on the run's own configuration.
        """
        if not self._report_publication_enabled():
            return None
        if self._report_publication is not None:
            return self._report_publication
        for line in self.execution_logger.get_agent_output_lines() or []:
            parsed = parse_report_publication_marker(line)
            if parsed is not None:
                self._report_publication = parsed
        return self._report_publication

    def _follow_up_filing_project_id(self, plan: Any) -> str:
        """The tracker project the approved follow ups are filed into.

        Configuration only, in the order an operator would expect: the block's
        own ``project_id``, then the project of the repository this flow
        clones, then the project that triggered the run. Two different
        repository projects is an ambiguity this refuses to resolve by
        guessing: filing into the wrong tracker is worse than not filing.
        """
        if plan.project_id:
            return str(plan.project_id)

        config = getattr(self.flow, "git_clone_config", None) or {}
        repositories = config.get("repositories") if isinstance(config, dict) else None
        candidates = {
            str(entry.get("project_id"))
            for entry in (repositories or [])
            if isinstance(entry, dict) and entry.get("project_id")
        }
        if len(candidates) == 1:
            return candidates.pop()
        if len(candidates) > 1:
            raise FollowUpFilingError(
                "project_ambiguous",
                "the flow clones repositories from more than one project",
            )

        trigger_project_id = (self.trigger_event_data or {}).get("project_id")
        if trigger_project_id:
            return str(trigger_project_id)
        watched = [
            str(pid)
            for pid in (getattr(self.flow, "trigger_project_ids", None) or [])
            if pid
        ]
        if len(watched) == 1:
            return watched[0]
        if len(watched) > 1:
            raise FollowUpFilingError(
                "project_ambiguous",
                "this flow watches more than one project and the trigger "
                "named none of them",
            )
        raise FollowUpFilingError(
            "project_missing",
            "no tracker project is configured for this flow",
        )

    async def _follow_up_filing_target(self, plan: Any) -> Tuple[Any, str, str]:
        """A tracker client, the project key to file into, and the tracker type."""
        from preloop.api.common import get_tracker_client
        from preloop.models.crud import crud_project

        project_id = self._follow_up_filing_project_id(plan)
        account_id = self._flow_account_id()
        if account_id is None:
            raise FollowUpFilingError(
                "project_missing",
                f"project {project_id} cannot be resolved: the flow has no account",
            )
        project = crud_project.get(self.db, id=project_id, account_id=account_id)
        if not project or not getattr(project, "organization_id", None):
            raise FollowUpFilingError(
                "project_missing",
                f"project {project_id} is unknown or has no organization",
            )

        users = crud_user.get_by_account(
            self.db, account_id=self.flow.account_id, limit=1
        )
        if not users:
            raise FollowUpFilingError(
                "credentials_unavailable",
                "the account has no user whose tracker credential could be used",
            )

        try:
            client = await get_tracker_client(
                organization_id=project.organization_id,
                project_id=project.id,
                db=self.db,
                current_user=users[0],
            )
        except Exception as error:
            raise FollowUpFilingError(
                "tracker_unavailable",
                f"no tracker client for project {project_id}",
            ) from error
        if client is None:
            raise FollowUpFilingError(
                "tracker_unavailable",
                f"no tracker client for project {project_id}",
            )

        tracker_type = str(
            getattr(client, "tracker_type", None) or type(client).__name__
        )
        return client, str(project.identifier), tracker_type

    def _follow_up_filing_context(self, result: Dict[str, Any]) -> FilingContext:
        """What every filed issue quotes about where it came from."""
        git = result.get("git") if isinstance(result.get("git"), dict) else {}
        artifacts = (
            result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
        )
        return FilingContext(
            execution_id=str(getattr(self.execution_log, "id", "")) or None,
            flow_name=getattr(self.flow, "name", None),
            repository=git.get("remote"),
            commit=git.get("commit"),
            report_path=artifacts.get("report"),
        )

    def _follow_up_filing_platform_gate(
        self, result: Mapping[str, Any]
    ) -> Optional[PlatformFollowUpGate]:
        """The follow-ups approval this execution actually recorded.

        The agent-authored envelope is not the source of truth for *whether*
        a row was approved. That lives on ``ApprovalRequest.structured_answer``.
        A missing or unreadable request is ``None`` so the caller can refuse
        with ``gate_unresolved`` instead of filing from the envelope.
        """
        from preloop.models.crud import crud_approval_request
        from preloop.services.question_schema import question_form

        execution_id = str(getattr(self.execution_log, "id", "") or "")
        if not execution_id:
            return None
        try:
            requests = crud_approval_request.get_multi_by_execution(
                self.db, execution_id=execution_id, limit=100
            )
        except Exception:
            logger.error(
                "Could not read approval requests for follow up filing on %s",
                execution_id,
            )
            return None

        claimed_id = follow_up_gate_request_id(result)
        chosen = None
        for request in requests:
            schema, items = question_form(request)
            if claimed_id and str(getattr(request, "id", "")) == claimed_id:
                chosen = (request, schema, items)
                break
            if chosen is None and is_follow_up_gate_schema(schema):
                chosen = (request, schema, items)
        if chosen is None:
            return None
        request, _schema, items = chosen
        return parse_platform_follow_up_gate(
            status=getattr(request, "status", None),
            structured_answer=getattr(request, "structured_answer", None),
            items=items,
        )

    async def _file_approved_follow_ups(self, merged_result: Any) -> None:
        """Turn the follow ups a human approved into tracker issues (#687).

        Runs on the terminal path, after the agent process is gone, so the
        flow that read the projects never held ``create_issue``. It cannot
        fail the execution: the review already succeeded and its report is
        already written, so every problem here becomes a receipt on the
        result and a warning on the timeline.
        """
        if self._read_only_review_mode():
            return
        if not isinstance(merged_result, dict) or not self.flow:
            return
        plan = resolve_follow_up_filing(getattr(self.flow, "git_clone_config", None))
        if plan is None:
            return

        try:
            platform = self._follow_up_filing_platform_gate(merged_result)
            if platform is None:
                envelope_rows, envelope_invalid = approved_follow_ups(merged_result)
                if envelope_rows or envelope_invalid:
                    blocked = "gate_unresolved"
                else:
                    blocked = filing_blocked_reason(merged_result, [])
                apply_filing_to_result(
                    merged_result, blocked_outcome(blocked or "gate_unresolved")
                )
                self.execution_logger.log_milestone(
                    FOLLOW_UP_FILING_RESULT_KEY,
                    dict(merged_result[FOLLOW_UP_FILING_RESULT_KEY]),
                )
                return

            if platform.status in {"expired", "declined", "cancelled"}:
                apply_filing_to_result(merged_result, blocked_outcome("gate_expired"))
                self.execution_logger.log_milestone(
                    FOLLOW_UP_FILING_RESULT_KEY,
                    dict(merged_result[FOLLOW_UP_FILING_RESULT_KEY]),
                )
                return

            rows, invalid = approved_follow_ups(
                merged_result,
                allowed_ids=platform.allowed_ids,
                notes=platform.notes,
                titles=platform.titles,
                approved_by=platform.approved_by,
                approved_at=platform.approved_at,
            )
            blocked = filing_blocked_reason(merged_result, rows, invalid=invalid)
            if blocked is not None:
                # An expired gate and an empty approval both file nothing, and
                # the result says which one rather than staying silent.
                apply_filing_to_result(merged_result, blocked_outcome(blocked))
                self.execution_logger.log_milestone(
                    FOLLOW_UP_FILING_RESULT_KEY,
                    dict(merged_result[FOLLOW_UP_FILING_RESULT_KEY]),
                )
                return

            try:
                client, project_key, tracker_type = await self._follow_up_filing_target(
                    plan
                )
            except FollowUpFilingError as error:
                apply_filing_to_result(merged_result, blocked_outcome(error.reason))
                await self._emit_execution_warning(
                    f"{len(rows)} approved follow up(s) were not filed: {error}.",
                    details={"reason": error.reason},
                )
                return

            ledger = load_filed_follow_ups(
                self.db,
                flow_id=self.flow.id,
                exclude_execution_id=getattr(self.execution_log, "id", None),
            )
            outcome = await file_follow_ups(
                client=client,
                project_key=project_key,
                rows=rows,
                context=self._follow_up_filing_context(merged_result),
                plan=plan,
                already_filed=ledger,
                tracker=tracker_type,
            )
            receipt = apply_filing_to_result(merged_result, outcome)
            self.execution_logger.log_milestone(
                FOLLOW_UP_FILING_RESULT_KEY, dict(receipt)
            )
            logger.info(
                "Follow up filing: %s filed, %s already filed, %s failed",
                outcome.filed,
                outcome.already_filed,
                outcome.failed,
            )
            if outcome.failed:
                await self._emit_execution_warning(
                    f"{outcome.failed} approved follow up(s) could not be filed; "
                    f"{outcome.filed} were. The tracker error is in the execution logs.",
                    details={"reason": "tracker_error"},
                )
        except Exception:
            # Filing is the last thing a successful review does. It never
            # turns that review into a failed execution.
            logger.error("Filing the approved follow ups failed")

    def _delivery_report_inputs(
        self, trigger_event_data: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Seed the merge audits and the report checks for a Delivery Report run.

        The run reads the window's completed merge audits as
        ``previous/merge_audits.json`` beside the previous report, so an
        audited closed issue is not assessed again, and runs the fetch-scope
        and parent-commit checks from ``tools/delivery_report_checks.py``.
        A failed audit read seeds the checks only; the report pass
        applies the audits again when the run ends.
        """
        from preloop.services.delivery_report import (
            load_merge_audits,
            with_merge_audits_seed,
            with_report_checks_seed,
        )
        from preloop.utils.workspace_seed import MAX_SINGLE_SEED_ENCODED_BYTES

        trigger_event_data = with_report_checks_seed(trigger_event_data)
        payload = (trigger_event_data or {}).get("payload")
        window = payload.get("window") if isinstance(payload, dict) else None
        run = self._plan_delivery_report_run()
        if run is not None and isinstance(payload, dict):
            # The policy the run applies: windows, criteria source, the
            # per-repository layers and why this run may assess (#2020).
            trigger_event_data = {
                **(trigger_event_data or {}),
                "payload": {**payload, "report_policy": run.payload()},
            }
        try:
            document = load_merge_audits(
                self.db,
                account_id=self.flow.account_id,
                window=window,
                # Base64 grows the document by 4/3; keep the seed under cap.
                max_bytes=MAX_SINGLE_SEED_ENCODED_BYTES * 3 // 4 - 1024,
            )
        except Exception:
            logger.warning("Could not read merge audits for the report")
            return trigger_event_data
        return with_merge_audits_seed(trigger_event_data, document)

    def _plan_delivery_report_run(self) -> Optional["PolicyRun"]:
        """The stored policy's decision for a Delivery Report run (#2020).

        None for any other flow, and None when the policy cannot be read,
        which keeps the preset's own defaults (an assessed run under the
        flow's per-run ceiling) rather than failing the run.
        """
        if self.flow is None or not is_delivery_report_flow(self.flow):
            return None
        cached: Optional["PolicyRun"] = getattr(self, "_delivery_report_run", None)
        if cached is not None:
            return cached
        from preloop.services.delivery_report import plan_policy_run

        details = getattr(self.execution_log, "trigger_event_details", None) or {}
        project = details.get("delivery_report_project")
        try:
            run = plan_policy_run(
                self.db,
                flow=self.flow,
                exclude_execution_id=getattr(self.execution_log, "id", None),
                project=project,
            )
        except Exception:
            # A scoped manual run must never fall back to an account-wide run.
            if project is not None:
                raise
            logger.warning("Could not read the delivery report policy")
            return None
        self._delivery_report_run = run
        return run

    def _run_deterministic_delivery_report(self, run: "PolicyRun") -> Dict[str, Any]:
        """Build the no-model report and shape it like an agent result."""
        from preloop.services.delivery_report import (
            deterministic_report,
            report_window,
        )

        payload = (self.trigger_event_data or {}).get("payload")
        try:
            report = deterministic_report(
                self.db,
                flow=self.flow,
                execution=self.execution_log,
                run=run,
                window=report_window(payload),
            )
        except Exception as exc:
            logger.error("Building the deterministic delivery report failed")
            return {
                "status": "FAILED",
                "output_summary": "The deterministic Delivery Report failed.",
                "error_message": str(exc),
                "result": {"status": "error", "reason": "deterministic report failed"},
            }
        return {
            "status": "SUCCEEDED",
            "output_summary": (
                "Delivery Report turned off; nothing was sent."
                if run.decision == "disabled"
                else "Deterministic Delivery Report (no model call)."
            ),
            "result": report,
        }

    def _finalize_delivery_report(self, merged_result: Any) -> Any:
        """Apply the Delivery Report pass to a marked flow's result (#2019).

        Any other flow's result is returned unchanged. A failure here keeps
        the agent's result rather than failing a run whose report exists.
        """
        if not is_delivery_report_flow(self.flow) or self.execution_log is None:
            return merged_result
        try:
            run = getattr(self, "_delivery_report_run", None)
            if run is not None and run.decision == "disabled":
                return merged_result
            merged_result = finalize_delivery_report_for_execution(
                self.db,
                flow=self.flow,
                execution=self.execution_log,
                result=merged_result,
                assessment=run.decision if run is not None else None,
            )
        except Exception:
            logger.error("Finalizing the delivery report failed")
            return merged_result
        self._delivery_report_finalized = True
        return merged_result

    async def _send_finalized_delivery_report(self, merged_result: Any) -> Any:
        """Distribute the report once :meth:`_finalize_delivery_report` built it."""
        if not getattr(self, "_delivery_report_finalized", False):
            return merged_result
        from preloop.plugins import get_plugin_manager

        distributor = get_plugin_manager().get_service("delivery_report_distributor")
        if (
            distributor is not None
            and isinstance(merged_result, dict)
            and merged_result.get("status") == "success"
        ):
            try:
                from preloop.services.delivery_report_facts import (
                    collect_forge_engagement,
                )

                engagement = await collect_forge_engagement(
                    self.db,
                    account_id=self.flow.account_id,
                    report=merged_result,
                )
                merged_result = {**merged_result, "engagement": engagement}
            except Exception:
                logger.warning("Could not read report engagement")
        run = getattr(self, "_delivery_report_run", None)
        return await self._distribute_delivery_report(merged_result, run)

    async def _distribute_delivery_report(
        self, merged_result: Any, run: Optional["PolicyRun"]
    ) -> Any:
        """Email the finished report to its recipients and record it (#2020).

        Deterministic and assessed reports both go out here, once per run.
        A failed send is logged and leaves the report as it is.
        """
        from preloop.services.delivery_report_email import (
            DISTRIBUTION_KEY,
            distribute_report,
        )

        if not isinstance(merged_result, dict):
            return merged_result
        try:
            from preloop.plugins import get_plugin_manager

            distributor = get_plugin_manager().get_service(
                "delivery_report_distributor"
            )
            if distributor is None:
                record = await distribute_report(
                    self.db,
                    flow=self.flow,
                    execution=self.execution_log,
                    report=merged_result,
                    policy=run.policy if run is not None else None,
                )
            else:
                record = await distributor(
                    self.db,
                    flow=self.flow,
                    execution=self.execution_log,
                    report=merged_result,
                    policy=run.policy if run is not None else None,
                )
        except Exception:
            logger.error("Emailing the delivery report failed")
            return merged_result
        if record is not None:
            merged_result = {**merged_result, DISTRIBUTION_KEY: record}
        return merged_result

    async def _refresh_delivery_report_facts(self) -> None:
        """Read missing PR file lists before a deterministic report (#2020).

        Bounded forge reads; a failure leaves the ledger as it was and the
        report is built from what it holds.
        """
        from preloop.services.delivery_report import _parse_time, report_window
        from preloop.services.delivery_report_facts import (
            refresh_pull_request_details,
        )

        payload = (self.trigger_event_data or {}).get("payload")
        window = report_window(payload)
        end = _parse_time(window.get("to")) or datetime.now(timezone.utc)
        try:
            await refresh_pull_request_details(
                self.db,
                account_id=self.flow.account_id,
                start=_parse_time(window.get("from")),
                end=end,
            )
        except Exception:
            logger.warning("Could not refresh PR details for the report")
            self.db.rollback()

    def _resolve_verification_evidence(self) -> Optional[Dict[str, Any]]:
        """Gate evidence from the live stream, or from the stored log tail.

        A lost stream reconnect can drop the marker; the execution logger
        keeps every streamed line, so the accumulated output is scanned as a
        fallback (same recovery pattern as the completion sentinel).
        """
        if self._verification_evidence is not None:
            return self._verification_evidence
        lines = self.execution_logger.get_agent_output_lines()
        if not lines:
            return None
        parsed = extract_verification_evidence(lines)
        if parsed is not None:
            self._verification_evidence = parsed
        return parsed

    def _bind_cli_session(self, output_summary: Optional[str]) -> None:
        """Persist the agent CLI session on the terminal path.

        Rescans ``output_summary`` when the live stream missed the marker
        (reconnects can drop the tail). ``_note_agent_session`` does the
        actual persistence, so this only rescues a missed line.
        """
        if output_summary:
            for line in output_summary.splitlines():
                if any(
                    marker in line
                    for marker in (
                        AGENT_SESSION_MARKER,
                        "PRELOOP_NATIVE_SESSION_ARTIFACT ",
                        "PRELOOP_NATIVE_RESUME ",
                    )
                ):
                    self._note_agent_session(line)

    async def _replay_persisted_runner_logs(self) -> None:
        """Drain remaining runner pages before terminal PR/session/metrics binding.

        Live monitoring normally consumed these rows already. Reuse its cursor
        so terminal recovery cannot duplicate raw logs or derived metrics, and
        yield between bounded pages when a completed run has a large backlog.
        """
        if self.execution_log is None:
            return
        ref = getattr(self.execution_log, "agent_session_reference", "") or ""
        if not isinstance(ref, str) or not ref.startswith("runner:"):
            return
        while not await self._consume_runner_log_page(ref):
            await asyncio.sleep(0)

    def _bind_opened_pr(self, output_summary: Optional[str]) -> None:
        """Persist the wrapper-opened PR on this execution's result.

        Live log frames persist in ``_note_opened_pr``. This rescans
        ``output_summary`` when that path missed the marker, and binds a
        trusted publication receipt that never went through the wrapper
        marker. The same URL is not written twice.
        """
        if output_summary:
            for line in output_summary.splitlines():
                if PR_OPENED_MARKER in line:
                    self._note_opened_pr(line)
                if DECISION_MARKER in line:
                    self._note_decision(line)
        if getattr(self, "_opened_pr_bound", False):
            return
        if self._opened_pr is None or self.execution_log is None:
            return
        record_opened_pr(
            self.db,
            self.execution_log.id,
            self._opened_pr.get("url", ""),
            source_branch=self._opened_pr.get("branch"),
        )
        self._opened_pr_bound = True

    def _publication_context(self) -> Dict[str, Any]:
        ctx = getattr(self, "_execution_context", None)
        return ctx if isinstance(ctx, dict) else {}

    def _publication_target_branch(self) -> Optional[str]:
        """The branch the post-execution block pushes, when this run has one."""
        branch = self._publication_context().get("_git_target_branch")
        if isinstance(branch, str) and branch.strip():
            return branch.strip()
        return None

    def _publication_is_resume(self) -> bool:
        """A resume pushes onto a PR branch that existed before this run."""
        ctx = self._publication_context()
        source = ctx.get("_git_source_branch")
        target = ctx.get("_git_target_branch")
        if source and target and source == target:
            return True
        trigger = ctx.get("trigger_event_data")
        return isinstance(trigger, dict) and bool(trigger.get("_resume"))

    def _publication_lookup_enabled(self) -> bool:
        """Whether this run's post-execution block creates a PR/MR."""
        if getattr(self, "_isolated_publication_policy", None) is not None:
            # Only the trusted publisher can bind an isolated execution.
            return False
        if self.execution_log is None or self._publication_target_branch() is None:
            return False
        git_config = self._publication_context().get("git_clone_config")
        if not isinstance(git_config, dict):
            git_config = getattr(self.flow, "git_clone_config", None) or {}
        return isinstance(git_config, dict) and bool(
            git_config.get("create_pull_request")
        )

    async def _publication_tracker_clients(
        self, context: Optional[Dict[str, Any]] = None
    ) -> List[Any]:
        """Tracker clients for the repositories the post-exec block pushes to.

        Repositories that name a ``project_id`` resolve their own client.
        Otherwise the trigger project is the push target, as in the
        container's clone fallback (``_resolve_git_clone_repositories``).
        ``context`` overrides the execution context (host checkout context).
        """
        if self._read_only_review_mode():
            return []
        from preloop.api.common import get_tracker_client
        from preloop.models.crud import crud_project

        publication_context = (
            context if context is not None else self._publication_context()
        )
        git_config = publication_context.get("git_clone_config")
        if not isinstance(git_config, dict):
            git_config = {}
        project_ids = []
        for repo in git_config.get("repositories") or []:
            if isinstance(repo, dict) and repo.get("project_id"):
                if repo["project_id"] not in project_ids:
                    project_ids.append(repo["project_id"])
        if not project_ids:
            trigger_project_id = publication_context.get("trigger_project_id")
            if trigger_project_id:
                project_ids.append(trigger_project_id)
        if not project_ids:
            return []
        clients: List[Any] = []
        account_id = self._flow_account_id()
        if account_id is None:
            return []
        users = crud_user.get_by_account(
            self.db, account_id=self.flow.account_id, limit=1
        )
        if not users:
            return []
        for project_id in project_ids:
            try:
                project = crud_project.get(
                    self.db, id=project_id, account_id=account_id
                )
                if not project or not getattr(project, "organization_id", None):
                    continue
                client = await get_tracker_client(
                    organization_id=project.organization_id,
                    project_id=project.id,
                    db=self.db,
                    current_user=users[0],
                )
            except Exception as error:
                logger.warning(
                    "PR lookup: no tracker client for project %s: %s",
                    project_id,
                    type(error).__name__,
                )
                continue
            if client is not None:
                clients.append(client)
        return clients

    async def _open_host_published_pr(self, final_status: str) -> Optional[str]:
        """Open and bind the PR for a branch a host runner pushed (#1069).

        Reads only the runner-authored ``host_publication`` receipt the
        completion path stored. The branch must equal the managed branch the
        control plane planned; the agent never supplies a URL. Lookup comes
        before create, so a retry after a lost create response binds the
        existing pull request instead of opening another.

        Returns:
            An actionable ``publication_failed`` message, or None when there
            was nothing to do or the pull request is bound.
        """
        from preloop.services.host_exec import host_exec_effective_profile
        from preloop.services.host_exec_delivery import (
            build_host_exec_checkout,
            host_exec_target_branch,
        )
        from preloop.services.host_exec_publication import (
            HOST_PUBLICATION_RESULT_KEY,
            open_and_bind_host_pull_request,
        )
        from preloop.utils.pr_metadata import select_metadata

        if final_status != "SUCCEEDED" or self.execution_log is None:
            return None
        if not host_exec_effective_profile(
            getattr(self, "agent_type", None) or getattr(self.flow, "agent_type", None),
            getattr(self.flow, "agent_config", None),
        ):
            return None
        try:
            self.db.refresh(self.execution_log)
        except Exception:
            logger.debug("Could not refresh execution before host PR", exc_info=True)
        result = getattr(self.execution_log, "result", None)
        receipt = (
            result.get(HOST_PUBLICATION_RESULT_KEY)
            if isinstance(result, dict)
            else None
        )
        if not isinstance(receipt, dict):
            return None
        is_continuation = bool((self.trigger_event_data or {}).get("_resume"))
        # A continuation that made no new commit still binds the existing pull
        # request, so the thread's next continuation sees a confirmed PR.
        if receipt.get("status") != "pushed" and not (
            is_continuation and receipt.get("status") == "no_changes"
        ):
            return None
        branch = str(receipt.get("branch") or "")
        failed = (
            f"publication_failed: branch {branch} was pushed but the pull request "
            "could not be opened"
        )
        try:
            context = await self.prepare_host_exec_checkout_context()
            checkout = build_host_exec_checkout(context) if context else None
            if not context or not checkout or len(checkout["repositories"]) != 1:
                return f"{failed}: the flow no longer has one repository"
            if branch != host_exec_target_branch(context):
                return f"{failed}: the runner reported an unexpected branch"
            if result.get("pr_url"):
                return None
            clients = await self._publication_tracker_clients(context)
            if len(clients) != 1:
                return f"{failed}: no single code-host tracker for the repository"
            trigger = self.trigger_event_data or {}
            configured = context.get("git_clone_config") or {}
            from preloop.agents.container import interpolate_git_config_text

            title, body, _ = select_metadata(
                json.dumps(result, default=str).encode(),
                configured_title=interpolate_git_config_text(
                    configured.get("pull_request_title"), trigger
                ),
                configured_body=interpolate_git_config_text(
                    configured.get("pull_request_description"), trigger
                ),
                commit_title=str(self.flow.name or ""),
                # The runner reads the repository's PR template from its
                # checkout with the hosted discovery rules.
                commit_body=str(receipt.get("pr_template") or ""),
            )
            base_branch = await self._host_publication_base(
                clients[0],
                checkout["repositories"][0].get("branch"),
                branch=branch,
                configured=configured,
                is_continuation=is_continuation,
            )
            approval_error = self._host_publication_approval_error(
                configured,
                repository_url=str(checkout["repositories"][0].get("url") or ""),
                branch=branch,
                base_branch=base_branch,
                head_sha=str(receipt.get("head_sha") or ""),
                creates=receipt.get("status") == "pushed",
            )
            if approval_error:
                return f"{failed}: {approval_error}"
            found = await open_and_bind_host_pull_request(
                self.db,
                execution_id=self.execution_log.id,
                client=clients[0],
                allow_create=receipt.get("status") == "pushed",
                branch=branch,
                base_branch=base_branch,
                title=title,
                description=body,
            )
        except Exception as error:
            logger.warning("Host publication PR failed: %s", type(error).__name__)
            return (
                f"{failed}; the branch is kept, retry the run's publication or "
                "open the pull request from the branch"
            )
        self._record_published_destination(found)
        self._opened_pr = {"url": found["url"], "branch": branch}
        self._opened_pr_bound = True
        self.execution_logger.log_milestone("pull_request_opened", dict(found))
        return None

    @staticmethod
    async def _host_publication_base(
        client: Any,
        checkout_branch: Any,
        *,
        branch: str,
        configured: Mapping[str, Any],
        is_continuation: bool,
    ) -> str:
        """The branch a host-published pull request merges into.

        A first run clones the base, so the checkout branch is the base. A
        feedback continuation clones the existing pull request head, so the
        base comes from that open pull request, then the repository default.

        Args:
            client: Code-host tracker client of the bound repository.
            checkout_branch: Branch the runner checked out.
            branch: Managed branch the runner pushed.
            configured: The flow's ``git_clone_config``.
            is_continuation: True for a feedback continuation.

        Returns:
            The base branch name.
        """
        default = _first_repository_default_branch(configured) or "main"
        checked_out = str(checkout_branch or "")
        if checked_out and checked_out != branch and not is_continuation:
            return checked_out
        lookup = getattr(client, "list_open_pull_requests_by_source_branch", None)
        if lookup is not None:
            try:
                found = BaseTracker._first_listed_for_branch(
                    await lookup(branch), branch
                )
            except Exception as error:
                logger.warning("Host PR base lookup failed: %s", type(error).__name__)
                found = None
            target = str((found or {}).get("target_branch") or "")
            if target and target != branch:
                return target
        return default

    def _host_publication_approval_error(
        self,
        configured: Mapping[str, Any],
        *,
        repository_url: str,
        branch: str,
        base_branch: str,
        head_sha: str,
        creates: bool,
    ) -> Optional[str]:
        """Apply the saved ``publication_approval`` gate to a host-pushed head.

        The same human approval hosted publication requires: an approved,
        unexpired, human-decided ``request_approval`` whose candidates name
        this repository, branch, base and head SHA. Binding an existing pull
        request after a continuation that pushed nothing opens nothing, so it
        is not gated.

        Args:
            configured: The flow's ``git_clone_config``.
            repository_url: Checkout repository URL (no credentials).
            branch: Managed branch the runner pushed.
            base_branch: Branch the pull request merges into.
            head_sha: Commit the runner pushed.
            creates: True when this call may open a new pull request.

        Returns:
            An actionable refusal, or None when publication may proceed.
        """
        from preloop.services.product_provenance import (
            ProductProvenanceError,
            enforce_saved_publication_approval,
            publication_approval_required,
        )

        if not creates or not publication_approval_required(configured):
            return None
        try:
            enforce_saved_publication_approval(
                self.db,
                flow=self.flow,
                account_id=str(getattr(self.flow, "account_id", "") or ""),
                execution_id=str(self.execution_log.id),
                candidates=[
                    {
                        "repository_url": repository_url,
                        "branch": branch,
                        "base": base_branch,
                        "head_sha": head_sha,
                    }
                ],
            )
        except ProductProvenanceError:
            return (
                "publication_approval requires a human approval for "
                f"{branch} at {head_sha or 'the pushed head'} onto {base_branch}"
            )
        return None

    @staticmethod
    def _tracker_kind(client: Any) -> Optional[str]:
        """The git host kind of a tracker client, or None for issue trackers."""
        kind = str(getattr(client, "tracker_type", "") or "").lower()
        return kind if kind in {"github", "gitlab", "bitbucket"} else None

    async def _lookup_published_pr(
        self, client: Any, branch: str
    ) -> Optional[Dict[str, str]]:
        """The open PR/MR whose head is ``branch`` on ``client``'s repo.

        The forge's ``created_at`` is carried along, so "PR opened" is the
        forge's time, not the bind time.
        """
        kind = self._tracker_kind(client)
        lookup = getattr(client, "list_open_pull_requests_by_source_branch", None)
        if kind is None or lookup is None:
            return None
        # The provider filter is authoritative; the guard skips anything a
        # tracker returned for another branch or without a URL.
        item = BaseTracker._first_listed_for_branch(await lookup(branch), branch)
        if item is None:
            return None
        found = {"url": str(item["url"]), "branch": branch, "provider": kind}
        created_at = item.get("created_at")
        if created_at:
            found["created_at"] = str(created_at)
        return found

    def _execution_already_bound(self) -> bool:
        """True when another path (MCP create_pull_request) bound a PR."""
        try:
            self.db.refresh(self.execution_log)
        except Exception:
            logger.debug("Could not refresh execution before PR lookup", exc_info=True)
        result = getattr(self.execution_log, "result", None)
        return isinstance(result, dict) and bool(result.get("pr_url"))

    async def _bind_published_pr_by_branch(self) -> Optional[Dict[str, str]]:
        """Bind the PR/MR the post-execution block opened, found by branch.

        The ``PRELOOP_PR_OPENED`` log line is the fast path. The PR itself is
        created by deterministic code, so when the line is missing (the
        script died after the create call, the stream dropped a frame) the
        tracker is the source of truth: look the PR up by head branch and
        bind it through ``record_opened_pr`` like the marker would.
        """
        if self._opened_pr is not None:
            return self._opened_pr
        if not self._publication_lookup_enabled():
            return None
        if self._execution_already_bound():
            return None
        branch = self._publication_target_branch()
        try:
            clients = await self._publication_tracker_clients()
        except Exception as error:
            logger.warning("PR lookup by branch skipped: %s", type(error).__name__)
            return None
        for client in clients:
            try:
                found = await self._lookup_published_pr(client, branch)
            except Exception as error:
                logger.warning(
                    "PR lookup by branch %s failed: %s", branch, type(error).__name__
                )
                continue
            if found is None:
                continue
            self._opened_pr = found
            self._opened_pr_by_lookup = True
            record_opened_pr(
                self.db,
                self.execution_log.id,
                found["url"],
                source_branch=found["branch"],
                opened_at=found.get("created_at"),
            )
            self._opened_pr_bound = True
            logger.info("Bound the published pull request by head branch lookup")
            self.execution_logger.log_milestone(
                "pull_request_opened",
                {
                    "pr_url": found["url"],
                    "branch": found["branch"],
                    "provider": found["provider"],
                    "source": "branch_lookup",
                },
            )
            return found
        return None

    async def _probe_remote_branch_published(self) -> None:
        """Record whether this run's fresh target branch now exists remotely.

        Only meaningful for a new branch: a resume pushes onto a PR branch
        that already existed, so its presence proves nothing about this run.
        """
        self._remote_branch_published = False
        if self._publication_is_resume() or not self._publication_lookup_enabled():
            return
        branch = self._publication_target_branch()
        try:
            clients = await self._publication_tracker_clients()
        except Exception:
            return
        for client in clients:
            if self._tracker_kind(client) is None:
                continue
            try:
                if await client.branch_exists(branch):
                    self._remote_branch_published = True
                    return
            except Exception as error:
                logger.warning(
                    "Remote branch probe for %s failed: %s",
                    branch,
                    type(error).__name__,
                )

    def _review_publication_required(self) -> bool:
        """Whether this flow opted in to a delivered review (never inherited)."""
        from preloop.services.review_publication import (
            review_publication_required,
        )

        flow = getattr(self, "flow", None)
        if flow is None:
            return False
        return review_publication_required(getattr(flow, "git_clone_config", None))

    def _chain_tool_calls(self, account_id: Any) -> List[Any]:
        """Tool calls of this run and of the parked runs it continues.

        A run resumed after an approval finishes the task of the runs before
        it, so a review they delivered counts for it.

        Args:
            account_id: Account that owns the flow.

        Returns:
            Activity rows, oldest first.
        """
        from preloop.models.crud import crud_runtime_session_activity

        run_id = self.execution_log.id
        earlier = crud_flow_execution.park_ancestor_ids(self.db, execution_id=run_id)
        rows: List[Any] = []
        for execution_id in (*reversed(earlier), run_id):
            rows.extend(
                crud_runtime_session_activity.list_tool_calls_for_flow_execution(
                    self.db, account_id=account_id, flow_execution_id=execution_id
                )
            )
        return rows

    def _apply_review_publication_gate(
        self, final_status: str, agent_result: Dict[str, Any], merged_result: Any
    ) -> tuple[str, Dict[str, Any], Any]:
        """Fail a review run whose review the code host never accepted (EE #202).

        Records ``result.review_publication`` on every terminal run of a flow
        that requires publication, so operators can tell review analysis
        from review delivery. Only a SUCCEEDED run is overridden; the report
        and the agent's blocker stay in the result for recovery.
        """
        if final_status in PARKED_STATUSES:
            return final_status, agent_result, merged_result
        from preloop.models.crud import crud_review_publication_receipt
        from preloop.services.review_publication import (
            REASON_LOOKUP_FAILED,
            REVIEW_PUBLICATION_INCOMPLETE,
            REVIEW_PUBLICATION_RESULT_KEY,
            STATUS_NOT_PUBLISHED,
            STATUS_UNVERIFIED,
            evaluate_review_publication,
            trigger_pull_request,
        )

        if not self._review_publication_required():
            return final_status, agent_result, merged_result
        lookup_failure_reason = REASON_LOOKUP_FAILED
        try:
            account_id = getattr(self.flow, "account_id", None)
            repository, pull_request = trigger_pull_request(self.trigger_event_data)
            head_sha = getattr(self, "_commit_sha", None) or self._extract_commit_sha()
            receipts = crud_review_publication_receipt.list_for_execution(
                self.db, account_id=account_id, execution_id=self.execution_log.id
            )

            def find_prior(repo: str, number: str, head: str) -> Any:
                return crud_review_publication_receipt.find_for_target(
                    self.db,
                    account_id=account_id,
                    repository=repo,
                    pull_request=number,
                    head_sha=head,
                )

            def list_review_activity() -> Any:
                return self._chain_tool_calls(account_id)

            outcome = evaluate_review_publication(
                receipts,
                repository=repository,
                pull_request=pull_request,
                head_sha=head_sha,
                artifact=merged_result,
                find_prior_receipt=find_prior,
                list_review_activity=list_review_activity,
            )
        except Exception:
            logger.error(
                "Could not verify review publication for execution %s: %s",
                getattr(self.execution_log, "id", None),
                lookup_failure_reason,
            )
            try:
                self.db.rollback()
            except Exception:
                pass
            outcome = {"status": STATUS_NOT_PUBLISHED, "reason": lookup_failure_reason}
        if not isinstance(merged_result, dict):
            merged_result = {}
        merged_result[REVIEW_PUBLICATION_RESULT_KEY] = outcome
        self.execution_logger.log_milestone("review_publication", dict(outcome))
        if outcome["status"] == STATUS_UNVERIFIED:
            logger.warning(
                "Execution %s has no review publication receipt; tool activity "
                "shows the review was delivered, recording it as unverified "
                "(API and worker builds may differ)",
                getattr(self.execution_log, "id", None),
            )
        if final_status == "SUCCEEDED" and outcome["status"] == STATUS_NOT_PUBLISHED:
            final_status = "FAILED"
            agent_result = {
                **agent_result,
                "status": "FAILED",
                "error_message": (
                    f"{REVIEW_PUBLICATION_INCOMPLETE}: {outcome.get('reason')}"
                ),
                "failure_category": FAILURE_CATEGORY_REVIEW_NOT_POSTED,
            }
        return final_status, agent_result, merged_result

    def _missing_publication_reason(
        self, final_status: str, merged_result: Any
    ) -> Optional[str]:
        """Why a successful run that should have opened a PR did not, or None.

        Applies only to a fresh (non-resume) run whose flow opens a pull
        request from a deterministic post-execution block. A bound PR (the
        wrapper marker, branch lookup, or MCP ``create_pull_request``) or a
        report-publication outcome means publication was handled.

        Args:
            final_status: Status about to be written.
            merged_result: Result about to be written.

        Returns:
            A human-readable reason, or None when nothing is missing.
        """
        from preloop.services.flow_execution_notifications import (
            extract_opened_pr_url,
        )

        if final_status != "SUCCEEDED" or self._opened_pr is not None:
            return None
        if not self._publication_lookup_enabled() or self._publication_is_resume():
            return None
        result = merged_result if isinstance(merged_result, dict) else {}
        if extract_opened_pr_url(result) or result.get(REPORT_PUBLICATION_RESULT_KEY):
            return None
        branch = self._publication_target_branch()
        if getattr(self, "_post_exec_no_commits", False):
            return (
                f"the post-execution git step found no commits on {branch}, "
                "so nothing was pushed and no pull request was opened"
            )
        return (
            f"no pull request exists for branch {branch}: the push or the "
            "pull request request did not complete (see the execution log)"
        )

    def _publication_side_effect_evidence(
        self, agent_result: Dict[str, Any]
    ) -> Optional[str]:
        """Why this failed attempt already published, or ``None``.

        The post-exec block can fail after it pushed and opened a PR (the
        2026-09-25 ``unbound variable`` abort one line after
        ``PR create HTTP 201``). A non-zero exit then does not mean "no side
        effects", and relaunching from a fresh clone would redo the work
        against a branch and PR that already exist.
        """
        opened = self._opened_pr
        if opened is not None and not (
            getattr(self, "_opened_pr_by_lookup", False)
            and self._publication_is_resume()
        ):
            # The URL stays off this string. It is logged with the retry
            # decision, and a pull-request URL can carry a credential.
            return "a pull request is bound"
        if getattr(self, "_remote_branch_published", False):
            return "the branch now exists on the remote"
        lines = [
            str(line) for line in self.execution_logger.get_agent_output_lines()[-400:]
        ]
        lines.extend(str(agent_result.get("error_message") or "").splitlines())
        for line in lines:
            for label, pattern in _PUBLICATION_SIDE_EFFECT_PATTERNS:
                if pattern.search(line):
                    return f"the log shows {label}"
        return None

    async def _start_queued_followup(self) -> None:
        """Start the single follow-up resume queued while this run was going.

        Comments that arrive during a run set ``result.pending_followup``
        instead of starting a competing execution; many comments collapse into
        one flag, so exactly one follow-up run is started here.
        """
        if self.execution_log is None or self.flow is None:
            return
        try:
            followup = take_pending_followup(self.db, self.execution_log)
            if not followup:
                return
            event_data = dict(self.execution_log.trigger_event_details or {})
            resume = dict(event_data.get("_resume") or {})
            resume["execution_id"] = str(self.execution_log.id)
            # The session to resume is the one this execution just ran; a
            # fresh capture replaces whatever older id the metadata carried.
            # The in-memory capture wins: it is authoritative for this run
            # even when the row write was skipped or the object is stale.
            cli_session = self._agent_session or resume_cli_session_of(
                self.execution_log
            )
            if isinstance(cli_session, dict) and cli_session.get("session_id"):
                resume["cli_session"] = dict(cli_session)
            if followup.get("pr_url"):
                resume["pr_url"] = followup["pr_url"]
            if followup.get("source_branch"):
                resume["source_branch"] = followup["source_branch"]
            if followup.get("comment_url"):
                resume["comment_url"] = followup["comment_url"]
            resume["followup_of_execution_id"] = str(self.execution_log.id)
            event_data["_resume"] = resume
            event_data.pop("test_mode", None)

            pr_url = resume.get("pr_url")
            opener = self.execution_log
            if pr_url:
                found = find_bound_execution(self.db, self.flow.id, pr_url)
                if found is not None:
                    opener = found
            cap = max_resumes_per_pr(self.flow)
            started = resume_count(opener)
            if started >= cap:
                logger.info(
                    "Skipping queued follow-up for execution %s: already "
                    "started %s/%s resumes for this PR",
                    self.execution_log.id,
                    started,
                    cap,
                )
                return
            resume["resume_index"] = note_resume_started(self.db, opener)
            event_data["_resume"] = resume

            from preloop.services.flow_trigger_service import FlowTriggerService

            trigger_service = FlowTriggerService(self.db)
            await trigger_service._start_flow_execution(
                flow=self.flow,
                event_data=event_data,
                nats_client=self.nats_client,
                source_execution=self.execution_log,
            )
            logger.info(
                "Started queued follow-up resume after execution %s (index %s)",
                self.execution_log.id,
                resume.get("resume_index"),
            )
        except Exception:
            logger.warning(
                "Failed to start the queued follow-up resume for execution %s",
                getattr(self.execution_log, "id", None),
            )

    def _note_inplace_nudge(self, *, source: str) -> None:
        """Record that the agent script ran its own completion reminder.

        Emitted once per execution as the ``completion_nudge`` timeline
        event, whether the marker was seen live or recovered from the
        post-exit log refetch. The orchestrator does not nudge again after
        this: the agent has already been asked, in the container where the
        work happened, and asking twice is two model calls for one answer.

        Args:
            source: Where the marker was observed (``live_stream`` or
                ``post_exit_rescan``).
        """
        self._inplace_nudge_seen = True
        if self._inplace_nudge_logged:
            return
        self._inplace_nudge_logged = True
        self.execution_logger.log_milestone(
            "completion_nudge",
            {
                "mode": "in_place",
                "source": source,
                "agent_type": self.agent_type,
            },
        )
        logger.info("In-place completion nudge observed (source=%s)", source)

    def _note_no_commits(self, line: str) -> None:
        """Record the container's report that the branch carried no commit.

        One line per run, printed by the post-execution git block right where
        it would otherwise push. Kept as a fact about the run, not a verdict:
        a successful review flow legitimately commits nothing. The terminal
        path combines it with other facts: with an explicit agent failure it
        is ``agent_no_progress``; on a fresh run configured to open a pull
        request that ended without one it names the ``publication_missing``
        reason (see ``_missing_publication_reason``).

        Args:
            line: The ``PRELOOP_NO_COMMITS <branch>`` line as printed.
        """
        if self._post_exec_no_commits:
            return
        self._post_exec_no_commits = True
        logger.info("Post-execution git block found no commit on the working branch")

    def _no_progress_guard_config(self) -> Optional[NoProgressGuardConfig]:
        """The live guard's deadlines for this flow, or None when it is off."""
        return parse_guard_config(getattr(self.flow, "agent_config", None))

    async def _probe_workspace_changed(
        self, agent_executor: Any, session_reference: str
    ) -> Optional[bool]:
        """Ask the runtime whether anything in the checkout has changed yet.

        Args:
            agent_executor: The executor owning the live session.
            session_reference: The live session.

        Returns:
            True when the workspace holds a tracked or untracked change,
            False when it is provably clean, and None when the runtime cannot
            answer (no probe support, an exec failure, no repository). None is
            not "clean": the guard stops runs, and a stop must never rest on a
            probe that did not run.
        """
        probe = getattr(agent_executor, "probe_workspace_changed", None)
        if not callable(probe):
            return None
        try:
            answer = await probe(session_reference)
        except Exception as probe_error:
            logger.warning(
                "Workspace progress probe failed for %s: %s",
                session_reference,
                type(probe_error).__name__,
            )
            return None
        return answer if isinstance(answer, bool) else None

    async def _check_no_progress(
        self, agent_executor: Any, session_reference: str, elapsed: int
    ) -> bool:
        """Nudge, then stop, a live run that has changed nothing at all.

        Called once per poll iteration. The probe itself runs at most every
        :data:`NO_PROGRESS_PROBE_INTERVAL_SECONDS` seconds and only after the
        configured deadline is in reach, so an enabled guard costs one cheap
        exec a minute for the runs it is watching and nothing for the rest.

        The sequence is: one nudge at ``no_progress_after_seconds``, then a
        stop at ``no_progress_grace_seconds`` after it. The first observed
        change ends the guard for the rest of the run, because a run that has
        started editing is exactly the run this must never interrupt.

        Args:
            agent_executor: The executor owning the live session.
            session_reference: The live session.
            elapsed: Seconds this attempt has been monitored.

        Returns:
            True when the caller must stop the run as ``agent_no_progress``.
        """
        if (self.trigger_event_data or {}).get("_conversation_id"):
            from preloop.models.crud import flow_conversation as conversations

            thread = conversations.get(
                self.db,
                uuid.UUID(self.trigger_event_data["_conversation_id"]),
                self.flow.account_id,
            )
            if thread and thread.state == "waiting":
                return False
        config = self._no_progress_guard_config()
        if config is None or self._workspace_change_seen:
            return False
        if elapsed < config.after_seconds:
            return False
        if (
            self._no_progress_last_probe_at is not None
            and elapsed - self._no_progress_last_probe_at
            < NO_PROGRESS_PROBE_INTERVAL_SECONDS
        ):
            return False

        self._no_progress_last_probe_at = elapsed
        changed = await self._probe_workspace_changed(agent_executor, session_reference)
        if changed is None:
            return False
        if changed:
            # Never nudged, never stopped: this run is working.
            self._workspace_change_seen = True
            logger.info(
                "Workspace change observed at %ss; no-progress guard stands down",
                elapsed,
            )
            return False

        if self._no_progress_nudged_at is None:
            await self._nudge_no_progress(
                agent_executor, session_reference, elapsed, config
            )
            return False

        if elapsed - self._no_progress_nudged_at < config.grace_seconds:
            return False

        self.execution_logger.log_milestone(
            "no_progress_stop",
            {
                "elapsed": elapsed,
                "after_seconds": config.after_seconds,
                "grace_seconds": config.grace_seconds,
                "agent_type": self.agent_type,
            },
        )
        logger.warning(
            "Stopping execution %s after %ss with no change in the workspace",
            self.execution_log.id if self.execution_log else "unknown",
            elapsed,
        )
        return True

    async def _nudge_no_progress(
        self,
        agent_executor: Any,
        session_reference: str,
        elapsed: int,
        config: NoProgressGuardConfig,
    ) -> None:
        """Deliver the one live reminder, or record that it was not possible.

        The reminder is the same in-place mechanism the completion contract
        uses (same container, same workspace, same harness session) with the
        opposite instruction: start implementing, or write ``result.json``
        with the blocker. A runtime that cannot be resumed in place gets no
        reminder, only the stop that follows the grace period, and the
        timeline says so.

        Args:
            agent_executor: The executor owning the live session.
            session_reference: The live session.
            elapsed: Seconds without a workspace change.
            config: The guard's deadlines, for the timeline event.
        """
        # The clock starts whether or not the reminder could be delivered:
        # the grace period is what the run is given after the deadline, and
        # a runtime nobody can talk to does not earn an unbounded one.
        self._no_progress_nudged_at = elapsed
        supported = (
            getattr(agent_executor, "supports_inplace_completion_nudge", False) is True
        )
        deliver = getattr(agent_executor, "deliver_live_nudge", None)
        delivered = False
        detail: Optional[str] = None
        if supported and callable(deliver):
            try:
                delivered = bool(
                    await deliver(
                        session_reference,
                        build_no_progress_nudge_prompt(elapsed),
                    )
                )
            except Exception as nudge_error:
                detail = _exception_message(nudge_error)
                logger.warning(
                    "Live no-progress nudge failed: session_id=%s", session_reference
                )
        elif not supported:
            detail = "runtime cannot resume its session in place"
        else:
            detail = "runtime has no live nudge channel"

        self.execution_logger.log_milestone(
            "no_progress_nudge",
            {
                "elapsed": elapsed,
                "after_seconds": config.after_seconds,
                "grace_seconds": config.grace_seconds,
                "delivered": delivered,
                "agent_type": self.agent_type,
                "detail": detail,
            },
        )
        await self._publish_update(
            "no_progress_nudge",
            {
                "elapsed": elapsed,
                "delivered": delivered,
                "grace_seconds": config.grace_seconds,
            },
        )
        await self._emit_execution_warning(
            (
                f"No change in the workspace after {elapsed // 60} minutes. "
                "The agent was reminded to start implementing."
                if delivered
                else (
                    f"No change in the workspace after {elapsed // 60} minutes. "
                    "This runtime cannot be reminded in place, so the run will "
                    "be stopped if nothing changes."
                )
            ),
            details={"elapsed": elapsed, "delivered": delivered},
        )

    def _note_inplace_nudge_result(self, line: str) -> None:
        """Record the exit code of the in-place reminder round."""
        self._inplace_nudge_seen = True
        exit_code: Optional[int] = None
        _, _, tail = line.partition("exit=")
        try:
            exit_code = int(tail.strip().split()[0])
        except (ValueError, IndexError):
            exit_code = None
        self.execution_logger.log_milestone(
            "completion_nudge_result",
            {"mode": "in_place", "exit_code": exit_code},
        )

    def _scan_inplace_nudge_markers(self, lines: List[str]) -> None:
        """Recover the in-place nudge markers from refetched logs.

        The live stream is best-effort; the same reconnect that loses a
        sentinel can lose these. The complete post-exit logs are the
        authoritative view, so they are rescanned before the orchestrator
        decides whether to start a nudge session of its own.
        """
        for line in _armed_log_lines(lines):
            if line == COMPLETION_NUDGE_MARKER:
                self._note_inplace_nudge(source="post_exit_rescan")
            elif line.startswith(COMPLETION_NUDGE_RESULT_MARKER):
                if not self._inplace_nudge_logged:
                    self._note_inplace_nudge(source="post_exit_rescan")
                self._inplace_nudge_seen = True
            elif line.startswith(COMPLETION_NUDGE_UNSUPPORTED_MARKER):
                self._inplace_nudge_unsupported = True

    def _accept_wider_completion_signal(
        self, agent_executor: Any, result_artifact: Optional[Dict[str, Any]]
    ) -> bool:
        """Whether a bare result.json counts as completion for this runtime.

        The fallback for runtimes that cannot be resumed in place (gemini,
        aider, openhands, remote runners): there is nobody left to ask, so a
        report the agent actually wrote is the best evidence available. A
        non-empty JSON object at ``/workspace/result.json`` is accepted as
        completion even when its status vocabulary is not one Preloop
        recognizes, except for known failure and incomplete statuses
        (``timeout``, ``cancelled``, ``in_progress``, ...): those say the
        work did not finish and must not be recorded as success. An explicit
        failure status is usually decided earlier; the check here is the
        last line of defence on this path.

        Runtimes that CAN resume are deliberately excluded: for them the
        agent was asked directly and declined to confirm, which is a much
        stronger signal than the presence of a file.

        The capability check is a strict identity test against ``False``, the
        mirror of the ``supports_confirmation_nudge is True`` check: widening
        what counts as success is a safety decision, so it is taken only for
        a runtime that positively declares it cannot be resumed, never for an
        executor whose capability is merely unknown (a mock, a partially
        implemented runtime), which keeps failing closed.
        """
        if (
            getattr(agent_executor, "supports_inplace_completion_nudge", None)
            is not False
        ):
            return False
        if self._inplace_nudge_seen:
            return False
        if not isinstance(result_artifact, dict) or not result_artifact:
            return False
        status = result_artifact.get("status")
        if isinstance(status, str):
            normalized = status.strip().lower()
            if (
                normalized in RESULT_ARTIFACT_FAILURE_STATUSES
                or normalized in RESULT_ARTIFACT_INCOMPLETE_STATUSES
            ):
                return False
        return True

    async def _resolve_missing_confirmation(
        self,
        agent_executor: Any,
        session_reference: str,
        result: Any,
        result_artifact: Optional[Dict[str, Any]],
    ) -> tuple[str, Optional[str], Optional[Dict[str, Any]]]:
        """Decision ladder for an exit-0 run with no success confirmation.

        Order (cheapest first):
          1. Layer 3 — refetch the complete runtime logs and rescan for the
             exact-line sentinel (covers the lost-stream-tail edge), and for
             the in-place completion-nudge markers.
          2. Layer 2 — one confirmation-round nudge, skipped when the agent
             script already nudged itself in place (the cheap layer) or when
             the run recorded actions a nudge could repeat.
          3. Wider completion signals for runtimes that cannot be resumed at
             all: a non-empty result.json is accepted as completion.
          4. Fail closed with the standard missing-confirmation message.

        Returns ``(final_status, error_message, result_artifact)``.
        """
        if self.execution_log is not None:
            failure = crud_flow_execution.current_failure(
                self.db, execution_id=self.execution_log.id
            )
            if (
                failure
                and failure.get("failure_category") == "context_truncated_suspected"
            ):
                return "FAILED", failure["error_message"], result_artifact
        # Layer 3: post-exit full-log refetch + sentinel rescan.
        refetched_lines = await self._refetch_exited_session_logs(
            agent_executor, session_reference
        )
        self._scan_inplace_nudge_markers(refetched_lines)
        sentinel_found = _sentinel_in_log_lines(refetched_lines)
        self.execution_logger.log_milestone(
            "post_exit_log_rescan",
            {
                "sentinel_found": sentinel_found,
                "line_count": len(refetched_lines),
            },
        )
        if sentinel_found:
            logger.info(
                "Post-exit log rescan found the success sentinel that the "
                "live stream missed — treating the run as confirmed."
            )
            self._success_sentinel_seen.set()
            return result.status.value, result.error_message, result_artifact

        # Layer 2: one-shot confirmation round.
        nudge = await self._run_confirmation_nudge(agent_executor, refetched_lines)
        nudge_outcome = nudge.get("outcome")
        nudge_artifact = nudge.get("artifact")
        merged_artifact = result_artifact
        if isinstance(nudge_artifact, dict):
            # "Completing" result.json: keep the rich original report (if
            # any) and let the nudge's completion fields land on top.
            merged_artifact = (
                {**result_artifact, **nudge_artifact}
                if isinstance(result_artifact, dict)
                else nudge_artifact
            )
            merged_artifact = self._persist_merged_artifact(
                merged_artifact, session_reference=session_reference
            )

        if nudge_outcome == "confirmed_success":
            return result.status.value, result.error_message, merged_artifact

        if nudge_outcome == "explicit_failure":
            reason = nudge.get("reason") or "no reason given"
            return (
                "FAILED",
                "Agent stated in the confirmation round that the original "
                f"task did not complete: {reason}",
                merged_artifact,
            )

        # Wider completion signals, for runtimes that cannot be resumed.
        if self._accept_wider_completion_signal(agent_executor, merged_artifact):
            assert merged_artifact is not None
            logger.info(
                "Accepting a written result.json as the completion signal for "
                "a runtime that cannot be resumed in place."
            )
            self.execution_logger.log_milestone(
                "completion_signal_accepted",
                {
                    "signal": "result_artifact_present",
                    "agent_type": self.agent_type,
                    "keys": sorted(merged_artifact.keys())[:20],
                },
            )
            return result.status.value, result.error_message, merged_artifact

        # Fail closed: no confirmation even after the ladder.
        logger.warning(
            f"Agent exited with SUCCEEDED status (exit_code={result.exit_code}) "
            f"but neither success-confirmation channel was used "
            f"(no sentinel in logs, no result.json success status). "
            f"Overriding status to FAILED."
        )
        self.execution_logger.log_milestone(
            "success_confirmation_missing",
            {
                "original_status": result.status.value,
                "exit_code": result.exit_code,
                "sentinel_seen": False,
                "artifact_confirmation": _result_artifact_confirmation(result_artifact),
                "nudge_outcome": nudge_outcome,
                "inplace_nudge": self._inplace_nudge_seen,
                "inplace_nudge_unsupported": self._inplace_nudge_unsupported,
            },
        )
        # When no error heuristics fired (result.error_message is empty),
        # say explicitly that the run failed ONLY for missing confirmation,
        # and name both channels — operators must be able to tell this
        # class apart from real failures at a glance.
        model_turns = 0
        for line in refetched_lines:
            try:
                event = json.loads(line)
            except (ValueError, TypeError):
                continue
            if isinstance(event, dict) and event.get("type") == "turn.completed":
                model_turns += 1
        if self.execution_log is not None:
            from preloop.models.crud import crud_api_usage

            usage = crud_api_usage.get_gateway_usage_for_execution(
                self.db, str(self.execution_log.id)
            )
            requests = usage.get("api_requests")
            if isinstance(requests, int):
                model_turns = max(model_turns, requests)
        tool_calls = self.tool_calls_count
        error_message = result.error_message or (
            f"Observed {model_turns} model turns, {tool_calls} tool calls. "
            "Agent exited with code 0 but did not confirm "
            "success on either channel: the "
            f"{FLOW_SUCCESS_SENTINEL} sentinel was not printed "
            "and no result.json with a recognized completion "
            'status (top-level {"status": "success"} or an '
            "audit verdict such as pass, pass_with_findings, "
            "or fail) was written."
        )
        if self._inplace_nudge_seen and not result.error_message:
            # Name the reminder round: an operator reading this should not
            # have to open the timeline to learn the agent was asked again.
            error_message += (
                " The agent was reminded once in its own container and still "
                "did not confirm."
            )
        if not result.error_message and tool_calls > 0:
            error_message += self._native_result_hint()
        return "FAILED", error_message, result_artifact

    def _native_result_hint(self) -> str:
        """Name the native-result flag in a Codex no-confirmation failure.

        A Codex review that exits 0 without a result document is the case
        native structured results exist for, so the message says whether the
        flag was on for this run and where it is documented. When it was on,
        it also says what was observed: no final answer, an answer that is
        not JSON (or not an object), or one that does not match the schema,
        with the failing paths.

        Returns:
            The sentence to append, or an empty string for other agents.
        """
        from preloop.services.flow_result_schema import (
            NATIVE_ANSWER_NOT_JSON,
            NATIVE_ANSWER_NOT_OBJECT,
            NO_NATIVE_ANSWER,
            RESULT_SCHEMA_MESSAGE_PATHS,
        )
        from preloop.services.native_result import (
            NATIVE_RESULT_DOC,
            native_result_enabled,
        )

        if str(getattr(self, "agent_type", "") or "").lower() != "codex":
            return ""
        enabled = getattr(self, "_native_result_effective", None)
        if enabled is None:
            enabled = native_result_enabled(
                getattr(getattr(self, "flow", None), "agent_config", None)
            )
        if not enabled:
            return (
                " agent_config.native_result was off for this run; set it to "
                "true with an enabled result_schema so the Codex CLI writes "
                f"result.json itself (see {NATIVE_RESULT_DOC})."
            )
        validation = getattr(self, "_result_schema_validation", None)
        errors = validation.get("errors") if isinstance(validation, dict) else None
        errors = errors if isinstance(errors, list) else []
        first = str(errors[0].get("message")) if errors else ""
        if isinstance(validation, dict) and validation.get("valid") is True:
            observed = "its final answer did not report a completed review"
        elif first == NATIVE_ANSWER_NOT_JSON:
            observed = "the final answer it wrote was not valid JSON"
        elif first == NATIVE_ANSWER_NOT_OBJECT:
            observed = "the final answer it wrote was not a JSON object"
        elif errors and first != NO_NATIVE_ANSWER:
            paths = list(dict.fromkeys(str(error.get("path")) for error in errors))
            named = ", ".join(paths[:RESULT_SCHEMA_MESSAGE_PATHS])
            if len(paths) > RESULT_SCHEMA_MESSAGE_PATHS:
                named += ", ..."
            observed = (
                f"its final answer did not match the flow result schema at {named}"
            )
        else:
            observed = (
                "no final answer was captured: the last session ended without "
                "writing one"
            )
        return (
            " agent_config.native_result was on for this run, so the Codex "
            "CLI was asked for a final answer that matches the flow result "
            f"schema; {observed}. See {NATIVE_RESULT_DOC}."
        )

    async def _run_confirmation_nudge(
        self, agent_executor: Any, prior_log_lines: List[str]
    ) -> Dict[str, Any]:
        """Layer 2: re-invoke the agent ONCE to confirm or deny completion.

        The nudge is a fresh, cheap invocation carrying prior context (head
        of the original prompt + tail of the previous run's output, bounded
        by ``flow_confirmation_nudge_max_tokens``). Its only job: if and only
        if the original task completed, confirm through the
        originally-instructed channel (result.json preferred, sentinel also
        accepted); otherwise state the failure plainly.

        Single-shot by construction (``_confirmation_nudge_attempted``) and a
        graceful no-op for runtimes that cannot cheaply re-invoke with prior
        context (``supports_confirmation_nudge`` is not ``True``). Every call
        logs the ``confirmation_nudge_used`` milestone with its outcome.

        Returns a dict with ``outcome`` and, when available, ``reason`` /
        ``artifact``. Outcomes: ``confirmed_success``, ``explicit_failure``,
        ``no_confirmation``, ``timeout``, ``error``,
        ``skipped_already_used``, ``skipped_unsupported_runtime``,
        ``skipped_no_execution_context``.
        """

        def _finish(
            outcome: str,
            *,
            reason: Optional[str] = None,
            artifact: Optional[Dict[str, Any]] = None,
            channel: Optional[str] = None,
            extra: Optional[Dict[str, Any]] = None,
        ) -> Dict[str, Any]:
            details: Dict[str, Any] = {"outcome": outcome}
            if channel:
                details["channel"] = channel
            if reason:
                details["reason"] = str(reason)[:500]
            if extra:
                details.update(extra)
            self.execution_logger.log_milestone("confirmation_nudge_used", details)
            logger.info(f"Confirmation nudge outcome: {outcome}")
            return {"outcome": outcome, "reason": reason, "artifact": artifact}

        if self._confirmation_nudge_attempted:
            # One round max — even across flow-level retry attempts.
            return _finish("skipped_already_used")
        self._confirmation_nudge_attempted = True

        if self._inplace_nudge_seen:
            # The agent script already asked, in the container where the work
            # happened. A second round would be a second model call for the
            # same answer, from a session that knows strictly less.
            log_lines = (
                prior_log_lines or self.execution_logger.get_agent_output_lines()
            )
            armed_lines = _armed_log_lines(log_lines)
            # A truncated tail may retain only the result marker. The
            # observed in-place round still makes its explicit failure useful.
            nudge_start = (
                armed_lines.index(COMPLETION_NUDGE_MARKER) + 1
                if COMPLETION_NUDGE_MARKER in armed_lines
                else 0
            )
            failure_reason = _failure_report_in_log_lines(armed_lines[nudge_start:])
            if failure_reason is not None:
                return _finish(
                    "explicit_failure",
                    reason=failure_reason,
                    channel="inplace_failure_report",
                )
            return _finish("skipped_inplace_nudge_used")

        actions_taken = self.execution_logger.get_actions_taken()
        if actions_taken:
            # A nudge re-invokes the agent. Once side effects are on record
            # (a posted comment, a push), a model that decides to "finish the
            # job" repeats them, and a duplicate review comment is worse than
            # a run reported as unconfirmed.
            return _finish(
                "skipped_actions_recorded",
                extra={"action_count": len(actions_taken)},
            )

        # Strict identity check: mock executors (AsyncMock) auto-create
        # truthy attributes, and an accidental nudge in tests or on an
        # unvalidated runtime must be impossible.
        if getattr(agent_executor, "supports_confirmation_nudge", False) is not True:
            return _finish(
                "skipped_unsupported_runtime",
                extra={"agent_type": getattr(agent_executor, "agent_type", None)},
            )

        context = self._execution_context
        if not isinstance(context, dict) or not context.get("prompt"):
            return _finish("skipped_no_execution_context")

        max_tokens = max(256, int(settings.flow_confirmation_nudge_max_tokens))
        timeout_seconds = confirmation_nudge_timeout_seconds()
        log_lines = prior_log_lines or self.execution_logger.get_agent_output_lines()

        nudge_context = dict(context)
        nudge_context["prompt"] = _build_confirmation_nudge_prompt(
            context["prompt"], log_lines, max_tokens
        )
        # No clone, no custom commands, no post-exec push/PR: the nudge must
        # not repeat side effects of the original run.
        nudge_context["git_clone_config"] = None
        nudge_context["custom_commands"] = None
        nudge_context["confirmation_nudge"] = True
        # The nudge is a second session for the SAME execution, started while
        # the original agent Job still exists (it lingers until its TTL). It
        # therefore needs its own runtime session name, or the nudge can only
        # ever fail with a 409 name conflict on Kubernetes.
        nudge_context[AGENT_SESSION_SUFFIX_KEY] = "nudge"
        # Token ceiling for runtimes that honor model parameters; the prompt
        # budget above enforces the input side regardless. The nudge ceiling
        # is a hard cap: a larger limit inherited from the flow's model is
        # clamped down, while a tighter pre-existing limit is respected.
        model_parameters = dict(context.get("model_parameters") or {})
        existing_limit = model_parameters.get("max_output_tokens")
        if isinstance(existing_limit, int) and 0 < existing_limit < max_tokens:
            model_parameters["max_output_tokens"] = existing_limit
        else:
            model_parameters["max_output_tokens"] = max_tokens
        nudge_context["model_parameters"] = model_parameters

        try:
            nudge_reference, nudge_executor = await self._start_agent_session(
                nudge_context
            )
        except Exception as start_error:
            return _finish("error", reason=_exception_message(start_error))

        try:
            poll_interval = 5
            elapsed = 0
            status: Optional[AgentStatus] = None
            terminal = (
                AgentStatus.SUCCEEDED,
                AgentStatus.FAILED,
                AgentStatus.STOPPED,
            )
            while elapsed < timeout_seconds:
                try:
                    status = await nudge_executor.get_status(nudge_reference)
                except Exception as status_error:
                    logger.warning(
                        f"Nudge status check failed: {type(status_error).__name__}"
                    )
                if status in terminal:
                    break
                await asyncio.sleep(poll_interval)
                elapsed += poll_interval

            if status not in terminal:
                try:
                    await nudge_executor.stop(nudge_reference)
                except Exception as stop_error:
                    # Best-effort stop of the timed-out nudge session; the
                    # finally block still runs cleanup, and we fail closed
                    # with the timeout outcome either way.
                    logger.warning(
                        f"Failed to stop timed-out nudge session: {type(stop_error).__name__}"
                    )
                return _finish(
                    "timeout",
                    extra={
                        "timeout_seconds": timeout_seconds,
                        "session_reference": nudge_reference,
                    },
                )

            nudge_logs: List[str] = []
            try:
                fetched = await nudge_executor.get_logs(nudge_reference, tail=None)
                if isinstance(fetched, list):
                    nudge_logs = [line for line in fetched if isinstance(line, str)]
            except Exception as log_error:
                logger.warning(
                    f"Failed to fetch nudge logs: {type(log_error).__name__}"
                )

            artifact = await self._capture_result_artifact(
                nudge_executor, nudge_reference
            )
            artifact_confirmation = _result_artifact_confirmation(artifact)
            failure_reason = _failure_report_in_log_lines(nudge_logs)

            # An explicit failure statement wins over everything, mirroring
            # the main completion contract.
            if artifact_confirmation == "failure" or failure_reason is not None:
                reason = failure_reason
                if reason is None and isinstance(artifact, dict):
                    reason = (
                        artifact.get("reason")
                        or artifact.get("error")
                        or artifact.get("summary")
                        or f"result.json status={artifact.get('status')!r}"
                    )
                return _finish(
                    "explicit_failure",
                    reason=reason,
                    artifact=artifact,
                    channel=(
                        "result_artifact"
                        if artifact_confirmation == "failure"
                        else "failure_line"
                    ),
                )

            if artifact_confirmation == "success" or _sentinel_in_log_lines(nudge_logs):
                return _finish(
                    "confirmed_success",
                    artifact=artifact,
                    channel=(
                        "result_artifact"
                        if artifact_confirmation == "success"
                        else "sentinel"
                    ),
                )

            return _finish(
                "no_confirmation",
                extra={
                    "nudge_status": status.value
                    if isinstance(status, AgentStatus)
                    else None,
                    "session_reference": nudge_reference,
                },
            )
        except Exception as nudge_error:
            return _finish("error", reason=_exception_message(nudge_error))
        finally:
            try:
                await nudge_executor.cleanup()
            except Exception as cleanup_error:
                logger.warning(
                    f"Error during nudge executor cleanup: {type(cleanup_error).__name__}"
                )

    def _execution_timeout_budget(self) -> TimeoutBudget:
        """Resolve the wall-clock budget for this execution.

        A flow that carries ``timeout_seconds`` sets its own budget; every
        other flow keeps the global default. The value is clamped so that a
        bad number cannot make a flow unrunnable or let one hold a worker
        slot indefinitely.
        """
        pinned = getattr(self, "_monitor_budget", None)
        if isinstance(pinned, TimeoutBudget):
            return pinned
        seconds, source = resolve_flow_timeout_seconds(self.flow)
        return self._budget_after_park(TimeoutBudget(seconds=seconds, source=source))

    def _execution_deadline(self, budget: TimeoutBudget) -> ExecutionDeadline:
        """The one deadline this execution runs against, created once.

        Anchored at ``launch_requested_at`` (read fresh from the row, so a
        worker that resumes monitoring after a handoff gets the same anchor),
        else ``start_time``, else now. Every attempt and retry shares it.
        """
        existing = getattr(self, "_deadline", None)
        if existing is not None:
            return existing
        anchor: Optional[datetime] = None
        execution = self.execution_log
        if execution is not None:
            stored: tuple = ()
            try:
                row = crud_flow_execution.get(self.db, id=execution.id, refresh=True)
                if row is not None:
                    stored = (row.launch_requested_at, row.start_time)
            except Exception:
                logger.debug("Could not read the launch time", exc_info=True)
            for candidate in (
                *stored,
                getattr(execution, "launch_requested_at", None),
                getattr(execution, "start_time", None),
            ):
                # Unit fixtures use mocks; only a real timestamp anchors.
                if isinstance(candidate, datetime):
                    anchor = _aware(candidate)
                    break
        deadline = ExecutionDeadline(
            anchor=anchor or _utcnow(), budget_seconds=budget.seconds
        )
        self._deadline = deadline
        return deadline

    def _name_stream_stall(
        self, timeout_result: Dict[str, Any], budget: TimeoutBudget
    ) -> None:
        """Say so when a timed-out run was waiting on a silent model stream.

        Without this, a run that spent its budget on a stream that sent
        nothing reads exactly like a run that needed more time (issue #872).
        When the log shows the stall was still on at the deadline, the
        message names it, ``failure_category`` is ``model_stream_idle``, and
        ``result.stream_stall`` carries the evidence. Otherwise the result is
        left as the plain timeout it is.

        Args:
            timeout_result: The monitor's timeout result, updated in place.
            budget: The budget that expired.
        """
        stall = detect_stream_stall(self.execution_logger.get_agent_output_lines())
        if stall is None:
            return
        evidence = stall.as_result()
        timeout_result["error_message"] = stall.timeout_message(
            budget.seconds, budget.label()
        )
        timeout_result["failure_category"] = FAILURE_CATEGORY_MODEL_STREAM_IDLE
        result = timeout_result.get("result")
        result = dict(result) if isinstance(result, dict) else {}
        result[STREAM_STALL_RESULT_KEY] = evidence
        timeout_result["result"] = result
        self.execution_logger.log_milestone("agent_stream_stalled", evidence)

    def _explain_model_call_timeout(
        self, timeout_result: dict[str, Any], budget: TimeoutBudget, elapsed: int
    ) -> None:
        """Use a recorded model call to explain an expired agent deadline.

        Args:
            timeout_result: The monitor's timeout result, updated in place.
            budget: The budget that expired.
            elapsed: Wall-clock seconds since launch.
        """
        context = self._execution_context
        if context is None:
            context = {"agent_config": self.flow.agent_config}
        idle_seconds = resolve_stream_idle_timeout_seconds(
            context.get("agent_config"),
            context.get("flow_timeout_seconds", budget.seconds),
        )
        try:
            evidence = crud_api_usage.find_model_call_timeout_evidence(
                self.db,
                execution_id=self.execution_log.id,
                account_id=self.flow.account_id,
                idle_seconds=idle_seconds,
            )
        except SQLAlchemyError:
            self.db.rollback()
            logger.warning(
                "Could not read model call evidence for an execution timeout"
            )
            return
        self._end_read_transaction()
        if evidence is None:
            return

        duration, status_code = evidence
        call = (
            f"A model call took {duration:g} seconds and returned HTTP {status_code}."
        )
        if timeout_result.get("failure_category") == FAILURE_CATEGORY_MODEL_STREAM_IDLE:
            timeout_result["error_message"] += f" {call}"
            return

        setting = f"agent_config.{STREAM_IDLE_TIMEOUT_CONFIG_KEY}"
        if duration > idle_seconds:
            category = FAILURE_CATEGORY_MODEL_STREAM_IDLE
            advice = (
                f"The stream idle bound was {idle_seconds} seconds. "
                f"Lower {setting} to give up on a silent stream sooner, "
                "or try a different model or provider."
            )
        else:
            category = FAILURE_CATEGORY_MODEL_TRANSIENT
            advice = (
                "Check the provider or try a different model. "
                f"The stream idle bound was {idle_seconds} seconds and can be set "
                f"with {setting}."
            )
        timeout_result["error_message"] = budget.timeout_message(
            elapsed, advice=f"{call} {advice}"
        )
        timeout_result["failure_category"] = category

    def _chain_consumed_seconds(self) -> int:
        """Agent wall clock already spent by the park chain this run continues."""
        from preloop.services.approval_park import consumed_seconds_from_details

        if (self.trigger_event_data or {}).get("_conversation_id"):
            from preloop.services.flow_conversations import consumed_seconds

            return consumed_seconds(
                self.db,
                uuid.UUID(self.trigger_event_data["_conversation_id"]),
                self.execution_log.id,
            )
        return consumed_seconds_from_details(self.trigger_event_data)

    def _budget_after_park(self, budget: TimeoutBudget) -> TimeoutBudget:
        """Charge a resumed run only the remainder of its flow's budget.

        Without this, every park would hand the run a fresh full budget and a
        flow could be resumed indefinitely. With it, the budget pauses while
        parked and resumes where it stopped.
        """
        consumed = self._chain_consumed_seconds()
        if consumed <= 0:
            return budget
        remaining = max(
            0
            if (self.trigger_event_data or {}).get("_conversation_id")
            else FLOW_TIMEOUT_SECONDS_MIN,
            budget.seconds - consumed,
        )
        logger.info(
            "Resumed execution budget: %ss of %ss remain after %ss spent "
            "before the park",
            remaining,
            budget.seconds,
            consumed,
        )
        return TimeoutBudget(
            seconds=remaining, source=budget.source, consumed_seconds=consumed
        )

    def _end_read_transaction(self) -> None:
        """End the session transaction before a wait, keeping loaded state.

        ``release_transaction`` commits, and a default commit expires every
        loaded instance. The next ``self.execution_log.id`` (log lines,
        ``_publish_update``) would then lazy-load the row and reopen a
        transaction just before the NATS publish or agent call it was meant
        to avoid. The monitor never relied on expiry between polls (it
        committed rarely before this was added) and reads what must be fresh
        with explicit queries, so the commit here keeps loaded state.
        """
        previous = self.db.expire_on_commit
        self.db.expire_on_commit = False
        try:
            release_transaction(self.db)
        finally:
            self.db.expire_on_commit = previous

    def _read_pending_park_request(self) -> Optional[Dict[str, Any]]:
        """Return the unconfirmed park request for this execution, if any."""
        from preloop.models.crud import crud_flow_execution

        # A stop in the pre-park window writes durable intent (and often
        # STOPPED) before this monitor notices the agent exited. Confirming
        # the park here would resurrect WAITING_FOR_CHILDREN over a row the
        # operator just stopped.
        if crud_flow_execution.get_stop_request(
            self.db, execution_id=self.execution_log.id
        ):
            return None
        current = crud_flow_execution.get(
            self.db, id=self.execution_log.id, refresh=True
        )
        if current is not None and str(current.status or "").upper() in (
            crud_flow_execution.TERMINAL_EXECUTION_STATUSES
        ):
            return None
        park_request = crud_flow_execution.get_park_request(
            self.db,
            execution_id=self.execution_log.id,
        )
        if not park_request or park_request.get("parked_at") is not None:
            return None
        return park_request

    def _refuse_hosted_approval_gap(self, execution_context: Dict[str, Any]) -> None:
        """Gate or refuse a hosted launch that has native approval rules.

        Hosted Codex installs the Preloop PreToolUse hook in its container
        (``preloop.agents.codex_native_hook``), so an approval-required
        native rule parks the run exactly as on a private-runner host
        profile. Such a launch is marked ``native_hook_required``: the
        container refuses to start Codex with ``approval_unavailable`` if the
        hook cannot be installed. Other hosted harnesses have no native hook
        and are still refused before launch. Codex in the read-only sandbox
        runs with its shell tool disabled and has no native commands to gate.

        Raises:
            AgentStartError: With ``approval_unavailable`` when a rule applies
                to a hosted harness without the hook.
        """
        from preloop.agents.errors import AgentStartError
        from preloop.services.flow_failure_category import (
            FAILURE_CATEGORY_APPROVAL_UNAVAILABLE,
        )
        from preloop.services.native_flow_park import hosted_approval_gap

        flow = getattr(self, "flow", None)
        if flow is None:
            return
        agent_type = str(self.agent_type or flow.agent_type or "")
        config = execution_context.get("agent_config") or {}
        if (
            agent_type == "codex"
            and isinstance(config, dict)
            and config.get("sandbox_type") == "read-only"
        ):
            return
        if agent_type == "codex":
            # Deny rules are enforced by the same hook, so they make it
            # required too: a run must not fall open when it cannot install.
            if hosted_approval_gap(self.db, flow, actions=("require_approval", "deny")):
                execution_context["native_hook_required"] = True
            return
        reason = hosted_approval_gap(self.db, flow)
        if reason:
            raise AgentStartError(
                reason, category=FAILURE_CATEGORY_APPROVAL_UNAVAILABLE
            )

    def _refuse_invalid_hook_binding(self, execution_context: Dict[str, Any]) -> None:
        """Refuse a hosted Codex launch whose hook credential would be refused.

        Hosted Codex installs the Preloop PreToolUse hook unless the shell is
        locked, and the hook presents the execution's runtime credential to
        ``POST /api/v1/agents/permission-check``. When that endpoint would
        refuse the credential, every native command is denied and the run
        spends model calls on commands that cannot execute (#2264). This runs
        the same identity resolution before the container starts, so such a
        run ends with ``hook_binding_invalid`` and no model call. A read-only
        review with no runtime credential at all is refused the same way; it
        must never start with its hook failing open.

        Args:
            execution_context: Launch context carrying ``account_api_token``.

        Raises:
            AgentStartError: With ``hook_binding_invalid`` when the credential
                is missing (read-only review) or refused.
        """
        from fastapi import HTTPException

        from preloop.agents.errors import AgentStartError
        from preloop.api.endpoints.agent_permission import (
            resolve_permission_identity_in_session,
        )
        from preloop.services.flow_failure_category import (
            FAILURE_CATEGORY_HOOK_BINDING_INVALID,
        )

        flow = getattr(self, "flow", None)
        agent_type = str(self.agent_type or getattr(flow, "agent_type", None) or "")
        config = execution_context.get("agent_config") or {}
        if agent_type != "codex" or (
            isinstance(config, dict) and config.get("sandbox_type") == "read-only"
        ):
            return
        token = execution_context.get("account_api_token")
        message = (
            "Native permission credential binding is invalid for this "
            "execution: the Preloop command hook would be refused by "
            "permission-check ({cause}), so the agent was not started"
        )
        if not token:
            if execution_context.get("read_only_review") or (
                self._read_only_review_mode()
            ):
                raise AgentStartError(
                    message.format(cause="no runtime credential was minted"),
                    category=FAILURE_CATEGORY_HOOK_BINDING_INVALID,
                )
            return
        try:
            resolve_permission_identity_in_session(
                self.db, str(token), allow_read_only_review=True
            )
        except HTTPException as exc:
            raise AgentStartError(
                message.format(cause=f"HTTP {exc.status_code}: {exc.detail}"),
                category=FAILURE_CATEGORY_HOOK_BINDING_INVALID,
            ) from None

    def _is_platform_park_resume(self, resume: Dict[str, Any]) -> bool:
        """Whether ``_resume`` continues a parked run the platform resumed.

        True only when the execution named by ``resume["execution_id"]``
        belongs to this flow and its ``resume_execution_id`` is this
        execution, or an execution this one retries (directly or through
        a short retry chain). That link is written by the park resume path when it
        creates this row, so a ``_resume`` copied into a trigger payload by
        a caller does not satisfy it.

        Args:
            resume: The ``_resume`` binding from the trigger event data.

        Returns:
            True when the parked row links to this execution.
        """
        parked_id = resume.get("execution_id")
        if not parked_id:
            return False
        from preloop.models.crud import crud_flow_execution

        try:
            parked = crud_flow_execution.get(
                self.db, id=str(parked_id), account_id=str(self.flow.account_id)
            )
        except Exception:
            logger.warning("Could not verify the park link of resume %s", parked_id)
            return False
        if parked is None or str(getattr(parked, "flow_id", "")) != str(self.flow.id):
            return False
        linked = str(getattr(parked, "resume_execution_id", "") or "")
        if not linked:
            return False
        # A retry of a failed resume is a new row whose retry chain leads
        # back to the execution the parked row names.
        current: Any = self.execution_log
        for _ in range(_MAX_PARK_RESUME_RETRY_HOPS + 1):
            if str(current.id) == linked:
                return True
            retry_of = getattr(current, "retry_of_execution_id", None)
            if not retry_of:
                return False
            try:
                current = crud_flow_execution.get(
                    self.db, id=str(retry_of), account_id=str(self.flow.account_id)
                )
            except Exception:
                return False
            if current is None or str(getattr(current, "flow_id", "")) != str(
                self.flow.id
            ):
                return False
        return False

    def _park_checkpoint_stamp(self) -> Optional[tuple[uuid.UUID, datetime]]:
        """Read which workspace checkpoint this run has, holding no transaction.

        Returns:
            The newest checkpoint's id and last write, or None.
        """
        from preloop.models.crud import flow_artifact

        try:
            return flow_artifact.checkpoint_stamp(
                self.db,
                account_id=self.flow.account_id,
                execution_id=self.execution_log.id,
            )
        except Exception:
            self.db.rollback()
            logger.warning("Could not read the checkpoint of a parking execution")
            return None
        finally:
            self._end_read_transaction()

    async def _await_park_checkpoint(
        self,
        agent_executor: Any,
        session_reference: str,
        before: Optional[tuple[uuid.UUID, datetime]],
        grace_seconds: float,
    ) -> bool:
        """Hold the park open until the stopped runtime has exited.

        A new checkpoint alone does not end the wait: a periodic capture may
        have been uploading when the stop arrived, and the final one, which has
        the newer files, commits after it. The runtime exits after both.

        Args:
            agent_executor: Executor that was asked to stop the runtime.
            session_reference: Container id or Job name.
            before: The checkpoint seen before the runtime was stopped.
            grace_seconds: How long the runtime may still take to exit.

        Returns:
            True when the runtime committed a checkpoint after the stop.
        """
        deadline = time.monotonic() + grace_seconds
        while time.monotonic() < deadline:
            try:
                if await agent_executor.is_stopped(session_reference):
                    break
            except Exception as error:
                logger.debug(
                    "Could not check whether parked execution %s exited: %s",
                    self.execution_log.id,
                    type(error).__name__,
                )
            await asyncio.sleep(PARK_CHECKPOINT_POLL_SECONDS)
        current = self._park_checkpoint_stamp()
        if current is not None and current != before:
            return True
        logger.warning(
            "Execution %s parked without a final checkpoint (earlier one: %s)",
            self.execution_log.id,
            before is not None,
        )
        return False

    def _state_missing_park_checkpoint(self, execution_context: Dict[str, Any]) -> None:
        """Tell the agent and the run log that a resume has a fresh checkout.

        Args:
            execution_context: Launch context; its prompt is extended in place.
        """
        from preloop.services.approval_park import CHECKPOINT_MISSING_NOTE

        prompt = str(execution_context.get("prompt") or "")
        execution_context["prompt"] = f"{prompt}\n\n{CHECKPOINT_MISSING_NOTE}"
        logger.warning(
            "Resuming execution %s without a workspace checkpoint",
            self.execution_log.id,
        )
        self.execution_logger.log_milestone("resumed_without_checkpoint", {})

    async def _park_if_requested(
        self, agent_executor: Any, session_reference: str, elapsed: float
    ) -> Optional[Dict[str, Any]]:
        """Park this run if something asked for it; else None.

        Called from two places in the monitor loop, and that is the point.
        The park request is written by a different process (the approval
        path, or the ``run_flow`` tool call waiting for children) and observed
        here on a 5 second poll, while the agent that received
        ``parked_for_human`` or ``parked_for_children`` stops on its own.
        Checking only at the top of the loop leaves a window in which the
        agent exits first and the run is completed, fail-closed and notified
        as terminal while a human still holds the question, or while the
        children are still running. So the terminal branch asks again.

        The park kind on the row decides which parked status is confirmed;
        everything else about the handshake is identical, which is exactly
        why children reuse it instead of getting a second mechanism.
        """
        from preloop.models.crud import crud_flow_execution

        if self.execution_log is None:
            return None
        # The release below keeps loaded state. Keep the id in a local
        # for the log line across capture.
        execution_id = self.execution_log.id
        park_request = self._read_pending_park_request()
        # End the read transaction before returning or awaiting anything:
        # both call sites go on to await the agent (status, result, artifact
        # capture), and an open read here holds AccessShareLock on
        # flow_execution across that wait, which blocks migrations.
        self._end_read_transaction()
        if park_request is None:
            return None
        park_kind = str(park_request.get("kind") or "human")
        parked_status = crud_flow_execution.parked_status_for_kind(park_kind)
        logger.info(
            "Parking execution %s on %s %s (expires %s)",
            execution_id,
            park_kind,
            park_request["request_id"],
            park_request.get("expires_at"),
        )
        self.execution_logger.log_milestone(
            "execution_parked",
            {
                "park_kind": park_kind,
                "approval_request_id": str(park_request["request_id"]),
                "expires_at": (
                    park_request["expires_at"].isoformat()
                    if park_request.get("expires_at")
                    else None
                ),
                "elapsed": elapsed,
            },
        )
        # Capture BEFORE stopping: the result artifact call also captures the
        # evidence pack, the workspace snapshot and the packed CLI session,
        # which are exactly what the resume restores. On the terminal-branch
        # call the container has already exited, and capture still works
        # because the container is kept (AutoRemove=False).
        result_artifact = await self._capture_result_artifact(
            agent_executor, session_reference
        )
        # A runtime with direct uploads saves its own workspace as it exits, and
        # the server refuses that upload once the row says it is waiting.
        grace = getattr(agent_executor, "park_checkpoint_grace_seconds", None)
        saves_itself = isinstance(grace, (int, float))
        before = self._park_checkpoint_stamp() if saves_itself else None
        try:
            await agent_executor.stop(session_reference)
        except Exception:
            logger.warning(
                "Could not stop the runtime for parked execution %s", execution_id
            )
        if saves_itself:
            await self._await_park_checkpoint(
                agent_executor, session_reference, before, float(grace)
            )
        await self._publish_update(
            "execution_parked",
            {
                "park_kind": park_kind,
                "approval_request_id": str(park_request["request_id"]),
                "elapsed": elapsed,
            },
        )
        return {
            "status": parked_status,
            "output_summary": None,
            "error_message": None,
            "actions_taken": self.execution_logger.get_actions_taken(),
            "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
            "result": result_artifact,
            "park": {
                "kind": park_kind,
                "approval_request_id": str(park_request["request_id"]),
                "compute_seconds": (self._chain_consumed_seconds() + int(elapsed)),
            },
        }

    @staticmethod
    def _durable_stop_message(stop_request: Dict[str, Any], elapsed: Any) -> str:
        """``error_message`` of a run ended by a persisted stop request."""
        source = stop_request.get("source")
        if source in (None, crud_flow_execution.STOP_SOURCE_ACCOUNT_HALT):
            return "Execution terminated after account kill-switch request"
        if source == crud_flow_execution.STOP_SOURCE_MANUAL:
            return f"Execution stopped by user request after {elapsed} seconds."
        reason = stop_request.get("reason")
        return reason or f"Execution stopped ({source}) after {elapsed} seconds."

    def _signalled_stop_message(self, elapsed: Any) -> str:
        """``error_message`` of a run ended by a stop command over NATS.

        The stop path records who asked before it signals the run, so the
        durable stop request names the actor: an API token stop (a CI job's
        cleanup step) must not read as a person's.

        Args:
            elapsed: Seconds the run had been going.

        Returns:
            The message for the stored row.
        """
        manual = f"Execution stopped by user request after {elapsed} seconds."
        try:
            stop_request = crud_flow_execution.get_stop_request(
                self.db, execution_id=self.execution_log.id
            )
        except Exception:
            logger.warning(
                "Could not read the stop request of execution %s",
                getattr(self.execution_log, "id", None),
            )
            return manual
        finally:
            self._end_read_transaction()
        if not isinstance(stop_request, dict) or not stop_request.get("source"):
            return manual
        return self._durable_stop_message(stop_request, elapsed)

    async def _monitor_agent_execution(
        self, session_reference: str, agent_executor: Any
    ) -> Dict[str, Any]:
        """
        Monitor agent execution until completion with real-time log streaming.

        Args:
            session_reference: Reference to the agent session
            agent_executor: Agent executor instance to use for monitoring

        Returns:
            Dict with execution results including status, output, errors
        """
        logger.info(f"Monitoring agent execution {session_reference}")
        if isinstance(agent_executor, ContainerAgentExecutor):
            agent_executor.pull_progress = self._record_pull_progress
        timeout_budget = self._execution_timeout_budget()
        # One wall-clock deadline from launch for the whole execution: it
        # already includes startup, and a retry attempt resumes it rather
        # than starting a new one.
        deadline = self._execution_deadline(timeout_budget)
        self.execution_logger.log_milestone(
            "agent_monitoring_started",
            {
                "session_reference": session_reference,
                "timeout_seconds": timeout_budget.seconds,
                "timeout_source": timeout_budget.source,
                "deadline": deadline.deadline.isoformat(),
                "elapsed_since_launch": deadline.elapsed_seconds(),
            },
        )

        interrupted: asyncio.CancelledError | None = None
        timeout_stopped = False
        try:
            # Start listening for user commands
            await self._listen_for_commands()

            # Start background task for log streaming
            self._log_streaming_task = asyncio.create_task(
                self._stream_logs_to_nats(agent_executor, session_reference)
            )

            # Poll agent status until completion, bounded by this flow's
            # timeout budget (flow.timeout_seconds, else the global default).
            poll_interval = 5  # Check status every 5 seconds
            # ``elapsed``: wall-clock seconds since launch (what the budget
            # and every user-facing "after N seconds" report). ``monitored``:
            # seconds this monitor has run, for intervals local to it.
            elapsed = deadline.elapsed_seconds()
            monitor_started_at = elapsed
            monitored = 0
            consecutive_failures = 0
            max_consecutive_failures = (
                3  # Fail after 3 consecutive status check failures
            )
            # Grace period after success sentinel is seen in logs.
            # The agent may have finished but post-exec commands (git push,
            # PR creation) keep the container alive.  Once the sentinel
            # appears we give at most this many extra seconds before
            # treating the execution as succeeded.
            post_sentinel_grace = 120  # seconds
            sentinel_seen_at: Optional[float] = None
            while not deadline.expired():
                elapsed = deadline.elapsed_seconds()
                monitored = elapsed - monitor_started_at
                stop_request = crud_flow_execution.get_stop_request(
                    self.db,
                    execution_id=self.execution_log.id,
                )
                # stop_request is a plain dict or None. End the read
                # transaction before the executor calls and sleeps below, so
                # the poll does not hold AccessShareLock on flow_execution
                # across them and block migrations on lock_timeout.
                self._end_read_transaction()
                if stop_request:
                    # Persisted intent survives a worker restart and a quick
                    # scope re-enable. A runner halt flag is only a request.
                    from preloop.agents.agent_control import AgentControlExecutor

                    already_terminal = False
                    try:
                        if isinstance(agent_executor, AgentControlExecutor):
                            status = await agent_executor.get_status(session_reference)
                            already_terminal = status in {
                                AgentStatus.SUCCEEDED,
                                AgentStatus.FAILED,
                                AgentStatus.STOPPED,
                            }
                        if not already_terminal:
                            await agent_executor.stop(session_reference)
                            if (
                                await agent_executor.is_stopped(session_reference)
                                is True
                            ):
                                crud_flow_execution.confirm_stop(
                                    self.db, execution_id=self.execution_log.id
                                )
                                return {
                                    "status": "STOPPED",
                                    "error_message": self._durable_stop_message(
                                        stop_request, elapsed
                                    ),
                                    "actions_taken": self.execution_logger.get_actions_taken(),
                                    "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                                    "result": await self._capture_result_artifact(
                                        agent_executor, session_reference
                                    ),
                                }
                    except Exception:
                        logger.error(
                            "Stop requested but not confirmed for %s",
                            self.execution_log.id,
                        )
                    if not already_terminal:
                        self._end_read_transaction()
                        await wait_for_poll(poll_interval, session_reference)
                        deadline.credit_sleep(poll_interval)
                        continue

                # Parked on a human decision: the approval path recorded a
                # park request on this row because the question will not be
                # answered on a container's timescale. Release the runtime and
                # hand the run to the resume path; nothing here fails.
                parked_result = await self._park_if_requested(
                    agent_executor, session_reference, elapsed
                )
                if parked_result is not None:
                    return parked_result
                # The park check reads flow_execution; release before the
                # status call and any sleep below.
                self._end_read_transaction()

                # Check if user requested stop
                if self._stop_requested.is_set():
                    logger.info(
                        f"User requested stop for execution {self.execution_log.id}"
                    )
                    from preloop.agents.agent_control import AgentControlExecutor

                    already_terminal = False
                    if isinstance(agent_executor, AgentControlExecutor):
                        status = await agent_executor.get_status(session_reference)
                        already_terminal = status in {
                            AgentStatus.SUCCEEDED,
                            AgentStatus.FAILED,
                            AgentStatus.STOPPED,
                        }
                    if not already_terminal:
                        await agent_executor.stop(session_reference)
                        if (
                            isinstance(agent_executor, AgentControlExecutor)
                            and await agent_executor.is_stopped(session_reference)
                            is not True
                        ):
                            self._end_read_transaction()
                            await wait_for_poll(poll_interval, session_reference)
                            deadline.credit_sleep(poll_interval)
                            continue
                        await self._publish_update("user_stopped", {"elapsed": elapsed})
                        self.execution_logger.log_milestone(
                            "user_requested_stop", {"elapsed": elapsed}
                        )
                        # Return explicitly: falling through to the end of the
                        # while loop would report this as "Execution timed out
                        # after {max_wait_time} seconds", which is wrong and very
                        # confusing (executions stopped after 45s were reported as
                        # 3600s timeouts).
                        return {
                            "status": "STOPPED",
                            "error_message": self._signalled_stop_message(elapsed),
                            "actions_taken": self.execution_logger.get_actions_taken(),
                            "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                            # An eval run may have already written result.json
                            # before the user stopped it; the container is kept
                            # (AutoRemove=False) so capture still works.
                            "result": await self._capture_result_artifact(
                                agent_executor, session_reference
                            ),
                        }

                # Get status with error handling
                try:
                    status = await agent_executor.get_status(session_reference)
                    logger.debug(f"Agent status at {elapsed}s: {status.value}")
                    consecutive_failures = 0  # Reset failure counter on success
                except Exception as status_error:
                    status_error_message = _exception_message(status_error)
                    logger.error(
                        f"Error getting agent status at {elapsed}s: {type(status_error).__name__}"
                    )
                    # Retry once after a short delay
                    await asyncio.sleep(2)
                    try:
                        status = await agent_executor.get_status(session_reference)
                        logger.info(f"Status check recovered: {status.value}")
                        consecutive_failures = 0  # Reset on successful retry
                    except Exception as retry_error:
                        logger.error(
                            f"Status check retry failed: {type(retry_error).__name__}"
                        )
                        consecutive_failures += 1

                        # Fail execution if too many consecutive failures
                        if consecutive_failures >= max_consecutive_failures:
                            logger.error(
                                "Agent monitoring failed after %s consecutive "
                                "failures: %s at %s",
                                consecutive_failures,
                                type(retry_error).__name__,
                                _exception_location(retry_error),
                            )
                            _report_monitor_exception(retry_error)
                            self.execution_logger.log_milestone(
                                "agent_monitoring_failed",
                                {
                                    "consecutive_failures": consecutive_failures,
                                    "location": _exception_location(retry_error),
                                },
                            )
                            return {
                                "status": "FAILED",
                                "error_message": _monitoring_error_message(retry_error),
                                "actions_taken": self.execution_logger.get_actions_taken(),
                                "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                                # Best-effort: the daemon may be the very
                                # thing that is failing, but if the artifact
                                # is reachable we must not lose it.
                                "result": await self._capture_result_artifact(
                                    agent_executor, session_reference
                                ),
                            }

                        # Continue polling for transient errors
                        self._end_read_transaction()
                        await wait_for_poll(poll_interval, session_reference)
                        deadline.credit_sleep(poll_interval)
                        continue

                if getattr(agent_executor, "streams_logs_externally", False) is True:
                    caught_up = await self._consume_runner_log_page(session_reference)
                    if not caught_up and status in (
                        AgentStatus.SUCCEEDED,
                        AgentStatus.FAILED,
                        AgentStatus.STOPPED,
                    ):
                        # Drain the final backlog one bounded page at a time,
                        # yielding between pages before deciding completion.
                        await asyncio.sleep(0)
                        continue

                # Runtime exit is provisional until result/integrity gates finish.
                # Only finalization may publish a terminal execution status.
                if status.value not in TERMINAL_EXECUTION_STATUSES:
                    try:
                        await self._publish_update(
                            "agent_status", {"status": status.value, "elapsed": elapsed}
                        )
                    except Exception as publish_error:
                        logger.warning(
                            "Failed to publish status update: %s",
                            type(publish_error).__name__,
                        )

                # A run that has changed nothing at all after the configured
                # deadline is reminded once and, if still unchanged after the
                # grace period, stopped here rather than at the end of a
                # budget it was never going to use (#851).
                if status == AgentStatus.RUNNING and await self._check_no_progress(
                    agent_executor, session_reference, monitored
                ):
                    await agent_executor.stop(session_reference)
                    return {
                        "status": "FAILED",
                        "error_message": (
                            f"Execution stopped after {elapsed} seconds with no "
                            "change in the workspace: the agent read and planned "
                            "but never edited a file."
                        ),
                        "failure_category": FAILURE_CATEGORY_AGENT_NO_PROGRESS,
                        "actions_taken": self.execution_logger.get_actions_taken(),
                        "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                        # The agent may have written a blocker into result.json
                        # when the nudge asked it to; that report is the most
                        # useful thing this run produced.
                        "result": await self._capture_result_artifact(
                            agent_executor, session_reference
                        ),
                    }

                loop_detection = await self._sync_runtime_tool_activity_metrics()
                if loop_detection:
                    repeated_tools = ", ".join(
                        f"{item.get('server_name')}/{item.get('tool_name')}"
                        + (
                            f" (command {item['command_name']})"
                            if item.get("command_name")
                            else ""
                        )
                        for item in loop_detection["pattern"]
                    )
                    error_message = AGENT_TOOL_LOOP.format(
                        tools=repeated_tools, repetitions=loop_detection["repetitions"]
                    )
                    logger.warning(error_message)
                    self.execution_logger.log_milestone(
                        "mcp_tool_loop_detected",
                        {**loop_detection, "elapsed": elapsed},
                    )
                    await self._publish_update(
                        "agent_loop_detected",
                        {
                            "error": error_message,
                            "elapsed": elapsed,
                            **loop_detection,
                        },
                    )
                    self._record_stop_before_exit(
                        agent_executor, error_message, FAILURE_CATEGORY_AGENT_TOOL_LOOP
                    )
                    await agent_executor.stop(session_reference)
                    artifact = await self._capture_result_artifact(
                        agent_executor, session_reference
                    )
                    completed_review = self._usable_native_review(artifact)
                    return {
                        "status": "SUCCEEDED" if completed_review else "FAILED",
                        "error_message": None if completed_review else error_message,
                        "failure_category": (
                            None
                            if completed_review
                            else FAILURE_CATEGORY_AGENT_TOOL_LOOP
                        ),
                        "actions_taken": self.execution_logger.get_actions_taken(),
                        "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                        "result": artifact,
                    }

                if status in (
                    AgentStatus.SUCCEEDED,
                    AgentStatus.FAILED,
                    AgentStatus.STOPPED,
                ):
                    # An agent handed `parked_for_human` stops working and
                    # exits, which it can do entirely between two 5 second
                    # polls of this loop. Ask once more before treating the
                    # exit as the end of the run: a park that lost this race
                    # would be completed, fail-closed and notified as
                    # terminal while a human still holds the question, and
                    # the eventual decision would have nothing to resume.
                    parked_result = await self._park_if_requested(
                        agent_executor, session_reference, elapsed
                    )
                    if parked_result is not None:
                        return parked_result

                    # Agent finished, get final result
                    logger.info(
                        f"Agent finished with status {status.value} at {elapsed}s"
                    )
                    result = await agent_executor.get_result(session_reference)

                    self._record_completion(
                        agent_finished={
                            "status": AgentStatus.SUCCEEDED.value
                            if getattr(result, "log_failure_override", False) is True
                            else result.status.value,
                            "exit_code": result.exit_code,
                        },
                        finalization_started_at=datetime.now(timezone.utc).isoformat(),
                    )

                    self.execution_logger.log_milestone(
                        "agent_execution_completed",
                        {
                            "status": result.status.value,
                            "exit_code": result.exit_code,
                            "container_termination": (
                                asdict(result.termination)
                                if result.termination is not None
                                else None
                            ),
                        },
                    )

                    # The agent's own output ends at "exited with code: 137".
                    if is_out_of_memory(result.error_message):
                        await self._emit_execution_warning(result.error_message)

                    # Structured result artifact (/workspace/result.json)
                    # captured first-class from the workspace — the
                    # eval/observe contract surface (no log scraping). Fetched
                    # BEFORE the status decision: it is confirmation channel 2.
                    result_artifact = await self._capture_result_artifact(
                        agent_executor, session_reference
                    )
                    validation = getattr(self, "_result_schema_validation", None)
                    native_valid = (
                        getattr(self, "_native_result_effective", False) is True
                        and isinstance(result_artifact, dict)
                        and isinstance(validation, dict)
                        and validation.get("valid") is True
                    )
                    artifact_confirmation = _result_completion_confirmation(
                        result_artifact, native_valid=native_valid
                    )

                    # Positive-confirmation contract (fail-closed):
                    # Exit code 0 is NEVER sufficient for success — agent CLIs
                    # exit 0 even when the agent died mid-task. A run reported
                    # SUCCEEDED by the container must be explicitly confirmed
                    # through one of two channels, either of which suffices:
                    #   1. the FLOW_EXECUTION_SUCCESS sentinel printed in logs
                    #   2. a result.json artifact with a success status
                    # An explicit failure status in result.json wins over
                    # everything, including a printed sentinel.
                    # Guard: only apply the override when the agent-exec-start
                    # marker was actually seen in logs.  If we never streamed
                    # real logs (e.g. mocks, or the log stream failed before
                    # any output), the sentinel's absence is not meaningful.
                    final_status = result.status.value
                    error_message = result.error_message
                    failure_category: Optional[str] = None
                    # The log heuristic is a safety net for a clean exit with
                    # no word from the agent. An explicit success in the
                    # agent's result.json is that word, and wins over it: a
                    # CI review reads failing jobs' tracebacks on purpose.
                    if (
                        artifact_confirmation == "success"
                        and getattr(result, "log_failure_override", False) is True
                    ):
                        final_status = "SUCCEEDED"
                        error_message = None
                        self.execution_logger.log_milestone(
                            "result_superseded_log_heuristic",
                            {
                                "exit_code": result.exit_code,
                                "native": native_valid,
                            },
                        )

                    if (
                        getattr(self, "_native_answer_error", None)
                        == "selection_unavailable"
                    ):
                        # The agent's answer arrived in the native transport,
                        # but this run has no native decision to open it with.
                        # That is our failure, not the model's or the agent's.
                        from preloop.services.flow_result_schema import (
                            NATIVE_SELECTION_UNAVAILABLE,
                        )

                        final_status = "FAILED"
                        error_message = NATIVE_SELECTION_UNAVAILABLE
                        failure_category = FAILURE_CATEGORY_RESULT_SELECTION_FAILED
                    elif (
                        result.status == AgentStatus.SUCCEEDED
                        and artifact_confirmation == "failure"
                    ):
                        assert result_artifact is not None
                        artifact_status = result_artifact.get("status")
                        # Name the field that actually classified this, not
                        # always "status": a CRA incompletion envelope (#512)
                        # carries no status key and is classified on verdict.
                        signal_field, signal_value = _artifact_failure_signal(
                            result_artifact
                        )
                        logger.warning(
                            "Agent result reports failure: field=%s; overriding status to FAILED",
                            signal_field,
                        )
                        self.execution_logger.log_milestone(
                            "result_artifact_failure_override",
                            {
                                "original_status": result.status.value,
                                "exit_code": result.exit_code,
                                "artifact_status": artifact_status,
                                "signal_field": signal_field,
                                "signal_value": signal_value,
                                "sentinel_seen": self._success_sentinel_seen.is_set(),
                            },
                        )
                        final_status = "FAILED"
                        error_message = result.error_message or (
                            agent_reported_failure_message(
                                result_artifact, signal_field, signal_value
                            )
                        )
                    elif (
                        result.status == AgentStatus.SUCCEEDED
                        and self._agent_exec_started
                        and not self._success_sentinel_seen.is_set()
                        and artifact_confirmation != "success"
                        and getattr(self, "_native_result_effective", False) is True
                        and (
                            isinstance(result_artifact, dict)
                            # An answer that was written but is not JSON (or
                            # not an object) leaves no document to capture;
                            # it still exists and still fails the schema.
                            or getattr(self, "_native_answer_error", None)
                            in {"not_json", "not_object"}
                        )
                        and isinstance(validation, dict)
                        and validation.get("valid") is False
                    ):
                        # The native answer exists and fails the schema (a
                        # progress note has none of the required fields, so
                        # no status either). That is a schema failure, not a
                        # missing confirmation: the ladder below would report
                        # that no result was written. The schema gate only
                        # looks at runs that are still SUCCEEDED, so name it
                        # here; the review gates still run on this outcome.
                        from preloop.services.flow_result_schema import (
                            schema_failure_message,
                        )

                        final_status = "FAILED"
                        error_message = schema_failure_message(validation)
                        failure_category = FAILURE_CATEGORY_RESULT_SCHEMA_INVALID
                        self.execution_logger.log_milestone(
                            "result_schema_invalid",
                            {
                                "error_count": validation.get("error_count"),
                                "errors": (validation.get("errors") or [])[:3],
                                "confirmation": "none",
                            },
                        )
                    elif (
                        result.status == AgentStatus.SUCCEEDED
                        and self._agent_exec_started
                        and not self._success_sentinel_seen.is_set()
                        and artifact_confirmation != "success"
                    ):
                        # Neither confirmation channel was used. Before
                        # failing closed, walk the recovery ladder:
                        #   1. refetch the COMPLETE runtime logs and rescan
                        #      for the sentinel (a late stream reconnect can
                        #      lose the tail of an otherwise confirmed run),
                        #   2. one confirmation-round nudge (supported
                        #      runtimes only),
                        #   3. FAILED with the standard missing-confirmation
                        #      message.
                        (
                            final_status,
                            error_message,
                            result_artifact,
                        ) = await self._resolve_missing_confirmation(
                            agent_executor,
                            session_reference,
                            result,
                            result_artifact,
                        )
                    elif (
                        result.status == AgentStatus.SUCCEEDED
                        and not self._success_sentinel_seen.is_set()
                        and artifact_confirmation == "success"
                    ):
                        # The artifact alone confirmed the run — record it so
                        # operators can see which channel was used.
                        assert result_artifact is not None
                        self.execution_logger.log_milestone(
                            "result_artifact_confirmed_success",
                            {"artifact_status": result_artifact.get("status")},
                        )

                    final_status, error_message = self._apply_cra_fail_closed(
                        final_status, error_message
                    )
                    return {
                        **(
                            {"failure_category": failure_category}
                            if failure_category and final_status == "FAILED"
                            else {}
                        ),
                        "status": final_status,
                        "output_summary": result.output_summary,
                        "error_message": error_message,
                        "control_usage": result.usage,
                        "actions_taken": self.execution_logger.get_actions_taken(),
                        "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                        "result": result_artifact,
                        "exit_code": result.exit_code,
                        "container_termination": (
                            asdict(result.termination)
                            if result.termination is not None
                            else None
                        ),
                        # First-pass failure classification made against the
                        # FULL container logs. error_message keeps only the
                        # generated sentence, which cannot encode the
                        # transient/terminal verdict — _retry_decision needs
                        # this to survive.
                        "failure_analysis": (
                            asdict(result.failure_analysis)
                            if result.failure_analysis is not None
                            else None
                        ),
                    }

                # Check if the success sentinel was seen in logs while
                # the container is still running (post-exec commands).
                # The sentinel is only armed after AGENT_EXEC_START_MARKER is
                # seen, so prompt echoes cannot trigger it.
                if self._success_sentinel_seen.is_set() and not (
                    self.trigger_event_data or {}
                ).get("_conversation_id"):
                    if sentinel_seen_at is None:
                        sentinel_seen_at = monitored
                        logger.info(
                            f"Success sentinel seen at {elapsed}s, "
                            f"allowing {post_sentinel_grace}s grace period"
                        )
                    elif monitored - sentinel_seen_at >= post_sentinel_grace:
                        logger.info(
                            f"Grace period expired ({post_sentinel_grace}s) "
                            f"after success sentinel — treating as SUCCEEDED"
                        )
                        self.execution_logger.log_milestone(
                            "sentinel_grace_period_expired",
                            {"sentinel_seen_at": sentinel_seen_at, "elapsed": elapsed},
                        )
                        # Container is still alive here (post-exec
                        # commands); the archive API works either way.
                        result_artifact = await self._capture_result_artifact(
                            agent_executor, session_reference
                        )
                        if _result_artifact_confirmation(result_artifact) == "failure":
                            # Same invariant as the terminal path: an explicit
                            # failure in result.json wins over the sentinel.
                            assert result_artifact is not None
                            artifact_status = result_artifact.get("status")
                            # Name the field that classified this, not always
                            # "status": a CRA incompletion envelope has no status
                            # key and is classified on verdict.
                            signal_field, signal_value = _artifact_failure_signal(
                                result_artifact
                            )
                            # Container may still be in post-exec; fetch the
                            # result so _retry_decision sees exit_code instead
                            # of treating it as unknown.
                            result = await agent_executor.get_result(session_reference)
                            self.execution_logger.log_milestone(
                                "result_artifact_failure_override",
                                {
                                    "artifact_status": artifact_status,
                                    "signal_field": signal_field,
                                    "signal_value": signal_value,
                                    "sentinel_seen": True,
                                    "exit_code": result.exit_code,
                                },
                            )
                            return {
                                "status": "FAILED",
                                "error_message": (
                                    "Agent reported an explicit failure in "
                                    "result.json "
                                    f"({signal_field}={signal_value!r})."
                                ),
                                "actions_taken": self.execution_logger.get_actions_taken(),
                                "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                                "result": result_artifact,
                                "exit_code": result.exit_code,
                                "failure_analysis": (
                                    asdict(result.failure_analysis)
                                    if result.failure_analysis is not None
                                    else None
                                ),
                            }
                        # A terminal execution must not leave the runtime
                        # retrying or performing post-execution work. Capture
                        # artifacts above before deleting a Kubernetes Job.
                        await agent_executor.stop(session_reference)
                        cra_status, cra_error = self._apply_cra_fail_closed(
                            "SUCCEEDED", None
                        )
                        return {
                            "status": cra_status,
                            "output_summary": self.execution_logger.get_agent_output_summary(),
                            "error_message": cra_error,
                            "actions_taken": self.execution_logger.get_actions_taken(),
                            "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                            "result": result_artifact,
                        }

                # Wait before next poll, outside any transaction.
                self._end_read_transaction()
                await wait_for_poll(poll_interval, session_reference)
                deadline.credit_sleep(poll_interval)

            # Timeout reached
            elapsed = deadline.elapsed_seconds()
            logger.warning(
                f"Agent execution {session_reference} timed out {elapsed}s after "
                f"launch (budget {timeout_budget.seconds}s)"
            )
            self.execution_logger.log_milestone(
                "agent_execution_timeout",
                {
                    "timeout_seconds": timeout_budget.seconds,
                    "timeout_source": timeout_budget.source,
                    "elapsed_seconds": elapsed,
                },
            )
            # Docker retains stopped containers, but Kubernetes stop deletes
            # the Job and its pods. Read available artifacts first, within a
            # short cleanup bound, and always stop even if capture fails or
            # this monitor is canceled. The execution still failed its budget.
            from preloop.agents.remote_runner import RemoteRunnerExecutor
            from preloop.services.flow_failure_messages import RUNNER_UNAVAILABLE

            if isinstance(
                agent_executor, RemoteRunnerExecutor
            ) and agent_executor.fail_if_unleased(session_reference, elapsed):
                return {
                    "status": "FAILED",
                    "failure_category": "runner_unavailable",
                    "error_message": RUNNER_UNAVAILABLE.format(
                        pool=agent_executor.pool, wait_seconds=elapsed
                    ),
                    "actions_taken": self.execution_logger.get_actions_taken(),
                    "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                    "result": None,
                }

            # A container that never left STARTING did no work: there is no
            # artifact to capture and the flow's budget was not the problem.
            # An image pull still in progress keeps its own message below.
            if getattr(agent_executor, "start_observed", None) is False and not getattr(
                agent_executor, "pull_wait_reason", None
            ):
                from preloop.services.flow_failure_messages import (
                    AGENT_NEVER_STARTED,
                )

                self.execution_logger.log_milestone(
                    "agent_never_started", {"elapsed_seconds": elapsed}
                )
                try:
                    await agent_executor.stop(session_reference)
                except Exception as error:
                    logger.warning(
                        "Could not remove the unstarted agent %s: %s",
                        session_reference,
                        type(error).__name__,
                    )
                return {
                    "status": "FAILED",
                    "failure_category": "runner_unavailable",
                    "error_message": AGENT_NEVER_STARTED.format(wait_seconds=elapsed),
                    "actions_taken": self.execution_logger.get_actions_taken(),
                    "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                    "result": None,
                }

            try:
                self._record_completion(
                    finalization_started_at=datetime.now(timezone.utc).isoformat()
                )
                result_artifact = await self._capture_result_artifact(
                    agent_executor,
                    session_reference,
                    timeout_seconds=TIMEOUT_ARTIFACT_CAPTURE_SECONDS,
                )
            finally:
                await agent_executor.stop(session_reference)
                timeout_stopped = True

            # The limit can fire after the agent already answered (a container
            # that outlives its agent, or a final answer that lands just
            # before the budget). A native review that every check the
            # tool-loop path applies accepts is finalized as that path does;
            # the finalize gates still run on it. Anything else stays timeout.
            if self._usable_native_review(result_artifact):
                self._record_completion(time_limit_after_result=True)
                self.execution_logger.log_milestone(
                    "native_result_ready_at_time_limit",
                    {
                        "timeout_seconds": timeout_budget.seconds,
                        "elapsed_seconds": elapsed,
                    },
                )
                return {
                    "status": "SUCCEEDED",
                    "error_message": None,
                    "failure_category": None,
                    "actions_taken": self.execution_logger.get_actions_taken(),
                    "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                    "result": result_artifact,
                }

            timeout_result = {
                "status": "FAILED",
                "error_message": timeout_budget.timeout_message(elapsed),
                "actions_taken": self.execution_logger.get_actions_taken(),
                "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                "result": result_artifact,
            }
            if (
                isinstance(agent_executor, ContainerAgentExecutor)
                and agent_executor.pull_wait_reason
            ):
                timeout_result["error_message"] += (
                    f" while pulling agent image: {agent_executor.pull_wait_reason}"
                )
            self._name_stream_stall(timeout_result, timeout_budget)
            self._explain_model_call_timeout(timeout_result, timeout_budget, elapsed)
            return timeout_result

        except asyncio.CancelledError as exc:
            interrupted = exc
            raise
        except Exception as e:
            error_message = _monitoring_error_message(e)
            logger.error(
                "Error monitoring agent execution %s: %s at %s",
                session_reference,
                type(e).__name__,
                _exception_location(e),
            )
            _report_monitor_exception(e)
            self.execution_logger.log_milestone(
                "agent_execution_error",
                {"error": error_message, "location": _exception_location(e)},
            )
            return {
                "status": "FAILED",
                "error_message": error_message,
                "actions_taken": self.execution_logger.get_actions_taken(),
                "mcp_usage_logs": self.execution_logger.get_mcp_usage_logs(),
                # _capture_result_artifact never raises; best-effort capture
                # so an unexpected monitor error does not lose the artifact.
                "result": await self._capture_result_artifact(
                    agent_executor, session_reference
                ),
            }
        finally:
            # A handoff leaves the runtime and its work with the next
            # monitor. Do not remove isolated jobs or publish partial evidence.
            owner = asyncio.current_task()
            try:
                if interrupted and self._log_streaming_task:
                    self._log_streaming_task.cancel()
                    await asyncio.gather(
                        self._log_streaming_task, return_exceptions=True
                    )
                await self._cleanup_monitoring()
                if interrupted is not None:
                    raise interrupted
                if owner is not None and owner.cancelling():
                    raise asyncio.CancelledError
            except asyncio.CancelledError:
                # A completed timeout stop leaves no live runtime to hand off.
                # Otherwise cleanup could delete a running job's dependencies.
                if timeout_stopped:
                    await self._cleanup_agent_executor(agent_executor)
                raise
            # Closing clients is not proof that sandbox writers are gone.
            # Evidence/checkpoints have already been captured above.
            self._publication_runtime_stopped = False
            try:
                policy = getattr(self, "_isolated_publication_policy", None)
                if policy is not None and not getattr(policy, "private", False):
                    from preloop.services.publication_runtime import (
                        remove_owned_publication_runtime,
                    )

                    await self._persist_isolated_recovery()
                    await remove_owned_publication_runtime(
                        agent_executor, session_reference, str(self.execution_log.id)
                    )
                    self._publication_executor = agent_executor
                    self._publication_runtime_stopped = True
            except Exception as cleanup_error:
                self._publication_runtime_stopped = False
                logger.warning(
                    f"Error during agent removal: {type(cleanup_error).__name__}"
                )
            finally:
                await self._cleanup_agent_executor(agent_executor)

    async def _cleanup_agent_executor(self, agent_executor: Any) -> None:
        """Release executor resources without masking the monitor outcome."""
        try:
            await agent_executor.cleanup()
        except Exception as cleanup_error:
            self._publication_runtime_stopped = False
            logger.warning(
                "Error during agent cleanup: %s", type(cleanup_error).__name__
            )

    def _create_execution_log(self) -> None:
        """Create an initial record in FlowExecutions.

        Bind the selected launch definition to the new or pre-created execution.
        """
        if self.execution_log is not None:
            logger.info("Using pre-created execution log: %s", self.execution_log.id)
            crud_flow_execution.record_configuration(
                self.db, self.execution_log.id, self.flow, "launch"
            )
            self.db.commit()
            self._sync_runtime_session()
            return

        logger.info("Creating initial execution log")

        # Ensure trigger_event_data is JSON serializable (convert UUIDs, datetimes, etc.)
        serializable_event_data = _make_json_serializable(self.trigger_event_data)
        attach_trigger_subject(serializable_event_data)
        attach_workspace_file_paths(serializable_event_data)

        execution_create = schemas.FlowExecutionCreate(
            flow_id=self.flow_id,
            status="PENDING",
            trigger_event_details=serializable_event_data,
            trigger_event_id=self.trigger_event_data.get("event_id"),
        )

        db_execution_log = crud_flow_execution.create(self.db, obj_in=execution_create)
        crud_flow_execution.record_configuration(
            self.db, db_execution_log.id, self.flow, "launch"
        )
        self.db.commit()
        self.db.refresh(db_execution_log)
        self.execution_log = db_execution_log
        self._sync_runtime_session()

        logger.info(f"Execution log created with ID: {self.execution_log.id}")

    def _keep_gateway_ceiling_outcome(
        self, status: str, kwargs: Dict[str, Any]
    ) -> None:
        """Keep a gateway stop or provider rejection already recorded on the row.

        The gateway marks the execution FAILED with ``budget_exceeded`` or
        ``default_limit_reached`` and the limit message when it refuses a
        request over a ceiling, and with ``repeated_upstream_failure`` when
        its breaker stops a run whose calls keep failing identically (#1336).
        Authentication and configuration rejections retain ``model_auth`` and
        ``model_config``. The agent then fails in its own way (a
        checkpoint or capture call answered 409 because the execution is
        closed), and that later error must not replace the reason the run
        stopped.

        Args:
            status: Status about to be written.
            kwargs: Update fields; rewritten in place.
        """
        from preloop.services.flow_failure_category import (
            FAILURE_CATEGORY_BUDGET_EXCEEDED,
            FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED,
            FAILURE_CATEGORY_CONTEXT_TRUNCATED,
            FAILURE_CATEGORY_MODEL_AUTH,
            FAILURE_CATEGORY_MODEL_CONFIG,
            FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE,
        )

        execution = getattr(self, "execution_log", None)
        if execution is None or str(status).upper() != "FAILED":
            return
        try:
            self.db.refresh(execution)
        except Exception:  # noqa: BLE001 - a stale row only loses this guard
            logger.debug("Could not refresh execution before final write")
            return
        stored = getattr(execution, "failure_category", None)
        recorded_provider_rejection = str(
            getattr(execution, "status", "") or ""
        ).upper() == "FAILED" and stored in (
            FAILURE_CATEGORY_MODEL_AUTH,
            FAILURE_CATEGORY_MODEL_CONFIG,
        )
        if (
            stored
            in (
                FAILURE_CATEGORY_BUDGET_EXCEEDED,
                FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED,
                FAILURE_CATEGORY_CONTEXT_TRUNCATED,
                FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE,
            )
            or recorded_provider_rejection
        ):
            kwargs["failure_category"] = stored
            message = getattr(execution, "error_message", None)
            if message:
                kwargs["error_message"] = message
            return
        if kwargs.get("failure_category") is not None:
            return
        derived = derive_failure_category(
            status=status, error_message=kwargs.get("error_message")
        )
        if derived not in (FAILURE_CATEGORY_UNKNOWN, FAILURE_CATEGORY_EXECUTION_ERROR):
            return
        # An unclassifiable failure (often the agent's last prose) on a run
        # that has spent a ceiling: the ceiling is why it stopped.
        from preloop.services.flow_execution_limits import (
            describe_execution_limits,
            evaluate_execution_limits,
        )

        try:
            limits, usage = describe_execution_limits(self.db, execution)
            violation = (
                None if limits.is_empty else evaluate_execution_limits(limits, usage)
            )
        except Exception:  # noqa: BLE001 - classification never fails a write
            logger.debug("Could not evaluate limits for the final write")
            return
        if violation is None:
            return
        kwargs["failure_category"] = violation.category
        kwargs["error_message"] = f"Execution budget exceeded: {violation.message}"

    async def _update_execution_log(
        self, status: Optional[str] = None, **kwargs
    ) -> Optional[str]:
        """Update the execution log and publish the update to NATS.

        Returns:
            The status written, after a stop that landed first has been kept.
            None when this update did not carry a status.
        """
        logger.info(f"Updating execution log to status: {status}")

        captured = getattr(self, "_captured_result", None)
        if isinstance(captured, dict) and (
            ("result" in kwargs and kwargs["result"] is None)
            or (
                status in TERMINAL_EXECUTION_STATUSES
                and getattr(self.execution_log, "result", None) is None
            )
        ):
            kwargs["result"] = captured
            kwargs["result_schema_validation"] = self._result_schema_validation

        from preloop.services.native_result import NATIVE_CANDIDATES_KEY

        stored_result = kwargs.get("result")
        if isinstance(stored_result, dict) and NATIVE_CANDIDATES_KEY in stored_result:
            # The native capture transport is never a run's result; selection
            # opens it (see _select_native_result_candidate).
            logger.error("Refusing to store the native result transport as a result")
            kwargs["result"] = None
            kwargs.pop("result_schema_validation", None)

        if status == "SUCCEEDED":
            from preloop.services.flow_execution_outcome import result_failure_signal

            reported = kwargs.get("result", getattr(self.execution_log, "result", None))
            signal = result_failure_signal(reported)
            if signal is not None:
                field, value = signal
                status = "FAILED"
                kwargs["error_message"] = agent_reported_failure_message(
                    reported, field, value
                )
                kwargs["failure_category"] = "agent_reported_failure"

        if self.execution_log is not None and status is not None:
            status = self._guard_status_write(status, kwargs)

        # Every terminal write goes through here, so this is the one place
        # that guarantees a failed execution carries a failure_category.
        # Callers that hold richer evidence (an agent result with a failure
        # analysis, or the exception that aborted the run) pass an explicit
        # category and it is respected; everyone else gets one derived from
        # the message being stored, falling back to the message already on
        # the row when this update only moves the status.
        # Park finalize omits status so confirm_park's conditional UPDATE
        # is the only writer; deriving a category from a missing status
        # would invent one for a still-live run.
        if status is not None:
            self._keep_gateway_ceiling_outcome(status, kwargs)
        if status is not None and kwargs.get("failure_category") is None:
            derived = derive_failure_category(
                status=status,
                fallback_category=FAILURE_CATEGORY_ORCHESTRATOR_ERROR,
                error_message=(
                    kwargs.get("error_message")
                    or getattr(self.execution_log, "error_message", None)
                ),
            )
            existing = getattr(self.execution_log, "failure_category", None)
            if derived in (
                FAILURE_CATEGORY_UNKNOWN,
                FAILURE_CATEGORY_EXECUTION_ERROR,
                FAILURE_CATEGORY_ORCHESTRATOR_ERROR,
            ) and existing not in (None, FAILURE_CATEGORY_UNKNOWN):
                # Never downgrade a category an earlier, better-informed
                # write already established.
                derived = existing
            if derived is not None:
                kwargs["failure_category"] = derived

        # Debug logging for metrics
        if "tool_calls_count" in kwargs or "total_tokens" in kwargs:
            logger.info(
                f"Updating execution metrics: tool_calls_count={kwargs.get('tool_calls_count')}, "
                f"total_tokens={kwargs.get('total_tokens')}, estimated_cost={kwargs.get('estimated_cost')}"
            )

        update_data = (
            schemas.FlowExecutionUpdate(status=status, **kwargs)
            if status is not None
            else schemas.FlowExecutionUpdate(**kwargs)
        )

        # Debug: Log what fields are actually in the update
        update_dict = update_data.model_dump(exclude_unset=True)
        logger.info(f"Update data fields: {list(update_dict.keys())}")
        if "tool_calls_count" in update_dict or "total_tokens" in update_dict:
            logger.info(
                f"Update dict metrics: tool_calls_count={update_dict.get('tool_calls_count')}, "
                f"total_tokens={update_dict.get('total_tokens')}, estimated_cost={update_dict.get('estimated_cost')}"
            )

        if status in TERMINAL_EXECUTION_STATUSES and self.execution_log is not None:
            crud_flow_execution.settle_result_capture(
                self.db,
                execution_id=self.execution_log.id,
                captured=isinstance(getattr(self, "_captured_result", None), dict),
                source="native_structured_result"
                if getattr(self, "_native_result_effective", False)
                else "file",
            )
        updated_log = crud_flow_execution.update(
            self.db, db_obj=self.execution_log, obj_in=update_data
        )
        self.db.commit()
        self.db.refresh(updated_log)
        self.execution_log = updated_log

        # A run that has finished cannot deliver an answer. Cancel questions
        # it still holds so the console does not offer one. Parked runs omit
        # status here; their approval stays pending until the human decides.
        if status in _APPROVAL_CANCEL_ON_TERMINAL:
            self._cancel_pending_approvals(status)

        # Debug: Verify the values were actually set
        if "tool_calls_count" in kwargs or "total_tokens" in kwargs:
            logger.info(
                f"After update - DB values: tool_calls_count={updated_log.tool_calls_count}, "
                f"total_tokens={updated_log.total_tokens}, estimated_cost={updated_log.estimated_cost}"
            )

        # Publish update to NATS for real-time UI updates
        # Convert datetime objects to ISO format strings for JSON serialization
        serializable_kwargs = {}
        for key, value in kwargs.items():
            if isinstance(value, datetime):
                serializable_kwargs[key] = value.isoformat()
            else:
                serializable_kwargs[key] = value

        status_payload = dict(serializable_kwargs)
        if status is not None:
            status_payload["status"] = status
        try:
            await self._publish_update("status_update", status_payload)
        except Exception:
            self.db.rollback()
            self._record_post_result_failure("log_shipping")
            logger.warning("Could not publish the persisted execution status")

        logger.debug(f"Execution log updated: status={status}")
        return status

    def _guard_status_write(self, status: str, kwargs: Dict[str, Any]) -> str:
        """Keep a stop that landed first from being overwritten.

        A launch status (``INITIALIZING``/``STARTING``/``RUNNING``) is only
        written while the row is not terminal, through a conditional UPDATE
        whose row lock is held until this update commits. When the row is
        already terminal, the launch lost the race against a stop:
        :class:`ExecutionStoppedError` is raised and nothing is written.

        A terminal status other than ``STOPPED`` does not replace a stored
        ``STOPPED``: an operator's stop stands even when the agent reports
        success or failure afterwards. The rest of the update (result,
        metrics, logs) is still written, but a missing ``error_message``
        does not erase the stop's message.

        Returns:
            The status to write.
        """
        execution_id = self.execution_log.id
        if getattr(
            self, "_orchestrator_worker_id", None
        ) and not crud_flow_execution.lock_owned_execution(
            self.db,
            execution_id=execution_id,
            worker_id=self._orchestrator_worker_id,
        ):
            raise asyncio.CancelledError(
                "Execution ownership changed before status write"
            )
        if status in crud_flow_execution.LIVE_LAUNCH_STATUSES:
            if crud_flow_execution.claim_live_status(
                self.db, execution_id=execution_id, status=status
            ):
                return status
            self.db.commit()
            try:
                self.db.refresh(self.execution_log)
            except Exception:  # pragma: no cover - detached row
                logger.debug("Could not refresh stopped execution", exc_info=True)
            stored = getattr(self.execution_log, "status", None)
            logger.info(
                "Execution %s is %s; not writing %s over it",
                execution_id,
                stored,
                status,
            )
            raise ExecutionStoppedError(
                f"Execution {execution_id} is {stored}; launch status {status} refused"
            )
        if status in TERMINAL_EXECUTION_STATUSES and status != "STOPPED":
            stored = crud_flow_execution.current_status(
                self.db, execution_id=execution_id, lock=True
            )
            if stored == "STOPPED":
                logger.info(
                    "Execution %s was stopped; keeping STOPPED instead of %s",
                    execution_id,
                    status,
                )
                if kwargs.get("error_message") is None:
                    kwargs.pop("error_message", None)
                kwargs.pop("failure_category", None)
                return "STOPPED"
            if stored == "FAILED":
                failure = crud_flow_execution.current_failure(
                    self.db, execution_id=execution_id
                )
                if (
                    failure
                    and failure.get("failure_category") == "context_truncated_suspected"
                ):
                    kwargs.update(failure)
                    return "FAILED"
        return status

    async def _release_runtime_after_lost_launch(
        self, session_reference: Optional[str], agent_executor: Any
    ) -> None:
        """Tear down a runtime created while the execution was being stopped.

        The stop found no runtime reference to tear down, so this
        orchestrator owns the teardown: record the reference on the row (so
        the runtime stays counted against the account and the recovery pass
        can finish the job), stop it, and confirm the stop once the runtime
        reports it is gone. Never raises.
        """
        if self.execution_log is None:
            return
        execution_id = self.execution_log.id
        if session_reference:
            try:
                crud_flow_execution.record_session_reference(
                    self.db,
                    execution_id=execution_id,
                    session_reference=session_reference,
                )
            except Exception:
                logger.error(
                    "Could not record runtime %s of stopped execution %s",
                    session_reference,
                    execution_id,
                )
                self.db.rollback()
            confirmed = False
            try:
                await agent_executor.stop(session_reference)
                for attempt in range(LAUNCH_RACE_STOP_CONFIRM_ATTEMPTS):
                    if await agent_executor.is_stopped(session_reference) is True:
                        confirmed = True
                        break
                    if attempt + 1 < LAUNCH_RACE_STOP_CONFIRM_ATTEMPTS:
                        await asyncio.sleep(LAUNCH_RACE_STOP_CONFIRM_INTERVAL_SECONDS)
            except Exception:
                logger.error(
                    "Failed to stop runtime %s created for stopped execution %s",
                    session_reference,
                    execution_id,
                )
            if confirmed:
                from preloop.services.flow_execution_stop import (
                    NO_RUNTIME_REFERENCE_REASON,
                )

                # The stop wrote this sentence because it had no runtime to
                # check. Confirmation makes that sentence false.
                crud_flow_execution.confirm_stop(
                    self.db,
                    execution_id=execution_id,
                    drop_unconfirmed_reason=NO_RUNTIME_REFERENCE_REASON,
                )
            self.execution_logger.log_milestone(
                "launch_stopped",
                {
                    "session_reference": session_reference,
                    "termination_confirmed": confirmed,
                },
            )
        try:
            await agent_executor.cleanup()
        except Exception as cleanup_error:
            logger.warning(
                "Error during agent cleanup after a stopped launch: %s",
                type(cleanup_error).__name__,
            )

    async def _finish_stopped_launch(self) -> None:
        """Wrap up a run whose launch was refused because it was stopped.

        The stop path owns the row (status, end time, message); this only
        releases what the orchestrator holds and tells listeners. When no
        runtime was ever created, the stop is confirmed here.
        """
        if self.execution_log is None:
            return
        crud_flow_execution.settle_result_capture(
            self.db, execution_id=self.execution_log.id
        )
        self.db.commit()
        try:
            self.db.refresh(self.execution_log)
        except Exception:  # pragma: no cover - detached row
            logger.debug("Could not refresh stopped execution", exc_info=True)
        if not getattr(self.execution_log, "agent_session_reference", None):
            # Nothing was dispatched: nothing is left to terminate.
            crud_flow_execution.confirm_stop(
                self.db, execution_id=self.execution_log.id
            )
        status = getattr(self.execution_log, "status", None) or "STOPPED"
        await run_in_threadpool(
            self._emit_execution_finished_webhook,
            status,
            getattr(self.execution_log, "failure_category", None),
        )
        await self._publish_update("status_update", {"status": status})
        self._sync_runtime_session(ended_at=datetime.now(timezone.utc))
        await self._update_commit_status(
            state="failure",
            description="Preloop execution was stopped before it started",
        )

    def _cancel_pending_approvals(self, status: str) -> None:
        """Cancel pending approvals this execution can no longer deliver.

        Never raises: losing the cancel must not rewrite the terminal status
        that was just committed. The reason is stored on the request so the
        console can say why the question disappeared.
        """
        if self.execution_log is None:
            return
        try:
            from preloop.models.crud import crud_approval_request

            cancelled = crud_approval_request.cancel_pending_for_execution(
                self.db,
                execution_id=str(self.execution_log.id),
                reason=(
                    f"{crud_approval_request.EXECUTION_ENDED_CANCEL_REASON} "
                    f"Execution status: {status}."
                ),
            )
        except Exception:
            logger.error(
                "Could not cancel pending approvals for terminal execution %s",
                getattr(self.execution_log, "id", "unknown"),
            )
            return
        if cancelled:
            logger.info(
                "Cancelled %s pending approval(s) on terminal execution %s (%s)",
                cancelled,
                self.execution_log.id,
                status,
            )

    async def _publish_platform_review(self) -> None:
        """Post the validated read-only review and commit status (automatic).

        Only a flow whose platform review mode is ``automatic`` posts here.
        In ``manual`` mode the explicit publish call is the only poster.

        The work happens in ``preloop.services.platform_review`` on its own
        database session with a GitHub App token minted there; the
        orchestrator, the container and the agent never see that token. A
        failure is recorded on the publication row and retried by the
        execution monitor.
        """
        try:
            from preloop.services.platform_review import (
                MODE_AUTOMATIC,
                platform_review_mode,
                publish_finished_execution,
            )

            flow = self.flow
            execution = self.execution_log
            if (
                flow is None
                or execution is None
                or getattr(execution, "ci_review_binding", None) is None
                or platform_review_mode(getattr(flow, "git_clone_config", None))
                != MODE_AUTOMATIC
            ):
                return
            # Bounded so a slow provider cannot hold back the finished
            # event; an attempt cut short here is picked up by the monitor.
            await asyncio.wait_for(
                publish_finished_execution(
                    account_id=flow.account_id, execution_id=execution.id
                ),
                timeout=90,
            )
        except Exception:
            self._record_post_result_failure("publication")
            logger.error(
                "Platform review publication failed for execution %s",
                getattr(self.execution_log, "id", "unknown"),
            )

    def _emit_execution_finished_webhook(
        self, status: str, failure_category: Optional[str]
    ) -> None:
        """Queue flow.execution.finished for account webhook subscribers.

        Never raises: a webhook must not rewrite a terminal status.
        """
        try:
            from preloop.services.event_webhooks.emitters import (
                emit_cra_reportable_vulnerabilities,
                emit_flow_execution_finished,
            )

            enqueued = emit_flow_execution_finished(
                self.db,
                self.execution_log,
                self.flow,
                status=status,
                failure_category=failure_category
                or getattr(self.execution_log, "failure_category", None),
            )
            if enqueued is not None and enqueued.failed is True:
                raise RuntimeError("Completion event enqueue failed")
            # CRA Article 14 candidates ride the same commit. A 24 hour
            # deadline that only exists inside an evidence pack nobody opened
            # is not a notification.
            emit_cra_reportable_vulnerabilities(self.db, self.execution_log, self.flow)
            self.db.commit()
            if (
                enqueued is not None
                and type(enqueued.skipped_queue_full) is int
                and enqueued.skipped_queue_full > 0
            ):
                self._record_post_result_failure("completion_event_queueing")
        except Exception:
            # Completion still stands; the lost event is reported at error
            # level so it reaches the error tracker instead of a debug log.
            self.db.rollback()
            self._record_post_result_failure("completion_event_queueing")
            logger.error(
                "Failed to queue flow.execution.finished webhook for %s",
                getattr(self.execution_log, "id", "unknown"),
            )

    async def _finalize_park(
        self,
        *,
        agent_result: Dict[str, Any],
        output_summary: Optional[str],
        merged_result: Optional[Dict[str, Any]],
    ) -> None:
        """Persist a parked execution and release its runtime.

        A parked run is alive, not finished: it keeps its start_time, gets no
        end_time, no failure category and no terminal notification. What it
        does get is the checkpoint the resume needs (result artifact,
        workspace snapshot and CLI session were already captured before the
        executor was stopped) plus the park bookkeeping the decision path
        claims against.
        """
        park = agent_result.get("park") or {}
        park_kind = str(park.get("kind") or crud_flow_execution.PARK_KIND_HUMAN)
        # Checkpoint fields only. Parked status is applied solely by
        # confirm_park's conditional UPDATE (not terminal, no stop intent).
        # An unconditional setattr of WAITING_FOR_CHILDREN here would
        # overwrite a STOPPED the operator sealed after _park_if_requested
        # already passed, and the sweep would resume spend after a stop.
        await self._update_execution_log(
            model_output_summary=output_summary,
            failure_category=None,
            actions_taken_summary=agent_result.get("actions_taken"),
            mcp_usage_logs=agent_result.get("mcp_usage_logs"),
            result=merged_result,
            tool_calls_count=self.tool_calls_count,
            total_tokens=self.total_tokens,
            estimated_cost=self.estimated_cost,
        )
        # The runtime commit and any rollback can expire the ORM row.
        execution_id = str(self.execution_log.id)
        # The container is gone; the runtime token must not stay live for
        # however many days the approval takes.
        self._sync_runtime_session(ended_at=datetime.now(timezone.utc))

        def rollback() -> bool:
            """Keep a failed park transaction out of the terminal error path."""
            try:
                self.db.rollback()
            except Exception:
                logger.error("Park transaction rollback failed for %s", execution_id)
                return False
            return True

        try:
            confirmed = crud_flow_execution.confirm_park(
                self.db,
                execution_id=execution_id,
                compute_seconds=int(park.get("compute_seconds") or 0),
                kind=park_kind,
            )
        except Exception:
            logger.error("Could not confirm park for execution %s", execution_id)
            if not rollback():
                return
        else:
            # A continuation can claim the row before refresh. Report only
            # what this conditional write confirmed.
            if confirmed is True:
                logger.info("Confirmed park for execution %s", execution_id)
            else:
                logger.warning(
                    "No park confirmation from this write for execution %s",
                    execution_id,
                )

        try:
            self.db.refresh(self.execution_log)
        except Exception:
            logger.debug(
                "Could not refresh execution %s after park attempt", execution_id
            )
            rollback()
        # The parked part has spent its cost; the resumed run is another
        # execution and records only its own.
        try:
            from preloop.services.issue_cost_rollup import (
                record_execution_finished_safely,
            )

            record_execution_finished_safely(self.db, execution_id)
        except Exception:
            logger.error("Issue cost rollup needs a rebuild")

    async def _write_pull_request_back_to_jira(
        self, result: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Comment and link the opened pull request on the triggering Jira issue.

        Runs only when the trigger was a Jira issue event and the execution
        recorded a pull request URL. Never raises.

        Args:
            result: Terminal result, when the caller has it.

        Returns:
            True when the comment was posted, so the generic "PR opened"
            notification does not comment the same URL a second time.
        """
        try:
            from preloop.services.flow_execution_notifications import (
                extract_opened_pr_url,
            )
            from preloop.services.jira_pr_writeback import (
                jira_issue_key,
                write_pull_request_to_jira,
            )

            snapshot = getattr(self.execution_log, "trigger_event_details", None)
            issue_key = jira_issue_key(snapshot) or jira_issue_key(
                self.trigger_event_data
            )
            if not issue_key:
                return False
            payload = (
                result
                if isinstance(result, dict)
                else getattr(self.execution_log, "result", None)
            )
            payload = payload if isinstance(payload, dict) else {}
            opened = self._opened_pr or {}
            pr_url = extract_opened_pr_url(payload) or opened.get("url")
            if not pr_url:
                return False
            branch = payload.get("pr_source_branch") or opened.get("branch")
            client = await self._get_tracker_client_for_status()
            outcome = await write_pull_request_to_jira(
                jira_client=client,
                issue_key=issue_key,
                pr_url=pr_url,
                branch=branch,
                execution_id=str(self.execution_log.id),
            )
            logger.info(
                "Jira write-back for %s: comment=%s remote_link=%s skipped=%s",
                issue_key,
                outcome.comment_posted,
                outcome.remote_link_written,
                outcome.skipped_reason,
            )
            return outcome.comment_posted
        except Exception:
            logger.warning(
                "Jira pull request write-back failed for execution %s",
                getattr(self.execution_log, "id", "unknown"),
            )
            return False

    async def _link_pull_request_to_azure_work_item(
        self, result: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Link the opened pull request on the triggering Azure work item.

        Runs only when the trigger was an Azure Boards work item event and
        the execution recorded a pull request URL. Never raises.

        Args:
            result: Terminal result, when the caller has it.

        Returns:
            True when the link exists afterwards.
        """
        try:
            from preloop.services.azure_work_item_pr_link import (
                azure_work_item_key,
                link_pull_request_to_work_item,
            )
            from preloop.services.flow_execution_notifications import (
                extract_opened_pr_url,
            )

            snapshot = getattr(self.execution_log, "trigger_event_details", None)
            issue_key = azure_work_item_key(snapshot) or azure_work_item_key(
                self.trigger_event_data
            )
            if not issue_key:
                return False
            payload = (
                result
                if isinstance(result, dict)
                else getattr(self.execution_log, "result", None)
            )
            payload = payload if isinstance(payload, dict) else {}
            pr_url = extract_opened_pr_url(payload) or (self._opened_pr or {}).get(
                "url"
            )
            if not pr_url:
                return False
            client = await self._get_tracker_client_for_status()
            return await link_pull_request_to_work_item(
                client=client,
                issue_key=issue_key,
                pr_url=pr_url,
                execution_id=str(self.execution_log.id),
            )
        except Exception:
            logger.warning(
                "Azure work item pull request link failed for execution %s",
                getattr(self.execution_log, "id", "unknown"),
            )
            return False

    async def _comment_verification_refusal(
        self, status: str, result: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Tell the triggering ticket why the gate refused to publish.

        Runs once per execution, behind the terminal effects claim. Never
        raises.

        Args:
            status: Terminal status written on the execution.
            result: Terminal result, when the caller has it.

        Returns:
            True when the comment was posted.
        """
        try:
            from preloop.services.verification_refusal_comment import (
                REFUSAL_CATEGORIES,
                format_refusal_comment,
                post_refusal_comment,
                refusal_comment_target,
            )

            category = getattr(self.execution_log, "failure_category", None)
            if status != "FAILED" or category not in REFUSAL_CATEGORIES:
                return False
            trigger = (
                getattr(self.execution_log, "trigger_event_details", None)
                or self.trigger_event_data
            )
            if not refusal_comment_target(trigger):
                return False
            execution_id = self.execution_log.id
            base_url = settings.preloop_url.rstrip("/")
            body = format_refusal_comment(
                git_config=getattr(self.flow, "git_clone_config", None),
                result=result
                if isinstance(result, dict)
                else getattr(self.execution_log, "result", None),
                error_message=getattr(self.execution_log, "error_message", None),
                failure_category=category,
                execution_url=f"{base_url}/console/flows/executions/{execution_id}",
            )
            return await post_refusal_comment(
                tracker_client=await self._get_tracker_client_for_status(),
                trigger=trigger,
                body=body,
                execution_id=execution_id,
            )
        except Exception:
            logger.warning(
                "Verification refusal comment failed for execution %s",
                getattr(self.execution_log, "id", "unknown"),
            )
            return False

    async def _notify_terminal(
        self,
        status: str,
        result: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Post the configured tracker comment after a terminal status write.

        A successful run posts "PR opened: <url>". A failed run posts nothing
        (it is an attention item on Overview, not a log tail on someone's
        issue), except when the verification gate refused its changes: the
        ticket is waiting for a pull request, so it is told why none came.

        Never raises: a notification failure must not rewrite the execution
        status that was just persisted.
        """
        try:
            if not self.flow or not self.execution_log:
                return
            if not crud_flow_execution.claim_terminal_effects(
                self.db, execution_id=self.execution_log.id
            ):
                return
            report_notice: Optional[Dict[str, Any]] = None
            try:
                from preloop.services.delivery_report_email import distribute_failure

                report_notice = await distribute_failure(
                    self.db, flow=self.flow, execution=self.execution_log
                )
            except Exception:
                logger.error("Delivery Report failure notification failed")
            # Emitted before the tracker-notification work below, which
            # returns early when the flow has no notifications configured.
            # A webhook subscriber asked for every finish, not just the
            # finishes that also comment on a ticket. Callers persist
            # failure_category on the execution log before this runs.
            #
            # A read-only review flow that opted in has its validated result
            # posted by the control plane first, so the finished event can
            # say what was posted. Never raises and never touches the status
            # or result that were just stored.
            await self._publish_platform_review()
            # The publication wrote on its own session (who posted, the
            # record); read it back so the finished event reports it.
            try:
                self.db.refresh(self.execution_log)
            except Exception:
                logger.debug("Could not refresh the execution after posting")
            await run_in_threadpool(
                self._emit_execution_finished_webhook,
                status,
                getattr(self.execution_log, "failure_category", None),
            )
            # Flows chained on this flow's result (#1417). Never raises and
            # never touches the status or result that were just stored.
            try:
                from preloop.services.flow_chain_trigger import (
                    chain_execution_finished,
                )

                await chain_execution_finished(
                    self.db, self.execution_log, self.flow, status
                )
            except Exception:
                logger.error("Chained flow triggers could not be evaluated")
            try:
                from preloop.services.issue_lifecycle_runtime import (
                    lifecycle_execution_finished,
                )

                await lifecycle_execution_finished(
                    self.db, self.execution_log, self.flow
                )
            except Exception:
                logger.error("Issue lifecycle completion needs reconciliation")
            try:
                from preloop.services.issue_cost_rollup import (
                    record_execution_finished_safely,
                )

                record_execution_finished_safely(self.db, self.execution_log.id)
            except Exception:
                logger.error("Issue cost rollup needs a rebuild")
            from preloop.services.outcome_matching import (
                match_execution_finished_safely,
            )

            match_execution_finished_safely(self.db, self.execution_log.id)
            try:
                from preloop.services.security_maintenance_runtime import (
                    maintenance_execution_finished,
                )

                await maintenance_execution_finished(
                    self.db, self.execution_log, self.flow
                )
            except Exception:
                logger.error("Security maintenance completion needs reconciliation")
            # A parent parked on this run is waiting for exactly this moment.
            # Best effort on purpose: the sweep in execution_monitor.py covers
            # the parent whose resume never landed, so a failure here delays a
            # resume by one sweep instead of losing it.
            try:
                from preloop.services.flow_child_wait import (
                    notify_parent_child_finished,
                )

                await notify_parent_child_finished(str(self.execution_log.id))
            except Exception:
                logger.error(
                    "Could not resume the parent of execution %s; the sweep will retry",
                    self.execution_log.id,
                )
            # A Jira-triggered run that opened a pull request writes it back
            # onto the issue whatever flow.notifications says (issue #957).
            jira_comment_posted = await self._write_pull_request_back_to_jira(result)
            # A work item triggered run links the opened pull request on the
            # Azure Boards work item (Development section).
            await self._link_pull_request_to_azure_work_item(result)
            # Whatever flow.notifications says, like the write-back above.
            refusal_posted = await self._comment_verification_refusal(status, result)
            # The consecutive-failure alert runs for every terminal run,
            # independently of the tracker-comment notifications below, so a
            # flow with no ``notifications`` blob still has the safety net
            # (#1421).
            # A report run that already emailed its recipients about this
            # failure keeps the streak's push alert but not a second email.
            await self._notify_failure_streak(
                status,
                skip_email=bool((report_notice or {}).get("sent_to")),
            )
            notifications = getattr(self.flow, "notifications", None)
            if not notifications or refusal_posted:
                return

            result_payload = (
                result
                if result is not None
                else getattr(self.execution_log, "result", None)
            )
            tracker_client = None
            if needs_tracker_comment(
                notifications,
                status,
                result_payload if isinstance(result_payload, dict) else None,
            ):
                tracker_client = await self._get_tracker_client_for_status()

            trigger_details = (
                getattr(self.execution_log, "trigger_event_details", None)
                or self.trigger_event_data
            )
            await notify_terminal_execution(
                notifications=notifications,
                status=status,
                execution_id=str(self.execution_log.id),
                trigger_event_details=trigger_details,
                result=result_payload if isinstance(result_payload, dict) else None,
                tracker_client=tracker_client,
                # The Jira write-back already commented the PR URL.
                skip_success_comment=jira_comment_posted,
            )
        except Exception:
            logger.warning(
                "Flow terminal notification failed for execution %s",
                getattr(self.execution_log, "id", "unknown"),
            )

    async def _notify_failure_streak(
        self, status: str, *, skip_email: bool = False
    ) -> None:
        """Alert the flow's owners after N consecutive failures (#1421).

        ``skip_email`` leaves out the email channel only; push alerts still go
        out (a Delivery Report run that emailed its own failure notice).

        Best-effort and independent of ``flow.notifications``: the streak
        counter/cross-replica dedup live in
        :mod:`preloop.services.flow_failure_alerts`, which never raises.

        The CRUD reads, the per-owner SMTP sends and the push transports run
        off the event loop on a short-lived session. A slow transport on one
        failure streak must not stall the other in-flight executions a worker
        is babysitting; :func:`~preloop.services.db_executor.run_db_async` is
        the shared off-loop database pool used elsewhere for the same reason.
        The run that just finished is classified here, from the row already
        held, so the scan keeps its success fast path without reading an ORM
        instance across threads.
        """
        flow_id = getattr(self.flow, "id", None)
        execution_id = getattr(self.execution_log, "id", "unknown")
        if flow_id is None:
            return
        try:
            from types import SimpleNamespace

            from preloop.services.db_executor import run_db_async
            from preloop.services.flow_failure_alerts import (
                evaluate_failure_streak,
            )

            execution = SimpleNamespace(
                id=execution_id,
                status=getattr(self.execution_log, "status", None),
                model_output_summary=getattr(
                    self.execution_log, "model_output_summary", None
                ),
                result=getattr(self.execution_log, "result", None),
            )

            def _evaluate(db: Session) -> Optional[Any]:
                flow = crud_flow.get(db, id=flow_id)
                if flow is None:
                    return None
                return evaluate_failure_streak(
                    db, flow=flow, execution=execution, skip_email=skip_email
                )

            outcome = await run_db_async(_evaluate)
            if outcome is not None and outcome.alerted:
                logger.info(
                    "Flow failure alert sent for %s after terminal status %s "
                    "(%s recipients)",
                    flow_id,
                    status,
                    outcome.recipients,
                )
        except Exception:
            logger.warning(
                "Flow failure streak notification failed for execution %s", execution_id
            )

    def _terminal_failure_category(
        self, final_status: str, agent_result: Dict[str, Any]
    ) -> Optional[str]:
        """Classify the terminal outcome, naming no-progress runs (#851).

        The general derivation is unchanged: an explicit category from the
        code that raised wins, then message shapes, then the executor's
        full-log analysis. What is added here is the one verdict neither can
        reach, because it is made of two facts from different places: the
        agent said it failed (``result.json``), and the container's
        post-execution git block found nothing to push. Together they mean
        the run produced no work, which is a different problem from anything
        the provider or the runtime did, and a different fix.

        A run that committed and then failed keeps its own category: the
        no-commits marker is only printed when the branch was empty. A run
        that never reached the git block prints no marker and is likewise
        untouched, so a harness crash stays a harness crash.

        Args:
            final_status: Terminal status about to be written.
            agent_result: The monitored attempt's result.

        Returns:
            The category to store, or None for a non-failure.
        """
        explicit = agent_result.get("failure_category")
        if (
            explicit is None
            and final_status == "FAILED"
            and self._post_exec_no_commits
            and _result_artifact_confirmation(agent_result.get("result")) == "failure"
        ):
            explicit = FAILURE_CATEGORY_AGENT_NO_PROGRESS
        return derive_failure_category(
            status=final_status,
            error_message=agent_result.get("error_message"),
            explicit_category=explicit,
            failure_analysis=agent_result.get("failure_analysis"),
            fallback_category="agent_error",
        )

    async def _retry_after_no_progress(self, failure_category: Optional[str]) -> None:
        """Start one escalated retry of a run that never changed anything.

        Opt-in per flow (``agent_config.retry_on_no_progress``), at most one,
        and never for a run that is itself a retry: an escalation that can
        escalate again is a budget with no end. The retry is created through
        the same path the manual retry endpoint uses, so it inherits the
        trigger snapshot, the lineage link and every check that path makes.

        Never raises. The original execution is already terminal and
        correctly recorded at this point; a retry that cannot be created is
        logged and shown on the timeline, it does not rewrite that outcome.

        Args:
            failure_category: The category just written on this execution.
        """
        if failure_category != FAILURE_CATEGORY_AGENT_NO_PROGRESS:
            return
        config = parse_retry_config(getattr(self.flow, "agent_config", None))
        if not config.enabled or self.execution_log is None:
            return
        if getattr(self.execution_log, "retry_of_execution_id", None) is not None:
            logger.info(
                "Execution %s made no progress but is already a retry; not "
                "retrying again",
                self.execution_log.id,
            )
            self.execution_logger.log_milestone(
                "no_progress_retry_skipped",
                {"reason": "execution is already a retry"},
            )
            return

        from preloop.models.models.flow_execution import ROUTING_RECORD_KEY
        from preloop.services.flow_trigger_service import FlowTriggerService

        trigger_data = dict(
            getattr(self.execution_log, "trigger_event_details", None) or {}
        )
        trigger_data.pop(ROUTING_RECORD_KEY, None)
        original_id = self.execution_log.id
        try:
            result = await FlowTriggerService(self.db).trigger_flow(
                flow_id=self.flow_id,
                test_mode=False,
                trigger_event_data=trigger_data,
                retry_of_execution_id=original_id,
                triggered_by="Preloop no-progress guard",
                no_progress_escalation={
                    "ai_model_id": config.ai_model_id,
                    "reasoning_effort": config.reasoning_effort,
                },
            )
        except Exception as retry_error:
            logger.warning(
                "Could not start a no-progress retry of execution %s: %s",
                original_id,
                type(retry_error).__name__,
            )
            self.execution_logger.log_milestone(
                "no_progress_retry_failed",
                {"reason": _exception_message(retry_error)[:500]},
            )
            return

        self.execution_logger.log_milestone(
            "no_progress_retry_started",
            {
                "retry_execution_id": result.get("id"),
                "ai_model_id": config.ai_model_id,
                "reasoning_effort": config.reasoning_effort,
            },
        )
        logger.info(
            "Started no-progress retry %s of execution %s (model=%s, effort=%s)",
            result.get("id"),
            original_id,
            config.ai_model_id or "flow default",
            config.reasoning_effort or "unchanged",
        )

    def _retry_decision(self, agent_result: Dict[str, Any]) -> Optional[str]:
        """Decide whether a failed attempt may be retried.

        Returns ``None`` when the attempt is retryable, or a short reason
        string explaining why it is not. The reason is logged so an operator
        can see *why* a failure was treated as terminal.

        The safety boundary is the container's post-execution block (git push,
        pull-request/merge-request creation), which the agent entrypoints run
        only when the agent process exited ``0``. A non-zero exit usually
        means no external side effect was produced by the container, but not
        when the block itself failed after pushing (it exits non-zero too), so
        publication evidence is checked as well: a bound PR, the fresh branch
        on the remote, or the block's push / PR-create lines in the tail (see
        :meth:`_publication_side_effect_evidence`). Anything else — an exit code of 0, an
        unknown exit code, or side effects already recorded on the timeline —
        is treated as unsafe, because re-running it risks a duplicate comment,
        push or pull request. A wrong retry is worse than no retry.
        """
        status = agent_result.get("status")
        validation = getattr(self, "_captured_validation", None)
        if isinstance(validation, dict) and validation.get("valid") is True:
            return "a validated result is already captured; recover later steps without rerunning"
        if status != "FAILED":
            # STOPPED (user requested) and SUCCEEDED are never retried.
            # The status value itself stays out of the log: agent results are
            # tainted as secrets, and a fixed sentence says the same thing.
            return "status is not FAILED"

        exit_code = agent_result.get("exit_code")
        if exit_code is None:
            return "agent exit code is unknown, so external side effects cannot be ruled out"
        if exit_code == 0:
            return (
                "agent exited 0, so the container ran its post-execution "
                "push/pull-request block; retrying could double-post"
            )

        if self.execution_logger.get_actions_taken():
            return "the agent already recorded actions; retrying could repeat them"

        published = self._publication_side_effect_evidence(agent_result)
        if published:
            return (
                "the post-execution publication block already ran "
                f"({published}); relaunching would redo pushed work"
            )

        if not self._failure_is_transient(agent_result):
            return "the failure is not a transient upstream failure"

        return None

    def _failure_is_transient(self, agent_result: Dict[str, Any]) -> bool:
        """Whether the failed attempt is worth retrying.

        Prefers the first-pass verdict the agent executor classified against
        the FULL container logs (``failure_analysis`` on the result). The
        stored ``error_message`` is a lossy summary — a raw severed-stream
        stack yields a fallback message that re-analyses as non-transient,
        and a no-status "unreachable" sentence re-analyses as transient even
        for a policy-terminated run — so the message is only consulted for
        legacy results that carry no attached verdict.
        """
        # A publication-gate denial is a verdict about the code, not a
        # provider blip: retrying the identical attempt would fail the same
        # gate. The work goes back to the agent instead (issue #428). The
        # guard runs before the analysis because the agent phase of a
        # denied run can still contain transient-looking provider noise.
        error_message = agent_result.get("error_message") or ""
        if VERIFICATION_DENIED_MARKER in str(error_message) or any(
            VERIFICATION_DENIED_MARKER in str(line)
            for line in self.execution_logger.get_agent_output_lines()[-200:]
        ):
            return False

        analysis_payload = agent_result.get("failure_analysis")
        if isinstance(analysis_payload, dict) and "transient" in analysis_payload:
            return bool(analysis_payload["transient"])
        if analysis_payload is not None and hasattr(analysis_payload, "transient"):
            # Tolerate an un-serialised AgentFailureAnalysis instance.
            return bool(analysis_payload.transient)

        return analyze_agent_failure(error_message).transient

    async def _run_agent_with_retries(
        self, execution_context: Dict[str, Any]
    ) -> tuple[Dict[str, Any], Optional[str]]:
        """Start and monitor the agent, retrying transient upstream failures.

        One provider having a bad minute should not kill a whole review. Each
        attempt gets a fresh agent session; between attempts we back off so a
        briefly-overloaded provider has time to recover.

        Retries are deliberately conservative — see :meth:`_retry_decision`
        for the side-effect boundary that governs them — and always visible:
        every retry is recorded as an ``execution_retry_scheduled`` milestone
        and surfaced on the execution timeline, so flakiness is never hidden.

        Args:
            execution_context: Context prepared for the agent.

        Returns:
            Tuple of ``(agent_result, session_reference)`` for the final
            attempt made.
        """
        max_attempts = max(1, int(settings.flow_execution_max_attempts))
        backoff_seconds = max(0, int(settings.flow_execution_retry_backoff_seconds))

        # Kept for the completion-confirmation round: the nudge re-invokes
        # the agent with a minimal follow-up prompt derived from this context.
        self._execution_context = execution_context

        agent_result: Dict[str, Any] = {}
        session_reference: Optional[str] = None

        for attempt in range(1, max_attempts + 1):
            # Each attempt starts a NEW agent session, so it must ask the
            # runtime for a new session name. Without this, attempt 2 asked
            # Kubernetes for the Job name attempt 1 still owns and died with
            # "Failed to start agent Job: (409) Conflict" — the retry that
            # was supposed to rescue a transient provider failure became the
            # thing that failed the run. Attempt 1 keeps the historic
            # unsuffixed name so an in-flight run stays addressable by the
            # session reference stored before this change.
            execution_context[AGENT_SESSION_SUFFIX_KEY] = (
                f"a{attempt}" if attempt > 1 else None
            )
            # Each attempt runs its own CLI session; forget the previous
            # attempt's marker so the retry's session overwrites it.
            self._agent_session = None
            from preloop.services.kill_switch import FlowHaltActiveError

            try:
                session_reference, agent_executor = await self._start_agent_session(
                    execution_context
                )
            except FlowHaltActiveError:
                return {
                    "status": "STOPPED",
                    "error_message": "Account kill switch prevented agent launch",
                }, None

            try:
                await self._update_execution_log(
                    status="RUNNING",
                    agent_session_reference=session_reference,
                )
            except ExecutionStoppedError:
                # Stopped while the runtime was starting: the stop had no
                # reference to tear down, so this runtime is ours to stop.
                await self._release_runtime_after_lost_launch(
                    session_reference, agent_executor
                )
                raise
            self._sync_runtime_session(session_reference=session_reference)

            agent_result = await self._monitor_agent_execution(
                session_reference, agent_executor
            )

            if attempt >= max_attempts:
                if agent_result.get("status") == "FAILED" and max_attempts > 1:
                    logger.info(
                        "Execution %s exhausted all %s attempts",
                        self.execution_log.id if self.execution_log else "unknown",
                        max_attempts,
                    )
                    # Mirror the per-retry milestone: without this, the final
                    # failure of a retried run looks identical on the timeline
                    # to a first-attempt failure.
                    self.execution_logger.log_milestone(
                        "execution_retries_exhausted",
                        {
                            "attempts": max_attempts,
                            "session_reference": session_reference,
                        },
                    )
                    await self._emit_execution_warning(
                        f"All {max_attempts} attempts failed; giving up.",
                        details={"attempts": max_attempts},
                    )
                break

            if agent_result.get("status") == "FAILED":
                # Side-effect evidence for the retry boundary: the PR bound
                # by branch lookup, or the fresh branch now on the remote.
                await self._bind_published_pr_by_branch()
                if self._opened_pr is None:
                    await self._probe_remote_branch_published()
            reason = self._retry_decision(agent_result)
            if reason is not None:
                logger.info(
                    "Not retrying execution %s: %s",
                    self.execution_log.id if self.execution_log else "unknown",
                    reason,
                )
                break

            delay = backoff_seconds * (2 ** (attempt - 1))
            failure_summary = (agent_result.get("error_message") or "").strip()
            # Retries share the execution's one deadline. Do not back off into
            # it or start an attempt that would have no budget left.
            deadline = self._execution_deadline(self._execution_timeout_budget())
            remaining = deadline.remaining_seconds()
            if remaining <= delay + RETRY_MIN_REMAINING_SECONDS:
                logger.info(
                    "Not retrying execution %s: %ss of its timeout budget left",
                    self.execution_log.id if self.execution_log else "unknown",
                    remaining,
                )
                self.execution_logger.log_milestone(
                    "execution_retry_skipped_deadline",
                    {
                        "attempt": attempt,
                        "remaining_seconds": remaining,
                        "delay_seconds": delay,
                    },
                )
                break
            logger.warning(
                "Attempt %s/%s of execution %s hit a transient upstream failure; "
                "retrying in %ss",
                attempt,
                max_attempts,
                self.execution_log.id if self.execution_log else "unknown",
                delay,
            )
            self.execution_logger.log_milestone(
                "execution_retry_scheduled",
                {
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                    "delay_seconds": delay,
                    "reason": failure_summary,
                    "session_reference": session_reference,
                },
            )
            # Surfaced on the timeline so a user can see the run was retried
            # rather than silently taking twice as long.
            await self._emit_execution_warning(
                f"Attempt {attempt} of {max_attempts} failed with a transient "
                f"upstream error; retrying. ({failure_summary})",
                details={"attempt": attempt, "max_attempts": max_attempts},
            )
            await self._publish_update(
                "execution_retry",
                {
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                    "delay_seconds": delay,
                },
            )

            if delay:
                await asyncio.sleep(delay)
                deadline.credit_sleep(delay)

        return agent_result, session_reference

    async def _persist_isolated_recovery(self) -> None:
        """Keep the original runtime unless recoverable work is durably saved."""
        from preloop.services.multi_repo_publication import (
            is_multi_repo_policy,
            policy_targets,
            read_named_publication_bundles,
        )
        from preloop.services.publication_worker import inspect_bundle
        from preloop.services.trusted_publisher import (
            PublicationError,
            read_publication_bundle,
        )

        archive = getattr(self, "_evidence_archive", None)
        workspace = getattr(self, "_workspace_snapshot", None)
        policy = getattr(self, "_isolated_publication_policy", None)
        if workspace is None:
            if policy is None:
                raise PublicationError("Isolated recovery has no publication policy")
            targets = policy_targets(policy)
            if is_multi_repo_policy(policy):
                bundles = read_named_publication_bundles(archive or b"", targets)
                for target in targets:
                    inspect_bundle(bundles[target.slug], target.base_sha)
            else:
                inspect_bundle(
                    read_publication_bundle(archive or b""),
                    policy.base_sha,
                )
        crud_flow_execution.capture_publication_recovery(
            self.db, db_obj=self.execution_log, archive=archive, workspace=workspace
        )
        self.execution_logger.log_milestone(
            "publication_recovery_committed",
            {"execution_id": str(self.execution_log.id)},
        )

    def _load_evidence_archive_bytes(self) -> bytes | None:
        """Load the persisted evidence archive for checkout observation."""
        from uuid import UUID

        from preloop.services.flow_artifacts import (
            EvidenceUnavailableError,
            load_evidence,
        )

        execution = getattr(self, "execution_log", None)
        flow = getattr(self, "flow", None)
        if execution is None or flow is None or getattr(self, "db", None) is None:
            return None
        account_id = getattr(flow, "account_id", None)
        if account_id is None:
            return None
        try:
            archive, _receipt = load_evidence(
                self.db,
                account_id=UUID(str(account_id)),
                execution=execution,
            )
        except EvidenceUnavailableError:
            return None
        if isinstance(archive, (bytes, bytearray, memoryview)) and bytes(archive):
            self._evidence_archive = bytes(archive)
            return bytes(archive)
        return None

    def _product_runtime_facts(self) -> Any:
        """Trusted checkout URLs/SHAs and supplied SBOM bytes for mapping checks."""
        from preloop.services.multi_repo_publication import policy_targets
        from preloop.services.product_provenance import (
            RuntimeProvenanceFacts,
            extract_product_provenance_payload,
            facts_from_git_clone_config,
            facts_from_workspace_files,
        )

        mapping = extract_product_provenance_payload(
            getattr(self, "trigger_event_data", None)
        )
        sbom_path = None
        if isinstance(mapping, dict):
            sbom = mapping.get("sbom")
            if isinstance(sbom, dict) and isinstance(sbom.get("path"), str):
                sbom_path = sbom["path"]
        sbom_bytes, observed_path = (None, None)
        if mapping is not None:
            sbom_bytes, observed_path = facts_from_workspace_files(
                getattr(self, "trigger_event_data", None), sbom_path=sbom_path
            )
        git_config: dict[str, Any] = {}
        flow = getattr(self, "flow", None)
        effective_config = self._effective_git_clone_config()
        if flow is not None and isinstance(effective_config, dict):
            git_config = dict(effective_config)
        policy = getattr(self, "_isolated_publication_policy", None)
        clone_shas: dict[str, str] = {}
        requested_pins: dict[str, str] = {}
        archive = getattr(self, "_evidence_archive", None)
        checkout = None
        if policy is None:
            from preloop.services.security_maintenance_refs import (
                checkout_observation_policy,
            )

            checkout = checkout_observation_policy(
                flow, execution=getattr(self, "execution_log", None)
            )
        if policy is not None or checkout is not None:
            if not isinstance(archive, (bytes, bytearray, memoryview)) or not bytes(
                archive
            ):
                archive = self._load_evidence_archive_bytes()
        if policy is not None:
            from preloop.services.multi_repo_publication import observed_checkout_shas

            if isinstance(archive, (bytes, bytearray, memoryview)) and bytes(archive):
                clone_shas = observed_checkout_shas(policy, bytes(archive))
            for target in policy_targets(policy):
                if target.base_sha:
                    requested_pins[target.repository_url] = target.base_sha
            if getattr(policy, "targets", None):
                git_config["repositories"] = [
                    {
                        "repository_url": target.repository_url,
                        "clone_path": target.clone_path,
                    }
                    for target in policy_targets(policy)
                ]
        elif checkout is not None:
            from preloop.services.multi_repo_publication import (
                observed_checkout_shas,
                policy_targets as checkout_targets,
            )
            from preloop.services.trusted_publisher import PublicationError

            if isinstance(archive, (bytes, bytearray, memoryview)) and bytes(archive):
                try:
                    clone_shas = observed_checkout_shas(checkout, bytes(archive))
                except PublicationError:
                    clone_shas = {}
            for target in checkout_targets(checkout):
                if target.base_sha:
                    requested_pins[target.repository_url] = target.base_sha
        remotes, paths, _configured = facts_from_git_clone_config(
            git_config, clone_shas=clone_shas
        )
        return RuntimeProvenanceFacts(
            authorized_remotes=remotes,
            clone_paths=paths,
            clone_shas=clone_shas,
            sbom_bytes=sbom_bytes,
            sbom_path=observed_path,
            requested_pins=requested_pins,
        )

    def _verify_product_provenance_record(
        self, *, require_observed: bool = False
    ) -> Any:
        """Validate optional product mapping against trusted facts. None if unused."""
        from preloop.services.product_provenance import (
            ProductProvenanceError,
            extract_product_provenance_payload,
            validate_product_provenance,
        )
        from preloop.services.trusted_publisher import PublicationError

        if getattr(self, "flow", None) is None:
            return None
        mapping = extract_product_provenance_payload(
            getattr(self, "trigger_event_data", None)
        )
        if mapping is None:
            return None
        facts = self._product_runtime_facts()
        try:
            return validate_product_provenance(
                mapping, facts, require_observed=require_observed
            )
        except ProductProvenanceError as exc:
            raise PublicationError(str(exc)) from exc

    def _product_evidence_opt_in(
        self,
        agent_result: Dict[str, Any] | None = None,
        *,
        provenance: Any = None,
        publication: Dict[str, Any] | None = None,
    ) -> bool:
        """Dossier and approval reads only for mapping, CRA, or explicit context."""
        if provenance is not None or publication:
            return True
        if getattr(self, "_isolated_publication_policy", None) is not None:
            return True
        from preloop.services.product_provenance import (
            extract_product_provenance_payload,
        )

        if extract_product_provenance_payload(
            getattr(self, "trigger_event_data", None)
        ):
            return True
        raw = agent_result.get("result") if isinstance(agent_result, dict) else None
        if isinstance(raw, dict) and str(raw.get("schema") or "").startswith(
            "preloop.cra."
        ):
            return True
        context = getattr(self, "_product_evidence_context", None)
        return isinstance(context, dict) and bool(context.get("product_evidence"))

    def _captured_evidence_receipt(self) -> dict[str, Any] | None:
        """Return the evidence receipt captured in memory for this run.

        ``_capture_evidence_archive`` records the pack during monitoring;
        finalize persists that same receipt on the execution row only at the
        end of ``run()``. ``load_evidence`` reads the row, so it reports
        "missing" before finalize even when the pack is already captured.
        """
        receipt = getattr(self, "_evidence_receipt", None)
        if isinstance(receipt, dict) and receipt.get("status"):
            return receipt
        return None

    def _attach_product_evidence_records(
        self,
        agent_result: Dict[str, Any],
        *,
        provenance: Any = None,
        publication: Dict[str, Any] | None = None,
    ) -> None:
        """Write control-plane provenance and dossier; never trust agent copies."""
        from uuid import UUID

        from preloop.services.flow_artifacts import (
            EvidenceUnavailableError,
            load_evidence,
        )
        from preloop.services.product_dossier import (
            build_dossier_manifest,
            strip_control_plane_result,
        )

        if getattr(self, "flow", None) is None:
            return
        if not self._product_evidence_opt_in(
            agent_result, provenance=provenance, publication=publication
        ):
            return
        # Remember the inputs so the terminal path can rebuild this manifest
        # once the evidence receipt is attached; see
        # _refresh_product_dossier_after_evidence.
        self._product_dossier_inputs = (provenance, publication)
        raw_result = strip_control_plane_result(dict(agent_result.get("result") or {}))
        result = dict(raw_result)
        if provenance is not None:
            result["product_provenance"] = provenance.as_dict()
        execution_id = str(
            getattr(self, "execution_id", None)
            or getattr(getattr(self, "execution_log", None), "id", "")
            or ""
        )
        approvals: list[Any] = []
        evidence_receipt: dict[str, Any] | None = None
        execution = getattr(self, "execution_log", None)
        if execution_id:
            from preloop.models.crud import crud_approval_request

            approvals = crud_approval_request.get_multi_by_execution(
                self.db,
                execution_id=execution_id,
                account_id=str(self.flow.account_id),
            )
        if execution is not None:
            try:
                _, evidence_receipt = load_evidence(
                    self.db,
                    account_id=UUID(str(self.flow.account_id)),
                    execution=execution,
                )
            except EvidenceUnavailableError as exc:
                # The archive for this run was captured in memory during
                # monitoring but is persisted on the execution row only at
                # finalize, so load_evidence reports "missing" here for a
                # pack that exists. Trust the orchestrator's captured receipt
                # when the row is merely not updated yet; a DB receipt that
                # is genuinely failed or expired stays authoritative.
                captured = self._captured_evidence_receipt()
                if exc.code == "missing" and captured is not None:
                    evidence_receipt = captured
                else:
                    evidence_receipt = exc.receipt
        artifacts = result.get("artifacts")
        dossier = build_dossier_manifest(
            execution_id=execution_id,
            result=result,
            provenance=provenance,
            artifact_refs=artifacts if isinstance(artifacts, dict) else {},
            approvals=approvals,
            publication=publication,
            evidence_receipt=evidence_receipt,
            raw_result=raw_result,
        )
        result["dossier_manifest"] = dossier
        if publication:
            # Strip already dropped any agent-authored receipt. Reattach only
            # the controller-passed record so hosted persist/resume still sees
            # the complete trusted receipt, not the redacted dossier copy.
            result["trusted_publication"] = publication
        agent_result["result"] = result

    def _refresh_product_dossier_after_evidence(
        self, agent_result: Dict[str, Any]
    ) -> None:
        """Rebuild the dossier once the evidence receipt is durably attached.

        The first pass runs inside ``_finish_isolated_publication``, which is
        called before the terminal block writes ``evidence_receipt`` and
        ``evidence_archive`` onto the execution row. The ``load_evidence``
        probe in :meth:`_attach_product_evidence_records` therefore reads a
        row that has no evidence yet and stamps ``status: missing``,
        ``retained: false`` on a run that did retain its pack, while
        ``evidence-status`` for the same execution reports the archive as
        available with a digest (preloop/preloop#506). ``dossier_manifest``
        is the field a compliance reader is most likely to trust, so it must
        not be the one that is wrong.

        Rebuilding here re-reads the receipt from the same source the
        endpoint reads. Every other part of the manifest is a pure function
        of the stashed inputs and the agent result, so only ``evidence`` and
        ``generated_at`` change.
        """
        inputs = getattr(self, "_product_dossier_inputs", None)
        if inputs is None or not isinstance(agent_result, dict):
            return
        provenance, publication = inputs
        try:
            self._attach_product_evidence_records(
                agent_result, provenance=provenance, publication=publication
            )
        except Exception:
            # The pre-persist dossier is still attached. Keeping a stale
            # evidence block beats failing an execution that has already
            # finished its work.
            logger.warning(
                "Could not refresh the dossier manifest after evidence persistence"
            )

    async def _finish_isolated_publication(self, agent_result: Dict[str, Any]) -> None:
        """Run trusted publication after runtime cleanup; failure changes status."""
        if agent_result.get("status") in PARKED_STATUSES:
            # A parked run is mid-flight: publishing its work now would ship
            # exactly the change the human has not approved yet. The resumed
            # execution publishes when it finishes.
            return
        if not self._product_evidence_opt_in(agent_result):
            return
        reported_result = agent_result.get("result")
        if isinstance(reported_result, dict):
            reported_result = dict(reported_result)
            reported_result.pop("trusted_publication", None)
            reported_result.pop("_private_publication", None)
            reported_result.pop("product_provenance", None)
            reported_result.pop("dossier_manifest", None)
            agent_result["result"] = reported_result
        provenance = None
        from preloop.services.trusted_publisher import PublicationError

        try:
            provenance = self._verify_product_provenance_record(
                require_observed=getattr(self, "_isolated_publication_policy", None)
                is not None
            )
        except PublicationError as exc:
            if agent_result.get("status") == "SUCCEEDED":
                agent_result["status"] = "FAILED"
                agent_result["error_message"] = str(exc)
                if getattr(self, "execution_logger", None) is not None:
                    self.execution_logger.log_milestone(
                        "product_provenance_failed", {"reason": str(exc)}
                    )
        self._attach_product_evidence_records(agent_result, provenance=provenance)
        if self._read_only_review_mode():
            return
        policy = getattr(self, "_isolated_publication_policy", None)
        if policy is None:
            return
        import httpx
        from preloop.services.isolated_publication import finish_isolated_publication
        from preloop.services.multi_repo_publication import (
            IncompleteMultiRepoPublicationError,
            finish_multi_repo_isolated_publication,
            is_multi_repo_policy,
        )
        from preloop.services.publication_credentials import revoke_repository_lease
        from preloop.services.trusted_publisher import PublicationError

        try:
            if agent_result.get("status") != "SUCCEEDED":
                return
            if getattr(policy, "private", False):
                from preloop.services.private_publication import trusted_private_receipt

                execution = crud_flow_execution.get(
                    self.db,
                    id=policy.execution_id,
                    account_id=policy.account_id,
                    refresh=True,
                )
                if execution is None:
                    raise PublicationError(
                        "Private publication execution is no longer authorized"
                    )
                publication = trusted_private_receipt(execution)
                if not isinstance(publication, dict):
                    raise PublicationError(
                        "Private publication has no controller-accepted completion receipt"
                    )
            else:
                if not getattr(self, "_publication_runtime_stopped", False):
                    raise PublicationError(
                        "Agent runtime cleanup was not confirmed; refusing to issue publication credentials"
                    )
                from preloop.services.publication_hosted_verifier import (
                    verify_hosted_publication,
                )
                from preloop.services.trusted_publisher import read_publication_bundle

                def claim_publication() -> Any:
                    execution = getattr(self, "execution_log", None)
                    saved = getattr(execution, "monitor_config", None)
                    if not isinstance(saved, dict):
                        raise PublicationError(
                            "Hosted publication requires durable launch admission"
                        )
                    from preloop.services.execution_monitor_config import (
                        authorized_hosted_flow,
                    )

                    live = authorized_hosted_flow(
                        self.db,
                        self.execution_log,
                        saved,
                    )
                    if not crud_flow_execution.claim_external_effect(
                        self.db,
                        execution_id=self.execution_log.id,
                        worker_id=getattr(self, "_orchestrator_worker_id", None),
                    ):
                        raise PublicationError(
                            "Hosted publication stopped or already claimed; inspect the original publication"
                        )
                    return live

                executor = getattr(self, "_publication_executor", None)
                if executor is None:
                    raise PublicationError("Missing trusted verifier runtime adapter")
                try:
                    if is_multi_repo_policy(policy):

                        async def verify(target_policy: Any, bundle: bytes) -> Any:
                            return await verify_hosted_publication(
                                executor, target_policy, bundle
                            )

                        publication = await finish_multi_repo_isolated_publication(
                            db=self.db,
                            policy=policy,
                            agent_result=agent_result,
                            archive=self._evidence_archive,
                            verify=verify,
                            flow=self.flow,
                            claim_publication=claim_publication,
                        )
                    else:
                        verified = await verify_hosted_publication(
                            executor,
                            policy,
                            read_publication_bundle(self._evidence_archive or b""),
                        )
                        self._publication_verification = verified.verification
                        self.execution_logger.log_milestone(
                            "trusted_verification_succeeded",
                            {
                                "manifest": verified.manifest,
                                "checks": list(verified.checks),
                                "image": verified.image,
                            },
                        )
                        publication = await finish_isolated_publication(
                            self.db,
                            policy,
                            agent_result,
                            self._evidence_archive,
                            getattr(self, "_publication_verification", None),
                            flow=claim_publication(),
                        )
                finally:
                    await executor.cleanup()
            result = dict(agent_result.get("result") or {})
            result["trusted_publication"] = publication
            agent_result["result"] = result
            self._record_published_destination(publication)
            self._opened_pr = publication
            self._attach_product_evidence_records(
                agent_result, provenance=provenance, publication=publication
            )
            self.execution_logger.log_milestone(
                "trusted_publication_succeeded",
                {
                    "url": publication.get("url"),
                    "head_sha": publication.get("head_sha"),
                    "complete": publication.get("complete", True),
                    "metadata_warnings": publication.get("metadata_warnings", []),
                },
            )
        except IncompleteMultiRepoPublicationError as exc:
            agent_result["status"] = "FAILED"
            agent_result["error_message"] = str(exc)
            result = dict(agent_result.get("result") or {})
            result["trusted_publication"] = exc.receipt
            agent_result["result"] = result
            self._attach_product_evidence_records(
                agent_result, provenance=provenance, publication=exc.receipt
            )
            self.execution_logger.log_milestone(
                "trusted_publication_failed",
                {"reason": str(exc), "receipt": exc.receipt},
            )
        except PublicationError as exc:
            agent_result["status"] = "FAILED"
            agent_result["error_message"] = str(exc)
            failure = {"reason": str(exc)}
            from preloop.services.publication_hosted_verifier import (
                HostedVerificationError,
            )

            if isinstance(exc, HostedVerificationError):
                failure["verification"] = exc.evidence
            self.execution_logger.log_milestone("trusted_publication_failed", failure)
        finally:
            leases = tuple(getattr(policy, "read_leases", ()) or ())
            if not leases and getattr(policy, "read_lease", None) is not None:
                leases = (policy.read_lease,)
            if leases:
                async with httpx.AsyncClient() as client:
                    for lease in leases:
                        try:
                            await revoke_repository_lease(lease, client)
                        except PublicationError as exc:
                            self.execution_logger.log_milestone(
                                "publication_credential_revocation_failed",
                                {"reason": str(exc)},
                            )

    def _resolve_backport_plan(self) -> Optional["BackportPlan"]:
        """The flow's backport plan, or None for an ordinary agent flow.

        Raises:
            BackportConfigError: The block is enabled but invalid. Raised
                rather than ignored so a misconfigured backport flow fails
                instead of running an agent nobody asked for.
        """
        from preloop.services.backport import resolve_backport_plan

        if self.flow is None:
            return None
        return resolve_backport_plan(getattr(self.flow, "git_clone_config", None))

    async def _run_backport_within_budget(self, plan: "BackportPlan") -> Dict[str, Any]:
        """Run the backport under the flow's wall-clock budget.

        The agent path enforces ``timeout_seconds`` in its monitor, which a
        backport never reaches, so the same budget is applied here. A run cut
        short keeps whatever it already pushed or opened, and a retry picks
        that work up (branch names are deterministic).

        Args:
            plan: The flow's validated backport plan.

        Returns:
            The backport result, or a FAILED timeout result.
        """
        budget = self._execution_timeout_budget()
        try:
            async with asyncio.timeout(budget.seconds):
                return await self._run_backport(plan)
        except TimeoutError:
            message = budget.timeout_message()
            return {
                "status": "FAILED",
                "output_summary": f"Backport did not finish: {message}",
                "error_message": message,
                "failure_category": FAILURE_CATEGORY_TIMEOUT,
                "result": {"backport": {"error": message, "targets": []}},
            }

    async def _run_backport(self, plan: "BackportPlan") -> Dict[str, Any]:
        """Run the control-plane backport and shape it like an agent result.

        Args:
            plan: The flow's validated backport plan.

        Returns:
            A dict the terminal path of :meth:`run` understands: ``status``,
            ``output_summary``, ``error_message``, ``failure_category`` and
            ``result`` (the per-target report under ``backport``).
        """
        from preloop.models.crud import crud_tracker
        from preloop.services.backport import (
            BackportEventError,
            agent_result_for,
            agent_result_for_error,
            event_base_branch,
            extract_merged_change,
            run_backport,
        )
        from preloop.services.backport_hosts import (
            BackportHostError,
            backport_host_for,
        )

        # Defense in depth: the trigger service already refuses these events.
        if event_base_branch(self.trigger_event_data) != plan.source_branch:
            return agent_result_for_error(
                "the event is not a merge into the configured source branch "
                f"{plan.source_branch}"
            )
        try:
            change = extract_merged_change(self.trigger_event_data)
        except BackportEventError as error:
            return agent_result_for_error(str(error))

        tracker_id = self.trigger_event_data.get("tracker_id")
        tracker = crud_tracker.get(self.db, id=tracker_id) if tracker_id else None
        if tracker is None:
            return agent_result_for_error("the triggering tracker was not found")
        try:
            backport_host_for(tracker.tracker_type, None)
        except BackportHostError as error:
            return agent_result_for_error(str(error))

        client = await self._get_tracker_client_for_status()
        if client is None:
            return agent_result_for_error(
                "no tracker client could be resolved for the triggering repository"
            )
        host = backport_host_for(tracker.tracker_type, client)
        token = await resolve_tracker_git_token(tracker)

        git_config = getattr(self.flow, "git_clone_config", None)
        if not isinstance(git_config, dict):
            git_config = {}
        report = await run_backport(
            plan,
            change,
            host,
            token=token,
            committer_name=str(git_config.get("git_user_name") or "Preloop"),
            committer_email=str(git_config.get("git_user_email") or "git@preloop.ai"),
        )
        if report.comment_status == "failed":
            await self._emit_execution_warning(
                "Backport summary comment could not be posted on the original "
                f"pull request: {report.comment_error}",
            )
        for item in report.targets:
            if item.review_request_error:
                await self._emit_execution_warning(
                    f"Backport to {item.target_branch}: the review request "
                    f"failed ({item.review_request_error}). The pull request "
                    "stays open.",
                )
        return agent_result_for(report)

    async def run(self):
        """
        Execute the flow through its full lifecycle.

        Lifecycle stages:
        1. PENDING: Execution log created
        2. INITIALIZING: Flow and AI model details retrieved
        3. RUNNING: Agent session started
        4. SUCCEEDED/FAILED: Execution completed

        A failed attempt whose cause was a transient upstream model-provider
        failure is retried (see :meth:`_run_agent_with_retries`).
        """
        try:
            # Stage 1: Retrieve flow details first (needed for account_id in messages)
            self._get_flow_details()

            # Stage 2: Create execution log
            self._create_execution_log()

            from preloop.services.flow_review_privacy import check_review_route

            check_review_route(self.flow, self.trigger_event_data or {}, self.ai_model)

            from preloop.services.read_only_review import validate_read_only_flow

            from preloop.services.native_result import (
                COLD_START_MESSAGE,
                native_result_cold_start,
                validate_native_result_config,
            )

            validate_native_result_config(
                self.flow.agent_config,
                self.flow.result_schema,
                self.flow.validate_result,
            )
            native_enabled = self._resolve_native_result()
            if native_result_cold_start(
                self.flow, self.trigger_event_data, enabled=native_enabled
            ):
                await self._emit_execution_warning(COLD_START_MESSAGE)
            validate_read_only_flow(self.flow)
            if (
                getattr(getattr(self, "execution_log", None), "ci_principal_id", None)
                is not None
            ):
                from preloop.models import crud

                crud.crud_ci_execution.authorize_dispatch(
                    self.db, execution=self.execution_log
                )
            self._read_only_review_execution = self._read_only_review_mode()
            if (
                self._read_only_review_execution
                and not self.execution_log.ci_principal_id
            ):
                from pydantic import ValidationError

                from preloop.schemas.ci_execution import EventReviewBinding

                try:
                    EventReviewBinding.model_validate(
                        self.execution_log.ci_review_binding
                    )
                except ValidationError:
                    raise ValueError(
                        "Read-only review requires a restricted CI execution"
                    ) from None

            # Publish execution_started event for UI notification
            # This allows the flow executions list to update automatically
            await self._publish_update(
                "execution_started",
                {
                    "status": "PENDING",
                    "flow_id": str(self.flow_id),
                    "flow_name": self.flow.name if self.flow else None,
                },
            )

            await self._publish_update("status_update", {"status": "PENDING"})
            logger.info(f"Flow execution started: {self.execution_log.id}")

            # Update commit status to pending (appears in GitHub/GitLab checks)
            await self._update_commit_status(
                state="pending",
                description=f"Preloop is reviewing: {self.flow.name}"
                if self.flow
                else "Preloop is reviewing",
            )

            # Stage 3: Mark as initializing
            await self._update_execution_log(status="INITIALIZING")

            # Backport flows (issue #961) run no agent: the control plane
            # cherry-picks the merged change and opens the pull requests, so
            # a conflict can never be "resolved" by a model.
            code_flow = getattr(self.flow, "agent_type", None) == "mcp_code"
            backport_plan = None if code_flow else self._resolve_backport_plan()
            report_run = None if code_flow else self._plan_delivery_report_run()
            if code_flow:
                from preloop.services.mcp_code_flow_runtime import run_code_flow

                if self.runtime_session is None:
                    raise PermissionError("Code flow runtime is unavailable.")
                await self._update_execution_log(
                    status="RUNNING",
                    resolved_input_prompt="Reviewed Code Mode execution",
                    model_output_summary=f"Owner review /console/code-executions/{self.execution_log.id}",
                )
                agent_result = await run_code_flow(
                    self.db,
                    self.flow,
                    self.execution_log,
                    self._orchestrator_worker_id,
                    self.runtime_session.id,
                )
            elif (
                backport_plan is None
                and report_run is not None
                and not report_run.calls_model
            ):
                # Delivery Report runs that may not call a model (#2020): the
                # deterministic report is built from stored tracker facts, so
                # it still goes out with no budget or credit left.
                await self._update_execution_log(
                    status="RUNNING",
                    resolved_input_prompt=(
                        f"Delivery Report (no model call): {report_run.decision}"
                    ),
                )
                if report_run.decision != "disabled":
                    await self._refresh_delivery_report_facts()
                agent_result = self._run_deterministic_delivery_report(report_run)
            elif backport_plan is not None:
                await self._update_execution_log(
                    status="RUNNING",
                    resolved_input_prompt=(
                        "Backport (no agent): cherry-pick the merged change "
                        f"from {backport_plan.source_branch} onto "
                        + ", ".join(backport_plan.target_branches)
                    ),
                )
                if isinstance(
                    self.execution_log, models.FlowExecution
                ) and not crud_flow_execution.claim_external_effect(
                    self.db,
                    execution_id=self.execution_log.id,
                    worker_id=self._orchestrator_worker_id,
                ):
                    raise RuntimeError(
                        "Backport may have started before interruption; inspect the original targets before retrying"
                    )
                agent_result = await self._run_backport_within_budget(backport_plan)
            else:
                # Legacy queued rows can bypass trigger admission. Check the
                # actual model branch before context preparation/runtime launch;
                # deterministic backport/report branches invoke no model.
                from preloop.services.model_routing import (
                    validate_execution_model_principal,
                )

                validate_execution_model_principal(
                    self.db, self.flow, self.trigger_event_data or {}
                )
                # Stage 3: Prepare execution context
                execution_context = await self._prepare_execution_context()

                # Store resolved prompt for debugging/audit and mark as STARTING
                await self._update_execution_log(
                    status="STARTING",
                    resolved_input_prompt=execution_context["prompt"],
                )

                # Stages 4 and 5: start the agent and monitor it, retrying the
                # whole attempt when the upstream model provider failed in a
                # way that another attempt could plausibly survive.
                from preloop.services.review_completion_evidence import completion_facts

                if not completion_facts(self.execution_log).get("result_captured_at"):
                    self._record_completion(
                        capture_state="pending", finalization_state="pending"
                    )
                agent_result, session_reference = await self._run_agent_with_retries(
                    execution_context
                )

                # Fold private-runner logs before terminal binding. Isolated
                # publication still ignores agent-controlled PR markers.
                await self._replay_persisted_runner_logs()
                self._finalization_step = "publication"
                await self._finish_isolated_publication(agent_result)
                self._finalization_step = "finalization"

            # Update execution log with final results including detailed logs
            final_status = agent_result.get("status", "FAILED")

            # Use output_summary from agent result, or fallback to stored logs
            output_summary = agent_result.get("output_summary")
            if not output_summary:
                logger.warning(
                    "Agent result has no output_summary, using stored logs as fallback"
                )
                output_summary = self.execution_logger.get_agent_output_summary()
                if output_summary:
                    logger.info(
                        f"Using stored logs for output_summary ({len(output_summary)} chars)"
                    )

            # Sync metrics one last time before final status
            try:
                from preloop.services.execution_metrics import ExecutionMetricsService

                metrics_service = ExecutionMetricsService(self.db)
                final_metrics = metrics_service.get_execution_metrics(
                    str(self.execution_log.id)
                )
                self.tool_calls_count = final_metrics.get(
                    "tool_calls", self.tool_calls_count
                )
                from preloop.agents.agent_control import settle_control_usage

                control_usage = agent_result.get("control_usage")
                if not isinstance(control_usage, dict):
                    control_usage = None
                tokens, cost = settle_control_usage(
                    final_metrics,
                    control_usage,
                    total_tokens=self.total_tokens,
                    estimated_cost=self.estimated_cost,
                )
                # Persist sidecar tokens even when pricing lookup fails.
                self.total_tokens = tokens
                self.estimated_cost = cost
                if (
                    control_usage is not None
                    and not int(final_metrics.get("api_requests") or 0)
                    and control_usage.get("estimated_cost") is None
                    and tokens
                ):
                    try:
                        priced = metrics_service.estimate_token_cost(
                            self.execution_log,
                            {
                                "total_tokens": tokens,
                                "input_tokens": int(
                                    control_usage.get("input_tokens") or 0
                                ),
                                "output_tokens": int(
                                    control_usage.get("output_tokens") or 0
                                ),
                            },
                        )
                        if priced is not None:
                            self.estimated_cost = priced
                    except Exception:
                        logger.warning(
                            "Could not price sidecar token usage for %s",
                            self.execution_log.id,
                        )
            except Exception as e:
                logger.error(
                    f"Failed to calculate final metrics for execution: {type(e).__name__}"
                )

            # Persist the evidence pack (if one was captured before executor
            # cleanup) in the same transaction as the terminal status update.
            have_binary_artifacts = (
                self._evidence_archive is not None
                or self._workspace_snapshot is not None
                or self._evidence_receipt is not None
            )
            if have_binary_artifacts and self.execution_log is not None:
                try:
                    receipt = self._evidence_receipt
                    # A pack already in the artifact store (direct upload, or
                    # a legacy pack ingested and signed, #2190) is not copied
                    # into the execution row as well.
                    direct_evidence = isinstance(receipt, dict) and (
                        receipt.get("transport") == "direct"
                        or bool(receipt.get("artifact_id"))
                    )
                    if self._evidence_archive is not None and not direct_evidence:
                        crud_flow_execution.set_evidence_archive(
                            self.db,
                            db_obj=self.execution_log,
                            archive=self._evidence_archive,
                        )
                    if self._workspace_snapshot is not None:
                        crud_flow_execution.set_workspace_snapshot(
                            self.db,
                            db_obj=self.execution_log,
                            archive=self._workspace_snapshot,
                        )
                    if receipt is not None:
                        crud_flow_execution.set_evidence_receipt(
                            self.db,
                            db_obj=self.execution_log,
                            receipt=receipt,
                        )
                except Exception as evidence_error:
                    logger.warning(
                        f"Failed to persist evidence archive / workspace snapshot: {type(evidence_error).__name__}"
                    )
                    self._evidence_receipt = {
                        "version": 1,
                        "status": "failed",
                        "transport": (
                            (self._evidence_receipt or {}).get("transport") or "legacy"
                        ),
                        "execution_id": str(self.execution_log.id),
                        "object_lock": False,
                        "legal_hold": False,
                        "error": "evidence_persist_failed",
                    }
                    # A failed flush must not poison the terminal status
                    # update that follows.
                    #
                    # NOTE: rollback() discards ALL pending session state,
                    # not just the failed archive. That is safe here only
                    # because the archive is the sole pending change at this
                    # point and _update_execution_log() below re-persists
                    # status/result/metrics and commits. If you add another
                    # pending write to this terminal block BEFORE this line,
                    # it would be silently dropped — narrow this recovery
                    # (expire + rebind the execution row) instead.
                    self.db.rollback()
                    self._record_post_result_failure("artifact_storage")
                    try:
                        crud_flow_execution.set_evidence_receipt(
                            self.db,
                            db_obj=self.execution_log,
                            receipt=self._evidence_receipt,
                        )
                    except Exception:
                        self.db.rollback()

                # The dossier reports evidence availability, and the pass
                # that built it ran before the receipt above existed. Rebuild
                # it now so dossier_manifest.evidence agrees with the
                # evidence-status endpoint, including when the persist above
                # failed and the receipt says so.
                self._refresh_product_dossier_after_evidence(agent_result)

            # Managed host publication (#1069): the runner pushed the branch;
            # the control plane opens and binds the pull request.
            self._finalization_step = "publication"
            host_publication_error = await self._open_host_published_pr(final_status)
            self._finalization_step = "finalization"
            if host_publication_error is not None:
                self._record_post_result_failure("publication")
                final_status = "FAILED"
                agent_result = {
                    **agent_result,
                    "status": "FAILED",
                    "error_message": host_publication_error,
                    "failure_category": FAILURE_CATEGORY_PUBLICATION_MISSING,
                }

            # The wrapper opens PRs with a raw curl whose response never
            # reaches Python; bind it here, before the refresh below, so the
            # merged result keeps pr_url for comment-driven resume.
            self._bind_opened_pr(output_summary)
            # Marker missing: the tracker is the source of truth for the PR
            # the deterministic post-exec block opened, whatever the status.
            if self._opened_pr is None:
                await self._bind_published_pr_by_branch()
            # Same channel pattern for the native CLI session id: rescued
            # from the output summary when the live stream missed it.
            self._bind_cli_session(output_summary)

            # MCP create_pull_request writes pr_url onto result in another
            # session. Refresh so a None agent result cannot wipe the binding.
            try:
                self.db.refresh(self.execution_log)
            except Exception:
                logger.debug(
                    "Could not refresh execution log before merging result",
                    exc_info=True,
                )
            merged_result = merge_result_with_brief(
                getattr(self.execution_log, "result", None),
                agent_result.get("result"),
            )

            # Only the executor's runtime observation owns this key. Agent
            # result.json claims cannot overwrite or fabricate termination.
            if isinstance(merged_result, dict):
                merged_result.pop("container_termination", None)
            termination = agent_result.get("container_termination")
            if isinstance(termination, dict):
                if not isinstance(merged_result, dict):
                    merged_result = {}
                merged_result["container_termination"] = termination

            # Publication-gate evidence (issue #428): the runner-captured
            # verdict owns the ``verification`` key of the stored result, so
            # the implemented status (the agent's ``status`` field) and the
            # verification status (``verification.status``) stay two
            # different, separately auditable things. An agent-authored
            # ``verification`` claim survives renamed as
            # ``verification_reported``.
            # Report publication (issue #648): the control plane owns this
            # key, so a failed publish is recorded on a run that still
            # succeeded, with its report artifact intact, and an agent cannot
            # claim a pull request it has no tools to open.
            report_publication = self._resolve_report_publication()
            if report_publication is not None:
                if not isinstance(merged_result, dict):
                    merged_result = {}
                merged_result[REPORT_PUBLICATION_RESULT_KEY] = dict(report_publication)

            # Delivery Report (#2019): the platform applies the honesty
            # rules, the delta and the spend to the agent's report. The agent
            # cannot author what the run spent or what the last report asked.
            merged_result = self._finalize_delivery_report(merged_result)
            merged_result = await self._send_finalized_delivery_report(merged_result)

            verification_evidence = self._resolve_verification_evidence()
            if verification_evidence is not None and isinstance(merged_result, dict):
                separate_agent_verification_claim(merged_result)
                merged_result["verification"] = {
                    **verification_evidence,
                    "source": "sandbox_log",
                    "authenticated": False,
                }

            # A result that does not match the flow's result schema is not
            # usable, so the run did not succeed (#868). The document is
            # still stored below for the consumer to inspect.
            final_status, agent_result = self._apply_result_schema_gate(
                final_status, agent_result
            )

            from preloop.services.review_context import requires_context_evidence

            if final_status == "SUCCEEDED" and requires_context_evidence(
                getattr(self, "execution_log", None)
            ):
                from preloop.services.review_context_runtime import check_context

                try:
                    deadline = self._execution_deadline(
                        self._execution_timeout_budget()
                    )
                    if deadline.expired():
                        raise TimeoutError
                    async with asyncio.timeout(deadline.remaining_seconds()):
                        comparison = await check_context(
                            self.db, self.flow, self.execution_log, merged_result
                        )
                except TimeoutError:
                    self.db.rollback()
                    comparison = "deadline"
                except Exception:
                    # Provider errors can contain private text. Missing evidence
                    # is rejected by the normal gate immediately below.
                    self.db.rollback()
                    comparison = "unavailable"
                self.execution_logger.log_milestone(
                    "pinned_file_comparison", {"outcome": comparison}
                )

            # A read-only review result must name the admitted revision and
            # the run must have read the repository (#2100). A schema-valid
            # placeholder "pass" is not a review of this change.
            final_status, agent_result, merged_result = (
                self._apply_review_integrity_gate(
                    final_status, agent_result, merged_result
                )
            )

            # A review flow that requires publication succeeds only with a
            # server-recorded review the code host accepted (EE #202). The
            # agent's report, exit code and success line are claims.
            final_status, agent_result, merged_result = (
                self._apply_review_publication_gate(
                    final_status, agent_result, merged_result
                )
            )

            # A run configured to open a pull request that ends without one
            # is not a success: say why on the row and on the issue.
            missing_publication = self._missing_publication_reason(
                final_status, merged_result
            )
            if missing_publication is not None:
                self._record_post_result_failure("publication")
                final_status = "FAILED"
                agent_result = {
                    **agent_result,
                    "status": "FAILED",
                    "error_message": f"publication_missing: {missing_publication}",
                    "failure_category": FAILURE_CATEGORY_PUBLICATION_MISSING,
                }
                if not isinstance(merged_result, dict):
                    merged_result = {}
                merged_result[PUBLICATION_MISSING_RESULT_KEY] = {
                    "status": "not_published",
                    "reason": missing_publication,
                    "branch": self._publication_target_branch(),
                }
                self.execution_logger.log_milestone(
                    "publication_missing", {"reason": missing_publication}
                )

            # Parked on a human decision: not terminal, so no end_time, no
            # commit status, no terminal notification and no queued follow-up.
            # The runtime is released (the container is gone) and the row
            # records what the decision needs to resume it.
            if final_status in PARKED_STATUSES:
                await self._finalize_park(
                    agent_result=agent_result,
                    output_summary=output_summary,
                    merged_result=merged_result,
                )
                return

            agent_result = self._explain_schema_rejection(agent_result)
            terminal_failure_category = self._terminal_failure_category(
                final_status, agent_result
            )

            stored_status = await self._update_execution_log(
                status=final_status,
                model_output_summary=output_summary,
                error_message=agent_result.get("error_message"),
                # The agent executor already classified the failure against
                # the FULL container logs; that verdict is strictly better
                # evidence than the truncated error message, so pass it in
                # rather than letting _update_execution_log re-derive from
                # prose.
                failure_category=terminal_failure_category,
                actions_taken_summary=agent_result.get("actions_taken"),
                mcp_usage_logs=agent_result.get("mcp_usage_logs"),
                result=merged_result,
                result_schema_validation=getattr(
                    self, "_result_schema_validation", None
                ),
                end_time=datetime.now(timezone.utc),
                tool_calls_count=self.tool_calls_count,
                total_tokens=self.total_tokens,
                estimated_cost=self.estimated_cost,
            )
            # A stop that landed first keeps STOPPED. Commit status, the
            # terminal notification, follow-up filing and a queued resume
            # follow that stored status, not the agent's local report.
            if not stored_status:
                stored_status = str(
                    getattr(self.execution_log, "status", None) or final_status
                )

            # Follow up filing (issue #687): the other output of a review the
            # agent has no tool to deliver. Filed only after the guarded
            # write, and only when that write stayed SUCCEEDED, so a stopped
            # run does not open tracker issues. The receipt is persisted
            # afterwards because filing mutates the result the row already
            # holds.
            if stored_status == "SUCCEEDED":
                await self._file_approved_follow_ups(merged_result)
                if (
                    isinstance(merged_result, dict)
                    and FOLLOW_UP_FILING_RESULT_KEY in merged_result
                ):
                    await self._update_execution_log(result=merged_result)
            self._sync_runtime_session(ended_at=datetime.now(timezone.utc))

            # Update commit status to success/failure
            status_state = "success" if stored_status == "SUCCEEDED" else "failure"
            status_description = (
                f"Preloop review completed: {self.flow.name}"
                if self.flow
                else "Preloop review completed"
            )
            if stored_status == "STOPPED":
                status_description = "Preloop execution was stopped"
            elif stored_status != "SUCCEEDED":
                detail = agent_result.get("error_message") or "Unknown error"
                status_description = (
                    f"Preloop review failed: {_first_line(detail)[:80]}"
                )
            if stored_status != "SUCCEEDED":
                # A run that already submitted its review says so, and names
                # the post-review step it never completed (#1683). It fails
                # unless every post-review step completed before the stop.
                incomplete = self._describe_incomplete_review(
                    stored_status, merged_result
                )
                if incomplete:
                    status_state, status_description = incomplete
            await self._update_commit_status(
                state=status_state,
                description=status_description,
            )
            await self._notify_terminal(
                status=stored_status,
                result=merged_result,
            )

            logger.info(
                "Flow execution completed with status %s: %s",
                stored_status,
                self.execution_log.id,
            )

            # Comments that arrived while this run was going were queued as a
            # single follow-up; start it now that the run is terminal. A stop
            # that replaced a success report does not start one: the run the
            # comments were about was stopped, not completed.
            if not (stored_status == "STOPPED" and final_status != "STOPPED"):
                await self._start_queued_followup()

            # A run that produced nothing is the one failure a plain repeat
            # cannot fix, so the retry only happens when the flow asked for
            # it and it changes something about the attempt (#851).
            await self._retry_after_no_progress(terminal_failure_category)

        except ExecutionStoppedError as stopped_error:
            # An operator stopped the run while it was being launched. The
            # stop already wrote the row; do not turn it into FAILED.
            logger.info(
                "Flow execution launch abandoned: %s", type(stopped_error).__name__
            )
            await self._finish_stopped_launch()
        except asyncio.CancelledError:
            # Deploy drain: the worker cancels in-flight handlers, releases the
            # claim and re-dispatches so a peer resumes monitoring the agent,
            # which keeps running. Nothing is finalized here (the execution is
            # not over) and, critically, the runtime token is left active for
            # the agent that is still streaming.
            logger.info(
                "Flow execution %s interrupted; leaving it to the worker that "
                "resumes it (agent and runtime token untouched)",
                self.execution_log.id if self.execution_log else "unknown",
            )
            raise
        except Exception as e:
            logger.error(
                f"Flow execution {(self.execution_log.id if self.execution_log else 'unknown')} failed: {type(e).__name__}"
            )
            self.db.rollback()
            self._record_post_result_failure(
                getattr(self, "_finalization_step", "finalization")
            )

            # Update commit status to failure
            await self._update_commit_status(
                state="failure",
                description=f"Preloop execution failed: {str(e)[:80]}",
            )

            if self.execution_log:
                try:
                    # Sync metrics one last time before final status
                    try:
                        from preloop.services.execution_metrics import (
                            ExecutionMetricsService,
                        )

                        metrics_service = ExecutionMetricsService(self.db)
                        final_metrics = metrics_service.get_execution_metrics(
                            str(self.execution_log.id)
                        )
                        self.tool_calls_count = final_metrics.get(
                            "tool_calls", self.tool_calls_count
                        )
                        self.total_tokens = final_metrics.get("token_usage", {}).get(
                            "total_tokens", self.total_tokens
                        )
                        self.estimated_cost = final_metrics.get(
                            "estimated_cost", self.estimated_cost
                        )
                    except Exception as metrics_error:
                        logger.error(
                            f"Failed to calculate final metrics for failed execution: {type(metrics_error).__name__}"
                        )

                    exception_category = derive_failure_category(
                        status="FAILED",
                        error_message=str(e),
                        exception=e,
                        fallback_category=FAILURE_CATEGORY_ORCHESTRATOR_ERROR,
                    )
                    if getattr(self, "_finalization_step", None) == "publication":
                        exception_category = FAILURE_CATEGORY_PUBLICATION_MISSING
                    await self._update_execution_log(
                        status="FAILED",
                        error_message=str(e),
                        # The exception type carries the category for failures
                        # raised by the runtime itself (e.g. AgentStartError on
                        # an unresolvable Job name conflict), which no amount
                        # of message matching would recover as reliably.
                        failure_category=exception_category,
                        end_time=datetime.now(timezone.utc),
                        tool_calls_count=self.tool_calls_count,
                        total_tokens=self.total_tokens,
                        estimated_cost=self.estimated_cost,
                    )
                    self._sync_runtime_session(ended_at=datetime.now(timezone.utc))
                    await self._notify_terminal(status="FAILED")
                except Exception as update_error:
                    logger.error(
                        f"Failed to update execution log after error: {type(update_error).__name__}"
                    )
                # A failed run is still terminal: release the queued
                # follow-up so a review comment is not lost with it.
                await self._start_queued_followup()
            else:
                logger.error("Cannot update execution log - not created yet")
        finally:
            try:
                await self._revoke_read_only_review_leases()
            except Exception:
                self.db.rollback()
                self._record_post_result_failure("lease_revocation")
                logger.warning(
                    "Read-only lease cleanup failed; provider expiry remains"
                )
            # Retire the runtime token, but only if this execution is over.
            self._cleanup_temporary_api_token()
            await retire_successful_agent(self.execution_log)
