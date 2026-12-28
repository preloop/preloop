"""Shared hosted conversation lifecycle, independent of the client transport."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt
from sqlalchemy.orm import Session

from preloop.agents.conversation_runtime import MESSAGE_SLOT
from preloop.agents.images import (
    OPENCODE_CONVERSATION_VERSION,
    OPENCODE_CONVERSATION_VERSIONS,
)
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution, flow_artifact
from preloop.models.crud import flow_conversation as crud
from preloop.models.crud.flow_execution import ConversationRun
from preloop.schemas.flow_conversation import InteractiveSettings
from preloop.services import agent_source
from preloop.services.flow_failure_category import is_out_of_memory

BUSY_NOTICE = (
    "The agent is working. Wait for its answer before sending another message."
)
EXPIRED_NOTICE = "The checkpoint is missing or expired. Start a new conversation; this conversation cannot resume."


def interactive_settings(agent_type: str, config: Any) -> InteractiveSettings:
    """Validate the supported hosted transport without enabling old flows."""
    raw = (config or {}).get("interactive") or {}
    policy = InteractiveSettings.model_validate(raw)
    if policy.enabled:
        if (
            agent_type == "opencode"
            and (config or {}).get(
                "opencode_cli_version", OPENCODE_CONVERSATION_VERSION
            )
            not in OPENCODE_CONVERSATION_VERSIONS
        ):
            raise ValueError(
                "Interactive conversations require a tested OpenCode version: "
                + ", ".join(OPENCODE_CONVERSATION_VERSIONS)
                + "."
            )
        if agent_type not in {"opencode", "deepseek"}:
            raise ValueError(
                "Interactive conversations require hosted OpenCode or DeepSeek Harness. Pi and other harnesses are not supported."
            )
        if (config or {}).get("runner_id") or (config or {}).get(
            "execution_path"
        ) == "persistent":
            raise ValueError(
                "Interactive conversations require a hosted OpenCode or DeepSeek Harness container."
            )
        if (config or {}).get("workspace_snapshots") == "never":
            raise ValueError(
                "Interactive conversations require workspace checkpoints for resume."
            )
    return policy


def resume_checkpoint(
    db: Session,
    row: models.FlowConversation,
    prior: models.FlowExecution | None = None,
) -> dict[str, Any]:
    """Require both artifacts and an explicit native identity; never start cold.

    Args:
        db: Session to read with.
        row: An already authorized conversation.
        prior: The run that saved the checkpoint, when the conversation already
            points to the run that restores it. The current run without it.

    Returns:
        The native session identity with its artifact reference.

    Raises:
        ValueError: The checkpoint is missing, expired or of another session.
    """
    from preloop.services.flow_artifacts import artifact_reference

    prior = prior or crud.current_execution(db, row)
    if not prior:
        raise ValueError(EXPIRED_NOTICE)
    session = _native_session(row, prior)
    for kind in ("native_session", "workspace"):
        artifact = flow_artifact.latest(
            db,
            account_id=row.account_id,
            flow_id=row.flow_id,
            thread_id=str(row.id),
            execution_id=prior.id,
            kind=kind,
        )
        if (
            artifact is None
            or artifact.ciphertext is None
            or artifact.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC)
        ):
            raise ValueError(EXPIRED_NOTICE)
        if kind == "native_session":
            reference = artifact_reference(artifact).model_dump(mode="json")
            if (session.get("artifact_reference") or {}).get(
                "artifact_id"
            ) != reference["artifact_id"]:
                raise ValueError(EXPIRED_NOTICE)
            session["artifact_reference"] = reference
    return session


def _native_session(
    row: models.FlowConversation, prior: models.FlowExecution | ConversationRun
) -> dict[str, Any]:
    """Validate a saved identity before using its checkpoint reference."""
    from preloop.agents.cli_session import valid_session_id

    session = dict(prior.cli_session or {})
    if (
        prior.flow_id != row.flow_id
        or session.get("agent_type") not in {"opencode", "deepseek"}
        or not valid_session_id(
            session.get("agent_type", ""), session.get("session_id", "")
        )
    ):
        raise ValueError(EXPIRED_NOTICE)
    return session


#: A private conversation whose workspace is gone starts another one by itself.
WORKSPACE_STOPPED = "The workspace stopped. Send a message to go on."
OUT_OF_MEMORY_TURN = (
    "The agent ran out of memory. Ask again. If it happens again, ask for less at once."
)


def _failure_notice(error: str, *, private: bool = False) -> str:
    """Describe driver failures without echoing adjacent log or transcript text."""
    advice = "Ask again." if private else "Start a new conversation."
    marker = "PRELOOP_CONVERSATION_FAILED "
    if error.startswith(marker):
        reason = error.splitlines()[0].removeprefix(marker)
        match reason:
            case "RuntimeError: OpenCode event stream disconnected":
                detail = "OpenCode lost its event stream before the turn finished."
            case "RuntimeError: OpenCode did not finish the conversation turn":
                detail = "OpenCode did not finish the conversation turn."
            case (
                "RuntimeError: OpenCode server exited during startup"
                | "RuntimeError: OpenCode server did not become ready"
            ):
                detail = "The OpenCode server failed to start."
            case (
                "RuntimeError: The saved OpenCode session could not be restored"
                | "RuntimeError: The restored OpenCode session identity does not match"
            ):
                detail = "OpenCode could not restore the saved session."
            case _:
                detail = "The conversation runtime failed."
        return f"{detail} {advice}"
    if is_out_of_memory(error):
        return (
            OUT_OF_MEMORY_TURN
            if private
            else (
                "The agent ran out of memory. Start a new conversation. If it "
                "happens again, ask for less at once."
            )
        )
    if private:
        return f"The agent stopped before it finished. {advice}"
    if any(word in error.lower() for word in ("resume", "checkpoint")):
        return (
            "The saved session could not be resumed. Start a new conversation; "
            "no fresh session was started."
        )
    return "The execution stopped or hit a limit. Start a new conversation."


def _needs_execution(row: models.FlowConversation) -> bool:
    """Only unresolved lifecycle states require a run lookup."""
    return (
        row.execution_id is not None
        and row.state not in {"ended", "stopped"}
        # The turn already says why it failed; the run knows less.
        and not (
            row.state == "failed"
            and row.stop_reason in {"dispatch_failed", *crud.TURN_FAILURES}
        )
    )


def reconcile(db: Session, row: models.FlowConversation) -> None:
    """Recover visible terminal state even after a worker or browser disconnect."""
    if not _needs_execution(row):
        return
    execution = crud.current_execution(db, row)
    if execution is None:
        return
    private = row.flow_id in crud_flow.private_ids(db, [row.flow_id])
    if changes := _transition(db, row, execution, private=private):
        if private:
            crud.fail_open_turn(db, row)
        crud.save(db, row, **changes)


def failed_run(db: Session, row: models.FlowConversation) -> str | None:
    """Explain a run that failed without telling its conversation.

    Reads one execution by its key and changes nothing, so a polled view can
    use it.

    Args:
        db: Database session.
        row: A conversation its owner is reading.

    Returns:
        The notice to show, or None while the run can still report itself.
    """
    if row.state not in {"starting", "working"} or row.end_requested:
        return None
    execution = crud.current_execution(db, row) if row.execution_id else None
    if execution is None or execution.status == "SUCCEEDED":
        return None
    private = row.flow_id in crud_flow.private_ids(db, [row.flow_id])
    notice = _transition(db, row, execution, private=private).get("notice")
    return str(notice) if notice else None


def reconcile_page(db: Session, rows: list[models.FlowConversation]) -> None:
    """Recover a visible page in batches without reading checkpoint payloads."""
    pending = [row for row in rows if _needs_execution(row)]
    if not pending:
        return
    runs = crud_flow_execution.conversation_page_executions(db, pending)
    stopped = [
        row
        for row in pending
        if row.execution_id in runs
        and runs[row.execution_id].status == "SUCCEEDED"
        and not row.end_requested
        and row.stop_reason != "limit"
    ]
    checkpoints = crud.page_checkpoints(db, stopped) if stopped else {}
    private = crud_flow.private_ids(db, list({row.flow_id for row in pending}))
    changes = {}
    for row in pending:
        run = runs.get(row.execution_id) if row.execution_id else None
        own = row.flow_id in private
        if run and (transition := _transition(db, row, run, checkpoints, private=own)):
            changes[row.id] = transition
            if own:
                crud.fail_open_turn(db, row)
    if changes:
        crud.save_page(db, rows, changes)


def _transition(
    db: Session,
    row: models.FlowConversation,
    execution: models.FlowExecution | ConversationRun,
    checkpoints: dict[tuple[str, str], UUID] | None = None,
    *,
    private: bool = False,
) -> dict[str, object]:
    """Use the same recovery rules for a detail read and a paged read.

    A ``private`` conversation never fails as a whole: without its workspace
    or its checkpoint, the next message starts a new workspace.
    """
    if execution.status not in {
        "SUCCEEDED",
        "FAILED",
        "STOPPED",
        "CANCELLED",
        "ABORTED",
    }:
        return {}
    ended = "You ended this conversation. Start a new conversation to continue."
    if row.end_requested and row.stop_reason == "ended":
        return dict(state="ended", idle_deadline=None, notice=ended)
    if execution.status != "SUCCEEDED" and private:
        idle = row.state == "waiting"
        return dict(
            state="stopped",
            idle_deadline=None,
            # A turn that already said why it failed knows more than its run.
            notice=(row.notice if row.stop_reason else WORKSPACE_STOPPED)
            if idle
            else _failure_notice(str(execution.error_message or ""), private=True),
        )
    if execution.status != "SUCCEEDED":
        return dict(
            state="failed",
            idle_deadline=None,
            notice=_failure_notice(str(execution.error_message or "")),
        )
    if row.stop_reason == "limit":
        return dict(state="failed", idle_deadline=None)
    if row.end_requested:
        return dict(
            state="ended",
            idle_deadline=None,
            notice="The turn limit was reached. Start a new conversation."
            if row.stop_reason == "turn_limit"
            else ended,
        )
    if private:
        return dict(
            state="stopped",
            idle_deadline=None,
            notice=WORKSPACE_STOPPED,
        )
    try:
        if checkpoints is None:
            resume_checkpoint(db, row)
        else:
            session = _native_session(row, execution)
            native = checkpoints.get((str(row.id), "native_session"))
            if (
                not native
                or (str(row.id), "workspace") not in checkpoints
                or (session.get("artifact_reference") or {}).get("artifact_id")
                != str(native)
            ):
                raise ValueError(EXPIRED_NOTICE)
    except ValueError:
        return dict(state="failed", idle_deadline=None, notice=EXPIRED_NOTICE)
    return dict(
        state="stopped",
        idle_deadline=None,
        notice="The container stopped after the idle timeout. Send a message to resume this conversation.",
    )


def admission_notice(
    row: models.FlowConversation, now: datetime | None = None
) -> str | None:
    """Explain every refused input without silently queuing or losing a message."""
    now = now or datetime.now(UTC)
    if row.end_requested or row.state == "ended" or row.turns >= row.max_turns:
        return "This conversation has ended or reached its turn limit. Start a new conversation."
    if row.state == "failed":
        return row.notice
    if row.state == crud.WARM:
        # Only a first message turns a workspace into a conversation.
        return "This conversation has not started yet. Start a new conversation."
    if row.state in {"starting", "working"}:
        return BUSY_NOTICE
    if (
        row.state == "waiting"
        and row.idle_deadline
        and row.idle_deadline.replace(tzinfo=UTC) <= now
    ):
        return "The container is saving its checkpoint. Wait until it stops, then send your message to resume."
    return None


def budget_notice(
    db: Session, row: models.FlowConversation, flow: models.Flow
) -> str | None:
    """Refuse a new turn before spending beyond the conversation's remaining limits."""
    from preloop.services.flow_execution_limits import (
        evaluate_execution_limits,
        get_execution_usage,
        load_execution_limits,
    )

    if row.execution_id is None:
        return None
    execution = crud.current_execution(db, row)
    if execution is None:
        return "The previous execution is unavailable. Start a new conversation."
    violation = evaluate_execution_limits(
        load_execution_limits(db, execution), get_execution_usage(db, row.execution_id)
    )
    if violation:
        return "This conversation reached its token, request or spend limit. Start a new conversation after reviewing the flow limits."
    allowed = int(flow.timeout_seconds or settings.flow_execution_max_wait_seconds)
    if consumed_seconds(db, row.id) >= allowed:
        return "This conversation reached its wall-clock limit. Start a new conversation after reviewing the flow limits."
    return None


def runtime_environment(db: Session, context: dict[str, Any]) -> dict[str, str]:
    """Mint a narrow capability only for the controller-bound active execution."""
    details = context.get("trigger_event_data") or {}
    conversation_id = details.get("_conversation_id")
    if not conversation_id:
        return {}
    if context.get("model_gateway_enabled") is not True:
        raise ValueError(
            "Interactive conversations require the Preloop model gateway for metering and limits."
        )
    row = crud.get(db, UUID(conversation_id), UUID(str(context["account_id"])))
    if (
        row is None
        or str(row.execution_id) != str(context["execution_id"])
        or str(row.flow_id) != str(context["flow_id"])
    ):
        raise ValueError("Conversation runtime binding is no longer valid.")
    extra = {}
    private: dict[str, str] = {}
    flow = crud_flow.get(db, id=row.flow_id)
    if flow and flow.builtin_agent is True:
        run = crud_flow_execution.get(
            db, id=row.execution_id, account_id=row.account_id
        )
        if (
            not run
            or not run.runtime_attempt_id
            or str(row.owner_user_id) != details.get("_conversation_owner_user_id")
        ):
            raise ValueError("Missing owner or runtime attempt.")
        extra["builtin_attempt"] = str(run.runtime_attempt_id)
        private["PRELOOP_CONVERSATION_BOUNDED"] = "1"
        if agent_source.available():
            private["PRELOOP_CONVERSATION_SOURCE"] = agent_source.COMMIT
    ttl = int(context.get("flow_timeout_seconds") or 86400) + 300
    token = jwt.encode(
        {
            **extra,
            "aud": "flow-conversation",
            "exp": datetime.now(UTC) + timedelta(seconds=ttl),
            "account_id": str(row.account_id),
            "conversation_id": str(row.id),
            "execution_id": str(row.execution_id),
        },
        settings.security.secret_key,
        algorithm="HS256",
    )
    # Child filtering prevents inheritance, but same-UID tools can still read
    # the container environment via /proc. See the interactive conversation guide.
    return {
        "PRELOOP_CONVERSATION_URL": settings.preloop_url.rstrip("/")
        + f"/api/v1/flow-conversations/{row.id}/runtime",
        "PRELOOP_CONVERSATION_TOKEN": token,
        # A workspace started ahead of the first message always waits for it,
        # also when the message was accepted before the container came up.
        "PRELOOP_CONVERSATION_TURN": "0"
        if details.get("_conversation_message") == MESSAGE_SLOT
        else str(row.turns),
        # A person waits for this agent, so its model retries are bounded.
        **private,
    }


def bound_resume(db: Session, context: dict[str, Any]) -> dict[str, Any] | None:
    """Authorize checkpoint restoration from this conversation's previous turn."""
    details = context.get("trigger_event_data") or {}
    conversation_id = details.get("_conversation_id")
    if not conversation_id:
        return None
    row = crud.get(db, UUID(conversation_id), UUID(str(context["account_id"])))
    if row is None or str(row.execution_id) != str(context["execution_id"]):
        raise ValueError("Conversation execution binding mismatch.")
    resume = details.get("_resume") or {}
    if not resume:
        return None
    prior_id = UUID(resume["execution_id"])
    if prior_id not in crud.executions(db, row.id):
        raise ValueError("Conversation checkpoint does not belong to this thread.")
    # The conversation already points to the run that starts now.
    prior = crud.earlier_execution(db, row, prior_id)
    if prior is None:
        raise ValueError(EXPIRED_NOTICE)
    native = resume_checkpoint(db, row, prior)
    workspace = flow_artifact.latest(
        db,
        account_id=row.account_id,
        flow_id=row.flow_id,
        thread_id=str(row.id),
        execution_id=prior_id,
        kind="workspace",
    )
    if workspace is None:
        raise ValueError(EXPIRED_NOTICE)
    context["conversation_workspace_repositories"] = (
        workspace.manifest.get("metadata") or {}
    ).get("repositories", [])
    context["checkpoint_resume_authorized"] = True
    return native


def restart_details(
    db: Session,
    flow: models.Flow,
    execution_id: object,
    details: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Start the private agent anew when its saved work cannot be restored.

    The checkpoint was there when the person sent the message and is gone or
    expired now. The conversation is stored, so a new workspace can answer. A
    shared conversation still fails: its workspace holds work nobody else has.

    Args:
        db: Session to read with.
        flow: The flow about to start.
        execution_id: The run that starts.
        details: The run's trigger details.

    Returns:
        The details without the checkpoint and with the earlier turns in the
        message, or None when the run starts as it was dispatched.
    """
    from preloop.services import agent_guide

    if getattr(flow, "builtin_agent", False) is not True or not details:
        return None
    if not details.get("_conversation_id") or not details.get("_resume"):
        return None
    row = crud.get(db, UUID(str(details["_conversation_id"])), flow.account_id)
    if row is None or str(row.execution_id) != str(execution_id):
        return None
    try:
        prior = crud.earlier_execution(
            db, row, UUID(str(details["_resume"]["execution_id"]))
        )
        if prior is None:
            raise ValueError(EXPIRED_NOTICE)
        resume_checkpoint(db, row, prior)
    except ValueError:
        anew = {key: value for key, value in details.items() if key != "_resume"}
        anew["_conversation_message"] = agent_guide.history(db, row) + str(
            details.get("_conversation_message") or ""
        )
        return anew
    return None


#: What a person can do about a run that failed before its container started.
START_FAILED = "The agent could not start this turn. Ask again."
_START_MODEL = (
    "Your default model could not be used. Check its key or choose another "
    "model in Models, then ask again."
)
_START_FAILURES = {
    "model_auth": _START_MODEL,
    "model_config": _START_MODEL,
    "model_policy": _START_MODEL,
    "model_quota": _START_MODEL,
    "provider_billing": _START_MODEL,
    "budget_exceeded": crud.TURN_FAILURES["budget"],
}


def start_failure(db: Session, row: models.FlowConversation) -> str:
    """Say why a turn never started, in words the person can act on.

    Args:
        db: Session to read with.
        row: A conversation its owner is reading, whose run failed to start.

    Returns:
        A fixed sentence. The run's own error is never repeated.
    """
    from preloop.services.flow_failure_category import derive_failure_category

    run = crud.current_execution(db, row)
    if run is None:
        return START_FAILED
    if is_out_of_memory(run.error_message):
        return OUT_OF_MEMORY_TURN
    category = run.failure_category or derive_failure_category(
        status=run.status, error_message=run.error_message
    )
    return _START_FAILURES.get(category or "", START_FAILED)


def consumed_seconds(
    db: Session, conversation_id: UUID, current_execution_id: UUID | None = None
) -> int:
    """Charge startup, work and idle runtime across all prior containers."""
    import math

    total = 0.0
    for execution_id in crud.executions(db, conversation_id):
        if execution_id == current_execution_id:
            continue
        execution = crud_flow_execution.get(db, id=execution_id)
        if execution and execution.end_time and execution.start_time:
            total += max(
                0.0, (execution.end_time - execution.start_time).total_seconds()
            )
    return math.ceil(total)
