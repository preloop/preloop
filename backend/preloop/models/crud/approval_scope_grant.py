"""CRUD operations for ApprovalScopeGrant (remembered approval decisions)."""

from datetime import datetime
from typing import List, Optional
from uuid import UUID

from sqlalchemy import Select, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import Session

from ..models.approval_scope_grant import ApprovalScope, ApprovalScopeGrant
from .base import CRUDBase

#: Requests that are never remembered: answers to questions, notes, takeover
#: of a live desktop and security maintenance each need a fresh human decision.
UNSCOPABLE_TOOLS = frozenset(
    {"ask_user", "send_note", "desktop_control", "security_maintenance"}
)


class CRUDApprovalScopeGrant(CRUDBase[ApprovalScopeGrant]):
    """CRUD operations for ApprovalScopeGrant."""

    def create_grant(
        self,
        db: Session,
        *,
        account_id: UUID,
        managed_agent_id: UUID,
        tool_name: str,
        scope: str,
        runtime_session_id: Optional[UUID] = None,
        created_by_user_id: Optional[UUID] = None,
        source_approval_request_id: Optional[UUID] = None,
    ) -> ApprovalScopeGrant:
        """Store a remembered decision, reusing an equal active one.

        Args:
            db: Sync database session.
            account_id: Owning account.
            managed_agent_id: Agent the grant applies to.
            tool_name: Tool the grant approves.
            scope: ``session`` or ``always``.
            runtime_session_id: Required for ``session``; ignored for ``always``.
            created_by_user_id: Approver.
            source_approval_request_id: Request whose approval created it.

        Returns:
            The active grant.

        Raises:
            ValueError: Unknown scope, or ``session`` without a session.
        """
        if scope not in (ApprovalScope.SESSION, ApprovalScope.ALWAYS):
            raise ValueError(f"unsupported approval scope {scope!r}")
        if scope == ApprovalScope.SESSION and runtime_session_id is None:
            raise ValueError("scope=session needs a runtime session")
        session_id = runtime_session_id if scope == ApprovalScope.SESSION else None
        existing = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.managed_agent_id == managed_agent_id,
                self.model.tool_name == tool_name,
                self.model.scope == scope,
                self.model.runtime_session_id.is_(None)
                if session_id is None
                else self.model.runtime_session_id == session_id,
                self.model.revoked_at.is_(None),
            )
            .first()
        )
        if existing is not None:
            return existing
        grant = ApprovalScopeGrant(
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            runtime_session_id=session_id,
            tool_name=tool_name,
            scope=scope,
            created_by_user_id=created_by_user_id,
            source_approval_request_id=source_approval_request_id,
        )
        db.add(grant)
        db.commit()
        db.refresh(grant)
        return grant

    def list_active_for_agent(
        self, db: Session, *, account_id: UUID, managed_agent_id: UUID
    ) -> List[ApprovalScopeGrant]:
        """Active grants of one agent, newest first.

        Args:
            db: Sync database session.
            account_id: Owning account.
            managed_agent_id: Agent.

        Returns:
            Unrevoked grants.
        """
        return list(
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.managed_agent_id == managed_agent_id,
                self.model.revoked_at.is_(None),
            )
            .order_by(self.model.created_at.desc())
            .all()
        )

    def revoke(
        self,
        db: Session,
        *,
        account_id: UUID,
        managed_agent_id: UUID,
        grant_id: UUID,
    ) -> Optional[ApprovalScopeGrant]:
        """Revoke one grant.

        Args:
            db: Sync database session.
            account_id: Owning account.
            managed_agent_id: Agent the grant must belong to.
            grant_id: Grant to revoke.

        Returns:
            The revoked grant, or None when it does not exist here.
        """
        grant = (
            db.query(self.model)
            .filter(
                self.model.id == grant_id,
                self.model.account_id == account_id,
                self.model.managed_agent_id == managed_agent_id,
            )
            .first()
        )
        if grant is None:
            return None
        if grant.revoked_at is None:
            grant.revoked_at = datetime.utcnow()
            db.commit()
            db.refresh(grant)
        return grant


async def find_scope_grant_async(
    db: AsyncSession,
    *,
    account_id: UUID,
    managed_agent_id: Optional[UUID],
    runtime_session_id: Optional[UUID],
    tool_name: str,
) -> Optional[ApprovalScopeGrant]:
    """Active grant that covers a new request, or None.

    Args:
        db: Async database session.
        account_id: Owning account.
        managed_agent_id: Agent raising the request.
        runtime_session_id: Session the request came from, if known.
        tool_name: Tool the request is for.

    Returns:
        A matching ``always`` grant, or a ``session`` grant for this session.
    """
    query = scope_grant_query(
        account_id=account_id,
        managed_agent_id=managed_agent_id,
        runtime_session_id=runtime_session_id,
        tool_name=tool_name,
    )
    if query is None:
        return None
    result = await db.execute(query)
    return result.scalars().first()


def scope_grant_query(
    *,
    account_id: UUID,
    managed_agent_id: Optional[UUID],
    runtime_session_id: Optional[UUID],
    tool_name: str,
) -> Optional[Select[ApprovalScopeGrant]]:
    """Select the active grant covering a request, or None if none can.

    Args:
        account_id: Owning account.
        managed_agent_id: Agent raising the request.
        runtime_session_id: Session the request came from, if known.
        tool_name: Tool the request is for.

    Returns:
        The statement, or None for requests that are never remembered.
    """
    if managed_agent_id is None or tool_name in UNSCOPABLE_TOOLS:
        return None
    session_match = (
        ApprovalScopeGrant.runtime_session_id.is_(None)
        if runtime_session_id is None
        else or_(
            ApprovalScopeGrant.runtime_session_id.is_(None),
            ApprovalScopeGrant.runtime_session_id == runtime_session_id,
        )
    )
    return (
        select(ApprovalScopeGrant)
        .where(
            ApprovalScopeGrant.account_id == account_id,
            ApprovalScopeGrant.managed_agent_id == managed_agent_id,
            ApprovalScopeGrant.tool_name == tool_name,
            ApprovalScopeGrant.revoked_at.is_(None),
            session_match,
        )
        .limit(1)
    )


crud_approval_scope_grant = CRUDApprovalScopeGrant(ApprovalScopeGrant)
