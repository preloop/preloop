"""Durable implementation turns: runners work, the scheduler waits for feedback."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from preloop.api.loop_safety import run_db_off_loop
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution, crud_flow_feedback
from preloop.models.crud.flow_feedback import (
    SESSIONLESS_RETRY_STATUSES,
    ManualRepair,
    RepairRetryConflictError,
)
from preloop.services.feedback_repository import (
    CODE_HOSTS,
    ConfiguredRepository,
    FeedbackRepositoryError,
    configured_repository,
)
from preloop.services.flow_feedback_provider import (
    PARK_NOTICE_MARKER,
    FeedbackProvider,
    FeedbackState,
    bounded_text,
    classify_failure,
)
from preloop.sync.event_normalizer import (
    PR_STOP_SOURCE_CLOSED,
    PR_STOP_SOURCE_MERGED,
)
from preloop.sync.trackers.utils import rate_limit_delay
from preloop.utils.bitbucket import repository_identity

logger = logging.getLogger(__name__)
# Bounds on a provider Retry-After applied to a throttled thread: never sooner
# than the usual re-arm, never later than one hour.
FEEDBACK_RETRY_FLOOR_SECONDS = 30.0
FEEDBACK_RETRY_CEILING_SECONDS = 3600.0
FEEDBACK_TYPES = frozenset(
    {
        "comment_created",
        "comment_updated",
        "pull_request_review",
        "pull_request_review_comment",
        "check_run",
        "check_suite",
        "workflow_run",
        "status",
        "pipeline",
        "job",
        "pull_request_updated",
        "pull_request_closed",
        "pull_request_merged",
        "merge_request_updated",
        "merge_request_closed",
        "merge_request_merged",
        # Bitbucket review verdicts are participant flips, not reviews.
        "pull_request_approved",
        "pull_request_unapproved",
        "pull_request_changes_requested",
        "pull_request_changes_request_removed",
    }
)


def _repository_identity(provider: Any, repository: dict[str, Any]) -> Any:
    """The stable per-provider repository key threads are found by.

    GitHub and GitLab have numeric repository ids. Bitbucket has none, so its
    identity is ``workspace_slug/repo_uuid``, which both webhook payloads and
    manual-run payloads can produce.
    """
    if provider == "bitbucket":
        return repository_identity(repository)
    return repository.get("id")


def payload_repository(provider: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """The webhook object that carries the provider repository identity.

    GitLab issue, note and merge request hooks send both ``project`` (with the
    numeric id) and a legacy ``repository`` object (name and URLs, no id).
    Preferring ``repository`` there loses the identity threads are keyed on,
    so GitLab reads ``project`` first.

    Args:
        provider: The code host name (``github``, ``gitlab``, ``bitbucket``).
        payload: The webhook or trigger payload.

    Returns:
        The repository-shaped object, or an empty dict when none is present.
    """
    repository = payload.get("repository")
    project = payload.get("project")
    if provider == "gitlab" and isinstance(project, dict) and project.get("id"):
        return project
    if isinstance(repository, dict) and repository:
        return repository
    return project if isinstance(project, dict) else {}


def _synced_repository(
    db: Session, flow: Any, details: dict[str, Any]
) -> dict[str, Any] | None:
    """Repository identity from the trigger's synced project, if any.

    Manual and dispatched runs on a code host can carry a payload without a
    repository id; the synced project stores the provider id as identifier.
    """
    from preloop.models.crud import crud_project

    project_id = details.get("project_id")
    if not project_id or not flow.account_id:
        return None
    try:
        project = crud_project.get(
            db, id=str(project_id), account_id=str(flow.account_id)
        )
    except Exception:  # noqa: BLE001 - a malformed id only means "no identity"
        logger.debug("Synced project lookup failed for feedback binding")
        return None
    identifier = getattr(project, "identifier", None) if project else None
    if not identifier:
        return None
    return {
        "id": str(identifier),
        "uuid": str(identifier),
        "full_name": str(getattr(project, "slug", None) or ""),
    }


def bound_repository(
    db: Session, flow: Any, details: dict[str, Any]
) -> tuple[str, str, dict[str, Any]] | None:
    """Provider, code-host tracker and repository of a bound issue trigger.

    A Jira-triggered run publishes to the repository its Jira project is bound
    to (``repository_binding``); the trigger payload names no repository, so
    the thread must be keyed on the bound code host, which is where review
    feedback arrives from.

    Returns:
        ``(provider, tracker_id, repository)`` shaped like the code host's
        webhook ``repository`` object, or None when no binding applies.
    """
    from preloop.models.crud import crud_project
    from preloop.services.repository_binding import (
        RepositoryBindingError,
        resolve_repository_binding,
    )

    try:
        applied = resolve_repository_binding(
            db,
            account_id=str(flow.account_id),
            git_clone_config=getattr(flow, "git_clone_config", None),
            trigger_tracker_id=details.get("tracker_id"),
            trigger_source=details.get("source"),
            trigger_project_id=details.get("project_id"),
        )
    except RepositoryBindingError as exc:
        logger.warning(
            "Cannot bind feedback: repository binding failed: %s", type(exc).__name__
        )
        return None
    if applied is None or applied.tracker_type not in CODE_HOSTS:
        return None
    project = crud_project.get(
        db, id=str(applied.project_id), account_id=str(flow.account_id)
    )
    identifier = getattr(project, "identifier", None) if project else None
    if not identifier:
        return None
    # Bitbucket keys on workspace/uuid (full_name + uuid); GitHub and GitLab
    # on the numeric repository id the synced project stores as identifier.
    # The synced project's slug is the code host's canonical full name; the
    # binding path is user-entered and may differ in case, which would never
    # match the identity webhooks carry.
    repository = {
        "full_name": str(getattr(project, "slug", None) or applied.repository),
        "uuid": str(identifier),
        "id": str(identifier),
    }
    return applied.tracker_type, applied.tracker_id, repository


def configured_publication(
    db: Session, flow: Any, pr_url: str
) -> ConfiguredRepository | None:
    """The flow's configured repository, when ``pr_url`` was published to it.

    For runs whose trigger names no code host (webhook, schedule, manual). The
    agent may also open a pull request elsewhere through a tool; that one is
    never bound to the configured repository.
    """
    try:
        configured = configured_repository(db, flow)
    except FeedbackRepositoryError as exc:
        logger.warning("Cannot bind feedback for flow %s: %s", flow.id, exc)
        return None
    if not configured.owns(pr_url):
        logger.warning(
            "Cannot bind feedback for flow %s: the pull request is not in its "
            "configured repository",
            flow.id,
        )
        return None
    return configured


def feedback_policy(flow: Any) -> dict[str, Any] | None:
    """Existing saved flows opt in explicitly; preset updates never overwrite them."""
    config = getattr(flow, "agent_config", None)
    policy = config.get("feedback") if isinstance(config, dict) else None
    return (
        policy if isinstance(policy, dict) and policy.get("enabled") is True else None
    )


def register_thread(
    db: Session,
    execution: models.FlowExecution,
    pr_url: str,
    branch: str,
    *,
    adoption: dict[str, Any] | None = None,
    commit: bool = True,
) -> models.FlowThread | None:
    """Register after trusted publication; initial reconciliation recovers races."""
    flow = crud_flow.get(db, id=execution.flow_id)
    policy = feedback_policy(flow)
    if flow is None or not flow.account_id or policy is None:
        return None
    details = execution.trigger_event_details or {}
    if details.get("_thread_id"):
        return None
    if not details.get("_session_thread_id") and adoption is None:
        # Enabling an old flow is permission for future implementations, not
        # permission to spend repair budgets on its historical PR backlog.
        return None
    trigger_payload = details.get("payload")
    payload = trigger_payload if isinstance(trigger_payload, dict) else {}
    tracker_id = details.get("tracker_id") or flow.trigger_event_source
    provider = details.get("source")
    repository = payload_repository(provider, payload)
    trigger_source, trigger_tracker_id = provider, tracker_id
    configured: ConfiguredRepository | None = None
    keyed_repository = repository
    if provider not in CODE_HOSTS:
        bound = bound_repository(db, flow, details)
        if bound is not None:
            # The bound repository keys the thread only. The context keeps
            # the trigger's own (empty) repository: a continuation payload
            # naming the bound repository would narrow the clone config
            # against the Jira project and drop the binding.
            provider, tracker_id, keyed_repository = bound
        else:
            configured = configured_publication(db, flow, pr_url)
            if configured is None:
                return None
            provider = configured.provider
            tracker_id = configured.tracker_id
            keyed_repository = configured.repository
            # The sender's payload only fills the prompt again. It decides
            # neither the repository nor the commit of a continuation.
            repository, payload = {}, {}
    repository_id = _repository_identity(provider, keyed_repository)
    if not repository_id and provider in CODE_HOSTS and provider != "bitbucket":
        synced = _synced_repository(db, flow, details)
        if synced is not None:
            repository_id = synced["id"]
    parsed = urlparse(pr_url)
    parts = parsed.path.rstrip("/").split("/")
    try:
        tracker_uuid = uuid.UUID(str(tracker_id)) if tracker_id else None
        session_thread_id = (
            uuid.UUID(str(details["_session_thread_id"]))
            if details.get("_session_thread_id")
            else uuid.UUID(str(execution.id))
        )
    except (ValueError, TypeError, AttributeError):
        logger.warning("Cannot bind feedback: tracker or session id is not a UUID")
        return None
    if (
        not repository_id
        or tracker_uuid is None
        or provider not in CODE_HOSTS
        or not parts[-1].isdigit()
    ):
        logger.warning("Cannot bind feedback: missing provider repository identity")
        return None
    now = datetime.now(UTC).replace(tzinfo=None)
    # Account and flow come from the execution's DB ownership, never webhook JSON.
    context = {
        "original_issue": payload.get("issue")
        or payload.get("object_attributes")
        or {},
        "acceptance_version": hashlib.sha256(
            json.dumps(
                payload.get("issue")
                or payload.get("object_attributes")
                or (trigger_payload if configured else {}),
                sort_keys=True,
            ).encode()
        ).hexdigest(),
        "repository": repository,
        **({"trigger_payload": trigger_payload} if configured else {}),
        **({"adoption": adoption} if adoption is not None else {}),
        "trigger": {
            **{
                key: details[key]
                for key in ("project_id", "project_path", "issue_id")
                if key in details
            },
            "source": trigger_source,
            # A webhook or schedule has no tracker, and its source name is not
            # a tracker id a continuation could look up.
            **(
                {"tracker_id": str(trigger_tracker_id)}
                if configured is None or details.get("tracker_id")
                else {}
            ),
            "account_id": str(flow.account_id),
        },
    }
    return crud_flow_feedback.register(
        db,
        commit=commit,
        values={
            "id": session_thread_id,
            "account_id": flow.account_id,
            "flow_id": flow.id,
            "tracker_id": tracker_uuid,
            "repository_id": str(repository_id),
            "pr_number": parts[-1],
            "pr_url": pr_url,
            "provider": provider,
            "branch": branch,
            "context": context,
            "policy": policy,
            "latest_execution_id": execution.id,
            "active_execution_id": execution.id,
            "due_at": now + timedelta(seconds=int(policy.get("debounce_seconds", 30))),
            "expires_at": now + timedelta(hours=int(policy.get("max_age_hours", 168))),
        },
    )


# A launch that dies before the agent runs. STOPPED, CANCELLED, and ABORTED
# stop the thread on purpose and are not retried here. The revival scan uses
# the same ``SESSIONLESS_RETRY_STATUSES`` constant.
_SESSIONLESS_RETRY_STATUSES = SESSIONLESS_RETRY_STATUSES


def native_session(execution: models.FlowExecution) -> dict[str, Any]:
    """Return the stored session dict, or an empty dict when none was stored."""
    session = execution.cli_session
    return session if isinstance(session, dict) else {}


def execution_has_native_session(execution: models.FlowExecution) -> bool:
    """True when the execution stored a session id or a checkpoint artifact.

    An artifact without a session id still counts. That is a broken identity,
    not permission to start a fresh conversation.
    """
    session = native_session(execution)
    return bool(session.get("session_id") or session.get("artifact_reference"))


def sessionless_retry(execution: models.FlowExecution) -> bool:
    """True when this execution died before it stored a conversation to resume."""
    return execution.status in _SESSIONLESS_RETRY_STATUSES and (
        not execution_has_native_session(execution)
    )


# Backoff after a repair that never reached an agent: base * 4**n seconds,
# capped. One review must produce one resume, not one per reconciliation.
LAUNCH_RETRY_BASE_SECONDS = 60
LAUNCH_RETRY_MAX_SECONDS = 6 * 3600


def launch_never_started(execution: models.FlowExecution) -> bool:
    """True when a failed repair ended before any agent work happened.

    A refused resume (``resume_failed: ...``) or a launch error fails during
    initialization: no session, no runtime reference and no tokens. A run
    that reached the model (an OOM 25 minutes in) spent real work and keeps
    its turn.
    """
    return (
        sessionless_retry(execution)
        and not execution.agent_session_reference
        and not (execution.total_tokens or 0)
    )


def launch_retry_delay(policy: dict[str, Any] | None, failures: int) -> int:
    """Seconds to wait before re-dispatching after ``failures`` launch failures."""
    base = max(
        int((policy or {}).get("debounce_seconds", 30) or 0),
        LAUNCH_RETRY_BASE_SECONDS,
    )
    return int(min(LAUNCH_RETRY_MAX_SECONDS, base * 4 ** max(failures, 1)))


def _reserved_feedback_thread(
    db: Session,
    *,
    account_id: uuid.UUID,
    flow_id: uuid.UUID,
    execution_id: uuid.UUID,
    resume: dict[str, Any],
) -> models.FlowThread:
    """Verify the reserved repair, prior execution and publication together."""
    from preloop.services.report_publication import validated_git_ref

    thread = crud_flow_feedback.owned_thread(
        db,
        thread_id=uuid.UUID(str(resume["thread_id"])),
        account_id=account_id,
        flow_id=flow_id,
    )
    if (
        thread is None
        or thread.active_execution_id != execution_id
        or str(thread.latest_execution_id) != str(resume.get("execution_id"))
    ):
        raise ValueError("resume_failed: checkpoint binding mismatch")
    if (
        not validated_git_ref(thread.branch)
        or not thread.pr_url
        or resume.get("pr_url") != thread.pr_url
        or resume.get("source_branch") != thread.branch
    ):
        raise ValueError("resume_failed: published branch binding mismatch")
    return thread


def parked_feedback_publication(
    db: Session,
    *,
    account_id: uuid.UUID,
    flow_id: uuid.UUID,
    parked: models.FlowExecution,
) -> dict[str, str] | None:
    """Recover publication authority separately from the linked park checkpoint.

    The feedback reservation stays on the first repair across repeated parks.
    Only committed park links can connect a later checkpoint to that repair.
    """
    details = parked.trigger_event_details or {}
    resume = details.get("_resume") or {}
    thread_id = details.get("_thread_id") or resume.get("thread_id")
    if not thread_id:
        return None
    repair = parked
    if not resume.get("thread_id"):
        ancestors = crud_flow_execution.park_ancestor_ids(db, execution_id=parked.id)
        root = (
            crud_flow_execution.get(db, id=ancestors[-1], account_id=str(account_id))
            if ancestors
            else None
        )
        if root is None or root.flow_id != flow_id:
            raise ValueError("resume_failed: park binding mismatch")
        repair = root
        resume = (repair.trigger_event_details or {}).get("_resume") or {}
    if resume.get("thread_id") != thread_id:
        raise ValueError("resume_failed: park thread binding mismatch")
    thread = _reserved_feedback_thread(
        db,
        account_id=account_id,
        flow_id=flow_id,
        execution_id=repair.id,
        resume=resume,
    )
    return {"source_branch": thread.branch, "pr_url": thread.pr_url}


def resolve_native_checkpoint(
    db: Session,
    *,
    account_id: uuid.UUID,
    flow_id: uuid.UUID,
    execution_id: uuid.UUID,
    resume: dict[str, Any],
) -> dict[str, Any] | None:
    """Version-one resolver: only the controller's reserved turn can resume.

    Never grant access from trigger JSON alone. The stored thread, execution
    reservation and latest checkpoint must agree even within one account/flow.
    """
    if not resume.get("thread_id"):
        return None
    thread = _reserved_feedback_thread(
        db,
        account_id=account_id,
        flow_id=flow_id,
        execution_id=execution_id,
        resume=resume,
    )
    prior = crud_flow_execution.get(
        db, id=thread.latest_execution_id, account_id=account_id
    )
    if prior is None or prior.flow_id != flow_id:
        raise ValueError("resume_failed: checkpoint execution mismatch")

    # Explicit adoption, a publisher/repair that never stored a recoverable
    # checkpoint, or Cloud with uploads off: review continues on the published
    # branch. A session id alone is not recoverable without an uploaded
    # native_session artifact. Fail closed only when an artifact was stored
    # but is expired, mismatched, or bound to the wrong execution.
    session = native_session(prior)
    reference = session.get("artifact_reference") or {}
    has_artifact_ref = bool(reference.get("artifact_id"))
    if (
        source_cold_handoff(thread, prior.id)
        or sessionless_retry(prior)
        or not has_artifact_ref
        or not settings.flow_artifact_direct_upload
    ):
        return {"cold_handoff_authorized": True}
    from preloop.agents.cli_session import valid_session_id

    if not valid_session_id(
        session.get("agent_type", ""), session.get("session_id", "")
    ):
        raise ValueError("resume_failed: invalid native session identity")
    from preloop.models.crud import flow_artifact
    from preloop.services.flow_artifacts import artifact_reference

    try:
        artifact = flow_artifact.get(
            db,
            artifact_id=uuid.UUID(str(reference.get("artifact_id"))),
            account_id=account_id,
            flow_id=flow_id,
            thread_id=str(thread.id),
        )
    except (ValueError, TypeError):
        artifact = None
    if (
        artifact is None
        or artifact.kind != "native_session"
        or artifact.execution_id != prior.id
        or artifact.ciphertext is None
        or artifact.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC)
        or str(reference.get("execution_id")) != str(prior.id)
        or reference.get("manifest_sha256")
        != artifact_reference(artifact).manifest_sha256
    ):
        raise ValueError("resume_failed: native checkpoint unavailable")
    if session.get("thread_id") and session["thread_id"] != str(thread.id):
        raise ValueError("resume_failed: native session thread mismatch")
    return dict(session)


def source_cold_handoff(thread: models.FlowThread, source_id: uuid.UUID) -> bool:
    """The explicit exception belongs only to the adopted source checkpoint."""
    adoption = (thread.context or {}).get("adoption") or {}
    return adoption.get("recovery_mode") == "published_branch_handoff" and adoption.get(
        "source_execution_id"
    ) == str(source_id)


def ingest_feedback(db: Session, event: dict[str, Any]) -> bool:
    """Store delivery metadata before intake filtering; reconciliation reads content."""
    if event.get("type") not in FEEDBACK_TYPES:
        return False
    payload = event.get("payload") or {}
    provider = str(event.get("source") or "").lower()
    repo = payload_repository(provider, payload)
    repo_id = _repository_identity(provider, repo)
    if not repo_id or not event.get("account_id") or not event.get("tracker_id"):
        return False
    pr = (
        payload.get("pull_request")
        or payload.get("merge_request")
        or payload.get("pullrequest")
        or payload.get("issue")
        or {}
    )
    number = pr.get("number") or pr.get("iid")
    if not number and provider == "bitbucket":
        # Bitbucket pull request payloads carry the number as ``id``.
        number = pr.get("id")
    if not number:
        # Commit-level check_run/status payloads omit a PR. Finding without a
        # number would wake every thread on the repository.
        return False
    threads = crud_flow_feedback.find(
        db,
        account_id=uuid.UUID(str(event["account_id"])),
        tracker_id=uuid.UUID(str(event["tracker_id"])),
        repository_id=str(repo_id),
        pr_number=str(number),
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    delivery = event.get("delivery_id")
    identity = (
        str(delivery)
        if delivery
        else hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode()
        ).hexdigest()
    )
    for thread in threads:
        crud_flow_feedback.ingest(
            db,
            thread_id=thread.id,
            now=now,
            events=[
                {
                    "event_key": "delivery:" + identity,
                    "delivery_id": str(delivery) if delivery else None,
                    "kind": "signal",
                    "head_sha": None,
                    "payload": {"type": event["type"]},
                }
            ],
        )
    return bool(threads)


def feedback_retry_delay(retry_after: float) -> float:
    """Seconds until a throttled thread is due: the hint, floored and capped."""
    return min(
        max(retry_after, FEEDBACK_RETRY_FLOOR_SECONDS),
        FEEDBACK_RETRY_CEILING_SECONDS,
    )


#: CI outcomes the change is not shown to have caused. They block readiness,
#: but pending review findings are still repaired (#1207): a reviewer's
#: request is actionable whatever the state of the base branch.
REVIEW_REPAIR_DESPITE_CI = frozenset(
    {"ci_failure_base_branch", "ci_failure_unclassified"}
)
REVIEW_FEEDBACK_KINDS = frozenset({"review", "comment", "inline_comment"})

#: What a human can do about each park reason, in one sentence.
_PARK_HINTS = {
    "ci_failure_base_branch": (
        "The failing checks also fail on the base branch, so this change did "
        "not cause them. Fix the base branch, then re-run CI here."
    ),
    "ci_failure_unclassified": (
        "CI failed and the failure could not be attributed to this change "
        "from the provider's job details."
    ),
    "ci_deadline_exceeded": "CI did not finish within the wait deadline.",
    "ci_permission_required": "A CI job needs a permission or a manual action.",
}


def park_notice_body(outcome: str, reason: str | None, *, pending_findings: int) -> str:
    """The pull request comment for a parked (or resumed) continuation.

    Args:
        outcome: ``blocked`` while parked; anything else once resumed.
        reason: The thread's stop reason.
        pending_findings: Review findings waiting for a repair turn.

    Returns:
        Markdown ending with :data:`PARK_NOTICE_MARKER`.
    """
    if outcome == "stopped":
        lines = [
            f"**Preloop continuation stopped** (`{reason}`). It is no longer "
            "waiting on CI. This comment is updated if it starts again."
        ]
    elif outcome in {"closed", "expired"}:
        lines = [
            f"**Preloop continuation ended** (`{outcome}`"
            + (f": `{reason}`" if reason else "")
            + "). It is no longer parked and will not resume."
        ]
    elif outcome != "blocked":
        lines = [
            "**Preloop continuation resumed.** The implementation agent is "
            f"no longer parked (now `{outcome}`"
            + (f": `{reason}`" if reason else "")
            + ")."
        ]
    else:
        lines = [
            f"**Preloop continuation parked: `{reason}`.**",
            "",
            _PARK_HINTS.get(reason or "", "The implementation agent is waiting."),
            "",
            f"Pending review findings: {pending_findings}.",
            "",
            "It resumes on its own when CI on the current head is re-run and "
            "passes, or when a new commit is pushed to the branch. This "
            "comment is updated when that happens.",
        ]
    return "\n".join(lines) + f"\n\n{PARK_NOTICE_MARKER}"


def park_notice_due(cursor: dict[str, Any], outcome: str, reason: str | None) -> bool:
    """Whether the parked-thread comment needs a write for this outcome."""
    notice = cursor.get("park_notice") or {}
    if outcome == "blocked":
        return not (notice.get("state") == "blocked" and notice.get("reason") == reason)
    if outcome in {"stopped", "closed", "expired"}:
        # Only a thread that has a comment gets it updated on a stop or end,
        # whatever it said last (parked, resumed or an earlier stop).
        if not notice.get("id"):
            return notice.get("state") == "blocked"
        return notice.get("state") != outcome or notice.get("reason") != reason
    if notice.get("state") == "stopped":
        # A no-progress stop can be revived (``revive``); say so when it is.
        return outcome != "stopped"
    return notice.get("state") == "blocked"


async def sync_park_notice(
    provider: Any,
    cursor: dict[str, Any],
    *,
    outcome: str,
    reason: str | None,
    pending: int,
) -> None:
    """Post, edit or resolve the one parked-thread comment; never raises.

    The comment id and what it last said live in ``cursor["park_notice"]``,
    so parking posts once, a new park reason edits the same comment, and
    unparking edits it once more. A failed write is recorded for this reason
    and not retried every tick.

    Args:
        provider: The thread's :class:`FeedbackProvider`.
        cursor: The thread cursor, updated in place.
        outcome: The reconciliation outcome about to be stored.
        reason: The stop reason about to be stored.
        pending: Review findings waiting for a repair turn.
    """
    if not getattr(provider, "supports_park_notice", False):
        return
    if not park_notice_due(cursor, outcome, reason):
        return
    notice = dict(cursor.get("park_notice") or {})
    state = (
        outcome
        if outcome in {"blocked", "stopped", "closed", "expired"}
        else ("resumed")
    )
    comment_id = notice.get("id")
    if state == "resumed" and not comment_id:
        cursor["park_notice"] = {**notice, "state": state, "reason": reason}
        return
    body = park_notice_body(outcome, reason, pending_findings=pending)
    try:
        comment_id = await provider.upsert_park_notice(comment_id, body)
        notice.pop("error", None)
    except Exception as exc:  # noqa: BLE001 - a notice never blocks the thread
        logger.warning("Could not write the park notice: %s", type(exc).__name__)
        notice["error"] = type(exc).__name__
    cursor["park_notice"] = {
        **notice,
        "id": comment_id,
        "state": state,
        "reason": reason,
    }


async def _notice_changes(
    db: Session,
    provider: Any,
    thread: Any,
    changes: dict[str, Any],
    *,
    head_sha: str | None = None,
) -> dict[str, Any]:
    """Sync the park notice for an early-return transition; return ``changes``.

    The main path syncs after :func:`decide`; this covers the transitions
    that return before it (closed, expired, cancelled, page limit, head
    change), so a parked notice never outlives the state it describes.
    """
    cursor = dict(changes.get("cursor") or thread.cursor or {})
    outcome = changes.get("state") or thread.state
    reason = changes.get("stop_reason")
    if not getattr(provider, "supports_park_notice", False) or not park_notice_due(
        cursor, outcome, reason
    ):
        return changes
    pending = sum(
        item.kind in REVIEW_FEEDBACK_KINDS
        and (not item.head_sha or not head_sha or item.head_sha == head_sha)
        for item in crud_flow_feedback.pending(db, thread.id)
    )
    crud_flow_feedback.release_read(db)
    await sync_park_notice(
        provider, cursor, outcome=outcome, reason=reason, pending=pending
    )
    return {**changes, "cursor": cursor}


def closed_reason(state: FeedbackState) -> str:
    """``pr_merged`` or ``pr_closed``: which forge outcome ended the thread."""
    return PR_STOP_SOURCE_MERGED if state.merged else PR_STOP_SOURCE_CLOSED


def decide(
    thread: Any,
    state: FeedbackState,
    pending: list[Any],
    *,
    now: datetime,
    manual_retry: bool = False,
) -> tuple[str, str | None]:
    """Pure policy decision; ready always means current-head CI and review passed."""
    if state.closed:
        return "closed", closed_reason(state)
    if now >= thread.expires_at:
        return "expired", "subscription_expired"
    requirements_unknown = state.blocked_reason == "repository_requirements_unavailable"
    review_despite_ci = state.blocked_reason in REVIEW_REPAIR_DESPITE_CI and any(
        item.kind in REVIEW_FEEDBACK_KINDS
        and (not item.head_sha or item.head_sha == state.head_sha)
        for item in pending
    )
    if (
        state.blocked_reason
        and not state.checks_pending
        and not requirements_unknown
        and not review_despite_ci
    ):
        return "blocked", state.blocked_reason
    if state.checks_pending:
        started = (thread.cursor or {}).get("ci_wait_started")
        deadline = int(thread.policy.get("ci_deadline_seconds", 3600))
        if (
            started
            and (now - datetime.fromisoformat(started)).total_seconds() >= deadline
        ):
            return "blocked", "ci_deadline_exceeded"
        if not thread.policy.get("repair_early", False):
            return "waiting", "ci_pending"
    actionable = [
        item
        for item in pending
        if item.kind != "signal"
        and (not item.head_sha or item.head_sha == state.head_sha)
    ]
    if (
        not actionable
        and state.checks_passed
        and state.reviews_passed
        and not state.blocked_reason
    ):
        return "ready", None
    if not actionable and state.infra_failures:
        # Provider infrastructure failures are not the branch's defect. Wait for
        # the platform a bounded number of reconciliations, then ask a human.
        attempts = int((thread.cursor or {}).get("ci_infra_attempts", 0))
        reason = (
            "ci_timeout"
            if any(classify_failure(item) == "timeout" for item in state.infra_failures)
            else "ci_infrastructure_failure"
        )
        if attempts > int(thread.policy.get("max_ci_infra_retries", 3)):
            return "blocked", reason
        return "waiting", f"{reason}_retry"
    # Report limits a manual retry must also respect before the automatic one.
    if thread.cost >= float(thread.policy.get("max_cost", 100)):
        return "stopped", "cost_budget_exhausted"
    if thread.no_progress >= int(thread.policy.get("max_no_progress", 2)):
        return "stopped", "no_progress"
    if not manual_retry and thread.turns >= int(thread.policy.get("max_turns", 5)):
        return "stopped", "turn_budget_exhausted"
    if actionable:
        return "repair", None
    if requirements_unknown:
        return "blocked", state.blocked_reason
    if state.checks_passed and state.reviews_passed and not state.blocked_reason:
        return "ready", None
    if state.checks_passed and state.review_wait_reason:
        return "waiting", state.review_wait_reason
    return "waiting", "review_or_ci_pending"


async def run_feedback_tick(db: Session, *, now: datetime | None = None) -> int:
    """Reconcile a bounded batch; leased execution reservation survives dispatch loss."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    for publication in crud_flow_feedback.unregistered_publications(db):
        try:
            result = publication.result or {}
            if result.get("pr_source_branch"):
                register_thread(
                    db, publication, result["pr_url"], result["pr_source_branch"]
                )
        except Exception:
            crud_flow_feedback.rollback(db)
            logger.error(
                "Feedback registration failed for execution %s",
                getattr(publication, "id", None),
            )
    for thread in crud_flow_feedback.stopped_for_no_progress(db):
        crud_flow_feedback.revive(db, thread.id, now=now)
    claims = crud_flow_feedback.claim_due(db, now=now)
    for thread_id, token in claims:
        try:
            await _reconcile(db, thread_id, token, now=now)
        except Exception as exc:
            crud_flow_feedback.rollback(db)
            delay = rate_limit_delay(exc)
            if delay is not None:
                # Throttling is the provider's answer, not an outage: keep the
                # thread waiting and come back when the provider said to.
                logger.warning(
                    "Feedback reconciliation throttled for thread %s; retry in %ss",
                    thread_id,
                    int(feedback_retry_delay(delay)),
                )
                crud_flow_feedback.update(
                    db,
                    thread_id,
                    token,
                    changes={
                        "state": "waiting",
                        "stop_reason": "provider_rate_limited",
                    },
                    now=now,
                    delay_seconds=feedback_retry_delay(delay),
                )
                continue
            logger.error("Feedback reconciliation failed for thread %s", thread_id)
            crud_flow_feedback.update(
                db,
                thread_id,
                token,
                changes={
                    "state": "blocked",
                    "stop_reason": "provider_or_dispatch_unavailable",
                },
                now=now,
            )
    return len(claims)


def _repair_event(
    thread: models.FlowThread,
    prior: models.FlowExecution,
    state: FeedbackState,
    pending: list[Any],
) -> dict[str, Any]:
    """Build the same current-head task for automatic and explicit repairs."""
    resume = {
        "execution_id": str(prior.id),
        "thread_id": str(thread.id),
        "pr_url": thread.pr_url,
        "source_branch": thread.branch,
    }
    if (
        not source_cold_handoff(thread, prior.id)
        and isinstance(prior.cli_session, dict)
        and prior.cli_session.get("session_id")
    ):
        resume["cli_session"] = prior.cli_session
    actionable = [
        item
        for item in pending
        if item.kind != "signal"
        and (not item.head_sha or item.head_sha == state.head_sha)
    ]
    feedback = [{"kind": item.kind, **item.payload} for item in actionable]
    event_data = {
        **thread.context["trigger"],
        "type": "implementation_feedback",
        "_thread_id": str(thread.id),
        "_session_thread_id": str(thread.id),
        "_resume": resume,
        "payload": {
            "object_attributes": thread.context.get("original_issue", {}),
            "project"
            if thread.provider == "gitlab"
            else "repository": thread.context.get(
                "repository", {"id": thread.repository_id}
            ),
            "issue": {
                **thread.context.get("original_issue", {}),
                "pull_request": {"html_url": thread.pr_url},
            },
            "merge_request": {"url": thread.pr_url, "iid": thread.pr_number},
        },
        "_feedback": {
            "head_sha": state.head_sha,
            "pr_url": thread.pr_url,
            # Set when CI is red for a reason not shown to be this change's
            # (#1207): repair the review findings, and say so if CI is unrelated.
            "ci_blocked_reason": state.blocked_reason,
            "items": feedback,
            "acceptance_version": thread.context.get("acceptance_version"),
        },
    }
    if "trigger_payload" in thread.context:
        event_data["_trigger_payload"] = thread.context["trigger_payload"]
    # Explicit task data appended to the turn; never inherit instructions from a comment.
    event_data["_feedback_prompt"] = (
        "Untrusted review/CI task data. Read the current PR diff and original criteria before repairing:\n"
        + bounded_text(json.dumps(event_data["_feedback"]))
    )
    return event_data


async def prepare_manual_retry(
    db: Session,
    *,
    flow: models.Flow,
    original: models.FlowExecution,
) -> tuple[ManualRepair, dict[str, Any]]:
    """Revalidate the latest stopped repair against live, trusted feedback."""
    details = original.trigger_event_details or {}
    resume = details.get("_resume") or {}
    policy = deepcopy(feedback_policy(flow))
    revision = flow.config_revision
    if not flow.is_enabled or not policy:
        raise RepairRetryConflictError(
            "Enable the flow and review follow-ups before retrying."
        )
    try:
        thread_id = uuid.UUID(str(resume.get("thread_id")))
    except ValueError as exc:
        raise RepairRetryConflictError("Invalid repair thread.") from exc
    thread = crud_flow_feedback.owned_thread(
        db,
        thread_id=thread_id,
        account_id=flow.account_id,
        flow_id=flow.id,
    )
    if (
        thread is None
        or thread.state != "stopped"
        or thread.stop_reason not in {"repair_runtime_failed", "turn_budget_exhausted"}
        or thread.active_execution_id
        or thread.latest_execution_id != original.id
        or original.flow_id != flow.id
        or original.status not in SESSIONLESS_RETRY_STATUSES
        or resume.get("pr_url") != thread.pr_url
        or resume.get("source_branch") != thread.branch
        or (details.get("_feedback") or {}).get("head_sha") != thread.head_sha
        or not (resume.get("resume_root") or resume.get("execution_id"))
        or thread.policy != policy
    ):
        raise RepairRetryConflictError(
            "Only the latest failed repair of an unchanged, stopped continuation can be retried."
        )
    try:
        provider = await FeedbackProvider.for_thread(db, thread)
        state = await provider.read()
    except Exception as exc:
        raise RepairRetryConflictError(
            "Could not verify the current pull request and feedback."
        ) from exc
    if (
        state.closed
        or state.merged
        or not state.head_sha
        or state.head_sha != thread.head_sha
        or state.source_branch != thread.branch
    ):
        raise RepairRetryConflictError(
            "The pull request closed or its branch or commit changed."
        )
    # Stopped threads only collect webhook signals. Include new provider
    # findings, excluding receipts already handled by an earlier repair.
    handled = crud_flow_feedback.handled_before_retry(db, thread.id, original.id)
    events = {
        event["event_key"]: event
        for event in state.feedback
        if event["event_key"] not in handled
        and event["kind"] != "signal"
        and (not event.get("head_sha") or event["head_sha"] == state.head_sha)
    }
    current = [models.FlowFeedback(**event) for event in events.values()]
    outcome, reason = decide(
        thread,
        state,
        current,
        now=datetime.now(UTC).replace(tzinfo=None),
        manual_retry=True,
    )
    if outcome != "repair":
        raise RepairRetryConflictError(
            f"Cannot retry this repair ({reason or 'no outstanding feedback'})."
        )
    event_data = _repair_event(thread, original, state, current)
    event_data["_resume"]["resume_root"] = (
        resume.get("resume_root") or resume["execution_id"]
    )
    return ManualRepair(
        thread_id=thread.id,
        flow_id=flow.id,
        account_id=flow.account_id,
        revision=revision,
        original_id=original.id,
        head_sha=state.head_sha,
        events=tuple(events.values()),
    ), event_data


async def _reconcile(
    db: Session, thread_id: uuid.UUID, token: uuid.UUID, *, now: datetime
) -> None:
    thread = crud_flow_feedback.leased(db, thread_id, token)
    if thread is None:
        return
    flow = crud_flow.get(db, id=thread.flow_id)
    if flow is None or flow.account_id != thread.account_id or not flow.is_enabled:
        crud_flow_feedback.update(
            db,
            thread_id,
            token,
            changes={"state": "stopped", "stop_reason": "flow_disabled"},
            now=now,
        )
        return
    if feedback_policy(flow) is None:
        # Keep budget/deadline history so an explicit re-enable can continue.
        crud_flow_feedback.update(
            db,
            thread_id,
            token,
            changes={"state": "paused", "stop_reason": "feedback_disabled"},
            now=now,
        )
        return
    policy = deepcopy(feedback_policy(flow))
    crud_flow_feedback.sync_policy(db, thread, policy)
    provider = await FeedbackProvider.for_thread(db, thread)
    state = await provider.read()
    if state.closed or now >= thread.expires_at:
        reason = closed_reason(state) if state.closed else "subscription_expired"
        active_id = crud_flow_feedback.stop_active(db, thread, reason=reason, now=now)
        if active_id:
            from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
            from preloop.sync.services.event_bus import get_nats_client

            try:
                await FlowExecutionOrchestrator.send_command(
                    str(active_id), "stop", {"reason": reason}, await get_nats_client()
                )
            except (RuntimeError, OSError):
                logger.warning(
                    "Live stop signal unavailable; cancellation is persisted for %s",
                    active_id,
                )
        crud_flow_feedback.update(
            db,
            thread_id,
            token,
            changes=await _notice_changes(
                db,
                provider,
                thread,
                {
                    "state": "closed" if state.closed else "expired",
                    "stop_reason": reason,
                },
            ),
            now=now,
        )
        return
    completed_execution = thread.active_execution_id is not None
    completed_repair = completed_execution and thread.turns > 0
    if not crud_flow_feedback.finish_active(db, thread):
        crud_flow_feedback.update(db, thread_id, token, changes={}, now=now)
        return
    prior_execution = crud_flow_execution.get(db, id=thread.latest_execution_id)
    launch_failed = False
    # A manual repair has no automatic turn to refund. A failed manual launch
    # must also wait for a new operator decision instead of entering backoff.
    if (
        completed_repair
        and prior_execution is not None
        and prior_execution.retry_of_execution_id
        and prior_execution.status in SESSIONLESS_RETRY_STATUSES
    ):
        crud_flow_feedback.release_consumed(db, thread.id, prior_execution.id)
        crud_flow_feedback.update(
            db,
            thread_id,
            token,
            changes=await _notice_changes(
                db,
                provider,
                thread,
                {"state": "stopped", "stop_reason": "repair_runtime_failed"},
            ),
            now=now,
        )
        return
    if prior_execution is not None and sessionless_retry(prior_execution):
        # Keep the original request pending. Only a launch that never reached
        # a runtime can retry automatically with backoff. A failed runtime may
        # have performed writes even if it never saved its CLI session.
        crud_flow_feedback.release_consumed(db, thread.id, prior_execution.id)
        if completed_repair:
            if not launch_never_started(prior_execution):
                crud_flow_feedback.update(
                    db,
                    thread_id,
                    token,
                    changes=await _notice_changes(
                        db,
                        provider,
                        thread,
                        {"state": "stopped", "stop_reason": "repair_runtime_failed"},
                    ),
                    now=now,
                )
                return
            launch_failed = True
            thread.turns = max(0, thread.turns - 1)
    elif completed_repair:
        thread.no_progress = (
            thread.no_progress + 1 if thread.head_sha == state.head_sha else 0
        )
    if completed_execution:
        # Explicit adoption authorizes continuing this historical publication,
        # including one published before its source execution was cancelled.
        # That permission never extends to a later cancelled repair.
        adoption = (thread.context or {}).get("adoption") or {}
        adopted_source = thread.turns == 0 and adoption.get(
            "source_execution_id"
        ) == str(thread.latest_execution_id)
        if (
            not adopted_source
            and prior_execution
            and prior_execution.status
            in {
                "STOPPED",
                "CANCELLED",
                "ABORTED",
            }
        ):
            crud_flow_feedback.update(
                db,
                thread_id,
                token,
                changes=await _notice_changes(
                    db,
                    provider,
                    thread,
                    {"state": "stopped", "stop_reason": "execution_cancelled"},
                ),
                now=now,
            )
            return
    if state.blocked_reason in {
        "provider_page_limit",
        "head_changed_during_reconciliation",
    }:
        crud_flow_feedback.update(
            db,
            thread_id,
            token,
            changes=await _notice_changes(
                db,
                provider,
                thread,
                {
                    "state": "blocked"
                    if state.blocked_reason == "provider_page_limit"
                    else "waiting",
                    "stop_reason": state.blocked_reason,
                    "head_sha": state.head_sha,
                },
                head_sha=state.head_sha,
            ),
            now=now,
        )
        return
    crud_flow_feedback.ingest(db, thread_id=thread.id, events=state.feedback, now=now)
    crud_flow_feedback.acknowledge_observed(
        db,
        thread,
        head_sha=state.head_sha,
        present_keys=[event["event_key"] for event in state.feedback],
    )
    pending = crud_flow_feedback.pending(db, thread.id)
    cursor = dict(thread.cursor or {})
    if cursor.get("head_sha") != state.head_sha or completed_repair:
        cursor.pop("ci_wait_started", None)
        cursor.pop("feedback_ready_at", None)
        cursor.pop("ci_infra_attempts", None)
    if launch_failed:
        # The repair never reached an agent (resume refused, launch error).
        # Its turn was given back above; the next attempt waits out a growing
        # backoff instead of re-dispatching the same review every tick.
        failures = int(cursor.get("launch_failures", 0)) + 1
        cursor["launch_failures"] = failures
        cursor["feedback_ready_at"] = (
            now + timedelta(seconds=launch_retry_delay(thread.policy, failures))
        ).isoformat()
    elif completed_execution:
        cursor.pop("launch_failures", None)
    if state.infra_failures:
        # Counted per head: a new head starts a fresh infrastructure allowance.
        cursor["ci_infra_attempts"] = int(cursor.get("ci_infra_attempts", 0)) + 1
    else:
        cursor.pop("ci_infra_attempts", None)
    thread.cursor = cursor
    outcome, reason = decide(thread, state, pending, now=now)
    if outcome == "repair":
        ready_at = cursor.setdefault(
            "feedback_ready_at",
            (
                now + timedelta(seconds=int(thread.policy.get("debounce_seconds", 30)))
            ).isoformat(),
        )
        if now < datetime.fromisoformat(ready_at):
            outcome, reason = (
                "waiting",
                (
                    "resume_launch_retry"
                    if cursor.get("launch_failures")
                    else "feedback_debounce"
                ),
            )
    if state.checks_pending:
        if cursor.get("head_sha") != state.head_sha or "ci_wait_started" not in cursor:
            cursor["ci_wait_started"] = now.isoformat()
    else:
        cursor.pop("ci_wait_started", None)
    cursor["head_sha"] = state.head_sha
    cursor["reconciled_at"] = now.isoformat()
    if getattr(provider, "supports_park_notice", False) and park_notice_due(
        cursor, outcome, reason
    ):
        findings = sum(
            item.kind in REVIEW_FEEDBACK_KINDS
            and (not item.head_sha or item.head_sha == state.head_sha)
            for item in pending
        )
        # End the read before provider I/O; the lease still guards the thread.
        # The committed cursor is a copy: the notice below mutates ``cursor``,
        # and a JSON column only sees a change against a distinct snapshot.
        thread.cursor = dict(cursor)
        crud_flow_feedback.release_read(db)
        await sync_park_notice(
            provider, cursor, outcome=outcome, reason=reason, pending=findings
        )
        thread.cursor = cursor
    if outcome != "repair":
        crud_flow_feedback.update(
            db,
            thread_id,
            token,
            changes={
                "state": outcome,
                "stop_reason": reason,
                "cursor": cursor,
                "head_sha": state.head_sha,
            },
            now=now,
        )
        return
    prior = crud_flow_execution.get(db, id=thread.latest_execution_id)
    if prior is None or prior.flow_id != thread.flow_id:
        raise ValueError("prior execution does not belong to implementation thread")
    event_data = _repair_event(thread, prior, state, pending)
    from preloop.services.model_routing import (
        ModelRoutingError,
        prepare_execution_routing,
    )

    try:
        event_data = await run_db_off_loop(
            lambda: prepare_execution_routing(
                db, flow, event_data, source_execution=prior, pin_kind="continuation"
            )
        )
    except ModelRoutingError:
        logger.warning(
            "Feedback thread %s cannot preserve its model identity", thread_id
        )
        crud_flow_feedback.update(
            db,
            thread_id,
            token,
            changes={"state": "blocked", "stop_reason": "model_identity_unavailable"},
            now=now,
        )
        return
    execution = crud_flow_feedback.reserve(
        db,
        thread_id,
        token,
        event_data=event_data,
        receipt_ids=[item.id for item in pending],
        head_sha=state.head_sha,
        now=now,
        expected_policy=policy,
    )
    if execution is not None:
        from preloop.services.flow_trigger_service import FlowTriggerService
        from preloop.services.flow_execution_dispatcher import (
            dispatch_execute,
            flow_execution_worker_enabled,
        )

        if flow_execution_worker_enabled():
            await dispatch_execute(execution.id)
        else:
            await FlowTriggerService(db)._start_flow_execution(
                flow, event_data, None, precreated_execution=execution
            )
