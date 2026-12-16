"""CRUD operations for UserInvitation model."""

import hashlib
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from preloop.models import models

from ..models.user_invitation import UserInvitation, UserInvitationStatus
from .base import CRUDBase


def split_ids(value: Optional[str]) -> list[uuid.UUID]:
    """Parse a stored comma-separated id column.

    Args:
        value: Stored ``role_ids`` or ``team_ids`` value.

    Returns:
        The ids in stored order.
    """
    return [
        uuid.UUID(part.strip()) for part in (value or "").split(",") if part.strip()
    ]


@contextmanager
def role_grant_session(db: Session) -> Iterator[Session]:
    """Contain provider commits in savepoints on the acceptance connection.

    The caller owns the outer transaction. A provider may commit once per
    assignment and a subsequent failure still rolls back the entire invite.
    """
    db.flush()
    with Session(
        bind=db.connection(), join_transaction_mode="create_savepoint"
    ) as grants:
        yield grants
        if grants.in_transaction():
            grants.commit()


def _clear_pending_references(invitation: UserInvitation) -> None:
    """Drop the set reference that only a pending invitation may hold."""
    invitation.tool_set_id = None


class CRUDUserInvitation(CRUDBase[UserInvitation]):
    """CRUD operations for UserInvitation model."""

    def get_by_token(self, db: Session, *, token: str) -> Optional[UserInvitation]:
        """Get invitation by token.

        Args:
            db: Database session.
            token: Invitation token.

        Returns:
            UserInvitation if found, None otherwise.
        """
        return db.query(UserInvitation).filter(UserInvitation.token == token).first()

    def get_by_email(
        self, db: Session, *, email: str, account_id: str | uuid.UUID
    ) -> Optional[UserInvitation]:
        """Get pending invitation by email for an account.

        Args:
            db: Database session.
            email: Email address.
            account_id: Account ID.

        Returns:
            Pending UserInvitation if found, None otherwise.
        """
        return (
            db.query(UserInvitation)
            .filter(
                func.lower(UserInvitation.email) == email.strip().lower(),
                UserInvitation.account_id == account_id,
                UserInvitation.status == UserInvitationStatus.PENDING,
                UserInvitation.expires_at > datetime.now(timezone.utc),
            )
            .first()
        )

    def get_by_account(
        self,
        db: Session,
        *,
        account_id: str | uuid.UUID,
        status: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> List[UserInvitation]:
        """Get invitations for an account.

        Args:
            db: Database session.
            account_id: Account ID.
            status: Optional status filter.
            skip: Number of records to skip.
            limit: Maximum number of records to return.

        Returns:
            List of invitations.
        """
        query = db.query(UserInvitation).filter(UserInvitation.account_id == account_id)
        if status:
            query = query.filter(UserInvitation.status == status)
        return query.offset(skip).limit(limit).all()

    def count_by_account(
        self, db: Session, *, account_id: uuid.UUID, status: Optional[str] = None
    ) -> int:
        """Count invitations in an account with the same filter as the list."""
        query = db.query(UserInvitation).filter(UserInvitation.account_id == account_id)
        if status:
            query = query.filter(UserInvitation.status == status)
        return query.count()

    def get_pending(
        self, db: Session, *, account_id: str, skip: int = 0, limit: int = 100
    ) -> List[UserInvitation]:
        """Get pending invitations for an account.

        Args:
            db: Database session.
            account_id: Account ID.
            skip: Number of records to skip.
            limit: Maximum number of records to return.

        Returns:
            List of pending invitations.
        """
        return (
            db.query(UserInvitation)
            .filter(
                UserInvitation.account_id == account_id,
                UserInvitation.status == UserInvitationStatus.PENDING,
            )
            .offset(skip)
            .limit(limit)
            .all()
        )

    def accept(
        self, db: Session, *, invitation_id: uuid.UUID, user_id: uuid.UUID
    ) -> Optional[UserInvitation]:
        """Mark an invitation as accepted.

        Args:
            db: Database session.
            invitation_id: Invitation ID.
            user_id: ID of the user created from this invitation.

        Returns:
            Updated invitation if found, None otherwise.
        """
        invitation = (
            db.query(UserInvitation).filter(UserInvitation.id == invitation_id).first()
        )
        if invitation:
            invitation.status = UserInvitationStatus.ACCEPTED
            invitation.accepted_at = datetime.now(timezone.utc)
            invitation.accepted_by = user_id
            _clear_pending_references(invitation)
            db.add(invitation)
            db.commit()
            db.refresh(invitation)
        return invitation

    def cancel(
        self, db: Session, *, invitation_id: uuid.UUID
    ) -> Optional[UserInvitation]:
        """Cancel an invitation.

        Args:
            db: Database session.
            invitation_id: Invitation ID.

        Returns:
            Updated invitation if found, None otherwise.
        """
        invitation = (
            db.query(UserInvitation).filter(UserInvitation.id == invitation_id).first()
        )
        if invitation:
            invitation.status = UserInvitationStatus.CANCELLED
            _clear_pending_references(invitation)
            db.add(invitation)
            db.commit()
            db.refresh(invitation)
        return invitation

    def lock(
        self, db: Session, *, invitation_id: uuid.UUID, account_id: uuid.UUID
    ) -> Optional[UserInvitation]:
        """Lock one invitation row of an account and reload it.

        Args:
            db: Database session; the lock lasts until it commits or rolls back.
            invitation_id: Invitation ID.
            account_id: Account that must own the invitation.

        Returns:
            The freshly read invitation, or None.
        """
        return (
            db.query(UserInvitation)
            .filter(
                UserInvitation.id == invitation_id,
                UserInvitation.account_id == account_id,
            )
            .with_for_update()
            .populate_existing()
            .one_or_none()
        )

    def cancel_locked(self, db: Session, *, invitation: UserInvitation) -> None:
        """Cancel a locked pending invitation without committing.

        Args:
            db: Database session holding the row lock.
            invitation: Invitation returned by :meth:`lock`.
        """
        invitation.status = UserInvitationStatus.CANCELLED
        _clear_pending_references(invitation)
        db.add(invitation)
        db.flush()

    def scope_digest(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        role_ids: Iterable[uuid.UUID],
        team_ids: Iterable[uuid.UUID],
        tool_set_id: Optional[uuid.UUID],
        workflow_id: Optional[uuid.UUID],
    ) -> str:
        """Hash the reviewed scope as it exists in the database right now.

        The digest covers the role and team ids (with whether each still
        exists in the account and the team's own set), the tool set with its
        current members, rules and flags, and the approver workflow. Any
        change to these between issue and acceptance changes the digest.

        Args:
            db: Database session.
            account_id: Account that owns the invitation.
            role_ids: Roles the invitation grants.
            team_ids: Teams the invitation joins.
            tool_set_id: Tool set assigned at insert, if any.
            workflow_id: Workflow the invitee joins as approver, if any.

        Returns:
            Lowercase sha256 hex digest of the canonical JSON.
        """
        roles = []
        for role_id in sorted({str(r) for r in role_ids}):
            role = db.get(models.Role, uuid.UUID(role_id))
            present = role is not None and role.account_id in (None, account_id)
            roles.append([role_id, present])
        teams = []
        for team_id in sorted({str(t) for t in team_ids}):
            team = db.get(models.Team, uuid.UUID(team_id))
            if team is None or team.account_id != account_id:
                teams.append([team_id, False, None])
            else:
                set_ref = str(team.tool_set_id) if team.tool_set_id else None
                teams.append([team_id, True, set_ref])
        tool_set: Any = None
        if tool_set_id is not None:
            row = db.get(models.ToolSet, tool_set_id)
            if row is None or row.account_id != account_id:
                tool_set = {"id": str(tool_set_id), "present": False}
            else:
                db.refresh(row)
                tool_set = {
                    "id": str(row.id),
                    "present": True,
                    "enabled": bool(row.enabled),
                    "include_builtins": bool(row.include_builtins),
                    "read_only": bool(row.read_only),
                    "members": sorted(
                        [str(m.mcp_server_id or ""), m.tool_name or ""]
                        for m in row.members
                    ),
                    "rules": sorted(
                        [str(r.mcp_server_id or ""), r.tool_name, r.decision]
                        for r in row.rules
                    ),
                }
        workflow: Any = None
        if workflow_id is not None:
            found = db.get(models.ApprovalWorkflow, workflow_id)
            workflow = {
                "id": str(workflow_id),
                "present": found is not None and found.account_id == account_id,
            }
        canonical = json.dumps(
            {
                "v": 1,
                "roles": roles,
                "teams": teams,
                "tool_set": tool_set,
                "workflow": workflow,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    def current_digest(self, db: Session, invitation: UserInvitation) -> str:
        """Recompute the digest from an invitation's current references.

        Args:
            db: Database session.
            invitation: Invitation whose stored scope to hash.

        Returns:
            The digest of the scope as stored now.
        """
        return self.scope_digest(
            db,
            account_id=invitation.account_id,
            role_ids=split_ids(invitation.role_ids),
            team_ids=split_ids(invitation.team_ids),
            tool_set_id=invitation.tool_set_id,
            workflow_id=invitation.workflow_id,
        )

    def add_workflow_approver(
        self,
        db: Session,
        *,
        workflow_id: uuid.UUID,
        account_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> None:
        """Add a user to a workflow's approvers under a row lock, flush only.

        Args:
            db: Database session.
            workflow_id: Workflow ID.
            account_id: Account that must own the workflow.
            user_id: New approver.

        Raises:
            LookupError: The workflow no longer exists in the account.
        """
        workflow = (
            db.query(models.ApprovalWorkflow)
            .filter(
                models.ApprovalWorkflow.id == workflow_id,
                models.ApprovalWorkflow.account_id == account_id,
            )
            .with_for_update()
            .one_or_none()
        )
        if workflow is None:
            raise LookupError("Approval workflow unavailable")
        approvers = list(workflow.approver_user_ids or [])
        if user_id not in approvers:
            workflow.approver_user_ids = [*approvers, user_id]
        db.add(workflow)
        db.flush()

    def release_expired_set(
        self, db: Session, *, account_id: uuid.UUID, set_id: uuid.UUID
    ) -> None:
        """Release finished invitations before deleting an otherwise unused set."""
        now = datetime.now(timezone.utc)
        rows = (
            db.query(UserInvitation)
            .filter(
                UserInvitation.account_id == account_id,
                UserInvitation.tool_set_id == set_id,
                (UserInvitation.status != UserInvitationStatus.PENDING)
                | (UserInvitation.expires_at <= now),
            )
            .with_for_update()
            .populate_existing()
        )
        for invitation in rows:
            if invitation.status == UserInvitationStatus.PENDING:
                invitation.status = UserInvitationStatus.EXPIRED
            _clear_pending_references(invitation)
        db.flush()

    def expire_old_invitations(self, db: Session) -> int:
        """Mark expired invitations as expired.

        Args:
            db: Database session.

        Returns:
            Number of invitations marked as expired.
        """
        now = datetime.now(timezone.utc)
        expired = (
            db.query(UserInvitation)
            .filter(
                UserInvitation.status == UserInvitationStatus.PENDING,
                UserInvitation.expires_at < now,
            )
            .all()
        )

        count = 0
        for invitation in expired:
            invitation.status = UserInvitationStatus.EXPIRED
            _clear_pending_references(invitation)
            db.add(invitation)
            count += 1

        if count > 0:
            db.commit()

        return count

    def cleanup_expired(self, db: Session, *, days_old: int = 30) -> int:
        """Delete old expired invitations.

        Args:
            db: Database session.
            days_old: Delete invitations expired for this many days.

        Returns:
            Number of invitations deleted.
        """
        from datetime import timedelta

        cutoff_date = datetime.now(timezone.utc) - timedelta(days=days_old)
        expired = (
            db.query(UserInvitation)
            .filter(
                UserInvitation.status.in_(
                    [UserInvitationStatus.EXPIRED, UserInvitationStatus.CANCELLED]
                ),
                UserInvitation.expires_at < cutoff_date,
                # Keep the deduplication record while its connection exists.
                UserInvitation.claude_org_connection_id.is_(None),
            )
            .all()
        )

        count = 0
        for invitation in expired:
            db.delete(invitation)
            count += 1

        if count > 0:
            db.commit()

        return count


# Create instance
crud_user_invitation = CRUDUserInvitation(UserInvitation)
