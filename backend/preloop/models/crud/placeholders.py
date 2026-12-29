"""Bounded, batched storage for opaque tool result mappings."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models

Row = models.ToolPlaceholder
ACCOUNT_CAP = 32768
SCOPE_CAP = 8192
_BATCH = 2000


@dataclass(frozen=True)
class Scope:
    """Authenticated owner and keyed scope, including narrower session identity."""

    account_id: UUID
    user_id: UUID | None
    api_key_id: UUID | None
    family_id: UUID | None
    digest: bytes


def credential(
    db: Session,
    *,
    account: UUID,
    user: UUID | None,
    key: UUID | None,
    access: UUID | None,
    client: str | None,
    now: float,
) -> tuple[bool, UUID | None]:
    """Lock a live credential against revocation until this operation ends."""
    if key:
        api = models.ApiKey
        live = db.scalar(
            select(api.id)
            .where(
                api.id == key,
                api.account_id == account,
                api.is_active.is_(True),
                or_(
                    api.expires_at.is_(None),
                    api.expires_at
                    > datetime.fromtimestamp(now, UTC).replace(tzinfo=None),
                ),
            )
            .with_for_update(read=True)
        )
        return live is not None, None
    if access and user and client:
        token = models.OAuthMCPAccessToken
        family = db.scalar(
            select(func.coalesce(token.family_id, token.id))
            .where(
                token.id == access,
                token.account_id == account,
                token.user_id == user,
                token.client_id == client,
                token.is_revoked.is_(False),
                or_(token.expires_at.is_(None), token.expires_at > now),
            )
            .with_for_update(read=True)
        )
        return family is not None, family
    return not (access or client), None


def issue(
    db: Session,
    scope: Scope,
    wanted: list[bytes],
    seal: Callable[[bytes], tuple[str, str]],
    grants: dict[str, Any],
    *,
    now: float,
    ttl: int,
) -> dict[bytes, str]:
    """Reuse existing tokens and reserve capacity atomically across workers.

    The short account lock covers the two quotas and the grant union. A unique
    fingerprint and conflict reread also protect against concurrent inserts.
    """
    db.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended("tool-placeholder:" + str(scope.account_id), 0)
            )
        )
    )
    result: dict[bytes, str] = {}
    expired = []
    extend = []
    for start in range(0, len(wanted), _BATCH):
        rows = db.execute(
            select(Row.fingerprint, Row.token, Row.expires_at, Row.grants).where(
                Row.scope == scope.digest,
                Row.fingerprint.in_(wanted[start : start + _BATCH]),
            )
        )
        for fp, token, expires, existing in rows:
            if expires <= now:
                expired.append(token)
            else:
                result[fp] = token
                if any(existing.get(k) != v for k, v in grants.items()):
                    extend.append(token)
    if extend:
        db.execute(
            update(Row)
            .where(Row.token.in_(extend))
            .values(grants=Row.grants.concat(grants))
        )
    if len(result) == len(wanted):
        return result
    if expired:
        # Keep the old ciphertext only for a pending approval. Never let a
        # subsequent lookup renew the old handle or inherit its grants.
        db.execute(update(Row).where(Row.token.in_(expired)).values(fingerprint=None))
    account_count, scope_count = db.execute(
        select(func.count(), func.count().filter(Row.scope == scope.digest)).where(
            Row.account_id == scope.account_id, Row.retain_until > now
        )
    ).one()
    room = min(ACCOUNT_CAP - account_count, SCOPE_CAP - scope_count)
    pending: list[dict[str, Any]] = []
    for fp in wanted:
        if len(pending) >= room:
            break
        if fp not in result:
            token, ciphertext = seal(fp)
            pending.append(
                dict(
                    account_id=scope.account_id,
                    user_id=scope.user_id,
                    api_key_id=scope.api_key_id,
                    family_id=scope.family_id,
                    scope=scope.digest,
                    fingerprint=fp,
                    token=token,
                    ciphertext=ciphertext,
                    grants=grants,
                    expires_at=now + ttl,
                    retain_until=now + ttl,
                    holds={},
                )
            )
    for start in range(0, len(pending), _BATCH):
        batch = pending[start : start + _BATCH]
        stmt = (
            insert(Row)
            .on_conflict_do_nothing(index_elements=[Row.fingerprint])
            .returning(Row.fingerprint, Row.token)
        )
        for fingerprint, token in db.execute(stmt, batch):
            result[fingerprint] = token
        missing = [
            item["fingerprint"] for item in batch if item["fingerprint"] not in result
        ]
        if missing:
            for fingerprint, token in db.execute(
                select(Row.fingerprint, Row.token).where(
                    Row.scope == scope.digest,
                    Row.fingerprint.in_(missing),
                    Row.expires_at > now,
                )
            ):
                result[fingerprint] = token
    return result


def read(
    db: Session,
    scope: Scope,
    tokens: set[str],
    *,
    now: float,
    approval: str | None = None,
) -> dict[str, models.ToolPlaceholder]:
    """Read one bounded set. Only a specific approved call can use a hold."""
    if not tokens or len(tokens) > SCOPE_CAP:
        return {}
    rows = db.scalars(
        select(Row).where(
            Row.scope == scope.digest, Row.token.in_(tokens), Row.retain_until > now
        )
    ).all()
    if approval and any(approval in row.holds for row in rows):
        if any(row.holds.get(approval, 0) <= now for row in rows):
            return {}
        # Code Mode sets its context only after the trace has an approved
        # decision. Ordinary requests must also still be approved in storage.
        if not approval.startswith("code:"):
            request = models.ApprovalRequest
            if not db.scalar(
                select(request.id).where(
                    request.id == UUID(approval),
                    request.account_id == scope.account_id,
                    request.status == "approved",
                    request.expires_at
                    > datetime.fromtimestamp(now, UTC).replace(tzinfo=None),
                )
            ):
                return {}
        return {row.token: row for row in rows}
    return {row.token: row for row in rows if row.expires_at > now}


def hold(
    db: Session,
    scope: Scope,
    tokens: set[str],
    *,
    approval: str,
    until: float,
    now: float,
) -> bool:
    """Pin only live mappings for the trusted approval id and deadline."""
    if not tokens or len(tokens) > SCOPE_CAP or until <= now:
        return False
    held = db.scalars(
        update(Row)
        .where(Row.scope == scope.digest, Row.token.in_(tokens), Row.expires_at > now)
        .values(
            holds=Row.holds.concat({approval: until}),
            retain_until=func.greatest(Row.retain_until, until),
        )
        .returning(Row.token)
    )
    return set(held) == tokens


def purge(db: Session, *, now: float, account_id: str | None = None) -> int:
    """Delete an indexed batch of expired ciphertext, including idle accounts."""
    batch = select(Row.id).where(Row.retain_until <= now)
    if account_id:
        batch = batch.where(Row.account_id == UUID(account_id))
    batch = (
        batch.order_by(Row.retain_until).limit(10000).with_for_update(skip_locked=True)
    )
    count = len(
        db.scalars(delete(Row).where(Row.id.in_(batch)).returning(Row.id)).all()
    )
    db.commit()
    return count
