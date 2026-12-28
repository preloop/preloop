"""Account-scoped storage for private pinned review approvals."""

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models


def active(
    db: Session, *, account_id: UUID, flow_id: UUID
) -> models.ReviewContextGrant | None:
    """Refresh the exact active approval even in a long-lived worker session."""
    return (
        db.query(models.ReviewContextGrant)
        .filter_by(account_id=account_id, flow_id=flow_id, revoked_at=None)
        .populate_existing()
        .one_or_none()
    )


def create(
    db: Session,
    *,
    actor: models.User,
    flow: models.Flow,
    pins: list[dict[str, Any]],
    scope: dict[str, Any],
) -> UUID:
    """Insert under the flow lock in the administrator's approval transaction."""
    config = flow.git_clone_config
    if (
        not isinstance(config, dict)
        or flow.account_id != actor.account_id
        or len(config["repositories"]) != 1
    ):
        raise PermissionError("Dependency approval requires a dedicated flow")
    repository = {**config["repositories"][0], "context_repositories": pins}
    flow.git_clone_config = {**config, "repositories": [repository]}
    db.flush()
    row = models.ReviewContextGrant(
        account_id=actor.account_id,
        flow_id=flow.id,
        granted_by_user_id=actor.id,
        scope={**scope, "revision": flow.config_revision},
    )
    db.add(row)
    db.flush()
    grant_id = row.id
    db.commit()
    return grant_id


def revoke(db: Session, *, actor: models.User, grant_id: UUID) -> None:
    """Revoke just the chosen grant, never a later replacement."""
    row = (
        db.query(models.ReviewContextGrant)
        .filter_by(id=grant_id, account_id=actor.account_id, revoked_at=None)
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )
    if row is None:
        raise PermissionError("Dependency grant unavailable")
    row.revoked_at = datetime.now(timezone.utc)
    row.revoked_by_user_id = actor.id
    db.commit()


def claim_comparison(db: Session, *, execution_id: UUID, grant_id: UUID) -> None:
    """Reserve one paid call per execution even across worker handoffs."""
    from sqlalchemy.dialects.postgresql import insert

    receipt = models.ReviewContextReceipt
    claimed = db.execute(
        insert(receipt)
        .values(id=execution_id, grant_id=grant_id, digest="pending")
        .on_conflict_do_nothing(index_elements=[receipt.id])
        .returning(receipt.id)
    ).scalar_one_or_none()
    if claimed is None:
        raise PermissionError("Comparison already requested")
    db.commit()


def record_receipt(
    db: Session, *, execution_id: UUID, grant_id: UUID, digest: str
) -> None:
    """Finalize a pending comparison once in the execution receipt transaction."""
    receipt = models.ReviewContextReceipt
    updated = (
        db.query(receipt)
        .filter_by(id=execution_id, grant_id=grant_id, digest="pending")
        .update({"digest": digest})
    )
    if updated != 1:
        raise PermissionError("Missing or finalized comparison")


def verifies_receipt(
    db: Session, *, execution_id: UUID, grant_id: UUID, digest: str
) -> bool:
    """Match the original controller digest while the same grant remains active."""
    receipt = models.ReviewContextReceipt
    grant = models.ReviewContextGrant
    return (
        db.query(receipt.id)
        .join(grant, grant.id == receipt.grant_id)
        .filter(
            receipt.id == execution_id,
            receipt.grant_id == grant_id,
            receipt.digest == digest,
            grant.revoked_at.is_(None),
        )
        .first()
        is not None
    )


def clear(db: Session, *, flow: models.Flow) -> None:
    """Remove pins under the disabled flow lock after owner revocation."""
    config = flow.git_clone_config
    if not isinstance(config, dict) or not isinstance(config.get("repositories"), list):
        raise ValueError("Missing pinned repository")
    (repo,) = config["repositories"]
    if not isinstance(repo, dict) or not repo.get("context_repositories"):
        raise ValueError("Missing pinned repository")
    flow.git_clone_config = {
        **config,
        "repositories": [
            {k: v for k, v in repo.items() if k != "context_repositories"}
        ],
    }
    db.commit()
