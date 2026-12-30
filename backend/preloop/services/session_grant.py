"""One single-use grant for a native call that a person approved late.

A permission hook holds a native tool call while a person decides. When the
decision comes after the hook has gone (the session ended, or the wait ran
out), nothing is left to run the call: the approval was a record only and the
same call asked again. A late approval now allows the exact call that was
shown, once:

* the same tool and arguments (the fingerprint of
  :func:`preloop.services.native_flow_park.command_fingerprint`),
* the same agent and the same session,
* for one hour from the decision.

Changed arguments ask again. An emergency stop, a rule that now denies and a
revoked agent all win: the hook checks them before it looks for a grant (see
``request_agent_permission``).

This is the mechanism of unattended runs, not a second one. The marker holds
the fingerprint, and the grant is spent by
``crud_approval_request.consume_native_grant``: one conditional UPDATE on
``status = 'approved' AND tool_result IS NULL`` and the stored fingerprint.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from preloop.services.native_flow_park import command_fingerprint
from preloop.utils.approval_origin import SESSION_GRANT_MARKER

logger = logging.getLogger(__name__)

#: How long a late approval allows its call.
GRANT_SECONDS = 3600
#: ``rule_context`` key that says a late approval became a grant.
LATE_GRANT = "late_grant"


def grant_marker(
    tool_name: str, tool_input: Optional[Dict[str, Any]]
) -> Dict[str, str]:
    """The marker stored on a hook-recorded approval of a session's call.

    Args:
        tool_name: Native tool name.
        tool_input: Tool arguments as the hook sent them.

    Returns:
        The value for ``tool_args[SESSION_GRANT_MARKER]``.
    """
    return {"fingerprint": command_fingerprint(tool_name, tool_input)}


def is_session_call(request: Any) -> bool:
    """Whether a request records one native call of a session (not a run)."""
    tool_args = getattr(request, "tool_args", None)
    marker = (
        tool_args.get(SESSION_GRANT_MARKER) if isinstance(tool_args, dict) else None
    )
    return (
        isinstance(marker, dict)
        and bool(marker.get("fingerprint"))
        and getattr(request, "managed_agent_id", None) is not None
        and getattr(request, "runtime_session_id", None) is not None
    )


def granted_until(request: Any) -> Optional[datetime]:
    """When the grant of a late approval ends, or None when it has none."""
    context = getattr(request, "rule_context", None)
    grant = context.get(LATE_GRANT) if isinstance(context, dict) else None
    until = grant.get("until") if isinstance(grant, dict) else None
    if not isinstance(until, str):
        return None
    try:
        return datetime.fromisoformat(until)
    except ValueError:
        return None


def mint(
    db: Session,
    request: Any,
    *,
    now: Optional[datetime] = None,
    commit: bool = True,
) -> Optional[datetime]:
    """Grant the approved call once, when nothing waits for the approval.

    Args:
        db: Database session.
        request: The approved request.
        now: Override for tests.
        commit: Commit the update.

    Returns:
        When the grant ends, or None when this request cannot be granted
        (not a session's native call, not approved, or already used).
    """
    from preloop.models.crud import crud_approval_request

    if not is_session_call(request) or getattr(request, "status", None) != "approved":
        return None
    until = (now or datetime.now(UTC)) + timedelta(seconds=GRANT_SECONDS)
    granted = crud_approval_request.mint_late_grant(
        db,
        request_id=request.id,
        account_id=request.account_id,
        marker_key=SESSION_GRANT_MARKER,
        granted={
            "until": until.isoformat(),
            "session_id": str(request.runtime_session_id),
            "agent_id": str(request.managed_agent_id),
        },
        commit=commit,
    )
    return until if granted else None


def spend_in(
    db: Session,
    *,
    account_id: Any,
    managed_agent_id: Any,
    runtime_session_id: Any,
    tool_name: str,
    tool_input: Optional[Dict[str, Any]],
    rule_context: dict[str, Any] | None = None,
    workflow_id: Any = None,
    commit: bool = True,
) -> Optional[str]:
    """Spend a late approval for exactly this call of this session, once.

    Args:
        db: Database session.
        account_id: Owning account.
        managed_agent_id: Agent that makes the call.
        runtime_session_id: Session that makes the call.
        tool_name: Native tool name.
        tool_input: Tool arguments as the hook sent them.
        rule_context: Evaluated policy for the new call.
        workflow_id: Explicit route required by the rule.
        commit: Commit the update.

    Returns:
        The approval request id spent, or None.
    """
    from preloop.models.crud import crud_approval_request

    if managed_agent_id is None or runtime_session_id is None:
        return None
    try:
        account = uuid.UUID(str(account_id))
    except (TypeError, ValueError):
        return None
    fingerprint = command_fingerprint(tool_name, tool_input)
    for request_id in crud_approval_request.late_grant_candidates(
        db,
        account_id=account,
        managed_agent_id=managed_agent_id,
        runtime_session_id=runtime_session_id,
        tool_name=tool_name,
        marker_key=SESSION_GRANT_MARKER,
        fingerprint=fingerprint,
        max_age_seconds=GRANT_SECONDS,
        rule_context=rule_context,
        workflow_id=workflow_id,
    ):
        if crud_approval_request.consume_native_grant(
            db,
            request_id=request_id,
            account_id=account,
            marker_key=SESSION_GRANT_MARKER,
            fingerprint=fingerprint,
            execution_id=f"session:{runtime_session_id}",
            rule_context=rule_context,
            workflow_id=workflow_id,
            commit=commit,
        ):
            return str(request_id)
    return None


def spend(
    *,
    account_id: Any,
    managed_agent_id: Any,
    runtime_session_id: Any,
    tool_name: str,
    tool_input: Optional[Dict[str, Any]],
    rule_context: dict[str, Any] | None = None,
    workflow_id: Any = None,
) -> Optional[str]:
    """Spend a late approval in a session of its own, and audit it.

    Args:
        account_id: Owning account.
        managed_agent_id: Agent that makes the call.
        runtime_session_id: Session that makes the call.
        tool_name: Native tool name.
        tool_input: Tool arguments as the hook sent them.
        rule_context: Evaluated policy for the new call.
        workflow_id: Explicit route required by the rule.

    Returns:
        The approval request id spent, or None.
    """
    from preloop.models.db.session import get_session_factory

    with get_session_factory()() as db:
        spent = spend_in(
            db,
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            tool_name=tool_name,
            tool_input=tool_input,
            rule_context=rule_context,
            workflow_id=workflow_id,
        )
    if spent:
        _audit(account_id, spent, tool_name, runtime_session_id)
    return spent


def taken_by_waiting_call(*, account_id: Any, request_id: Any) -> bool:
    """Record that the hook that waited took the approval. Never raises.

    Args:
        account_id: Owning account.
        request_id: The approved request.
    """
    from preloop.models.crud import crud_approval_request
    from preloop.models.db.session import get_session_factory

    try:
        with get_session_factory()() as db:
            return crud_approval_request.mark_used_by_waiting_call(
                db,
                request_id=uuid.UUID(str(request_id)),
                account_id=uuid.UUID(str(account_id)),
                marker_key=SESSION_GRANT_MARKER,
            )
    except Exception:  # noqa: BLE001 - an uncertain claim cannot allow the call
        logger.error("Could not record the use of approval %s", request_id)
        return False


def _audit(account_id: Any, request_id: Any, tool_name: str, session_id: Any) -> None:
    """Best-effort lifecycle row for a spent grant."""
    try:
        from preloop.services.approval_service import _log_approval_lifecycle_async

        _log_approval_lifecycle_async(
            account_id=str(account_id),
            approval_id=uuid.UUID(str(request_id)),
            event="native_grant_consumed",
            tool_name=tool_name,
            reason="Call approved after its caller had gone; allowed once",
            extra_details={"late_grant": True, "runtime_session_id": str(session_id)},
        )
    except Exception:  # noqa: BLE001 - the grant is spent either way
        logger.error("Could not audit the late grant of %s", request_id)
