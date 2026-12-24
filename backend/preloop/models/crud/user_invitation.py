"""CRUD operations for UserInvitation model."""

import hashlib
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, List, Optional

from sqlalchemy import Select, case, func, select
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
        lock: bool = False,
    ) -> str:
        """Fingerprint the assignments and grants in a reviewed invitation.

        Version 1 omitted grants and team set contents. Pending v1 reviews
        must be reissued. All redemption servers need this check since an
        older reader can still redeem a v1 invitation without checking grants.

        Args:
            db: Database session.
            account_id: Destination account.
            role_ids: Direct role assignments.
            team_ids: Teams the invitation joins.
            tool_set_id: Direct tool ceiling, if any.
            workflow_id: Workflow to join as approver, if any.
            lock: Hold the reviewed rows through issuance or redemption.
                Read-only agent proposals leave them unlocked.

        Returns:
            Lowercase SHA-256 hex digest of the canonical scope.

        Raises:
            LookupError: A referenced row is missing or out of scope.
        """

        def rows(query: Select[Any], *, parent: bool = False) -> list[tuple[Any, ...]]:
            """Read columns afresh even if ORM instances are already loaded."""
            if lock:
                # Take FOR UPDATE on parents before reading their children.
                # This blocks new FK references, including the first grant.
                # FOR SHARE protects existing children from edits and removal.
                query = query.with_for_update(read=not parent)
            return [tuple(row) for row in db.execute(query)]

        def required(
            ids: set[uuid.UUID], query: Select[Any], *, parent: bool = True
        ) -> list[tuple[Any, ...]]:
            """Require every requested ID before following its references."""
            result = rows(query, parent=parent) if ids else []
            if {row[0] for row in result} != ids:
                raise LookupError("Invitation access unavailable")
            return result

        team, link = models.Team, models.TeamRole
        groups = set(team_ids)
        teams = required(
            groups,
            select(team.id, team.tool_set_id)
            .where(team.account_id == account_id, team.id.in_(groups))
            .order_by(team.id),
        )
        inherited = (
            rows(
                select(link.team_id, link.role_id)
                .where(link.team_id.in_(groups))
                .order_by(link.team_id, link.role_id)
            )
            if groups
            else []
        )

        role = models.Role
        direct = set(role_ids)
        assigned = direct | {role_id for _, role_id in inherited}
        roles = required(
            assigned,
            # System names can confer special rights such as owner access.
            select(role.id, case((role.is_system_role, role.name)))
            .where(
                role.id.in_(assigned),
                (role.account_id.is_(None) & role.is_system_role.is_(True))
                | ((role.account_id == account_id) & role.is_system_role.is_(False)),
            )
            .order_by(role.id),
        )
        grant, permission = models.RolePermission, models.Permission
        grants = (
            rows(
                select(
                    grant.role_id, permission.id, permission.name, permission.is_active
                )
                .join(permission, permission.id == grant.permission_id)
                .where(grant.role_id.in_(assigned))
                .order_by(grant.role_id, permission.id)
            )
            if assigned
            else []
        )

        ceiling, member, rule = models.ToolSet, models.ToolSetMember, models.ToolSetRule
        set_ids = {ref for _, ref in teams if ref is not None}
        if tool_set_id is not None:
            set_ids.add(tool_set_id)
        sets = required(
            set_ids,
            select(
                ceiling.id,
                ceiling.enabled,
                ceiling.include_builtins,
                ceiling.read_only,
                ceiling.approve_changes,
            )
            .where(ceiling.account_id == account_id, ceiling.id.in_(set_ids))
            .order_by(ceiling.id),
        )
        members, rules = [], []
        if set_ids:
            selection = (member.tool_set_id, member.mcp_server_id, member.tool_name)
            decisions = (
                rule.tool_set_id,
                rule.mcp_server_id,
                rule.tool_name,
                rule.decision,
                rule.preset,
            )
            members = rows(
                select(*selection)
                .where(member.tool_set_id.in_(set_ids))
                .order_by(*selection)
            )
            rules = rows(
                select(*decisions)
                .where(rule.tool_set_id.in_(set_ids))
                .order_by(*decisions)
            )
            servers = {row[1] for row in members + rules if row[1] is not None}
            if servers:
                server = models.MCPServer
                required(
                    servers,
                    select(server.id)
                    .where(server.account_id == account_id, server.id.in_(servers))
                    .order_by(server.id),
                    parent=False,
                )

        if workflow_id is not None:
            flow = models.ApprovalWorkflow
            required(
                {workflow_id},
                select(flow.id).where(
                    flow.account_id == account_id, flow.id == workflow_id
                ),
            )

        canonical = json.dumps(
            {
                "v": 2,
                "account": account_id,
                "direct_roles": sorted(direct),
                "teams": teams,
                "team_roles": inherited,
                "roles": roles,
                "grants": grants,
                "direct_set": tool_set_id,
                "sets": sets,
                "members": members,
                "rules": rules,
                "workflow": workflow_id,
            },
            default=str,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    def current_digest(self, db: Session, invitation: UserInvitation) -> str | None:
        """Recheck a pending invitation inside the acceptance transaction.

        Args:
            db: Session holding the account and invitation locks.
            invitation: Freshly locked invitation.

        Returns:
            The current fingerprint or None for malformed or unavailable scope.
        """
        try:
            return self.scope_digest(
                db,
                account_id=invitation.account_id,
                role_ids=split_ids(invitation.role_ids),
                team_ids=split_ids(invitation.team_ids),
                tool_set_id=invitation.tool_set_id,
                workflow_id=invitation.workflow_id,
                lock=True,
            )
        except (ValueError, LookupError):
            return None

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
            .populate_existing()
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
