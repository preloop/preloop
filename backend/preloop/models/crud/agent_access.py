"""Transactional operations for tools-only agent setup and verification."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from preloop.models import models
from preloop.models.crud import (
    crud_audit_log,
    crud_managed_agent_credential,
    key_governance,
    managed_agent_auth,
)
from preloop.models.crud.access_request import digest
from preloop.models.crud.approval_workflow import MEMBER_LABEL, MEMBER_RULE


def receipt(
    db: Session, user: models.User, operation_id: UUID
) -> models.AgentAccess | None:
    """Never use another operator's request id as an authority."""
    row = models.AgentAccess
    return db.scalar(
        select(row)
        .where(
            row.account_id == user.account_id,
            row.user_id == user.id,
            row.operation_id == operation_id,
        )
        .execution_options(populate_existing=True)
    )


def reserve(db: Session, user: models.User, operation_id: UUID) -> models.AgentAccess:
    """Consume an operation under the shared account lock, even on cancellation."""
    row = models.AgentAccess(
        account_id=user.account_id, user_id=user.id, operation_id=operation_id
    )
    db.add(row)
    db.flush()
    return row


def key_agents(db: Session, account_id: UUID, agent_ids: list[UUID]) -> set[UUID]:
    """Agents that connect with their own key: no machine, so no setup on one."""
    row = models.AgentAccess
    return set(
        db.scalars(
            select(row.agent_id).where(
                row.account_id == account_id, row.agent_id.in_(agent_ids)
            )
        )
    )


def tool_setup(
    db: Session, user: models.User, agent: models.ManagedAgent
) -> dict[str, Any] | None:
    """What a tools-only agent still needs to connect, without any key material.

    Args:
        db: Request session.
        user: The reader. Only the person who started the setup gets its
            operation id, because only that person can reopen it.
        agent: An agent the reader may manage.

    Returns:
        The slug of the tool set the agent uses now, when its key was last used
        and the operation id. None for an agent created any other way. The slug
        is None once the agent no longer uses the tool set it was created with.
    """
    row, selected = models.AgentAccess, models.ToolSet
    found = db.execute(
        select(row.user_id, row.operation_id, selected.slug)
        .outerjoin(
            selected,
            (selected.id == row.tool_set_id)
            & (selected.account_id == row.account_id)
            & (selected.id == agent.tool_set_id)
            & selected.enabled,
        )
        .where(row.agent_id == agent.id, row.account_id == agent.account_id)
    ).first()
    if not found:
        return None
    link, key = models.ManagedAgentCredential, models.ApiKey
    used = db.scalar(
        select(func.max(key.last_used_at))
        .join(link, link.api_key_id == key.id)
        .where(
            link.managed_agent_id == agent.id,
            link.account_id == agent.account_id,
            key.account_id == agent.account_id,
        )
    )
    return dict(
        slug=found.slug,
        last_used_at=_utc(used) if used else None,
        operation_id=found.operation_id if found.user_id == user.id else None,
    )


def name_taken(db: Session, account_id: UUID, name: str) -> bool:
    """Check all identities, without returning details about hidden rows."""
    agent = models.ManagedAgent
    return bool(
        db.scalar(
            select(agent.id)
            .where(
                agent.account_id == account_id,
                func.lower(func.trim(agent.display_name)) == name.lower(),
            )
            .limit(1)
        )
    )


def server_metadata(
    db: Session, account_id: UUID, server_id: UUID, *, lock: bool = False
) -> tuple[models.MCPServer, bool, bool]:
    """Read presence bits in SQL. Never materialize or decrypt provider secrets."""
    s = models.MCPServer
    config = s.auth_config
    query = (
        select(
            s,
            config["introspection"].as_string().is_not(None),
            ((s.auth_type == "bearer") & (config["token"].as_string() != ""))
            | ((s.auth_type == "api_key") & (config["api_key"].as_string() != ""))
            | ((s.auth_type == "oauth") & (config["access_token"].as_string() != "")),
        )
        .options(defer(s.auth_config, raiseload=True))
        .where(s.id == server_id, s.account_id == account_id)
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    found = db.execute(query).one_or_none()
    if not found:
        raise LookupError("Server unavailable")
    return found[0], bool(found[1]), bool(found[2])


def bindings(
    db: Session, account_id: UUID, agent_id: UUID, *, display: bool = False
) -> list[dict[str, Any]]:
    """Project only the effective machine sign-in, including a stale owner link."""
    a, c, s = models.UpstreamAssignment, models.UpstreamConnection, models.MCPServer
    agent, member = models.ManagedAgent, models.User
    query = (
        select(
            s.id,
            s.name,
            s.connection_mode,
            s.status,
            s.grant_revision,
            a.id,
            a.mode,
            a.consented_at,
            c.user_id,
            c.state,
            c.version,
            agent.owner_user_id,
            member.is_active,
            s.auth_type,
            c.agent_id,
            c.is_service_key,
            c.provider_identity,
            c.last_used_at,
        )
        .select_from(a)
        .join(agent, agent.id == a.agent_id)
        .join(s, s.id == a.server_id)
        .join(c, (c.id == a.connection_id) & (c.server_id == s.id))
        .outerjoin(member, (member.id == c.user_id) & (member.account_id == account_id))
        .where(
            agent.account_id == account_id,
            agent.id == agent_id,
            s.account_id == account_id,
            (c.agent_id == agent_id) | c.user_id.is_not(None),
        )
        .order_by(s.id)
    )
    result = []
    for (
        sid,
        name,
        mode,
        status,
        revision,
        aid,
        binding,
        consent,
        user,
        state,
        version,
        owner,
        active,
        auth_type,
        machine_id,
        service_key,
        provider,
        last_used,
    ) in db.execute(query):
        pending = binding == "member" and not consent
        service = binding == "service" and machine_id == agent_id and not user
        credential_kind = (
            ("key" if service_key or auth_type != "oauth" else "oauth")
            if service
            else None
        )
        available = (
            mode == "per_member"
            and status == "active"
            and state == "connected"
            and not pending
            and (
                (service and (not service_key or auth_type == "oauth"))
                or (
                    binding in {"member", "owner"}
                    and user
                    and active
                    and not service_key
                )
            )
            and (binding != "owner" or owner == user)
        )
        result.append(
            dict(
                server_id=sid,
                server_name=name,
                assignment_id=aid,
                mode=binding,
                user_id=user,
                effective_user_id=user if available else None,
                consented_at=consent,
                consent_required=pending,
                available=bool(available),
                revision=digest(revision, version, state, status, mode),
                **(
                    dict(
                        credential_kind=credential_kind,
                        provider_identity=provider
                        if available and credential_kind != "key"
                        else None,
                        last_used_at=last_used if available else None,
                    )
                    if display
                    else {}
                ),
            )
        )
    return result


def current_credential(
    db: Session, row: models.AgentAccess, *, lock: bool = False
) -> tuple[models.ManagedAgentCredential, models.ApiKey]:
    """Resolve the current credential by all three foreign identities."""
    c, k = models.ManagedAgentCredential, models.ApiKey
    query = (
        select(c, k)
        .join(k, k.id == c.api_key_id)
        .where(
            c.account_id == row.account_id,
            c.managed_agent_id == row.agent_id,
            c.id == row.credential_id,
            k.account_id == row.account_id,
        )
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    pair = db.execute(query).one_or_none()
    if not pair:
        raise LookupError("Credential unavailable")
    return pair[0], pair[1]


def first_use(
    db: Session, row: models.AgentAccess, key: models.ApiKey
) -> dict[str, Any] | None:
    """Find a successful gateway read, never a handshake, preview or held call."""
    event = models.AuditLog
    details = event.details
    if not row.issued_at:
        return None
    record = db.execute(
        select(event.id, event.timestamp, event.resource_id)
        .where(
            event.account_id == row.account_id,
            event.action == "tool_call",
            event.resource_type == "tool",
            event.status == "executed",
            event.timestamp >= row.issued_at,
            details["runtime_principal_type"].as_string() == "managed_agent",
            details["runtime_principal_id"].as_string() == str(row.agent_id),
            details["api_key_id"].as_string() == str(key.id),
            details["preview"].as_string().is_(None),
            event.resource_id.in_((row.selection or {}).get("read_names", [])),
        )
        .order_by(event.timestamp, event.id)
        .limit(1)
    ).first()
    if not record:
        return None
    return dict(
        case_id=record.id,
        tool_name=record.resource_id,
        at=record.timestamp.replace(tzinfo=UTC),
    )


# What happened to a governed tool call, in the words the wizard shows.
ARRIVAL_RESULTS = {
    "executed": "allowed",
    "pending_approval": "held",
    "declined": "refused",
    "failed": "failed",
    "upstream_error": "failed",
    "cancelled": "failed",
}
# Enough to see a first held call and the read that follows it.
ARRIVAL_LIMIT = 5
# The check is for right after creation; the hour bounds the audit read.
ARRIVAL_WINDOW = timedelta(hours=1)


def _utc(value: datetime) -> datetime:
    """Stored times are naive UTC; compare them as aware UTC."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def connected_at(row: models.AgentAccess, key: models.ApiKey) -> datetime | None:
    """The key's last use, only when it is after the key was issued."""
    if not row.issued_at or not key.last_used_at:
        return None
    used = _utc(key.last_used_at)
    return used if used >= _utc(row.issued_at) else None


def arrivals(
    db: Session,
    row: models.AgentAccess,
    key: models.ApiKey,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Recent tool calls by this agent on this key, whatever happened to them.

    The same account, action, agent, key and "not a preview" conditions as
    :func:`first_use`, for any tool and any result, from the later of issue
    time and an hour ago, newest first. Never arguments, results or another
    agent's or key's calls.

    Args:
        db: Request session.
        row: The setup operation.
        key: The operation's current key.
        now: Current time, for tests.

    Returns:
        At most ``ARRIVAL_LIMIT`` rows of case id, tool name, time and result.
    """
    if not row.issued_at:
        return []
    event = models.AuditLog
    details = event.details
    since = max(_utc(row.issued_at), _utc(now or datetime.now(UTC)) - ARRIVAL_WINDOW)
    if row.issued_at.tzinfo is None:
        # Compare in the same form the first-use read compares issue time.
        since = since.replace(tzinfo=None)
    records = db.execute(
        select(event.id, event.timestamp, event.resource_id, event.status)
        .where(
            event.account_id == row.account_id,
            event.action == "tool_call",
            event.resource_type == "tool",
            event.status.in_(ARRIVAL_RESULTS),
            event.timestamp >= since,
            details["runtime_principal_type"].as_string() == "managed_agent",
            details["runtime_principal_id"].as_string() == str(row.agent_id),
            details["api_key_id"].as_string() == str(key.id),
            details["preview"].as_string().is_(None),
        )
        .order_by(event.timestamp.desc(), event.id.desc())
        .limit(ARRIVAL_LIMIT)
    ).all()
    return [
        dict(
            case_id=record.id,
            tool_name=record.resource_id,
            at=_utc(record.timestamp),
            result=ARRIVAL_RESULTS[record.status],
        )
        for record in records
    ]


def revoke(db: Session, row: models.AgentAccess) -> None:
    """Revoke both bindings in the caller's transaction."""
    credential = crud_managed_agent_credential.revoke_for_agent(
        db,
        account_id=str(row.account_id),
        agent_id=str(row.agent_id),
        credential_id=str(row.credential_id),
        reason="Agent setup cancelled or replaced",
        commit=False,
    )
    if not credential:
        raise LookupError("Credential unavailable")
    crud_audit_log.log_action(
        db,
        account_id=row.account_id,
        user_id=row.user_id,
        action="api_key_revoked",
        resource_type="api_key",
        resource_id=str(credential.api_key_id),
        status="success",
        details={"agent_id": str(row.agent_id)},
        commit=False,
    )


def issue(
    db: Session, user: models.User, row: models.AgentAccess, expires_in_days: int
) -> str:
    """Stage an MCP-only credential on the exact selection before disclosure."""
    key_id = uuid4()
    name = f"Agent access {key_id.hex}"
    # MCP requires mcp:write for tools/call, even for a read-only upstream.
    scopes = ["mcp:read", "mcp:write"]
    resolved = key_governance.resolve_scope(
        db,
        user=user,
        name=name,
        scopes=scopes,
        agent_id=row.agent_id,
        tool_set_id=row.tool_set_id,
    )
    if (
        not resolved.agent
        or not resolved.context
        or resolved.agent.tool_set_id != row.tool_set_id
    ):
        raise ValueError("Agent selection changed")
    resolved.context["agent_access"] = str(row.id)
    key, token = key_governance.issue_reviewed(
        db,
        user=user,
        key_id=key_id,
        name=name,
        days=expires_in_days,
        scopes=scopes,
        tool_set_id=row.tool_set_id,
        resolved=resolved,
        commit=False,
    )
    row.issued_at = datetime.now(UTC).replace(tzinfo=None)
    row.previous_credential_id = row.credential_id
    if not key.managed_agent_credential:
        raise ValueError("Credential binding unavailable")
    row.credential_id = key.managed_agent_credential.id
    db.flush()
    if (
        not row.agent_id
        or not key.tool_set_id
        or key.tool_set_id != row.tool_set_id
        or managed_agent_auth.authenticate(
            db,
            account_id=row.account_id,
            key_id=key.id,
            agent_id=row.agent_id,
            touch=False,
        )
        is None
    ):
        raise ValueError("Credential binding unavailable")
    return token


def key_bindings(db: Session, agent: models.ManagedAgent) -> list[dict[str, Any]]:
    """Resolve unbound and bound active credential ids without their key material."""
    c, k = models.ManagedAgentCredential, models.ApiKey
    query = (
        select(c.id, c.name, k.id, k.tool_set_id, k.expires_at, k.scopes)
        .join(k, k.id == c.api_key_id)
        .where(
            c.account_id == agent.account_id,
            c.managed_agent_id == agent.id,
            k.account_id == agent.account_id,
            c.status == "active",
            k.is_active,
            k.context_data["managed_agent_id"].as_string() == str(agent.id),
            k.context_data["credential_kind"].as_string() == "managed_agent_durable",
            (k.expires_at.is_(None))
            | (k.expires_at > datetime.now(UTC).replace(tzinfo=None)),
        )
        .order_by(c.id)
    )
    return [
        dict(
            credential_id=cid,
            name=name,
            api_key_id=kid,
            tool_set_id=sid,
            expires_at=expiry,
            can_call="mcp:write" in (scopes or []),
        )
        for cid, name, kid, sid, expiry, scopes in db.execute(query)
    ]


def private_owner(db: Session, account_id: UUID, set_id: UUID) -> UUID | None:
    """Identify a private route before simulating an endpoint or key change."""
    receipt = models.AgentAccess
    return db.scalar(
        select(receipt.agent_id).where(
            receipt.account_id == account_id, receipt.tool_set_id == set_id
        )
    )


def private_sets(db: Session, account_id: UUID) -> set[UUID]:
    """Tool sets that each belong to one agent and serve nobody else."""
    receipt = models.AgentAccess
    return set(
        db.scalars(
            select(receipt.tool_set_id).where(
                receipt.account_id == account_id, receipt.tool_set_id.is_not(None)
            )
        )
    )


def visible_servers(db: Session, user: models.User, ids: set[UUID]) -> set[UUID]:
    """Apply resource visibility without reading server credentials."""
    from preloop.plugins.account_hooks import VISIBLE_MCP_SERVER, filter_viewable

    if not ids:
        return set()
    server = models.MCPServer
    rows = db.scalars(
        select(server)
        .options(defer(server.auth_config, raiseload=True))
        .where(server.account_id == user.account_id, server.id.in_(ids))
    ).all()
    return {s.id for s in filter_viewable(db, user, VISIBLE_MCP_SERVER, rows)}


def workflow_label(
    db: Session, account_id: UUID, workflow_id: UUID | None
) -> dict[str, str | None]:
    """Read only the public routing label, including the default destination."""
    w = models.ApprovalWorkflow
    row = db.execute(
        select(w.id, w.name, w.workflow_type)
        .where(
            w.account_id == account_id,
            w.id == workflow_id if workflow_id else w.is_default,
        )
        .limit(1)
    ).first()
    return {
        "workflow_id": str(row.id) if row else None,
        "workflow_name": (
            MEMBER_LABEL if row.workflow_type == MEMBER_RULE else row.name
        )
        if row
        else None,
    }


def review_workflows(
    db: Session, account_id: UUID, workflow_id: UUID, *, lock: bool
) -> list[models.ApprovalWorkflow]:
    """Project detached routing inputs without loading any delivery secrets."""
    w = models.ApprovalWorkflow
    fallback = select(w.escalation_workflow_id).where(
        w.account_id == account_id, w.id == workflow_id
    )
    channels = w.channel_configs
    config = w.approval_config
    query = (
        select(
            w.id,
            w.account_id,
            w.name,
            w.updated_at,
            w.approver_user_ids,
            w.approver_team_ids,
            w.approvals_required,
            w.timeout_seconds,
            w.timeout_decision,
            w.approval_type,
            w.approval_mode,
            w.ai_model,
            w.ai_fallback_behavior,
            w.escalation_workflow_id,
            w.is_default,
            (config["webhook_url"].as_string() != "").label("hook"),
            config["external_approval_link"].as_string().label("external"),
            channels["slack_bot"]["connection_id"].as_string().label("connection"),
            (channels["slack_bot"]["channel_id"].as_string() != "").label("channel"),
            channels["slack_bot"]["dms"].as_string().label("direct"),
            (channels["slack"].as_string().not_in(["", "{}", "null"])).label("slack"),
            *[
                (
                    (channels[name]["url"].as_string() != "")
                    | (channels[name]["webhook_url"].as_string() != "")
                ).label(name + "_hook")
                for name in ("webhook", "slack", "mattermost", "teams")
            ],
        )
        .where(
            w.account_id == account_id,
            w.workflow_type != MEMBER_RULE,
            (w.id == workflow_id) | w.id.in_(fallback),
        )
        .order_by(w.id)
    )
    if lock:
        query = query.with_for_update()
    result = []
    for row in db.execute(query).mappings():
        fields = dict(row)
        delivery: dict[str, dict[str, Any]] = {}
        for name in ("webhook", "slack", "mattermost", "teams"):
            if fields.pop(name + "_hook"):
                delivery[name] = {"url": "configured"}
        if fields.pop("slack") and "slack" not in delivery:
            delivery["slack"] = {"configured": False}
        connection, channel, direct = (
            fields.pop("connection"),
            fields.pop("channel"),
            fields.pop("direct"),
        )
        if connection:
            delivery["slack_bot"] = dict(
                connection_id=connection, channel_id=channel, dms=direct == "true"
            )
        approval = dict(
            external_approval_link=fields.pop("external") == "true",
            webhook_url="configured" if fields.pop("hook") else None,
        )
        result.append(w(**fields, approval_config=approval, channel_configs=delivery))
    return result
