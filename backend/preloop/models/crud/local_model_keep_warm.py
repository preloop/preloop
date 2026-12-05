"""CRUD for keep-warm state of local models (#2779)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, Iterable, Optional
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models.local_model_keep_warm import LocalModelKeepWarm
from .base import CRUDBase


class CRUDLocalModelKeepWarm(CRUDBase[LocalModelKeepWarm]):
    """Lease and last-outcome rows for the keep-warm ping."""

    def claim(
        self,
        db: Session,
        *,
        account_id: UUID,
        ai_model_id: UUID,
        now: datetime,
        lease: timedelta,
    ) -> bool:
        """Take the model's ping lease if nobody holds it. Commits.

        Args:
            db: Database session.
            account_id: Account that owns the model.
            ai_model_id: The local model.
            now: Current time (aware UTC).
            lease: How long the lease lasts if it is never released.

        Returns:
            True when this caller holds the lease and may ping.
        """
        db.execute(
            pg_insert(LocalModelKeepWarm)
            .values(account_id=account_id, ai_model_id=ai_model_id)
            .on_conflict_do_nothing(index_elements=["ai_model_id"])
        )
        claimed = db.execute(
            update(LocalModelKeepWarm)
            .where(
                LocalModelKeepWarm.ai_model_id == ai_model_id,
                or_(
                    LocalModelKeepWarm.lease_until.is_(None),
                    LocalModelKeepWarm.lease_until <= now,
                ),
            )
            .values(lease_until=now + lease, last_attempt_at=now)
            .returning(LocalModelKeepWarm.id)
            .execution_options(synchronize_session=False)
        ).scalar_one_or_none()
        db.commit()
        return claimed is not None

    def release(
        self,
        db: Session,
        *,
        ai_model_id: UUID,
        now: datetime,
        latency_ms: int,
        failure_reason: Optional[str] = None,
    ) -> None:
        """Record the ping's outcome and drop the lease. Commits.

        Args:
            db: Database session.
            ai_model_id: The local model.
            now: When the ping ended (aware UTC).
            latency_ms: Wall time of the ping.
            failure_reason: Reason code on failure; ``None`` on success.
        """
        values: Dict[str, object] = {
            "lease_until": None,
            "last_latency_ms": int(latency_ms),
        }
        if failure_reason is None:
            values["last_success_at"] = now
        else:
            values["last_failure_at"] = now
            values["last_failure_reason"] = failure_reason[:64]
        db.execute(
            update(LocalModelKeepWarm)
            .where(LocalModelKeepWarm.ai_model_id == ai_model_id)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        db.commit()

    def get_for_models(
        self, db: Session, *, account_id: UUID, ai_model_ids: Iterable[UUID]
    ) -> Dict[UUID, LocalModelKeepWarm]:
        """State rows of ``ai_model_ids`` in the account, by model id.

        Args:
            db: Database session.
            account_id: Owning account.
            ai_model_ids: Models to read.

        Returns:
            Rows by model id; models never pinged are absent.
        """
        ids = list(ai_model_ids)
        if not ids:
            return {}
        rows = db.execute(
            select(LocalModelKeepWarm).where(
                LocalModelKeepWarm.account_id == account_id,
                LocalModelKeepWarm.ai_model_id.in_(ids),
            )
        ).scalars()
        return {row.ai_model_id: row for row in rows}


crud_local_model_keep_warm = CRUDLocalModelKeepWarm(LocalModelKeepWarm)
