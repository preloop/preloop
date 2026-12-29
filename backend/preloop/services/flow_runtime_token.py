"""Short-lived runtime credentials for flow executions."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_flow_execution,
    crud_managed_agent,
    crud_runtime_session,
    crud_user,
)
from preloop.models.models.flow_execution import resolve_execution_agent_selection
from preloop.services.flow_timeout_budget import (
    RUNTIME_DEADLINE_GRACE_SECONDS,
    confirmation_nudge_timeout_seconds,
    resolve_flow_timeout_seconds,
)

logger = logging.getLogger(__name__)

#: Shortest lifetime of a flow execution's runtime token. Runs with a short
#: budget keep the two hours every run had before the lifetime followed the
#: budget; the token is revoked when the execution ends either way.
RUNTIME_TOKEN_MIN_LIFETIME_SECONDS = 7200


def flow_runtime_token_lifetime(flow: Any) -> timedelta:
    """How long a non-interactive execution's runtime token stays valid.

    The token has to authenticate for as long as any session of the execution
    may run. That is the flow's wall-clock budget (its ``timeout_seconds``,
    else the global default, clamped) plus the grace the runtime gets past
    its deadline, and then the confirmation nudge: a second session that
    reuses this token, starts after the main run ends (at the deadline at
    the latest) and has its own timeout and grace.

    The full budget is used even for a run resumed after a park, which may
    only spend the remainder, so the token can never be the shorter one.

    Args:
        flow: Flow the execution belongs to.

    Returns:
        The lifetime, never shorter than ``RUNTIME_TOKEN_MIN_LIFETIME_SECONDS``.
    """
    budget_seconds, _source = resolve_flow_timeout_seconds(flow)
    return timedelta(
        seconds=max(
            RUNTIME_TOKEN_MIN_LIFETIME_SECONDS,
            budget_seconds
            + RUNTIME_DEADLINE_GRACE_SECONDS
            + confirmation_nudge_timeout_seconds()
            + RUNTIME_DEADLINE_GRACE_SECONDS,
        )
    )


def revoke_flow_runtime_tokens(
    db: Session,
    *,
    account_id: Any,
    execution_id: Any,
    attempt_id: Any = None,
    commit: bool = True,
) -> int:
    """Revoke the credentials of a single flow runtime attempt.

    Recovery uses the persisted attempt identifier. A NULL identifier retires
    legacy untagged keys of executions launched before the upgrade.

    Args:
        db: Active database session.
        account_id: Account owning the execution.
        execution_id: Flow execution whose credentials are being retired.
        attempt_id: Credential scope recorded before the agent launch.
        commit: Whether to commit the revocation.

    Returns:
        Number of keys deactivated.
    """
    if account_id is None or execution_id is None:
        return 0
    try:
        revoked = crud_api_key.deactivate_runtime_keys_for_flow_execution(
            db,
            account_id=account_id,
            execution_id=execution_id,
            attempt_id=attempt_id,
            commit=commit,
        )
    except Exception as exc:
        logger.error(
            "Failed to revoke runtime tokens for flow execution %s: %s",
            execution_id,
            type(exc).__name__,
        )
        db.rollback()
        return 0
    if revoked:
        # Outcome only: key ids are treated as sensitive by CodeQL.
        logger.info(
            "Revoked %d runtime token(s) for flow execution %s",
            len(revoked),
            execution_id,
        )
    return len(revoked)


def end_flow_execution_runtime_session(
    db: Session,
    *,
    account_id: Any,
    execution_id: Any,
    ended_at: Optional[datetime] = None,
) -> bool:
    """Close the runtime session of a flow execution if one is still open.

    Only closes an existing session; it never creates one, because a code path
    that is retiring an execution has no business opening a session that was
    never started.

    Args:
        db: Active database session.
        account_id: Account owning the execution.
        execution_id: Flow execution whose session is being closed.
        ended_at: End timestamp; defaults to now.

    Returns:
        True if a session was closed by this call.
    """
    if account_id is None or execution_id is None:
        return False
    try:
        if not crud_runtime_session.end_for_execution(
            db,
            account_id=account_id,
            execution_id=execution_id,
            ended_at=ended_at or datetime.now(timezone.utc),
        ):
            return False
        db.commit()
        return True
    except Exception as exc:
        logger.error(
            "Failed to end runtime session for flow execution %s: %s",
            execution_id,
            type(exc).__name__,
        )
        db.rollback()
        return False


def execution_model_id(
    db: Session,
    *,
    flow: Any,
    execution_id: Optional[UUID],
    ai_model_id: Any,
    trigger_details: Any = None,
) -> Optional[str]:
    """The model this execution runs: explicit, routed, else the flow default."""
    if ai_model_id:
        return str(ai_model_id)
    flow_model_id = getattr(flow, "ai_model_id", None)
    if trigger_details is None and execution_id is not None:
        trigger_details = crud_flow_execution.get_trigger_details(db, id=execution_id)
    if trigger_details is not None:
        _agent_type, routed = resolve_execution_agent_selection(
            trigger_details,
            flow_agent_type=getattr(flow, "agent_type", None),
            flow_ai_model_id=flow_model_id,
        )
        if routed:
            return str(routed)
    return str(flow_model_id) if flow_model_id else None


def flow_runtime_owner(
    db: Session, account: models.Account, owner_user_id: UUID | str | None = None
) -> models.User | None:
    """Resolve the runtime owner for token creation and read-only previews."""
    if owner_user_id is not None:
        owner = crud_user.get(db, id=owner_user_id)
        if not owner or owner.account_id != account.id or not owner.is_active:
            return None
        return owner
    if account.primary_user_id:
        primary = crud_user.get(db, id=account.primary_user_id)
        if primary and primary.is_active:
            return primary
    users = crud_user.get_by_account(db, account_id=str(account.id))
    return next((user for user in users if user.is_active), None)


def create_flow_runtime_token(
    db: Session,
    *,
    flow: Any,
    execution_id: Optional[UUID],
    attempt_id: Optional[UUID] = None,
    runtime_session_id: Optional[UUID] = None,
    ai_model_id: Any = None,
    owner_user_id: UUID | str | None = None,
) -> tuple[Optional[str], Optional[UUID]]:
    """Mint a runtime (gateway and MCP) token scoped to one flow execution.

    The token outlives the flow's timeout budget and the confirmation nudge
    that may follow it (see :func:`flow_runtime_token_lifetime`), and is
    revoked earlier when the execution ends.

    ``ai_model_id`` is the model this execution actually runs (after matrix
    overrides and routing records). When omitted it is resolved from the
    execution's routing details, falling back to the flow's default. The
    gateway prefers this row when a requested alias matches several.
    """
    account_id = getattr(flow, "account_id", None)
    try:
        account = crud_account.get(db, id=account_id)
        if not account:
            logger.warning("Account %s not found", account_id)
            return None, None

        builtin = getattr(flow, "builtin_agent", False) is True
        if builtin:
            from preloop.models.crud import agent_settings
            from preloop.services.builtin_conversation import live_owner

            if not owner_user_id or not execution_id or not attempt_id:
                return None, None
            thread = agent_settings.by_execution(db, account.id, execution_id)
            if (
                not thread
                or thread.flow_id != flow.id
                or str(thread.owner_user_id) != str(owner_user_id)
                or str(ai_model_id or flow.ai_model_id) != str(flow.ai_model_id)
            ):
                return None, None
            live_owner(db, thread, attempt_id=attempt_id)
        principal_user = flow_runtime_owner(db, account, owner_user_id)
        if not principal_user:
            logger.warning(
                "No active users found for account %s, cannot create API token",
                account_id,
            )
            return None, None

        expires_at = datetime.now(timezone.utc) + (
            timedelta(
                seconds=int(getattr(flow, "timeout_seconds", None) or 86400) + 300
            )
            if owner_user_id is not None
            else flow_runtime_token_lifetime(flow)
        )
        flow_id = getattr(flow, "id", None)
        flow_name = getattr(flow, "name", None) or str(flow_id)
        execution_id_value = str(execution_id) if execution_id is not None else None
        from preloop.services.flow_review_privacy import (
            execution_zdr_route,
            summaries_disabled,
            SUMMARY_OPT_OUT,
        )

        trigger_details = (
            crud_flow_execution.get_trigger_details(db, id=execution_id)
            if execution_id is not None
            else None
        )
        strict_route = execution_zdr_route(trigger_details)
        config = getattr(flow, "agent_config", None)
        if (
            isinstance(config, dict)
            and config.get("require_zdr")
            and (not strict_route or strict_route != config.get("zdr_route"))
        ):
            raise ValueError("Missing or changed strict review privacy route.")
        context_data = {
            "flow_execution_id": execution_id_value,
            "runtime_session_id": (
                str(runtime_session_id) if runtime_session_id is not None else None
            ),
            "flow_id": str(flow_id),
            # The gateway prefers this row when an alias matches several.
            "ai_model_id": execution_model_id(
                db,
                flow=flow,
                execution_id=execution_id,
                ai_model_id=ai_model_id,
                trigger_details=trigger_details or {},
            ),
            "allowed_mcp_tools": getattr(flow, "allowed_mcp_tools", None) or [],
            "allowed_mcp_servers": getattr(flow, "allowed_mcp_servers", None) or [],
            "runtime_principal": {
                "type": "flow_execution",
                "id": execution_id_value,
                "name": flow_name,
                "user_id": str(principal_user.id),
                "username": principal_user.username,
            },
        }
        routing = (trigger_details or {}).get("_model_routing")
        if isinstance(routing, dict) and routing.get("fallback_ids"):
            context_data["model_fallbacks"] = True
        if builtin:
            context_data["builtin_agent"] = True
            context_data["conversation_id"] = str(thread.id)
            context_data[SUMMARY_OPT_OUT] = True
        if summaries_disabled(trigger_details) or (
            isinstance(config, dict) and config.get(SUMMARY_OPT_OUT) is True
        ):
            context_data[SUMMARY_OPT_OUT] = True
        if strict_route:
            context_data["zdr_route"] = strict_route
        if owner_user_id is not None:
            # Distinguish an explicit conversation owner from a legacy flow's
            # account fallback, even when both resolve to the same person.
            context_data["conversation_owner_user_id"] = str(owner_user_id)
        if attempt_id is not None:
            context_data["runtime_attempt_id"] = str(attempt_id)
        from preloop.services.read_only_review import (
            read_only_review,
            validate_read_only_flow,
        )

        from preloop.services.review_publication import managed_github_reviewer

        if managed_github_reviewer(flow, trigger_details):
            context_data["github_reviewer"] = True

        if (getattr(flow, "agent_config", None) or {}).get("codex_tools") == "lean":
            # Server-owned execution snapshot, not a client MCP parameter.
            context_data["codex_tools"] = "lean"

        if read_only_review(getattr(flow, "git_clone_config", None)):
            validate_read_only_flow(flow)
            context_data["read_only_review"] = True
            context_data["allowed_mcp_tools"] = []
            context_data["allowed_mcp_servers"] = []
        employee_binding = (getattr(flow, "trigger_config", None) or {}).get(
            "employee_events"
        )
        if isinstance(employee_binding, dict):
            target_id = (getattr(flow, "agent_config", None) or {}).get(
                "target_agent_id"
            )
            agent = crud_managed_agent.get_for_account(
                db,
                account_id=account_id,
                agent_id=str(target_id or ""),
            )
            if agent is None or agent.lifecycle_state != "active":
                logger.warning(
                    "Employee runtime token refused: target identity unavailable"
                )
                return None, None
            # Keep the Flow's model/MCP scope and execution principal while
            # enforcing the employee's native policy and lifecycle on every call.
            context_data["managed_agent_id"] = str(agent.id)
        if runtime_session_id is not None:
            if execution_id is None or flow_id is None:
                return None, None
            # Keep the account-first lock order used by admission and offboarding.
            crud_account.lock_for_update(db, account_id=account.id)
            if not crud_flow_execution.lock_runtime_source(
                db,
                account_id=account.id,
                flow_id=flow_id,
                execution_id=execution_id,
                runtime_session_id=runtime_session_id,
                attempt_id=attempt_id,
                builtin=builtin,
            ):
                raise ValueError("Runtime source unavailable")
        api_key, token_key = crud_api_key.create_runtime_key(
            db,
            name=f"Flow Execution {execution_id_value or 'temp'}",
            account_id=account_id,
            user_id=principal_user.id,
            expires_at=expires_at,
            scopes=["mcp:read"]
            if context_data.get("read_only_review")
            else ["mcp:read", "mcp:write"],
            context_data=context_data,
        )
        logger.info(
            "Created temporary API key record id=%s for flow execution %s "
            "(principal_user=%s), expires at %s",
            api_key.id,
            execution_id,
            principal_user.username,
            expires_at,
        )
        return token_key, api_key.id
    except Exception as exc:
        logger.error(
            "Failed to create temporary API key record: %s", type(exc).__name__
        )
        db.rollback()
        return None, None
