"""Permission-check endpoint for onboarded agents' native tool calls.

Onboarded agents call ``POST /api/v1/agents/permission-check`` (authenticated
with their managed-agent runtime bearer token) before executing a native tool.
The request is evaluated and, when human approval is required, routed through
the existing approval pipeline to mobile/watch; the endpoint blocks until a
decision (or timeout) and returns a simple allow/deny.
"""

import logging
import re
import shlex
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional, Sequence
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import (
    _authenticate_with_api_key,
    _managed_agent_for_api_key,
    _runtime_session_id_from_api_key,
)
from preloop.api.auth.key_scopes import (
    enforce_runtime_api_key_scope,
    is_read_only_review_api_key,
)
from preloop.api.loop_safety import run_db_off_loop
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_api_key,
    crud_extension_approval,
    crud_runtime_session,
)
from preloop.models.db.session import get_session_factory
from preloop.services import operator_notes
from preloop.services.agent_current_session import current_agent_session_id
from preloop.services import approval_edit
from preloop.services.agent_permission_service import (
    CLAUDE_CODE_PROMPTS_OLD_CLI_REASON,
    CLAUDE_CODE_PROMPTS_RELEASE_REASON,
    PermissionConfigTimeoutError,
    PromptAnsweredBy,
    is_claude_code_prompt,
    request_agent_permission,
)
from preloop.services.approval_outcome import ApprovalOutcome, read_approval_outcome
from preloop.services.flow_approval_policy import (
    FlowApprovalGrant,
    resolve_flow_grant,
    tool_call_within_policy,
)
from preloop.services.session_hook_events import (
    SESSION_END_HOOK_EVENTS,
    is_prompt_event,
    record_prompt,
    record_session_event,
)
from preloop.tools.native_defs import CODEX_EXEC_TOOLS
from preloop.utils.reserved_arguments import (
    reserved_argument_error,
    same_argument_name_error,
)

if TYPE_CHECKING:
    from preloop.services.fleet_work_refs import PushedRef

logger = logging.getLogger(__name__)

router = APIRouter()


@dataclass(frozen=True)
class PermissionIdentity:
    """Authenticated scalars safe to retain while awaiting a human decision."""

    account_id: str
    user_id: Optional[UUID]
    api_key_id: UUID
    managed_agent_id: Optional[UUID]
    runtime_session_id: Optional[UUID]
    managed_agent_name: str
    runtime_principal_type: Optional[str] = None
    runtime_principal_id: Optional[str] = None
    flow_id: Optional[UUID] = None
    #: Set only for an execution-scoped flow credential, i.e. an unattended
    #: run. Approval-required calls park this execution.
    flow_execution_id: Optional[UUID] = None

    @property
    def runner_join_actor(self) -> UUID:
        """Identity checked before a hook may join a runner-hosted session.

        A managed-agent credential has no human membership. Its agent id never
        matches a runner session's user, so the ownership guard refuses it
        instead of being skipped.
        """
        return self.user_id or self.managed_agent_id or self.api_key_id


def _flow_execution_id_from_context(context: dict) -> Optional[UUID]:
    """Return the execution id an execution-scoped flow token names."""
    if not context.get("flow_execution_id") or not context.get("flow_id"):
        return None
    try:
        return UUID(str(context.get("flow_execution_id")))
    except ValueError:
        return None


def _flow_id_from_context(context: dict) -> Optional[UUID]:
    """Return the flow id of an execution-scoped flow token, if valid."""
    if not context.get("flow_execution_id") or not context.get("flow_id"):
        return None
    try:
        return UUID(str(context.get("flow_id")))
    except ValueError:
        return None


def _resolve_permission_identity(
    token: str, *, allow_read_only_review: bool = False
) -> PermissionIdentity:
    """Authenticate in one worker-owned session, closed before approval waits."""
    with get_session_factory()() as db:
        return resolve_permission_identity_in_session(
            db, token, allow_read_only_review=allow_read_only_review
        )


def resolve_permission_identity_in_session(
    db: Session, token: str, *, allow_read_only_review: bool = False
) -> PermissionIdentity:
    """Resolve the identity ``permission-check`` grants a runtime credential.

    Shared by the endpoint and the hosted launch preflight, so a credential
    the native hook will present is judged by the same rules before the
    agent starts as on every hook call.

    Args:
        db: Database session the caller owns.
        token: Runtime API key the hook presents.
        allow_read_only_review: Accept an exactly bound read-only review key.

    Returns:
        The resolved permission identity.

    Raises:
        HTTPException: 401 or 403 when the credential is refused.
    """
    api_key = crud_api_key.get_by_key(db, key=token)
    restricted_review = allow_read_only_review and is_read_only_review_api_key(api_key)
    user = _authenticate_with_api_key(
        db,
        api_key,
        allow_managed_agent=True,
        allow_read_only_review=restricted_review,
    )
    if not restricted_review:
        enforce_runtime_api_key_scope(api_key)
    managed_agent = _managed_agent_for_api_key(db, api_key)
    runtime_session = None
    runtime_session_id = _runtime_session_id_from_api_key(api_key)
    if runtime_session_id is not None:
        runtime_session = crud_runtime_session.get_for_key_authentication(
            db,
            account_id=api_key.account_id,
            runtime_session_id=runtime_session_id,
        )
    context = api_key.context_data if isinstance(api_key.context_data, dict) else {}
    principal = context.get("runtime_principal")
    principal = principal if isinstance(principal, dict) else {}
    if managed_agent is None or context.get("flow_execution_id"):
        # Flow keys are ephemeral and account-scoped, and must name the
        # exact execution session they were issued for. Ordinary API keys
        # still cannot use this native approval endpoint.
        execution_id = context.get("flow_execution_id")
        if not (
            execution_id
            and runtime_session is not None
            and runtime_session.session_source_type == "flow_execution"
            and runtime_session.session_source_id == str(execution_id)
            and runtime_session.ended_at is None
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token is not bound to a managed agent or active flow execution",
                headers={"WWW-Authenticate": "Bearer"},
            )
    # Only permission-check and own-request expiry opt in. A review key
    # gains no general runtime access and still needs an exact live binding.
    if restricted_review and not (
        api_key.scopes == ["mcp:read"]
        and context.get("allowed_mcp_tools") == []
        and context.get("allowed_mcp_servers") == []
        and managed_agent is None
        and _flow_id_from_context(context) is not None
        and _flow_execution_id_from_context(context) is not None
        and principal.get("type") == "flow_execution"
        and principal.get("id") == str(context.get("flow_execution_id"))
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Read-only native permission credential binding is invalid",
        )
    return PermissionIdentity(
        account_id=str(api_key.account_id),
        user_id=user.id,
        api_key_id=api_key.id,
        managed_agent_id=managed_agent.id if managed_agent else None,
        runtime_session_id=runtime_session.id
        if runtime_session
        else runtime_session_id,
        flow_id=_flow_id_from_context(context),
        flow_execution_id=_flow_execution_id_from_context(context),
        runtime_principal_type=principal.get("type")
        or getattr(managed_agent, "session_source_type", None),
        runtime_principal_id=principal.get("id")
        or getattr(managed_agent, "session_source_id", None),
        managed_agent_name=(
            getattr(managed_agent, "display_name", None)
            or getattr(managed_agent, "name", None)
            or (runtime_session.runtime_principal_name if runtime_session else None)
            or "Agent"
        ),
    )


def _origin_matches_principal(
    session: models.RuntimeSession,
    principal_type: Optional[str],
    principal_id: Optional[str],
    gateway_source_id: Optional[str] = None,
) -> bool:
    """Reject another principal's row; legacy unbound rows remain compatible."""
    return (
        not session.runtime_principal_type
        or session.runtime_principal_type == principal_type
    ) and (
        not session.runtime_principal_id
        or session.runtime_principal_id in {principal_id, gateway_source_id}
    )


@dataclass(frozen=True)
class OriginSession:
    """The recorded session a hook call belongs to.

    ``hosted_runner`` is True when it is a runner-hosted session (#1482): the
    hook's approvals and notes then belong to that session itself.
    """

    runtime_session_id: str
    hosted_runner: bool = False


def _origin_runtime_session_id(
    identity: PermissionIdentity, source: Optional[str], session_id: str
) -> Optional[OriginSession]:
    """Link a hook session only to a recorded session in the caller's account."""
    from preloop.services.agent_session_lineage import runner_session_for_external

    source_type = {"codex_cli": "codex"}.get(source or "", source)
    with get_session_factory()() as db:
        # A runner-hosted harness (#1482) reports the id the runner minted;
        # its approvals and notes belong on the runner session itself.
        hosted = runner_session_for_external(
            db,
            account_id=identity.account_id,
            external_session_id=session_id,
            actor_user_id=identity.runner_join_actor,
        )
        if hosted is not None:
            return OriginSession(str(hosted.id), hosted_runner=True)
        principal_type = identity.runtime_principal_type
        principal_id = identity.runtime_principal_id
        if (not principal_type or not principal_id) and identity.runtime_session_id:
            base = crud_runtime_session.get_account_session(
                db,
                account_id=identity.account_id,
                runtime_session_id=identity.runtime_session_id,
            )
            if base is not None:
                principal_type = base.runtime_principal_type or base.session_source_type
                principal_id = base.runtime_principal_id or base.session_source_id
        # Gateway sessions use the authenticated durable principal plus run id.
        # A hook's declared source never substitutes for that trusted principal.
        if principal_type and principal_id:
            session = crud_runtime_session.get_by_source(
                db,
                account_id=identity.account_id,
                session_source_type=principal_type,
                session_source_id=f"{principal_id}:{session_id}",
            )
            if session is not None and _origin_matches_principal(
                session, principal_type, principal_id, f"{principal_id}:{session_id}"
            ):
                return OriginSession(str(session.id))
        # Usage importers and host observers record a bare native session id.
        if source_type:
            session = crud_runtime_session.get_by_source(
                db,
                account_id=identity.account_id,
                session_source_type=source_type,
                session_source_id=session_id,
            )
            if session is not None and _origin_matches_principal(
                session, principal_type, principal_id
            ):
                return OriginSession(str(session.id))
        return None


def _current_agent_session_id(identity: PermissionIdentity) -> Optional[UUID]:
    """Return the managed agent's current open session, account scoped.

    Never raises: without a session the check still decides the call, it is
    only unattributed, which is how it behaved before.
    """
    return current_agent_session_id(
        identity.account_id,
        identity.managed_agent_id,
        session_factory=get_session_factory(),
    )


def _records_native_tool_call(payload: "AgentPermissionCheckRequest") -> bool:
    """Whether this check is the one record of its tool call.

    Codex asks twice for an escalated call: a PreToolUse rules check and then
    a PermissionRequest. So does Claude Code when it raises its own prompt.
    The first already recorded the call; the approval the second raises is
    its own timeline item.
    """
    source = (payload.source or "").strip()
    if is_claude_code_prompt(source, payload.hook_event_name):
        return False
    return not (
        source == "codex_cli" and payload.evaluation_phase == "permission_request"
    )


def _native_tool_status(
    decision: str, approval_request_id: Optional[str], timed_out: bool
) -> str:
    """Name the outcome of a native permission check for the timeline."""
    if approval_request_id:
        if decision == "allow":
            return "approved"
        return "timed_out" if timed_out else "declined"
    return "allowed" if decision == "allow" else "denied"


def _native_command_name(arguments: dict[str, Any]) -> str | None:
    """Identify the executable for loop diagnostics without retaining arguments."""
    command = arguments.get("command") or arguments.get("cmd")
    if not isinstance(command, str):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    for word in words:
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", word):
            continue
        name = word.rsplit("/", 1)[-1]
        return name if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name) else None
    return None


def _record_native_tool_call(
    identity: PermissionIdentity,
    *,
    runtime_session_id: Any,
    payload: "AgentPermissionCheckRequest",
    decision: str,
    reason: Optional[str],
    approval_request_id: Optional[str],
    timed_out: bool,
    elapsed_ms: int,
    call_id: Optional[str] = None,
    origin_id: str | None = None,
) -> None:
    """Put one native tool call on its session timeline and live stream (#1149).

    MCP calls through Preloop were already recorded and broadcast; a native
    call decided by a hook was neither, so a watcher saw approvals but not
    the calls around them. The row has the same shape as an MCP tool call:
    tool name, outcome, and an arguments summary of key names and sizes only,
    never the values. A bounded executable name identifies repeated commands;
    command arguments and paths are not retained. The live event is the
    ``runtime_session_updated`` event
    MCP calls already emit, with the decision fields added.

    Never raises: the decision has been made and must reach the agent.
    """
    from preloop.models.crud import crud_runtime_session_activity
    from preloop.services.account_realtime import (
        ACCOUNT_TOPIC_RUNTIME_SESSIONS,
        build_account_event,
        emit_account_event,
    )
    from preloop.services.agent_permission_service import names_preloop_server
    from preloop.services.approval_attribution import call_digest
    from preloop.services.dynamic_fastmcp import (
        _bounded_summary,
        _hash_arguments,
        _summarize_arguments,
    )

    arguments = dict(payload.tool_input or {})
    source = (payload.source or "").strip() or "native"
    status_label = _native_tool_status(decision, approval_request_id, timed_out)
    metadata: dict[str, Any] = {
        "origin": "native_hook",
        "source": source,
        "decision": decision,
        "evaluation_phase": payload.evaluation_phase,
        "duration_ms": elapsed_ms,
        "arguments_summary": _summarize_arguments(arguments),
        "arguments_hash": _hash_arguments(arguments),
    }
    if call_id:
        metadata["call_id"] = call_id
    if identity.managed_agent_id:
        # Lets the firewall find the session of a call it is about to decide.
        metadata["managed_agent_id"] = str(identity.managed_agent_id)
        if names_preloop_server(payload.tool_name or ""):
            metadata["call_digest"] = call_digest(identity.account_id, arguments)
            if (
                origin_id
                and payload.mcp_tool_use_id
                and source == "claude_code"
                and payload.hook_event_name == "PreToolUse"
                and decision == "allow"
                and not identity.flow_execution_id
            ):
                metadata["mcp_tool_use_id"] = payload.mcp_tool_use_id
    command_name = _native_command_name(arguments)
    if command_name:
        from preloop.services.sensitive_data.storage import (
            StorageScope,
            apply_storage_redaction,
        )
        from preloop.utils.secret_scrubbing import scrub_secrets

        metadata["command_name"] = apply_storage_redaction(
            identity.account_id,
            scrub_secrets(command_name),
            scope=StorageScope(
                target="tool.args",
                tool_name=payload.tool_name,
                server_name=source,
                managed_agent_id=str(identity.managed_agent_id)
                if identity.managed_agent_id
                else None,
            ),
        )
    if approval_request_id:
        metadata["approval_request_id"] = approval_request_id
    work_ref = _native_work_ref(payload)
    if work_ref is not None:
        metadata["work_ref"] = work_ref
    try:
        with get_session_factory()() as db:
            activity = crud_runtime_session_activity.log_tool_call(
                db,
                account_id=identity.account_id,
                runtime_session_id=runtime_session_id,
                # Execution metrics and loop detection read this binding,
                # not the session id. Use authenticated identity only.
                flow_execution_id=identity.flow_execution_id,
                api_key_id=identity.api_key_id,
                server_name=source,
                tool_name=(payload.tool_name or "")[:255] or None,
                status=status_label,
                summary=_bounded_summary(reason),
                metadata=metadata,
            )
            timestamp = activity.timestamp.isoformat() if activity.timestamp else None
            activity_id = str(activity.id)
            push = _native_push(payload)
            if (
                push is not None
                and identity.flow_execution_id is None
                and status_label in {"allowed", "approved"}
            ):
                from preloop.services.pushed_branches import record_push

                record_push(
                    db,
                    account_id=activity.account_id,
                    runtime_session_id=activity.runtime_session_id,
                    activity_id=activity.id,
                    push=push,
                )
    except Exception:
        logger.warning("Recording the native tool call failed")
        return
    emit_account_event(
        build_account_event(
            account_id=identity.account_id,
            topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
            event_type="runtime_session_updated",
            payload={
                "runtime_session_id": str(runtime_session_id),
                "runtime_principal_type": identity.runtime_principal_type,
                "runtime_principal_id": identity.runtime_principal_id,
                "runtime_principal_name": identity.managed_agent_name,
                "last_activity_at": timestamp,
                "activity_id": activity_id,
                "managed_agent_id": str(identity.managed_agent_id)
                if identity.managed_agent_id
                else None,
                "flow_id": str(identity.flow_id) if identity.flow_id else None,
                "activity_type": "tool_call",
                "tool_name": payload.tool_name,
                "server_name": source,
                "status": status_label,
                "summary": _bounded_summary(reason),
                "metadata": metadata,
            },
            runtime_session_id=str(runtime_session_id),
        )
    )
    if work_ref is not None and status_label in {"allowed", "approved"}:
        from preloop.services.fleet_code_activity import emit_code_tool_event

        # Recorded at PreToolUse: the command was allowed, not yet observed
        # to succeed (no PostToolUse hook reaches this endpoint).
        emit_code_tool_event(
            account_id=identity.account_id,
            tool_name=payload.tool_name,
            metadata=metadata,
            managed_agent_id=identity.managed_agent_id,
            flow_id=identity.flow_id,
            runtime_session_id=runtime_session_id,
            timestamp=timestamp,
        )


#: Native tools whose input is a shell command line.
SHELL_TOOL_NAMES = frozenset(
    {
        "bash",
        "shell",
        "run_shell_command",
        "run_terminal_cmd",
        "execute_command",
        *CODEX_EXEC_TOOLS,
        "terminal",
        "local_shell",
    }
)


def _shell_input(payload: "AgentPermissionCheckRequest") -> Any:
    """Prefer the native command field in both work attribution and denial audits."""
    inputs = payload.tool_input or {}
    if payload.tool_name.strip().lower() in CODEX_EXEC_TOOLS:
        return inputs.get("cmd") or inputs.get("command")
    return inputs.get("command") or inputs.get("cmd")


def _native_work_ref(
    payload: "AgentPermissionCheckRequest",
) -> Optional[dict[str, Any]]:
    """Classify a ``gh``/``glab`` command in a native shell tool call.

    Only the parsed verb, object reference and repository are returned; the
    command line itself is never kept. Never raises.
    """
    from preloop.services.fleet_work_refs import classify_shell_command

    remote = payload.repository.remote if payload.repository is not None else None
    return classify_shell_command(_shell_command(payload), remote=remote)


def _shell_command(payload: "AgentPermissionCheckRequest") -> Any:
    """Command line of a native shell call, None for any other tool."""
    if (payload.tool_name or "").strip().lower() not in SHELL_TOOL_NAMES:
        return None
    command = _shell_input(payload)
    if isinstance(command, list):
        command = " ".join(str(part) for part in command)
    return command


def _native_push(payload: "AgentPermissionCheckRequest") -> Optional["PushedRef"]:
    """The branch a native ``git push`` publishes. Never raises."""
    from preloop.services.fleet_work_refs import classify_push

    repository = payload.repository
    if repository is None:
        return None
    root = repository.toplevel
    nested = f"{root}/{repository.relative_path}" if repository.relative_path else None
    return classify_push(
        _shell_command(payload),
        remote=repository.remote,
        current_branch=payload.git_branch,
        directories=(payload.cwd, root, nested if root else None),
    )


#: Longest working directory stored on a session; matches the column.
MAX_SESSION_CWD_CHARS = 1024


def _record_session_cwd(
    identity: PermissionIdentity, runtime_session_id: Any, cwd: str
) -> None:
    """Remember the working directory the hook reported for its session.

    The session list uses it to label sessions that have no title yet, so two
    runs started in the same second can be told apart (#1148). One guarded
    UPDATE: it writes only when the value changed, is bounded to the caller's
    account, and never raises, because a label must not turn a permission
    check into a denied tool call.
    """
    value = cwd.strip()[:MAX_SESSION_CWD_CHARS]
    if not value:
        return
    try:
        with get_session_factory()() as db:
            db.query(models.RuntimeSession).filter(
                models.RuntimeSession.id == runtime_session_id,
                models.RuntimeSession.account_id == identity.account_id,
                models.RuntimeSession.cwd.is_distinct_from(value),
                # A runner session shows its workspace label, never the host
                # path the runner's harness reports (#1482).
                models.RuntimeSession.session_source_type != "runner_session",
            ).update({models.RuntimeSession.cwd: value}, synchronize_session=False)
            db.commit()
    except Exception:
        logger.warning("Recording the session cwd failed")


def _claim_operator_note(
    identity: PermissionIdentity,
    origin_session_id: Optional[str] = None,
    *,
    defer_delivery: bool = False,
    hosted_origin: bool = False,
    host_execution_id: Optional[UUID] = None,
) -> Optional[str]:
    """Claim this session's pending operator notes for the hook channel.

    The hook's own conversation can be recorded as a session of its own (the
    origin session, from the hook's ``session_id``), and that is the session
    an operator finds in ``preloop sessions list`` and attaches to. A resolved
    origin owns the claim; only an unresolved origin uses the credential's
    session binding. A native conversation never claims another session's notes.

    Never raises: a note is a bonus on this route, and a store problem must
    not turn a permission check into a denied tool call.
    """
    execution_id = host_execution_id
    if (
        identity.flow_execution_id is not None
        and identity.runtime_principal_type == "flow_execution"
        and identity.runtime_principal_id == str(identity.flow_execution_id)
    ):
        execution_id = identity.flow_execution_id
    if (
        identity.managed_agent_id is None
        and execution_id is None
        and not (hosted_origin and origin_session_id)
    ):
        # A runner-hosted session has no managed agent; its notes are
        # addressed to the session and still reach the hook (#1482).
        return None
    # A known native conversation owns its claims. The bearer binding may be
    # a separate enrollment identity, or another session the token outlived.
    session_ids: list[Optional[str]] = [
        origin_session_id
        or (str(identity.runtime_session_id) if identity.runtime_session_id else None)
    ]
    # Claim only the authoritative scope. A storage failure leaves the
    # permission decision intact and must not trigger a broader-scope fallback.
    notes: list[Any] = []
    for session_id in session_ids:
        try:
            with get_session_factory()() as db:
                claimed = operator_notes.claim_pending_notes(
                    db,
                    account_id=identity.account_id,
                    managed_agent_id=(
                        str(identity.managed_agent_id)
                        if identity.managed_agent_id
                        else None
                    ),
                    runtime_session_id=session_id,
                    channel=operator_notes.CHANNEL_HOOK,
                    defer_delivery=defer_delivery,
                    event=operator_notes.EVENT_PRE_TOOL_USE,
                    **(
                        {"flow_execution_id": str(execution_id)}
                        if execution_id is not None and not defer_delivery
                        else {}
                    ),
                )
                if claimed:
                    # Rendered while the session is open; the rows expire
                    # on close.
                    notes.append(operator_notes.render_notes_block(claimed))
        except Exception:
            logger.warning("Operator note claim failed on permission check")
    return "\n".join(notes) if notes else None


def _permission_check_base_url() -> str:
    """Resolve the public Preloop base URL used in approval notifications."""
    base_url = (settings.preloop_url or "").strip().rstrip("/")
    if not base_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="PRELOOP_URL is not configured",
        )
    return base_url


class AgentPermissionRepository(BaseModel):
    """Trusted hook observation of the repository a native call ran in.

    The hook resolves its own ``cwd`` against git and sends the result; the
    caller-supplied tool arguments are never used, so an MCP tool cannot
    spoof the repository. Extra keys are forbidden and every string is
    bounded: the object travels into approval ``tool_args`` and onto the
    session timeline, and this is untrusted network input.
    """

    model_config = ConfigDict(extra="forbid")

    remote: str = Field(
        "",
        max_length=512,
        description=(
            "Normalized 'host/owner/repo' with credentials stripped; empty "
            "when the work tree has no origin remote."
        ),
    )
    toplevel: Optional[str] = Field(
        None, max_length=512, description="Absolute work-tree root."
    )
    relative_path: Optional[str] = Field(
        None, max_length=512, description="cwd relative to the work-tree root."
    )
    source: Optional[str] = Field(
        None,
        max_length=512,
        description="How the identity was observed, e.g. 'hook_cwd'.",
    )
    no_remote: bool = Field(
        False,
        description=(
            "True when the work tree has no origin, or the origin is not a "
            "host/owner/repo identity (a local path or file:// remote)."
        ),
    )

    @field_validator("remote", "toplevel", "relative_path", "source")
    @classmethod
    def _at_most_512_bytes(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and len(value.encode("utf-8")) > 512:
            raise ValueError("must be at most 512 bytes")
        return value


class AgentPermissionCheckRequest(BaseModel):
    """A native tool-call permission check from an onboarded agent."""

    mcp_tool_use_id: str | None = Field(None, max_length=200)
    hook_wait_seconds: int | None = Field(
        None,
        ge=1,
        le=86400,
        description="Remaining native hook wait, excluding HTTP headroom. Does not set the answer deadline.",
    )
    tool_name: str = Field(..., description="Native tool name, e.g. 'Bash'")
    tool_origin: Optional[Literal["native", "mcp"]] = Field(
        None, description="Tool origin observed by the harness hook."
    )
    tool_input: Dict[str, Any] = Field(
        default_factory=dict, description="Tool arguments (stored as tool_args)"
    )
    source: Optional[str] = Field(
        None,
        description=(
            "Originating agent adapter: 'claude_code', 'codex_cli', 'cursor', "
            "'opencode', 'openclaw', 'hermes', 'pi', or 'deepseek'. Stored as the "
            "'_preloop_source' marker inside tool_args so approver surfaces "
            "can label the requester."
        ),
    )
    hook_event_name: Optional[str] = Field(
        None,
        max_length=64,
        description="Harness event that will carry the response, used for delivery receipts.",
    )
    session_id: Optional[str] = Field(
        None, max_length=255, description="Originating agent session id"
    )
    model: Optional[str] = Field(
        None, max_length=255, description="Originating turn model observed by the hook"
    )
    cwd: Optional[str] = Field(None, description="Working directory")
    flow_execution_id: Optional[str] = Field(
        None,
        max_length=64,
        description=(
            "Persistent flow execution the session runs for, from "
            "PRELOOP_FLOW_EXECUTION_ID. Lets that flow's auto-approval rule "
            "apply to this session only."
        ),
    )
    repository: Optional[AgentPermissionRepository] = Field(
        None,
        description=(
            "Trusted repository identity the hook observed from its cwd. "
            "Stored as the '_preloop_repository' marker inside tool_args, next "
            "to '_preloop_source', so approvals and the session timeline can "
            "label which repository the call ran in."
        ),
    )
    git_branch: Optional[str] = Field(
        None,
        description=(
            "Branch checked out in the hook's cwd, sent with a git push so a "
            "push that names no branch can be linked to its pull request."
        ),
    )
    agent_reasoning: Optional[str] = Field(
        None, description="Why the agent wants this call (shown to the approver)"
    )
    client_decision: Optional[str] = Field(
        None,
        description=(
            "What the client's own policy decided: 'allow' | 'deny' | 'ask'. "
            "Absent/'ask' escalates to a human approver."
        ),
    )

    approval_request_id: Optional[UUID] = Field(
        None,
        description=(
            "Id the hook proposes for an approval this call may create, so it "
            "can end its wait through POST /approvals/{id}/expire when "
            "its own deadline passes. Ignored when the id is taken."
        ),
    )

    extension_content_hash: Optional[str] = Field(
        None,
        pattern=r"^sha256:[0-9a-f]{64}$",
        description=(
            "Content hash of the skill, command or subagent the call "
            "invokes, computed by the hook exactly as inventory hashes it. "
            "With runtime denial on, an Approved definition whose hash is not "
            "pinned is denied."
        ),
    )

    extension_content_status: Optional[Literal["too_large", "unreadable"]] = Field(
        None,
        description=(
            "Why the hook found the invoked definition but could not hash it. "
            "An Approved definition with pinned content is then denied."
        ),
    )

    extension_content_kind: Optional[Literal["skill", "command", "subagent"]] = Field(
        None,
        description=(
            "Kind of the definition the hook resolved and hashed. A skill and "
            "a command can share a name; only this kind's pins are compared."
        ),
    )

    accepts_prompt_answers: bool = Field(
        False,
        description=(
            "The hook reads prompt_answered_by, so a setting may answer Claude "
            "Code's own prompt without a person. Without it such a call is left "
            "to the terminal prompt."
        ),
    )

    accepts_local_prompt: bool = Field(
        False,
        description=(
            "A person sits at the agent and the hook reads ask_locally: it can "
            "put a call nobody answered in Preloop to the agent's own "
            "permission prompt. Never sent by a headless or flow run."
        ),
    )

    accepts_updated_input: bool = Field(
        False,
        description=(
            "The hook reads updated_input and can make the agent run this very "
            "call with it. Without it nobody can correct the call in Preloop."
        ),
    )

    evaluation_phase: Literal["permission_request", "pre_tool_use"] = Field(
        "permission_request",
        description=(
            "'pre_tool_use' checks central native rules without assuming a host "
            "permission decision: no matching rule continues without automatic "
            "human escalation. 'permission_request' retains normal remote "
            "escalation. A pre-tool allow never grants the host's permission."
        ),
    )


class AgentPermissionCheckResponse(BaseModel):
    """Allow/deny decision for the agent's native tool call."""

    native_hook_released: bool = Field(
        default=False,
        description=(
            "Defer to host permissions: an operator released this local hook, "
            "or no approval route exists for an escalated call."
        ),
    )
    decision: str = Field(..., description="'allow' or 'deny'")
    reason: str = ""
    reason_code: str | None = Field(default=None, exclude_if=lambda code: code is None)
    request_id: Optional[str] = None
    operator_note: Optional[str] = Field(
        default=None,
        description=(
            "A pending operator note, rendered for the model, to surface as "
            "additional context alongside this decision. Null when there is "
            "none, which is almost always: the PreToolUse call the agent was "
            "making anyway carries the note, so a note costs no extra round "
            "trip and no note costs nothing at all."
        ),
    )
    decided_by: Optional[str] = Field(
        default=None,
        description=(
            "Approval attribution shown by the hook. A person's display label "
            "(full name, username, or email), 'AI review', or 'policy' for an "
            "automatic policy approval. "
            "Null when the call had no approval record or the request expired."
        ),
    )
    approval_outcome: ApprovalOutcome | None = Field(
        default=None, exclude_if=lambda outcome: outcome is None
    )
    prompt_answered_by: PromptAnsweredBy | None = Field(
        default=None,
        exclude_if=lambda by: by is None,
        description=(
            "Set when the claude_code_prompts setting answered Claude Code's own "
            "prompt without a person: 'rule' (an allow rule a person wrote), "
            "'ai_review' (the approval route's AI approved) or 'auto_approve'. "
            "The hook passes on such an allow only when this is set."
        ),
    )
    updated_input: Optional[Dict[str, Any]] = Field(
        default=None,
        exclude_if=lambda changed: changed is None,
        description=(
            "The complete tool input to run instead of the reported one: a "
            "person corrected the call before approving it. Only sent on an "
            "'allow' to a hook with accepts_updated_input. The reported input "
            "was not approved."
        ),
    )
    argument_changes_note: Optional[str] = Field(
        default=None,
        exclude_if=lambda note: note is None,
        description="What the person changed, in words for the agent.",
    )
    timed_out: bool = Field(
        default=False,
        description=(
            "True when the deny is only the expiry of an unanswered approval "
            "request, not a human decision. It remains a denial; adapters must "
            "not replace required central approval with a local prompt."
        ),
    )
    ask_locally: bool = Field(
        default=False,
        exclude_if=lambda asked: not asked,
        description=(
            "Only with timed_out: nobody answered in Preloop and the account "
            "never chose what silence means, so the agent's own permission "
            "prompt decides. The decision stays 'deny' for a hook that cannot "
            "ask."
        ),
    )
    review_url: Optional[str] = Field(
        default=None,
        exclude_if=lambda url: url is None,
        description=(
            "Console page where an administrator reviews the extension that "
            "denied this call. Set only for extension denials, which create no "
            "approval request."
        ),
    )
    parked: bool = Field(
        default=False,
        description=(
            "True when the call needed a human and the unattended flow "
            "execution behind this credential is being paused on approval "
            "request_id. The decision is 'deny': the command must not run. "
            "The run resumes on approval and fails closed on refusal or expiry."
        ),
    )


def _audit_permission_denial(
    token: str,
    tool_name: str,
    reason_code: str,
    rule_message: str | None = None,
    command: str | None = None,
    approval_id: str | None = None,
) -> None:
    """Recover stored attribution even when authentication refused the key."""
    from preloop.services.denial_audit import write_denial

    with get_session_factory()() as db:
        key = crud_api_key.get_by_key(db, key=token, include_restricted=True)
        if key is None:
            # Unknown credentials have no trustworthy tenant or principal.
            # Never use request-supplied account/session ids for attribution.
            logger.info("Unattributed permission credential refused")
            return
        context = key.context_data if isinstance(key.context_data, dict) else {}
        principal = context.get("runtime_principal")
        principal = principal if isinstance(principal, dict) else {}
        principal_id = key.id
        principal_type = "api_key"
        try:
            if principal.get("type") in {"managed_agent", "flow_execution"}:
                principal_id = UUID(str(principal.get("id")))
                principal_type = principal["type"]
        except ValueError:
            pass
        try:
            agent = _managed_agent_for_api_key(db, key)
        except HTTPException:
            agent = None  # Invalid session bindings still have a stored key identity.
        if agent is not None:
            principal_id, principal_type = agent.id, "managed_agent"
        write_denial(
            db,
            account_id=key.account_id,
            principal_id=principal_id,
            principal_type=principal_type,
            user_id=key.user_id,
            principal_name=agent.display_name if agent else None,
            action="agent_permission_denied",
            target=tool_name.replace(token, "[REDACTED]") if token else tool_name,
            reason_code=reason_code,
            approval_id=approval_id,
            command=command.replace(token, "[REDACTED]")
            if command and token
            else command,
            rule_message=rule_message.replace(token, "[REDACTED]")
            if rule_message and token
            else rule_message,
        )


@router.post(
    "/agents/permission-check",
    response_model=AgentPermissionCheckResponse,
    tags=["Agent Permissions"],
)
async def agent_permission_check(
    payload: AgentPermissionCheckRequest,
    authorization: Optional[str] = Header(None),
    request: Request = None,  # type: ignore[assignment]
) -> AgentPermissionCheckResponse:
    """Decide whether an onboarded agent's native tool call may proceed."""
    from preloop.services.denial_audit import reason_for_detail

    token = (
        authorization.split(" ", 1)[1].strip()
        if authorization and authorization.lower().startswith("bearer ")
        else ""
    )
    try:
        result = await _agent_permission_check(payload, authorization, request)
    except PermissionConfigTimeoutError:
        logger.warning("Permission check tool configuration lookup timed out")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Permission check temporarily unavailable",
            headers={"Retry-After": "1"},
        ) from None
    except HTTPException as exc:
        if exc.status_code in {401, 403}:
            code = reason_for_detail(exc.detail, "permission_auth_denied")
            await _audit_permission_denial_safely(token, payload.tool_name, code)
        raise
    if result.decision == "deny":
        fallback = (
            "approval_pending"
            if result.parked
            else "approval_not_answered"
            if result.timed_out
            and is_claude_code_prompt(payload.source, payload.hook_event_name)
            else "approval_handed_back"
            if result.ask_locally
            else "approval_expired"
            if result.timed_out
            else "approval_denied"
            if result.request_id
            else "permission_denied"
        )
        code = (
            fallback
            if result.request_id or result.timed_out or result.parked
            else reason_for_detail(result.reason, fallback)
        )
        tool = payload.tool_name.strip().lower()
        command = (
            _shell_input(payload)
            if tool in {"bash", "shell", *CODEX_EXEC_TOOLS}
            else None
        )
        await _audit_permission_denial_safely(
            token,
            payload.tool_name,
            code,
            approval_id=result.request_id,
            rule_message=result.reason if code == "permission_denied" else None,
            command=command if isinstance(command, str) else None,
        )
    return result


async def _audit_permission_denial_safely(
    token: str,
    tool_name: str,
    reason_code: str,
    rule_message: str | None = None,
    command: str | None = None,
    approval_id: str | None = None,
) -> None:
    """Keep an audit outage from replacing the original permission decision."""
    try:
        await run_db_off_loop(
            lambda: _audit_permission_denial(
                token,
                tool_name,
                reason_code,
                approval_id=approval_id,
                rule_message=rule_message,
                command=command if isinstance(command, str) else None,
            )
        )
    except Exception as exc:
        logger.warning("Permission denial audit unavailable: %s", type(exc).__name__)


def _native_hook_lifecycle(token: str) -> str | None:
    """Read only the operator's hook instruction, even after key revocation.

    This grants no remote access. Unknown, independently revoked and flow
    credentials still take the normal authentication path and fail closed.
    """
    with get_session_factory()() as db:
        key = crud_api_key.get_by_key(db, key=token)
        if key is None:
            return None
        context = key.context_data if isinstance(key.context_data, dict) else {}
        if not context.get("managed_agent_id") or context.get("flow_execution_id"):
            return None
        action = context.get("native_hook_lifecycle")
        return (
            action
            if action in ("suspended", "decommissioned", "removed", "block")
            else None
        )


def extension_review_url(base_url: str, decision: Any) -> str:
    """Console page of the extension behind a runtime denial.

    Args:
        base_url: Public Preloop URL without a trailing slash.
        decision: The approval row that denied the call.

    Returns:
        The absolute URL of the extension's Compliance page.
    """
    from preloop.services.extension_runtime_deny import discovery_url, review_url

    link = discovery_url if getattr(decision, "discovery_review", False) else review_url
    return link(
        base_url, decision.agent_kind, decision.extension_kind, decision.extension_id
    )


def _unapproved_extension_reason(
    account_id: UUID,
    source: Optional[str],
    tool_name: str,
    tool_input: Dict[str, Any],
    content_hash: Optional[str] = None,
    content_status: Optional[str] = None,
    content_kind: Optional[str] = None,
) -> Optional[tuple[str, Any]]:
    """Deny an Unapproved or changed extension when the account asks.

    Covers Skill calls and typed commands (skills and commands), Agent calls
    (custom subagents) and MCP calls. An Approved definition with pinned content
    is denied when the device's hash is not one of the pins.

    Args:
        account_id: Caller's account.
        source: Hook adapter, e.g. ``claude_code`` or ``codex_cli``.
        tool_name: Native tool name.
        tool_input: Native tool arguments.
        content_hash: Device hash of the invoked definition, when known.
        content_status: Why a definition the device found has no hash.
        content_kind: Kind of the definition the device hashed.

    Returns:
        The denial reason and the decision row behind it, or None to continue
        with normal policy.
    """
    from preloop.models.crud import extension_enforcement_policy as policies
    from preloop.schemas.extension_policy import EnforcementOptions
    from preloop.services.agent_device_resolution import agent_kind_for_harness
    from preloop.services.extension_runtime_deny import call_target, denial

    target = call_target(
        tool_name, tool_input, content_hash, content_status, content_kind
    )
    if target is None:
        return None
    with get_session_factory()() as db:
        row = policies.get(db, account_id=account_id, agent_kind="claude_code")
        options = EnforcementOptions.model_validate(row.options if row else {})
        harness = (source or "claude_code").strip() or "claude_code"
        kinds = {harness, agent_kind_for_harness(harness)}
        if "claude_code" in kinds:
            from preloop.models.crud import discovery_rule
            from preloop.services.extension_runtime_deny import undecided_reason

            for review in discovery_rule.refusals(
                db, account_id, name=target.extension_id
            ):
                if review.kind in target.kinds and (
                    not target.content_kind or target.content_kind == review.kind
                ):
                    if target.content_hash and target.content_hash != review.facts.get(
                        "content_hash"
                    ):
                        continue
                    reason = (
                        "Not approved for this account"
                        if review.state == "decided"
                        else undecided_reason(review.kind, review.subject)
                    )
                    return reason, SimpleNamespace(
                        agent_kind=review.agent_kind,
                        extension_kind=review.kind,
                        extension_id=review.subject,
                        discovery_review=True,
                    )
        if not options.deny_unapproved_at_runtime:
            return None
        decisions = crud_extension_approval.list_all(db, account_id=account_id)
        if target.content_hash or target.content_status:
            decisions = _with_pins(db, target, kinds, decisions)
        return denial(target, kinds, decisions)


def _with_pins(
    db: Session, target: Any, kinds: set[str], decisions: Sequence[Any]
) -> List[Any]:
    """Attach pinned hashes to the approved decisions for the call's target."""
    matching = [
        row
        for row in decisions
        if row.approval_state == "approved"
        and row.agent_kind in kinds
        and row.extension_kind in target.kinds
        and row.extension_id == target.extension_id
    ]
    if not matching:
        return list(decisions)
    pins = crud_extension_approval.pins_for(db, approval_ids=[r.id for r in matching])
    pinned = {
        row.id: SimpleNamespace(
            agent_kind=row.agent_kind,
            extension_kind=row.extension_kind,
            extension_id=row.extension_id,
            approval_state=row.approval_state,
            content_scope=row.content_scope,
            pinned_hashes=frozenset(
                pin["content_hash"] for pin in pins.get(row.id, [])
            ),
        )
        for row in matching
    }
    return [pinned.get(row.id, row) for row in decisions]


def _self_answer_denial(
    identity: PermissionIdentity, tool_name: str, tool_input: Any
) -> Optional[AgentPermissionCheckResponse]:
    """Deny an agent answering a human item itself (human items accounts).

    Pattern based and best effort (see ``human_items.self_answer_violation``):
    it stops the direct forms, a shell command or a web fetch, not every
    obfuscation. The server-side rules on the item routes do not rely on it.
    """
    from preloop.services import human_items

    if not human_items.self_answer_violation(tool_name, tool_input):
        return None
    if not human_items.human_items_enabled(
        human_items.account_meta(identity.account_id)
    ):
        return None
    return AgentPermissionCheckResponse(
        decision="deny", reason=human_items.SELF_ANSWER_DENIAL
    )


async def _agent_permission_check(
    payload: AgentPermissionCheckRequest,
    authorization: Optional[str],
    request: Request | None = None,
) -> AgentPermissionCheckResponse:
    """Authenticate and evaluate a native call; the public wrapper audits refusals."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()

    # Authenticate normally first. Only an explicit lifecycle instruction may
    # release the local hook after authentication refuses its retired key.
    try:
        identity = await run_db_off_loop(
            lambda: _resolve_permission_identity(token, allow_read_only_review=True)
        )
    except HTTPException:
        lifecycle = await run_db_off_loop(lambda: _native_hook_lifecycle(token))
        if not lifecycle:
            raise
        if (
            lifecycle == "block"
            or (payload.client_decision or "").strip().lower() == "deny"
        ):
            return AgentPermissionCheckResponse(
                decision="deny",
                reason=(
                    "This agent is suspended with native tools blocked. "
                    "Ask an administrator to resume it in Preloop."
                ),
            )
        return AgentPermissionCheckResponse(
            decision="allow",
            native_hook_released=True,
            # The CLI shows this notice once per session instead of per call.
            reason_code="agent_lifecycle_released",
            reason=(
                f"This agent is {lifecycle} in Preloop; "
                "its local approval gate is released. "
                "Run `preloop agents offboard <agent>` to restore your configuration. "
                "A suspended agent's gate resumes when an administrator resumes it."
            ),
        )

    if identity.runtime_session_id is None and identity.managed_agent_id is not None:
        # A durable hook credential names the agent but no session. Without a
        # session, a note sent to the agent's session is never claimed here,
        # an approval is unattributed and the call is invisible to anyone
        # watching the session. Use the agent's current open session, the
        # same one ``notes send --agent`` resolves to.
        agent_session_id = await run_db_off_loop(
            lambda: _current_agent_session_id(identity)
        )
        if agent_session_id is not None:
            identity = replace(identity, runtime_session_id=agent_session_id)
    from preloop.services.human_items import self_answer_violation

    # Pattern first, in memory: the account read only happens for a match.
    if self_answer_violation(payload.tool_name, payload.tool_input):
        denial = await run_db_off_loop(
            lambda: _self_answer_denial(identity, payload.tool_name, payload.tool_input)
        )
        if denial is not None:
            return denial
    started = time.monotonic()

    # The harness runs the tool with the input it reported, so an argument no
    # approver would see cannot be dropped or renamed here: the call is
    # refused. Only the validated ``source``/``repository`` fields may set the
    # trust markers, so an argument cannot spoof the adapter or repository.
    if reserved := reserved_argument_error(payload.tool_input):
        return AgentPermissionCheckResponse(
            decision="deny", reason=reserved, reason_code="reserved_argument"
        )
    if same_name := same_argument_name_error(payload.tool_input):
        return AgentPermissionCheckResponse(
            decision="deny", reason=same_name, reason_code="same_argument_name"
        )
    tool_input = dict(payload.tool_input or {})
    server_args: Dict[str, Any] = {}
    if payload.session_id or payload.model:
        server_args["_preloop_origin"] = {
            "session_id": (payload.session_id or "").strip() or None,
            "model": (payload.model or "").strip() or None,
        }
    origin_id: Optional[str] = None
    hosted_origin = False
    if payload.session_id and payload.session_id.strip():
        origin = await run_db_off_loop(
            lambda: _origin_runtime_session_id(
                identity, payload.source, payload.session_id.strip()
            )
        )
        if origin is not None:
            origin_id = origin.runtime_session_id
            hosted_origin = origin.hosted_runner
        if origin_id:
            server_args["_preloop_origin"]["runtime_session_id"] = origin_id
    if payload.cwd:
        # ``cwd`` holds the session's directory, which rules read. A tool with
        # an argument of that name keeps its value under a name of its own.
        if "cwd" in tool_input and tool_input["cwd"] != payload.cwd:
            own = "tool_cwd"
            while own in tool_input:
                own = f"{own}_"
            tool_input[own] = tool_input["cwd"]
        tool_input["cwd"] = payload.cwd
        cwd_session_id = origin_id or identity.runtime_session_id
        if cwd_session_id is not None:
            await run_db_off_loop(
                lambda: _record_session_cwd(identity, cwd_session_id, payload.cwd)
            )
    # The approval model intentionally has no adapter column. Preserve the
    # non-sensitive origin alongside the native tool input so approver
    # surfaces can distinguish the adapter without a schema migration.
    if payload.source and payload.source.strip():
        server_args["_preloop_source"] = payload.source.strip()
    # Repository identity rides the same way as the source marker. Only the
    # fields the hook actually set are stored, so an absent remote stays
    # absent instead of materializing as an empty string.
    if payload.repository is not None:
        server_args["_preloop_repository"] = payload.repository.model_dump(
            exclude_unset=True, exclude_none=True
        )
    tool_input.update(server_args)

    host_execution_id = None
    if (
        payload.flow_execution_id
        and identity.managed_agent_id is not None
        and identity.flow_execution_id is None
    ):
        # A host-profile flow run: the operator's onboarded hook reports the
        # execution it runs for. Once verified, the approval belongs to that
        # execution and parks it instead of denying while the run goes on.
        from preloop.services import native_flow_park

        linked = await run_db_off_loop(
            lambda: native_flow_park.verified_host_execution(
                account_id=identity.account_id,
                user_id=identity.user_id,
                execution_id=payload.flow_execution_id,
                managed_agent_id=identity.managed_agent_id,
            )
        )
        if linked is not None:
            host_execution_id = linked["execution_id"]
            identity = replace(
                identity,
                flow_id=linked["flow_id"],
                flow_execution_id=linked["execution_id"],
            )

    flow_policy_label: Optional[str] = None
    if (
        payload.flow_execution_id
        and identity.managed_agent_id is not None
        and payload.session_id
        and payload.session_id.strip()
    ):
        grant = await run_db_off_loop(lambda: _flow_approval_grant(identity, payload))
        if grant is not None:
            # The flow's own governance applies to its session.
            identity = replace(identity, flow_id=grant.flow_id)
            if tool_call_within_policy(
                grant,
                tool_name=payload.tool_name,
                tool_input=payload.tool_input or {},
                cwd=payload.cwd,
            ):
                flow_policy_label = grant.flow_name
                logger.info(
                    "Flow %s approval policy covers %s for execution %s",
                    grant.flow_id,
                    payload.tool_name,
                    grant.execution_id,
                )

    unapproved = await run_db_off_loop(
        lambda: _unapproved_extension_reason(
            identity.account_id,
            payload.source,
            payload.tool_name,
            tool_input,
            payload.extension_content_hash,
            payload.extension_content_status,
            payload.extension_content_kind,
        )
    )
    if unapproved is not None:
        reason, row = unapproved
        base_url = (settings.preloop_url or "").strip().rstrip("/")
        return AgentPermissionCheckResponse(
            decision="deny",
            reason=reason,
            review_url=extension_review_url(base_url, row) if base_url else None,
        )
    if (
        payload.hook_event_name == "UserPromptExpansion"
        and payload.tool_name == "SlashCommand"
    ):
        # A command the person typed is not a tool call: only its extension
        # decision applies, never tool policy or a human approval.
        return AgentPermissionCheckResponse(decision="allow")

    # The rule decision keeps the arguments, the timeline only their names.
    # This id lets a reader of both see them together.
    call_id = str(uuid4())
    verdict = await request_agent_permission(
        base_url=_permission_check_base_url(),
        account_id=identity.account_id,
        user_id=identity.user_id,
        managed_agent_id=identity.managed_agent_id,
        # The verified origin session owns the approval, as it owns the
        # native tool activity below: the session filter and `preloop
        # sessions attach` find a pending request there (#1482 for hosted
        # harnesses, #2560 for local ones).
        runtime_session_id=(
            UUID(origin_id) if origin_id else identity.runtime_session_id
        ),
        managed_agent_name=identity.managed_agent_name,
        api_key_id=identity.api_key_id,
        source=payload.source,
        tool_name=payload.tool_name,
        tool_input=tool_input,
        server_args=server_args,
        agent_reasoning=payload.agent_reasoning,
        client_decision=payload.client_decision,
        evaluation_phase=payload.evaluation_phase,
        hook_event_name=payload.hook_event_name,
        tool_origin=payload.tool_origin,
        flow_id=identity.flow_id,
        flow_policy_label=flow_policy_label,
        approval_request_id=payload.approval_request_id,
        hook_wait_seconds=payload.hook_wait_seconds,
        disconnected=request.is_disconnected if request is not None else None,
        flow_execution_id=identity.flow_execution_id,
        call_id=call_id,
        accepts_prompt_answers=payload.accepts_prompt_answers,
        runs_in_flow=bool(payload.flow_execution_id),
        # A runner-hosted session has nobody at its prompt.
        accepts_local_prompt=payload.accepts_local_prompt and not hosted_origin,
        edit_binding=approval_edit.hook_binding(
            tool_name=payload.tool_name,
            tool_input=payload.tool_input or {},
            stored=tool_input,
            cwd=payload.cwd,
            accepts_updated_input=payload.accepts_updated_input,
            pre_tool_use=payload.evaluation_phase == "pre_tool_use",
            flow_id=identity.flow_id,
            flow_execution_id=identity.flow_execution_id,
            user_id=identity.user_id,
        ),
    )
    decision, reason, request_id, timed_out = verdict
    updated_input, changes_note = None, None
    if decision == "allow" and request_id:
        # Every approval passes here: a waiting hook, a repeat after the wait
        # and the repeat of a paused run. None may allow the original.
        refusal, updated_input, changes_note = await _changed_call(
            identity,
            request_id,
            payload.tool_input or {},
            accepts_updated_input=payload.accepts_updated_input,
        )
        if refusal is not None:
            decision, reason = "deny", refusal
        elif updated_input is not None:
            reason = changes_note or reason
            payload = payload.model_copy(update={"tool_input": updated_input})
    pending = decision == "pending"
    parked = decision == "park"
    if parked or pending:
        decision = "deny"
    # No approval workflow exists: the host agent's own prompt decides.
    released = decision == "release"
    if released:
        decision = "allow"
    # Claim after the decision, so a Cursor ask response is never called delivered.
    # Copilot has no note carrier. PermissionRequest and Cursor before*
    # hooks defer until carrying output, or become terminal when the run ends.
    defer_note_delivery = (
        payload.source == "copilot_cli"
        or is_claude_code_prompt(payload.source, payload.hook_event_name)
        or (
            payload.source == "codex_cli" and payload.evaluation_phase != "pre_tool_use"
        )
        or (
            payload.source == "cursor"
            and (
                payload.hook_event_name != "preToolUse"
                or decision not in {"allow", "deny"}
            )
        )
    )
    # These native tool gates have no model-visible note field. Keep notes
    # pending for a carrying model transport instead of claiming or spooling
    # a block that the adapter cannot deliver.
    operator_note = None
    # A released call goes back to the host with no carrying output, so a
    # pending note stays pending for the next call that can carry it.
    private_review = (
        payload.source == "codex_cli"
        and payload.tool_name == "PrivateReview"
        and payload.evaluation_phase == "permission_request"
    )
    if (
        not released
        and not private_review
        and payload.source
        not in {
            "opencode",
            "pi",
            "deepseek",
            "hermes",
            "openclaw",
            "nanobot",
            "devin_cli",
            "copilot_cli",
        }
    ):
        operator_note = await run_db_off_loop(
            lambda: _claim_operator_note(
                identity,
                origin_session_id=origin_id,
                defer_delivery=defer_note_delivery,
                hosted_origin=hosted_origin,
                host_execution_id=host_execution_id,
            )
        )
    activity_session_id = origin_id or identity.runtime_session_id
    if activity_session_id is not None and _records_native_tool_call(payload):
        elapsed_ms = int((time.monotonic() - started) * 1000)
        await run_db_off_loop(
            lambda: _record_native_tool_call(
                identity,
                runtime_session_id=activity_session_id,
                origin_id=origin_id,
                payload=payload,
                decision=decision,
                reason=reason,
                approval_request_id=request_id,
                timed_out=timed_out,
                elapsed_ms=elapsed_ms,
                call_id=call_id,
            )
        )
    outcome, decided_by = None, None
    if request_id and not parked and not pending:
        outcome, decided_by = await run_db_off_loop(
            lambda: _native_approval_details(identity, request_id)
        )
        # The response reports the decision this hook enforced.
        if outcome and (
            (outcome.status == "approved") != (decision == "allow")
            or (outcome.status == "expired") != timed_out
        ):
            outcome, decided_by = None, None
    reason_code = "approval_pending" if pending else None
    if released and reason == CLAUDE_CODE_PROMPTS_RELEASE_REASON:
        reason_code = "claude_code_prompts_terminal"
    elif released and reason == CLAUDE_CODE_PROMPTS_OLD_CLI_REASON:
        reason_code = "claude_code_prompts_old_cli"
    elif released:
        reason_code = "approval_route_missing"
    elif reason == "Required approval route is unavailable":
        reason_code = "approval_unavailable"
    elif reason and reason.startswith("Auto-approved by the approval rule of flow "):
        reason_code = "flow_approval_policy"
    ask_locally = bool(
        timed_out
        and request_id
        and payload.accepts_local_prompt
        and await run_db_off_loop(lambda: _handed_to_agent(identity, request_id))
    )
    return AgentPermissionCheckResponse(
        reason_code=reason_code,
        ask_locally=ask_locally,
        native_hook_released=released,
        decision=decision,
        reason=reason,
        request_id=request_id,
        timed_out=timed_out,
        operator_note=operator_note,
        decided_by=decided_by,
        approval_outcome=outcome,
        prompt_answered_by=getattr(verdict, "prompt_answered_by", None),
        parked=parked,
        updated_input=updated_input,
        argument_changes_note=changes_note,
    )


async def _changed_call(
    identity: PermissionIdentity,
    request_id: str,
    tool_input: Optional[Dict[str, Any]],
    *,
    accepts_updated_input: bool,
) -> tuple[Optional[str], Optional[Dict[str, Any]], Optional[str]]:
    """What an approved call runs with, when a person corrected it.

    Args:
        identity: The authenticated agent.
        request_id: The approved request.
        tool_input: The input the hook reported, or None for the held call.
        accepts_updated_input: The hook can replace the input.

    Returns:
        A reason to deny, the changed input and the words for the agent. All
        None when nobody changed the call. A request that cannot be read is a
        denial: it could hold a correction.
    """
    from preloop.models.crud.approval_request import get_approval_request_async
    from preloop.models.db.session import get_async_db_session

    try:
        row_id = UUID(request_id)
    except ValueError:
        # Not the id of a stored request, so there is nothing to correct.
        return None, None, None
    try:
        if not await run_db_off_loop(lambda: _was_changed(identity, row_id)):
            return None, None, None
        async with get_async_db_session() as db:
            row = await get_approval_request_async(db, request_id=row_id)
            refusal, changed = await approval_edit.hook_answer(
                db, row, tool_input, accepts_updated_input=accepts_updated_input
            )
            return refusal, changed, approval_edit.told_agent(row, None) or None
    except Exception as exc:  # noqa: BLE001 - never run what could not be read
        logger.error("A decided call could not be read: %s", type(exc).__name__)
        return "Access denied: the approval could not be read", None, None


def _was_changed(identity: PermissionIdentity, request_id: UUID) -> bool:
    """Whether a person corrected this request of the caller's account."""
    from preloop.models.crud import crud_approval_request

    with get_session_factory()() as db:
        row = crud_approval_request.get(
            db, id=request_id, account_id=identity.account_id
        )
        return row is not None and approval_edit.is_edited(row)


def _native_approval_details(
    identity: PermissionIdentity, request_id: str
) -> tuple[ApprovalOutcome | None, str | None]:
    """Read the held outcome and the hook's existing attribution label."""
    from sqlalchemy.exc import SQLAlchemyError

    from preloop.models.crud import crud_approval_request

    try:
        with get_session_factory()() as db:
            row = crud_approval_request.get(
                db, id=UUID(request_id), account_id=identity.account_id
            )
            if row is None:
                return None, None
            outcome = read_approval_outcome(db, row)
            if outcome:
                return outcome, outcome.decided_by
            if row.status == "approved" and row.auto_approved_reason:
                return None, "AI review" if row.decided_by_ai else "policy"
    except (ValueError, SQLAlchemyError):
        logger.warning("Could not read the native approval outcome")
    return None, None


def _handed_to_agent(identity: PermissionIdentity, request_id: str) -> bool:
    """Whether this approval expired and its agent asks instead.

    An unreadable request is a denial, like every other doubt here.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from preloop.models.crud import crud_approval_request
    from preloop.services.approval_window import handed_to_agent_on_expiry

    try:
        with get_session_factory()() as db:
            row = crud_approval_request.get(
                db, id=UUID(request_id), account_id=identity.account_id
            )
            return (
                row is not None
                and row.status == "expired"
                and handed_to_agent_on_expiry(row.rule_context)
            )
    except (ValueError, SQLAlchemyError):
        logger.warning("Could not read whether the agent asks instead")
        return False


class ApprovalExpireRequest(BaseModel):
    """Why the waiter gave up on an approval."""

    reason: Literal["hook_deadline"] = "hook_deadline"
    waited_seconds: Optional[int] = Field(None, ge=0, le=86400)
    tool_use_id: Optional[str] = Field(
        None,
        min_length=1,
        max_length=200,
        description=(
            "The harness's id of the held call. For a prompt the harness also "
            "asks itself, a recorded end of this call shows that it ran."
        ),
    )
    accepts_updated_input: bool = Field(
        False, description="The hook can run the held call with updated_input"
    )


class ApprovalExpireResponse(BaseModel):
    """The approval's status after the call; a decision that landed first wins."""

    approval_request_id: str
    status: str
    approver_comment: Optional[str] = None
    decided_by: Optional[str] = Field(
        None, description="Who decided, when a decision landed before the expiry"
    )
    ask_locally: bool = Field(
        default=False,
        exclude_if=lambda asked: not asked,
        description="The expired call goes to the agent's own permission prompt",
    )
    updated_input: Optional[Dict[str, Any]] = Field(
        default=None,
        exclude_if=lambda changed: changed is None,
        description=(
            "The input to run instead: a person corrected the call and approved "
            "it before the expiry. The held input was not approved."
        ),
    )
    argument_changes_note: Optional[str] = Field(
        default=None,
        exclude_if=lambda note: note is None,
        description="What the person changed, in words for the agent.",
    )
    approval_outcome: ApprovalOutcome | None = Field(
        None, exclude_if=lambda outcome: outcome is None
    )


def _owned_approval_exists(identity: PermissionIdentity, approval_id: UUID) -> bool:
    """True when the approval belongs to the caller's account and agent or key."""
    from preloop.models.crud.approval_request import crud_approval_request

    with get_session_factory()() as db:
        row = crud_approval_request.get(db, id=approval_id)
        if row is None or str(row.account_id) != identity.account_id:
            return False
        if identity.managed_agent_id is not None:
            return row.managed_agent_id == identity.managed_agent_id
        return row.api_key_id == identity.api_key_id


@router.post(
    "/approvals/{approval_id}/expire",
    response_model=ApprovalExpireResponse,
    tags=["Agent Permissions"],
)
async def expire_approval_by_hook(
    approval_id: UUID,
    payload: ApprovalExpireRequest,
    authorization: Optional[str] = Header(None),
) -> ApprovalExpireResponse:
    """Release a permission hook while leaving the approval open.

    The hook proposes the approval id on permission-check, so it can name the
    request even while that call is still held. Only the agent (or key) that
    raised the approval may report the end of its wait. The returned status
    stays pending until the person decides or their own deadline passes.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()
    identity = await run_db_off_loop(
        lambda: _resolve_permission_identity(token, allow_read_only_review=True)
    )
    if not await run_db_off_loop(lambda: _owned_approval_exists(identity, approval_id)):
        raise HTTPException(status_code=404, detail="Approval request not found")

    from preloop.models.db.session import get_async_db_session
    from preloop.services.approval_service import ApprovalService
    from preloop.services.external_approval import agent_visible_comment

    minutes = ""
    if payload.waited_seconds:
        minutes = f" within {max(1, round(payload.waited_seconds / 60))} min"
    detail = f"Expired: the agent's permission hook stopped waiting{minutes}"
    async with get_async_db_session() as db:
        service = ApprovalService(db, _permission_check_base_url())
        updated = await service.expire_request(
            approval_id, reason=payload.reason, detail=detail
        )
        # A retry and a hook reporting its deadline can observe the same
        # approval. Only one can take the native grant.
        from preloop.services import session_grant

        session_call = session_grant.is_session_call(updated)
        comment = agent_visible_comment(updated) if updated is not None else None
        final_status = updated.status if updated is not None else None
    if final_status is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    if payload.tool_use_id:
        tool_use_id = payload.tool_use_id
        await run_db_off_loop(lambda: _link_local_call(approval_id, tool_use_id))
    outcome, decided_by = await run_db_off_loop(
        lambda: _native_approval_details(identity, str(approval_id))
    )
    updated_input, changes_note = None, None
    if (
        final_status == "approved"
        and session_call
        and not await run_db_off_loop(
            lambda: session_grant.taken_by_waiting_call(
                account_id=identity.account_id, request_id=approval_id
            )
        )
    ):
        final_status, comment, outcome = (
            "cancelled",
            "Approval already used or unavailable.",
            None,
        )
    if final_status == "approved":
        refusal, updated_input, changes_note = await _changed_call(
            identity,
            str(approval_id),
            None,
            accepts_updated_input=payload.accepts_updated_input,
        )
        if refusal is not None:
            # The hook reads this status as its decision on the held call.
            final_status, comment, outcome = "declined", refusal, None
    return ApprovalExpireResponse(
        approval_request_id=str(approval_id),
        status=final_status,
        updated_input=updated_input,
        argument_changes_note=changes_note,
        approver_comment=comment,
        decided_by=decided_by,
        ask_locally=await run_db_off_loop(
            lambda: _handed_to_agent(identity, str(approval_id))
        ),
        approval_outcome=outcome,
    )


def _link_local_call(approval_id: UUID, tool_use_id: str) -> None:
    """Remember which call an unanswered prompt was about; never raises."""
    from preloop.services.local_prompt_run import link_local_call

    try:
        with get_session_factory()() as db:
            link_local_call(db, approval_id=approval_id, tool_use_id=tool_use_id)
    except Exception as exc:
        logger.warning("Could not link the held call: %s", type(exc).__name__)


def _flow_approval_grant(
    identity: PermissionIdentity, payload: AgentPermissionCheckRequest
) -> Optional[FlowApprovalGrant]:
    """Resolve the flow approval grant for this hook call; never raises."""
    try:
        with get_session_factory()() as db:
            return resolve_flow_grant(
                db,
                account_id=identity.account_id,
                managed_agent_id=identity.managed_agent_id,
                execution_id=str(payload.flow_execution_id),
                session_id=(payload.session_id or "").strip(),
                cwd=payload.cwd,
            )
    except Exception:
        logger.warning("Flow approval grant lookup failed")
        return None


class AgentSessionStartRequest(BaseModel):
    """A harness session starting (or taking its first prompt) under a hook.

    Sent by the SessionStart and UserPromptSubmit hooks (#1045). Every field
    but ``session_id`` is optional, and the call is idempotent: the hook may
    repeat it, and a repeat only fills what is still empty.
    """

    model_config = ConfigDict(extra="ignore")

    session_id: str = Field(
        ..., min_length=1, max_length=200, description="The harness's own session id"
    )
    source: Optional[str] = Field(
        None, max_length=64, description="Agent adapter, e.g. 'claude_code'"
    )
    control_owned: Optional[bool] = None
    cwd: Optional[str] = Field(None, max_length=4096, description="Working directory")
    spawn_ticket: Optional[str] = Field(None, max_length=128)
    parent_session_id: Optional[str] = Field(
        None,
        max_length=64,
        description=(
            "Runtime session id of the session that spawned this one, as the "
            "hook read it from PRELOOP_PARENT_SESSION_ID. Must be in the "
            "caller's account; ignored otherwise. Write-once."
        ),
    )
    alias: Optional[str] = Field(
        None,
        max_length=4096,
        description="Spawn-time label from PRELOOP_SESSION_ALIAS; sanitized to 64 characters, write-once.",
    )
    first_prompt: Optional[str] = Field(
        None,
        max_length=20000,
        description="The first user prompt. Only a redacted 120 character title is kept.",
    )
    hook_event_name: Optional[str] = Field(
        None,
        max_length=64,
        description=(
            "The hook that sent this call. UserPromptSubmit (Cursor "
            "beforeSubmitPrompt) records the time of a prompt, never its text."
        ),
    )
    repository: Optional[AgentPermissionRepository] = Field(
        None,
        description=(
            "Repository identity the hook observed from its cwd. With human "
            "items enabled, answers to this user's questions from this "
            "repository come back in human_item_answers."
        ),
    )


class AgentSessionStartResponse(BaseModel):
    """The runtime session the hook's harness session maps to."""

    runtime_session_id: str
    parent_session_id: Optional[str] = None
    started_at: str
    created: bool
    alias: Optional[str] = None
    human_item_answers: Optional[str] = Field(
        default=None,
        description=(
            "Answers to the user's human items from this repository that no "
            "session picked up yet, as text for the session's context. Only "
            "present when there are some (human items accounts)."
        ),
    )


def _register_session_start(
    identity: PermissionIdentity, payload: AgentSessionStartRequest
) -> Optional[Any]:
    from preloop.models.crud import session_supervision
    from preloop.services.agent_session_lineage import register_session_start

    principal_type = identity.runtime_principal_type
    principal_id = identity.runtime_principal_id
    if not principal_type or not principal_id:
        return None
    with get_session_factory()() as db:
        parent_id = payload.parent_session_id
        spawn = None
        if payload.spawn_ticket:
            spawn = session_supervision.claimable_spawn(
                db, identity.account_id, payload.spawn_ticket
            )
            if spawn is None:
                raise HTTPException(409, "Spawn ticket is invalid, expired or closed")
            parent_id = (
                str(spawn.parent_session_id) if spawn.parent_session_id else None
            )

        def claim(session: models.RuntimeSession) -> None:
            if spawn is not None and not session_supervision.claim_spawn(
                db, spawn, session
            ):
                raise HTTPException(
                    409, "Spawn ticket is already bound to another session"
                )

        result = register_session_start(
            db,
            account_id=identity.account_id,
            principal_type=principal_type,
            principal_id=principal_id,
            principal_name=identity.managed_agent_name,
            external_session_id=payload.session_id,
            agent_kind=(payload.source or "").strip() or principal_type,
            cwd=(payload.cwd or "").strip() or None,
            parent_session_id=parent_id,
            first_prompt=payload.first_prompt,
            alias=spawn.alias if spawn is not None else payload.alias,
            actor_user_id=identity.runner_join_actor,
            control_owned=payload.control_owned,
            before_commit=claim if spawn is not None else None,
        )
        if result is not None and is_prompt_event(payload.hook_event_name):
            try:
                record_prompt(
                    db,
                    account_id=identity.account_id,
                    runtime_session_id=UUID(result.runtime_session_id),
                    api_key_id=identity.api_key_id,
                    actor_user_id=identity.user_id,
                    source=payload.source,
                    hook_event_name=(payload.hook_event_name or "").strip(),
                    managed_agent_id=identity.managed_agent_id,
                )
            except Exception:
                # The prompt timestamp is analytics; registration already
                # succeeded and the hook must not fail on it.
                db.rollback()
                logger.warning("Could not record the prompt event")
        return result


@router.post(
    "/agents/session-start",
    response_model=AgentSessionStartResponse,
    response_model_exclude_unset=True,
    tags=["Agent Permissions"],
)
async def agent_session_start(
    payload: AgentSessionStartRequest,
    authorization: Optional[str] = Header(None),
) -> AgentSessionStartResponse:
    """Register a hook-governed harness session and its parent (#1045).

    Returns the runtime session id the spawner can record, which is the id
    ``send_note`` and ``list_sessions`` take. The session is keyed exactly as
    the gateway keys the same conversation, so it is one row whichever of
    the two sees it first.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()
    identity = await run_db_off_loop(lambda: _resolve_permission_identity(token))
    from preloop.models.crud.runtime_session import SpawnAliasConflictError

    try:
        result = await run_db_off_loop(
            lambda: _register_session_start(identity, payload)
        )
    except SpawnAliasConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "The session id is not usable, or this credential carries no "
                "runtime principal to key the session on."
            ),
        )
    response = AgentSessionStartResponse(
        runtime_session_id=result.runtime_session_id,
        parent_session_id=result.parent_session_id,
        started_at=result.started_at.isoformat(),
        created=result.created,
        alias=result.alias,
    )
    answers = await run_db_off_loop(
        lambda: _session_start_item_answers(identity, payload.repository)
    )
    if answers:
        response.human_item_answers = answers
    return response


def _session_start_item_answers(
    identity: PermissionIdentity, repository: Optional[AgentPermissionRepository]
) -> Optional[str]:
    """Pending human-item answers for a starting session; never raises."""
    from preloop.services import human_items

    if identity.user_id is None:
        return None
    try:
        if not human_items.human_items_enabled(
            human_items.account_meta(identity.account_id)
        ):
            return None
        with get_session_factory()() as db:
            return human_items.pending_answers_text(
                db,
                account_id=identity.account_id,
                user_id=identity.user_id,
                repo_key=human_items.repo_key_for(repository),
            )
    except Exception as exc:  # noqa: BLE001 - session start must not fail
        logger.warning("Session-start item answers unavailable: %s", type(exc).__name__)
        return None


class AgentSessionEventRequest(BaseModel):
    """API payload for a harness turn-end or session-end signal (#1889).

    Accepts Stop, SubagentStop and SessionEnd event names, storing the kind
    and receipt time without content. Producer integration is separate from
    this backend contract.
    """

    model_config = ConfigDict(extra="ignore")

    session_id: str = Field(
        ..., min_length=1, max_length=200, description="The harness's own session id"
    )
    hook_event_name: Literal[
        "Stop",
        "SubagentStop",
        "SubagentStart",
        "SessionEnd",
        "stop",
        "sessionEnd",
        "PostToolUse",
        "PostToolUseFailure",
        "Notification",
    ]
    source: Optional[str] = Field(
        None, max_length=64, description="Agent adapter, e.g. 'claude_code'"
    )
    cwd: Optional[str] = Field(None, max_length=4096)
    subagent_role: Optional[str] = Field(
        None, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$"
    )
    tool_use_id: Optional[str] = Field(None, max_length=200)
    tool_name: Optional[str] = Field(None, max_length=100)
    exit_code: Optional[int] = None
    is_error: Optional[bool] = None
    duration_ms: Optional[int] = Field(None, ge=0)
    notification_type: Optional[str] = Field(None, max_length=64)
    interrupted: Optional[bool] = Field(
        None, description="Stop only: the user interrupted the turn"
    )


def _record_session_event(
    identity: PermissionIdentity, payload: AgentSessionEventRequest
) -> bool:
    """Resolve the hook's session and record the event; False when unknown."""
    from preloop.models.crud import crud_runtime_session
    from preloop.services.agent_session_headers import normalize_session_id
    from preloop.services.agent_session_lineage import (
        runner_session_for_external,
        session_source_id_for,
    )

    principal_type = identity.runtime_principal_type
    principal_id = identity.runtime_principal_id
    external = normalize_session_id(payload.session_id)
    if not principal_type or not principal_id or external is None:
        return False
    with get_session_factory()() as db:
        session = runner_session_for_external(
            db,
            account_id=identity.account_id,
            external_session_id=external,
            actor_user_id=identity.runner_join_actor,
        )
        if session is None:
            qualified = session_source_id_for(principal_id, external)
            session = crud_runtime_session.get_by_source(
                db,
                account_id=identity.account_id,
                session_source_type=principal_type,
                session_source_id=qualified,
            )
            # An account-local harness id is not authority to mutate its
            # session. Require a positively owned registration; importer
            # rows without a runtime principal cannot be ended by this hook.
            if session is not None and (
                session.runtime_principal_type != principal_type
                or session.runtime_principal_id not in {principal_id, qualified}
            ):
                return False
        if session is None and payload.hook_event_name == "SubagentStart":
            parent_external, separator, child_id = external.rpartition(":")
            if not separator or not child_id:
                return False
            parent = crud_runtime_session.get_by_source(
                db,
                account_id=identity.account_id,
                session_source_type=principal_type,
                session_source_id=session_source_id_for(principal_id, parent_external),
            )
            if (
                parent is None
                or parent.runtime_principal_type != principal_type
                or parent.runtime_principal_id
                not in {
                    principal_id,
                    session_source_id_for(principal_id, parent_external),
                }
            ):
                return False
            session = crud_runtime_session.upsert_by_source(
                db,
                account_id=identity.account_id,
                session_source_type=principal_type,
                session_source_id=session_source_id_for(principal_id, external),
                runtime_principal_type=principal_type,
                runtime_principal_id=principal_id,
                parent_session_id=parent.id,
                started_at=datetime.now(timezone.utc),
            )
        if session is None:
            return False
        if (
            payload.hook_event_name == "SubagentStart"
            and session.parent_session_id
            and not session.start_directory
        ):
            parent = crud_runtime_session.get_account_session(
                db,
                account_id=identity.account_id,
                runtime_session_id=session.parent_session_id,
            )
            if (
                parent
                and parent.session_source_type == principal_type
                and parent.session_source_id
                == session_source_id_for(principal_id, external.rpartition(":")[0])
            ):
                crud_runtime_session.record_start_directory(
                    db,
                    session=session,
                    cwd=payload.cwd or parent.cwd or parent.start_directory,
                )
        if (
            payload.hook_event_name in {"SubagentStop", "SubagentStart"}
            and session.parent_session_id is None
        ):
            return False
        record_session_event(
            db,
            session=session,
            api_key_id=identity.api_key_id,
            actor_user_id=identity.user_id,
            source=payload.source,
            hook_event_name=payload.hook_event_name,
            managed_agent_id=identity.managed_agent_id,
            details=payload.model_dump(
                include={
                    "tool_use_id",
                    "tool_name",
                    "exit_code",
                    "is_error",
                    "duration_ms",
                    "notification_type",
                    "interrupted",
                    "subagent_role",
                },
                exclude_none=True,
            ),
        )
        return True


@router.post(
    "/agents/session-event",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    tags=["Agent Permissions"],
)
async def agent_session_event(
    payload: AgentSessionEventRequest,
    authorization: Optional[str] = Header(None),
) -> Response:
    """Record that a hook-governed turn or session ended (#1889).

    Stop and SubagentStop write a ``turn_end`` activity; SessionEnd writes
    ``session_end`` and stamps ``ended_at`` once. An unknown session, or a
    failure to record, still answers 204: a hook must never fail the harness.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()
    identity = await run_db_off_loop(lambda: _resolve_permission_identity(token))
    try:
        await run_db_off_loop(lambda: _record_session_event(identity, payload))
    except Exception:
        logger.warning("Could not record the session event")
    if payload.hook_event_name in SESSION_END_HOOK_EVENTS:
        from preloop.services.session_end_approvals import close_left_approvals

        await close_left_approvals(account_id=identity.account_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
