"""Account-scoped reads and attribution for observed Claude seats."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import String, cast, func, literal, select, union_all, update
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.models.person import normalize_email


def observed_seats(
    db: Session, connection: models.ClaudeOrgConnection, email: str | None = None
) -> list[dict[str, Any]]:
    """Page the newest seats, or look up a single address before inviting it."""
    device, subject, user = models.ClaudeOrgDevice, models.GatewaySubject, models.User
    observed = union_all(
        select(
            func.lower(device.seat_email).label("email"),
            device.id,
            device.first_seen_at,
            device.last_seen_at,
            (device.identity_state == "verified").label("verified"),
        ).where(
            device.account_id == connection.account_id,
            device.connection_id == connection.id,
            device.identity_state != "rejected",
            device.bootstrap_state.not_in(("offboarded", "offboarding")),
        ),
        select(
            func.lower(subject.email),
            subject.id,
            subject.first_seen_at,
            subject.last_seen_at,
            literal(True),
        ).where(
            subject.account_id == connection.account_id,
            subject.api_key_id == connection.api_key_id,
            subject.external_subject.startswith("claude:"),
        ),
    ).subquery()
    member = (
        select(user.id)
        .where(
            user.account_id == connection.account_id,
            user.is_active.is_(True),
            func.lower(user.email) == observed.c.email,
        )
        .order_by((user.membership_kind == "direct").desc(), user.id)
        .limit(1)
        .scalar_subquery()
    )
    query = select(
        observed.c.email,
        member.label("linked_user_id"),
        func.min(observed.c.first_seen_at).label("first_seen_at"),
        func.max(observed.c.last_seen_at).label("last_seen_at"),
        func.bool_or(observed.c.verified).label("verified"),
        func.bool_or(~observed.c.verified).label("has_claimed_devices"),
    ).group_by(
        observed.c.email, func.coalesce(observed.c.email, cast(observed.c.id, String))
    )
    if email is not None:
        query = query.where(observed.c.email == normalize_email(email))
    rows = db.execute(
        query.order_by(func.max(observed.c.last_seen_at).desc()).limit(200)
    ).mappings()
    return [dict(row) for row in rows]


def pending_invitations(
    db: Session, connection: models.ClaudeOrgConnection
) -> list[models.UserInvitation]:
    """Pending, redeemable seat invitations for this connection."""
    invite = models.UserInvitation
    return list(
        db.scalars(
            select(invite)
            .where(
                invite.account_id == connection.account_id,
                invite.claude_org_connection_id == connection.id,
                invite.status == "pending",
                invite.expires_at > func.now(),
            )
            .order_by(invite.created_at.desc())
        )
    )


def already_invited(db: Session, account_id: UUID, email: str) -> bool:
    """Remember prior seat invitations, including revocations and expirations."""
    invite = models.UserInvitation
    return bool(
        db.scalar(
            select(
                select(invite.id)
                .where(
                    invite.account_id == account_id,
                    func.lower(invite.email) == email,
                    invite.claude_org_connection_id.is_not(None),
                )
                .exists()
            )
        )
    )


def invitations_since(db: Session, connection_id: UUID, since: datetime) -> int:
    """Count all invitation attempts persisted in this connection's window."""
    invite = models.UserInvitation
    return (
        db.scalar(
            select(func.count(invite.id)).where(
                invite.claude_org_connection_id == connection_id,
                invite.created_at >= since,
            )
        )
        or 0
    )


def attribute_member(db: Session, member: models.User) -> None:
    """Link existing seat inventory when a member joins, in the join transaction."""
    if not member.is_active or not member.email:
        return
    if not db.scalar(
        select(
            select(models.ClaudeOrgConnection.id)
            .where(models.ClaudeOrgConnection.account_id == member.account_id)
            .exists()
        )
    ):
        return
    email = normalize_email(member.email)
    account = member.account_id
    device = models.ClaudeOrgDevice
    matching = (
        device.account_id == account,
        func.lower(device.seat_email) == email,
        device.identity_state != "rejected",
    )
    from . import crud_gateway_subject

    from . import crud_expected_device

    crud_expected_device.lock_account(db, account_id=account)
    member_id = crud_gateway_subject.find_member_by_email(
        db, account_id=account, email=email
    )
    if member_id != member.id:
        return
    ids = select(device.id).where(*matching)
    db.execute(update(device).where(*matching).values(member_user_id=member.id))
    db.execute(
        update(models.ManagedAgent)
        .where(
            models.ManagedAgent.account_id == account,
            models.ManagedAgent.session_source_type == "claude_org_device",
            models.ManagedAgent.session_source_id.in_(
                select(cast(device.id, String)).where(*matching)
            ),
        )
        .values(owner_user_id=member.id)
    )
    db.execute(
        update(models.DiscoveryObservation)
        .where(
            models.DiscoveryObservation.account_id == account,
            models.DiscoveryObservation.seat_email == email,
            models.DiscoveryObservation.owner_user_id.is_(None),
            models.DiscoveryObservation.source_ref.in_(
                select(device.id).where(
                    device.account_id == account, device.identity_state != "rejected"
                )
            ),
        )
        .values(owner_user_id=member.id)
    )
    db.execute(
        update(models.DiscoveryDevice)
        .where(
            models.DiscoveryDevice.account_id == account,
            models.DiscoveryDevice.reported_by_org_device_id.in_(ids),
        )
        .values(reported_by_user_id=member.id)
    )
    subject = models.GatewaySubject
    db.execute(
        update(subject)
        .where(
            subject.account_id == account,
            func.lower(subject.email) == email,
            subject.external_subject.startswith("claude:"),
            subject.api_key_id.in_(
                select(models.ClaudeOrgConnection.api_key_id).where(
                    models.ClaudeOrgConnection.account_id == account
                )
            ),
        )
        .values(linked_user_id=member.id)
    )


def clear_rejected_owner(db: Session, device: models.ClaudeOrgDevice) -> None:
    """Remove a contradicted claim from agent ownership and person inventory."""
    agent, report, workstation = (
        models.ManagedAgent,
        models.DiscoveryObservation,
        models.DiscoveryDevice,
    )
    db.execute(
        update(agent)
        .where(
            agent.account_id == device.account_id,
            agent.session_source_type == "claude_org_device",
            agent.session_source_id == str(device.id),
        )
        .values(owner_user_id=None)
    )
    db.execute(
        update(report)
        .where(report.account_id == device.account_id, report.source_ref == device.id)
        .values(owner_user_id=None)
    )
    db.execute(
        update(workstation)
        .where(
            workstation.account_id == device.account_id,
            workstation.reported_by_org_device_id == device.id,
        )
        .values(reported_by_user_id=None)
    )


def link_reported_agent(
    db: Session,
    device: models.ClaudeOrgDevice,
    candidate: models.DiscoveredAgentCandidate,
) -> None:
    """Attribute the device's discovered Claude Code agent without issuing a credential."""
    from . import crud_managed_agent

    if candidate.managed_agent_id is not None:
        agent = candidate.managed_agent
        if (
            agent is None
            or agent.session_source_type != "claude_org_device"
            or agent.session_source_id != str(device.id)
        ):
            return
    agent = crud_managed_agent.upsert_external_agent(
        db,
        account_id=device.account_id,
        session_source_type="claude_org_device",
        session_source_id=str(device.id),
        agent_kind=candidate.agent_kind,
        display_name="Claude Code",
        commit=False,
    )
    agent.owner_user_id = device.member_user_id
    candidate.managed_agent_id = agent.id
    db.flush()
