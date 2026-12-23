"""Account-scoped OAuth MCP connections and observed use."""

import time
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models


def observe(
    db: Session, *, account_id: UUID, user_id: UUID, client_id: str, tool_calls: int = 0
) -> None:
    """Record a verified client request or increment its tool-call count."""
    usage = models.OAuthMCPUsage
    if not tool_calls and db.scalar(
        select(usage.id).where(
            usage.account_id == account_id,
            usage.user_id == user_id,
            usage.client_id == client_id,
            usage.updated_at >= func.now() - timedelta(minutes=1),
        )
    ):
        return
    stmt = insert(usage).values(
        account_id=account_id,
        user_id=user_id,
        client_id=client_id,
        tool_calls=tool_calls,
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[usage.account_id, usage.user_id, usage.client_id],
            set_={
                "updated_at": func.greatest(usage.updated_at, func.now()),
                "tool_calls": usage.tool_calls + tool_calls,
            },
        )
    )
    db.commit()


def has_usable_grant(
    db: Session, *, account_id: UUID, user_id: UUID, client_id: str
) -> bool:
    """Whether the client can still call tools, not merely whether it is listed.

    A bound client stays listed after revocation; this requires a non-revoked,
    unexpired access or refresh token at the member's current auth generation,
    held by an active member.
    """
    now = int(time.time())
    for token in (models.OAuthMCPAccessToken, models.OAuthMCPRefreshToken):
        if db.scalar(
            select(token.id)
            .join(models.User, models.User.id == token.user_id)
            .where(
                token.account_id == account_id,
                token.user_id == user_id,
                token.client_id == client_id,
                token.is_revoked.is_(False),
                token.auth_generation >= models.User.auth_generation,
                models.User.is_active.is_(True),
                or_(token.expires_at.is_(None), token.expires_at > now),
            )
            .limit(1)
        ):
            return True
    return False


def proposal_clients(db: Session, account_id: UUID) -> list[dict[str, Any]]:
    """Return only active registrations eligible for an account rule."""
    query = connection_query(account_id=account_id, user_id=None, include_status=True)
    return [dict(row) for row in db.execute(query).mappings() if row["usable"]]


def list_connections(
    db: Session, *, account_id: UUID, user_id: UUID | None
) -> list[dict[str, Any]]:
    """List pairs with a usable access or refresh token, including older grants."""
    query = connection_query(account_id=account_id, user_id=user_id)
    return [dict(row) for row in db.execute(query).mappings()]


def connection_query(
    *, account_id: UUID, user_id: UUID | None, include_status: bool = False
) -> Any:
    """Share the exact usable and disconnected grant predicate with paged lists."""
    now = int(time.time())

    def active(token: Any) -> Any:
        """Select current grants within the viewer's membership scope."""
        query = (
            select(token.user_id, token.client_id)
            .join(models.User, models.User.id == token.user_id)
            .where(
                token.account_id == account_id,
                token.is_revoked.is_(False),
                token.auth_generation >= models.User.auth_generation,
                models.User.is_active.is_(True),
                or_(token.expires_at.is_(None), token.expires_at > now),
            )
        )
        return query.where(token.user_id == user_id) if user_id else query

    usage = models.OAuthMCPUsage
    # Keep a disconnected binding visible until an administrator clears it;
    # re-consent to the same registration must retain the ceiling.
    bound = select(usage.user_id, usage.client_id).where(
        usage.account_id == account_id, usage.tool_set_id.is_not(None)
    )
    if user_id:
        bound = bound.where(usage.user_id == user_id)
    grants = (
        active(models.OAuthMCPAccessToken)
        .union(active(models.OAuthMCPRefreshToken), bound)
        .subquery()
    )
    client = models.OAuthMCPClient
    user = models.User
    query = (
        select(
            grants.c.client_id,
            grants.c.user_id,
            client.client_name,
            usage.tool_set_id,
            func.coalesce(func.nullif(user.full_name, ""), user.username).label(
                "user_name"
            ),
            usage.created_at.label("first_use"),
            usage.updated_at.label("last_use"),
            func.coalesce(usage.tool_calls, 0).label("tool_calls"),
        )
        .select_from(grants)
        .join(user, and_(user.id == grants.c.user_id, user.account_id == account_id))
        .outerjoin(client, client.client_id == grants.c.client_id)
        .outerjoin(
            usage,
            and_(
                usage.account_id == account_id,
                usage.user_id == grants.c.user_id,
                usage.client_id == grants.c.client_id,
            ),
        )
        .order_by(
            usage.updated_at.desc().nullslast(), grants.c.client_id, grants.c.user_id
        )
    )
    if include_status:
        live = (
            active(models.OAuthMCPAccessToken)
            .union(active(models.OAuthMCPRefreshToken))
            .subquery()
        )
        query = query.add_columns(
            user.is_active.label("member_active"),
            select(live.c.user_id)
            .where(
                live.c.user_id == grants.c.user_id,
                live.c.client_id == grants.c.client_id,
            )
            .exists()
            .label("usable"),
        )
    return query


def revoke_connection(
    db: Session, *, account_id: UUID, user_id: UUID, client_id: str
) -> None:
    """Invalidate issued credentials and outstanding codes in one transaction."""
    # Token issuance and rotation lock the canonical person first. Use the same
    # order so revocation also covers credentials issued by an in-flight rotation.
    db.execute(
        select(models.Person.id)
        .join(models.User, models.User.person_id == models.Person.id)
        .where(models.User.id == user_id, models.User.account_id == account_id)
        .with_for_update(of=models.Person)
    ).all()
    for model, flag in (
        (models.OAuthMCPAuthorizationCode, "is_used"),
        (models.OAuthMCPRefreshToken, "is_revoked"),
        (models.OAuthMCPAccessToken, "is_revoked"),
    ):
        db.execute(
            update(model)
            .where(
                model.account_id == account_id,
                model.user_id == user_id,
                model.client_id == client_id,
                getattr(model, flag).is_(False),
            )
            .values({flag: True})
        )
    db.commit()
