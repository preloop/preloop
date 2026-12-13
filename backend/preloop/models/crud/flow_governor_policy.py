"""CRUD operations for the account flow governor policy (#2542)."""

from __future__ import annotations

import uuid
from typing import Any, List, Optional, Union

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models

from .base import CRUDBase


class GovernorRevisionConflictError(Exception):
    """The caller's revision is not the stored one."""

    def __init__(self, current: int) -> None:
        super().__init__(f"flow governor policy is at revision {current}")
        self.current = current


class CRUDFlowGovernorPolicy(CRUDBase[models.FlowGovernorPolicy]):
    """Read and replace the one governor policy an account may hold.

    No row reads the same as a disabled policy with no rules at revision 0.
    """

    def get_for_account(
        self, db: Session, *, account_id: Union[uuid.UUID, str]
    ) -> Optional[models.FlowGovernorPolicy]:
        """Return the account's policy row, or None when it never saved one.

        Args:
            db: Database session.
            account_id: Account to read.

        Returns:
            The policy row or None.
        """
        return (
            db.query(models.FlowGovernorPolicy)
            .filter(models.FlowGovernorPolicy.account_id == account_id)
            .first()
        )

    def replace(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        enabled: bool,
        rules: List[Any],
        escalate_after_hours: Optional[int],
        expected_revision: Optional[int] = None,
        updated_by_user_id: Optional[Union[uuid.UUID, str]] = None,
    ) -> models.FlowGovernorPolicy:
        """Replace the account's policy, creating the row on first save.

        Args:
            db: Database session; committed here.
            account_id: Account that owns the policy.
            enabled: Whether governed flows are held at all.
            rules: Validated rule documents (JSON-serializable).
            escalate_after_hours: Escalation period, or None to turn it off.
            expected_revision: The revision the caller read (0 when there
                was no row). None skips the check.
            updated_by_user_id: User making the change, for audit.

        Returns:
            The stored row with its new revision.

        Raises:
            GovernorRevisionConflictError: ``expected_revision`` is stale, or
                another first save inserted the row concurrently.
        """
        row = (
            db.query(models.FlowGovernorPolicy)
            .filter(models.FlowGovernorPolicy.account_id == account_id)
            .with_for_update()
            .first()
        )
        current = int(row.revision) if row is not None else 0
        if expected_revision is not None and expected_revision != current:
            raise GovernorRevisionConflictError(current)
        if row is None:
            row = models.FlowGovernorPolicy(account_id=account_id, revision=0)
            db.add(row)
        row.enabled = enabled
        row.rules = list(rules)
        row.escalate_after_hours = escalate_after_hours
        row.revision = current + 1
        row.updated_by_user_id = updated_by_user_id
        try:
            db.commit()
        except IntegrityError:
            # Two first saves raced: the other one inserted the row. The
            # caller read revision 0, which is now stale.
            db.rollback()
            winner = self.get_for_account(db, account_id=account_id)
            raise GovernorRevisionConflictError(
                int(winner.revision) if winner is not None else 0
            ) from None
        db.refresh(row)
        return row


crud_flow_governor_policy = CRUDFlowGovernorPolicy(models.FlowGovernorPolicy)
