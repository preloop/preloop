"""CRUD for scoped work selections and their per-target receipts."""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session

from preloop.models import models

from .base import CRUDBase

WorkSelection = models.WorkSelection
WorkSelectionItem = models.WorkSelectionItem


class CRUDWorkSelection(CRUDBase[WorkSelection]):
    """Selections are written once at preview; apply fills item receipts."""

    def create_with_items(
        self,
        db: Session,
        *,
        account_id: Any,
        actor_user_id: Any,
        kind: str,
        action: str,
        query_hash: str,
        filters: Dict[str, Any],
        expires_at: datetime,
        items: List[Dict[str, Any]],
    ) -> WorkSelection:
        """Freeze a selection and its targets in one transaction.

        Args:
            db: Database session.
            account_id: Owning account.
            actor_user_id: The person who previewed it.
            kind: ``run``, ``flow`` or ``runner``.
            action: The previewed action.
            query_hash: Hash of the scope that produced the targets.
            filters: The scope as sent, for the record.
            expires_at: After this, apply is refused.
            items: One dict per target with ``target_id``, ``revision``,
                ``name``, ``subject``, ``preview_outcome``, ``preview_reason``.

        Returns:
            The committed selection.
        """
        selection = WorkSelection(
            account_id=account_id,
            actor_user_id=actor_user_id,
            kind=kind,
            action=action,
            query_hash=query_hash,
            filters=filters,
            state="previewed",
            expires_at=expires_at,
        )
        db.add(selection)
        db.flush()
        if items:
            db.bulk_insert_mappings(
                WorkSelectionItem,  # type: ignore[arg-type]
                [
                    {**item, "selection_id": selection.id, "position": index}
                    for index, item in enumerate(items)
                ],
            )
        db.commit()
        db.refresh(selection)
        return selection

    def get_for_actor(
        self, db: Session, *, selection_id: Any, account_id: Any, user_id: Any
    ) -> Optional[WorkSelection]:
        """A selection the caller previewed, or None."""
        return (
            db.query(WorkSelection)
            .filter(
                WorkSelection.id == selection_id,
                WorkSelection.account_id == account_id,
                WorkSelection.actor_user_id == user_id,
            )
            .first()
        )

    def lock(self, db: Session, *, selection_id: Any) -> Optional[WorkSelection]:
        """Lock a selection row for an apply step."""
        return (
            db.query(WorkSelection)
            .filter(WorkSelection.id == selection_id)
            .populate_existing()
            .with_for_update()
            .first()
        )

    def list_items(
        self,
        db: Session,
        *,
        selection_id: Any,
        after_position: int = -1,
        limit: int = 50,
        outcome: Optional[str] = None,
    ) -> List[WorkSelectionItem]:
        """One page of items in preview order.

        Args:
            db: Database session.
            selection_id: The selection.
            after_position: Last position of the previous page.
            limit: Rows to return.
            outcome: Keep only items whose current outcome (the apply receipt
                when there is one, else the preview outcome) equals this.

        Returns:
            Items.
        """
        query = db.query(WorkSelectionItem).filter(
            WorkSelectionItem.selection_id == selection_id,
            WorkSelectionItem.position > after_position,
        )
        if outcome:
            query = query.filter(
                func.coalesce(
                    WorkSelectionItem.apply_outcome, WorkSelectionItem.preview_outcome
                )
                == outcome
            )
        return query.order_by(WorkSelectionItem.position).limit(limit).all()

    def pending_items(
        self, db: Session, *, selection_id: Any, limit: int
    ) -> List[WorkSelectionItem]:
        """Eligible items without a receipt yet, in preview order."""
        return (
            db.query(WorkSelectionItem)
            .filter(
                WorkSelectionItem.selection_id == selection_id,
                WorkSelectionItem.preview_outcome == "eligible",
                WorkSelectionItem.apply_outcome.is_(None),
            )
            .order_by(WorkSelectionItem.position)
            .limit(limit)
            .all()
        )

    def counts(self, db: Session, *, selection_id: Any) -> Dict[str, int]:
        """Item counts by preview outcome and by apply receipt.

        Returns:
            ``eligible``, ``already``, ``blocked`` (preview), ``changed``
            (preview-time drift, always 0 today) plus ``applied``,
            ``changed``, ``failed``, ``rejected`` and ``already`` receipts
            merged in, and ``pending`` eligible items without a receipt.
        """
        rows = (
            db.query(
                WorkSelectionItem.preview_outcome,
                WorkSelectionItem.apply_outcome,
                func.count(),
            )
            .filter(WorkSelectionItem.selection_id == selection_id)
            .group_by(
                WorkSelectionItem.preview_outcome, WorkSelectionItem.apply_outcome
            )
            .all()
        )
        counts: Dict[str, int] = {
            key: 0
            for key in (
                "eligible",
                "already",
                "blocked",
                "changed",
                "applied",
                "failed",
                "rejected",
                "pending",
            )
        }
        for preview, applied, number in rows:
            number = int(number)
            if preview == "eligible":
                counts["eligible"] += number
                if applied is None:
                    counts["pending"] += number
                else:
                    counts[applied] = counts.get(applied, 0) + number
            else:
                counts[preview] = counts.get(preview, 0) + number
        return counts

    def record_receipt(
        self,
        db: Session,
        *,
        item: WorkSelectionItem,
        outcome: str,
        reason: Optional[str],
        at: datetime,
    ) -> None:
        """Store one item's apply receipt (flushed; the caller commits)."""
        item.apply_outcome = outcome
        item.apply_reason = reason
        item.applied_at = at
        db.add(item)
        db.flush()

    def set_state(
        self,
        db: Session,
        *,
        selection: WorkSelection,
        state: str,
        idempotency_key: Optional[str] = None,
        applied_at: Optional[datetime] = None,
    ) -> WorkSelection:
        """Move a selection's state and commit."""
        selection.state = state
        if idempotency_key is not None:
            selection.idempotency_key = idempotency_key
        if applied_at is not None:
            selection.applied_at = applied_at
        db.add(selection)
        db.commit()
        db.refresh(selection)
        return selection


crud_work_selection = CRUDWorkSelection(WorkSelection)


def selection_id_or_none(value: Any) -> Optional[UUID]:
    """Parse a selection id, or None when malformed."""
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None
