"""CRUD operations for account activation milestones."""

from datetime import datetime, timezone
from typing import Dict, List, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models.account_milestone import AccountMilestone
from ..models.api_usage import ApiUsage
from .api_usage import gateway_action_condition
from .base import CRUDBase

ACTIVATION_MILESTONES = frozenset({"first_agent", "first_flow"})

#: The account's very first model call through the gateway ended in an error.
FIRST_CALL_FAILED = "first_call_failed"


class CRUDAccountMilestone(CRUDBase[AccountMilestone]):
    """CRUD operations for account milestones."""

    def create_if_absent(
        self,
        db: Session,
        *,
        account_id: UUID,
        milestone: str,
        achieved_at: Optional[datetime] = None,
        meta: Optional[dict] = None,
        commit: bool = True,
    ) -> bool:
        """Idempotently record a milestone.

        Returns:
            True only when the milestone was newly recorded.
        """
        statement = (
            pg_insert(AccountMilestone)
            .values(
                account_id=account_id,
                milestone=milestone,
                achieved_at=achieved_at or datetime.now(timezone.utc),
                meta=meta,
            )
            .on_conflict_do_nothing(constraint="uq_account_milestone_account_milestone")
            .returning(AccountMilestone.id)
        )
        inserted = db.execute(statement).first() is not None
        if commit:
            db.commit()
        return inserted

    def record_first_call_failed(
        self,
        db: Session,
        *,
        account_id: UUID,
        status_code: int,
        error_class: Optional[str],
        usage_id: Optional[UUID] = None,
        commit: bool = True,
    ) -> bool:
        """Record that the account's first gateway call failed.

        Written only when no other gateway call of the account exists, so a
        failure after a call that worked never counts. Stores the status code
        and the error class; never the message, the model or any content.

        Args:
            db: Database session.
            account_id: Account that made the call.
            status_code: HTTP status the agent received.
            error_class: The gateway's class for the failure, when it has one.
            usage_id: Usage row of this call, which is not an earlier call.
            commit: Commit the row.

        Returns:
            True only when the fact was newly recorded.
        """
        earlier = select(ApiUsage.id).where(
            ApiUsage.account_id == account_id, gateway_action_condition()
        )
        if usage_id is not None:
            earlier = earlier.where(ApiUsage.id != usage_id)
        if db.scalar(earlier.limit(1)) is not None:
            return False
        return self.create_if_absent(
            db,
            account_id=account_id,
            milestone=FIRST_CALL_FAILED,
            meta={"status_code": status_code, "error_class": error_class},
            commit=commit,
        )

    def get_for_account(
        self, db: Session, *, account_id: UUID
    ) -> List[AccountMilestone]:
        """All milestones for an account, oldest first."""
        return (
            db.query(AccountMilestone)
            .filter(AccountMilestone.account_id == account_id)
            .order_by(AccountMilestone.achieved_at.asc())
            .all()
        )

    def count_by_milestone(
        self, db: Session, *, since: Optional[datetime] = None
    ) -> Dict[str, int]:
        """Number of accounts having achieved each milestone."""
        from sqlalchemy import func

        query = db.query(AccountMilestone.milestone, func.count(AccountMilestone.id))
        if since is not None:
            query = query.filter(AccountMilestone.achieved_at >= since)
        return dict(query.group_by(AccountMilestone.milestone).all())


crud_account_milestone = CRUDAccountMilestone(AccountMilestone)
