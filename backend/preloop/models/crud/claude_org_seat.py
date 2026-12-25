"""Account-scoped reads and attribution for observed Claude seats."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Select,
    String,
    cast,
    func,
    literal,
    select,
    tuple_,
    union_all,
    update,
)
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.models.flow_runner import INVENTORY_ONLY_SOURCE
from preloop.models.models.person import normalize_email


def _observed(
    connection: models.ClaudeOrgConnection, email: str | None = None
) -> Select[Any]:
    """Group device and routed reports under the existing connection boundary."""
    device, subject = models.ClaudeOrgDevice, models.GatewaySubject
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
    # A connection-specific stable key avoids putting a seat email in a URL.
    identity = func.coalesce(observed.c.email, cast(observed.c.id, String))
    key = func.encode(
        func.sha256(
            func.convert_to(func.concat(str(connection.id), ":", identity), "UTF8")
        ),
        "hex",
    )
    query = select(
        observed.c.email,
        key.label("id"),
        func.min(observed.c.first_seen_at).label("first_seen_at"),
        func.max(observed.c.last_seen_at).label("last_seen_at"),
        func.bool_or(observed.c.verified).label("verified"),
        func.bool_or(~observed.c.verified).label("has_claimed_devices"),
    ).group_by(observed.c.email, identity)
    if email is not None:
        query = query.where(observed.c.email == normalize_email(email))
    return query


def observed_seats(
    db: Session,
    connection: models.ClaudeOrgConnection,
    email: str | None = None,
    *,
    cursor: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Page the newest seats, or look up a single address before inviting it."""
    groups = _observed(connection, email).cte("observed_groups")
    user = models.User
    member = (
        select(user.id)
        .where(
            user.account_id == connection.account_id,
            user.is_active.is_(True),
            func.lower(user.email) == groups.c.email,
        )
        .order_by((user.membership_kind == "direct").desc(), user.id)
        .limit(1)
        .scalar_subquery()
    )
    keys = (groups.c.last_seen_at, groups.c.id)
    query = select(groups, member.label("linked_user_id"))
    if cursor:
        boundary = select(*keys).where(groups.c.id == cursor).correlate(None)
        query = query.where(tuple_(*keys) < boundary.scalar_subquery())
    rows = db.execute(
        query.order_by(*(column.desc() for column in keys)).limit(limit)
    ).mappings()
    return [dict(row) for row in rows]


def observed_count(db: Session, connection: models.ClaudeOrgConnection) -> int:
    """Count the same groups without reading individual members or seat data."""
    groups = _observed(connection).with_only_columns(
        literal(1), maintain_column_froms=True
    )
    return db.scalar(select(func.count()).select_from(groups.subquery())) or 0


def enrolled_seats(db: Session, account_id: UUID) -> list[dict[str, Any]]:
    """Seats the account's Claude organization connections know from enrolled devices.

    Devices report a seat email through the plugin whether or not model
    routing sends their traffic through the gateway, so these seats exist
    even when the gateway never saw them. Rejected and offboarded devices
    and devices without an email are left out; devices of one connection
    that claim the same email form one seat.

    Args:
        db: Database session.
        account_id: Owning account.

    Returns:
        One dict per (connection, lowercased email) with ``connection_id``,
        ``connection_name``, ``email``, ``device_id`` (the most recently seen
        device), ``member_user_id``, ``verified``, ``device_count`` and
        ``last_seen_at``, most recently seen first.
    """
    device, connection = models.ClaudeOrgDevice, models.ClaudeOrgConnection
    rows = db.execute(
        select(device, connection.name)
        .join(connection, connection.id == device.connection_id)
        .where(
            device.account_id == account_id,
            connection.account_id == account_id,
            device.seat_email.is_not(None),
            device.identity_state != "rejected",
            device.bootstrap_state.not_in(("offboarded", "offboarding")),
        )
        .order_by(device.last_seen_at.desc(), device.id)
    ).all()
    seats: dict[tuple[UUID, str], dict[str, Any]] = {}
    for row, name in rows:
        email = normalize_email(row.seat_email)
        if not email:
            continue
        seat = seats.setdefault(
            (row.connection_id, email),
            {
                "connection_id": row.connection_id,
                "connection_name": name,
                "email": email,
                "device_id": row.id,
                "member_user_id": None,
                "verified": False,
                "device_count": 0,
                "last_seen_at": row.last_seen_at,
            },
        )
        seat["device_count"] += 1
        seat["verified"] = seat["verified"] or row.identity_state == "verified"
        if seat["member_user_id"] is None:
            seat["member_user_id"] = row.member_user_id
    return list(seats.values())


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


def connection_admin_id(db: Session, connection_id: Any) -> UUID | None:
    """The user who owns a connection's binding key (the connecting admin).

    Args:
        db: Database session.
        connection_id: Claude organization connection id.

    Returns:
        The admin's user id, or None when the key or connection is gone.
    """
    connection, key = models.ClaudeOrgConnection, models.ApiKey
    return db.scalar(
        select(key.user_id)
        .join(connection, connection.api_key_id == key.id)
        .where(connection.id == connection_id)
    )


def device_owner_id(db: Session, device: models.ClaudeOrgDevice) -> UUID | None:
    """Who a Claude organization device is credited to.

    The member whose email the seat claimed owns the device while that
    member is active, whether the claim is verified yet or still only
    claimed (the console marks the second with a "claimed" badge). The
    connecting admin is the fallback when no member matches, and the only
    owner of a seat whose claim was rejected.

    Args:
        db: Database session.
        device: The device.

    Returns:
        The owner's user id, or None when neither exists.
    """
    if device.identity_state != "rejected" and device.member_user_id is not None:
        member = db.get(models.User, device.member_user_id)
        if (
            member is not None
            and member.is_active
            and member.account_id == device.account_id
        ):
            return member.id
    return connection_admin_id(db, device.connection_id)


def device_owner_ids(
    db: Session, devices: list[models.ClaudeOrgDevice]
) -> dict[UUID, UUID | None]:
    """:func:`device_owner_id` for many devices in two queries.

    Args:
        db: Database session.
        devices: The devices.

    Returns:
        Owner user id (or None) per device id.
    """
    if not devices:
        return {}
    member_ids = {d.member_user_id for d in devices if d.member_user_id}
    user = models.User
    members = (
        {
            row.id: row.account_id
            for row in db.execute(
                select(user.id, user.account_id).where(
                    user.id.in_(member_ids), user.is_active.is_(True)
                )
            )
        }
        if member_ids
        else {}
    )
    connection, key = models.ClaudeOrgConnection, models.ApiKey
    admins: dict[UUID, UUID | None] = {
        connection_id: admin_id
        for connection_id, admin_id in db.execute(
            select(connection.id, key.user_id)
            .join(key, connection.api_key_id == key.id)
            .where(connection.id.in_({d.connection_id for d in devices}))
        )
    }
    owners: dict[UUID, UUID | None] = {}
    for d in devices:
        member = d.member_user_id
        if (
            d.identity_state != "rejected"
            and member is not None
            and members.get(member) == d.account_id
        ):
            owners[d.id] = member
        else:
            owners[d.id] = admins.get(d.connection_id)
    return owners


def credit_runner(db: Session, device: models.ClaudeOrgDevice) -> None:
    """Register the device's inventory-only runner to the device's owner.

    Args:
        db: Database session (not committed).
        device: The device whose owner may have changed.
    """
    _credit_org_runners(db, device.account_id, [device.id], device_owner_id(db, device))


def _credit_org_runners(
    db: Session,
    account_id: UUID,
    device_ids: Select[tuple[UUID]] | list[UUID],
    owner_id: UUID | None,
) -> None:
    """Update inventory runner registrants and the evidence they already sent.

    Args:
        db: Database session in the ownership change transaction.
        account_id: Account whose seats changed.
        device_ids: Organization devices whose runners should be re-credited.
        owner_id: New owner, or None to clear evidence of a rejected claim.
    """
    runner = models.FlowRunner
    matching = (
        runner.account_id == account_id,
        runner.claude_org_device_id.in_(device_ids),
        runner.enrollment_source == INVENTORY_ONLY_SOURCE,
    )
    if owner_id is not None:
        db.execute(
            update(runner).where(*matching).values(registered_by_user_id=owner_id)
        )
    observation = models.DiscoveryObservation
    db.execute(
        update(observation)
        .where(
            observation.account_id == account_id,
            observation.source_ref.in_(select(runner.id).where(*matching)),
        )
        .values(owner_user_id=owner_id)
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
    from . import crud_expected_device, crud_gateway_subject

    crud_expected_device.lock_account(db, account_id=account)
    member_id = crud_gateway_subject.find_member_by_email(
        db, account_id=account, email=email
    )
    if member_id != member.id:
        return
    ids = select(device.id).where(*matching)
    db.execute(update(device).where(*matching).values(member_user_id=member.id))
    _credit_org_runners(db, account, ids, member.id)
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
    # A bootstrapped machine's runner reports under the workstation
    # fingerprint and credited the connecting admin until now.
    admins = (
        select(models.ApiKey.user_id)
        .join(
            models.ClaudeOrgConnection,
            models.ClaudeOrgConnection.api_key_id == models.ApiKey.id,
        )
        .where(models.ClaudeOrgConnection.account_id == account)
    )
    db.execute(
        update(models.DiscoveryDevice)
        .where(
            models.DiscoveryDevice.account_id == account,
            models.DiscoveryDevice.workstation_fingerprint.in_(
                select(device.workstation_fingerprint).where(
                    *matching, device.runner_id.is_not(None)
                )
            ),
            models.DiscoveryDevice.reported_by_user_id.in_(admins),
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
    if device.workstation_fingerprint and device.member_user_id is not None:
        # The bootstrapped machine's runner reported for the claimed member.
        db.execute(
            update(workstation)
            .where(
                workstation.account_id == device.account_id,
                workstation.workstation_fingerprint == device.workstation_fingerprint,
                workstation.reported_by_user_id == device.member_user_id,
            )
            .values(reported_by_user_id=None)
        )


def link_reported_agent(
    db: Session,
    device: models.ClaudeOrgDevice,
    candidate: models.DiscoveredAgentCandidate,
    *,
    replace_enrollment: bool = False,
) -> None:
    """Attribute the device's discovered Claude Code agent without issuing a credential.

    Args:
        db: Database session (flushed, not committed).
        device: The Claude organization device that reported the agent.
        candidate: The discovered Claude Code row.
        replace_enrollment: Take the row over from an earlier enrollment by
            a person (an attended onboarding on the same machine). Only the
            bootstrapped machine's own reports pass it: the organization
            route is then the current account of who sits there. Another
            organization device's agent is never replaced.
    """
    from . import crud_managed_agent

    if candidate.managed_agent_id is not None:
        agent = candidate.managed_agent
        mine = (
            agent is not None
            and agent.session_source_type == "claude_org_device"
            and agent.session_source_id == str(device.id)
        )
        # A verified member's local enrollment remains authoritative for
        # their own profile. Never move credentials between principals.
        if (
            agent is not None
            and agent.session_source_type == "claude_code"
            and device.identity_state == "verified"
            and device.member_user_id is not None
            and agent.owner_user_id == device.member_user_id
            and candidate.status == "onboarded"
            and device.enrollment_os_user
            and device.enrollment_os_user
            == candidate.os_user
            == agent.enrollment_os_user
            and device.workstation_fingerprint == candidate.workstation_fingerprint
        ):
            return
        stale = (
            replace_enrollment
            and agent is not None
            and agent.session_source_type != "claude_org_device"
        )
        if not mine and not stale:
            return
    agent = crud_managed_agent.upsert_external_agent(
        db,
        account_id=device.account_id,
        session_source_type="claude_org_device",
        session_source_id=str(device.id),
        agent_kind=candidate.agent_kind,
        display_name="Claude Code",
        enrollment_hostname=candidate.hostname or device.enrollment_hostname,
        enrollment_os_user=candidate.os_user or device.enrollment_os_user,
        use_default_name=True,
        commit=False,
    )
    agent.owner_user_id = device.member_user_id
    candidate.managed_agent_id = agent.id
    db.flush()


def visible_agent_identity(account_id: object, scope: Any = None) -> Any:
    """Fold verified inventory into its visible local agent without moving keys."""
    from sqlalchemy import String, cast, func, or_, select
    from sqlalchemy.orm import aliased
    from sqlalchemy.sql.util import ClauseAdapter

    seat = models.ManagedAgent
    local = aliased(seat)
    device, candidate = models.ClaudeOrgDevice, models.DiscoveredAgentCandidate
    credential, key = models.ManagedAgentCredential, models.ApiKey
    linked = (
        select(local.id)
        .select_from(local)
        .join(candidate, candidate.managed_agent_id == local.id)
        .join(
            device, device.workstation_fingerprint == candidate.workstation_fingerprint
        )
        .join(credential, credential.managed_agent_id == local.id)
        .join(key, key.id == credential.api_key_id)
        .where(
            device.account_id == account_id,
            candidate.account_id == account_id,
            local.account_id == account_id,
            credential.account_id == account_id,
            key.account_id == account_id,
            device.identity_state == "verified",
            device.member_user_id == local.owner_user_id,
            seat.owner_user_id == local.owner_user_id,
            seat.session_source_id == cast(device.id, String),
            device.enrollment_os_user != "",
            device.enrollment_os_user == candidate.os_user,
            local.enrollment_os_user == candidate.os_user,
            candidate.status == "onboarded",
            candidate.agent_kind == "claude_code",
            local.agent_kind == candidate.agent_kind,
            local.session_source_type == "claude_code",
            credential.status == "active",
            key.is_active.is_(True),
            or_(key.expires_at.is_(None), key.expires_at > func.now()),
        )
        .correlate(seat)
    )
    if scope is not None:
        from sqlalchemy import inspect

        linked = linked.where(ClauseAdapter(inspect(local).selectable).traverse(scope))
    return or_(
        seat.account_id != account_id,
        seat.session_source_type.is_distinct_from("claude_org_device"),
        ~linked.exists(),
    )
