"""Remembered approval decisions ("allow for this session" / "always allow").

When an approver approves a request with ``scope`` ``session`` or ``always``,
the decision is stored here. Later requests from the same agent for the same
tool are then approved without asking:

``session``
    Bound to one runtime session. Ends with the session; nothing to clean up.
``always``
    Bound to the agent and tool, with no session. Listed on the agent and
    revocable, like a native "always allow" rule.

Requests approved this way are still created and recorded, with
``auto_approved_reason='approval_scope'`` and a timeline entry naming the grant
so the audit trail shows they ran on a remembered decision.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ApprovalScope(str):
    """Scope of a remembered approval decision."""

    ONCE = "once"
    SESSION = "session"
    ALWAYS = "always"


class ApprovalScopeGrant(Base):
    """One remembered "allow" for a tool on an agent (optionally one session)."""

    __tablename__ = "approval_scope_grant"
    __table_args__ = (
        Index(
            "ix_approval_scope_grant_lookup",
            "account_id",
            "managed_agent_id",
            "tool_name",
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        comment="Account the grant belongs to",
    )
    managed_agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("managed_agent.id", ondelete="CASCADE"),
        nullable=False,
        comment="Agent whose requests the grant approves",
    )
    runtime_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runtime_session.id", ondelete="CASCADE"),
        nullable=True,
        comment="Session for scope=session; NULL for scope=always",
    )
    tool_name: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="Tool the grant approves"
    )
    scope: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="'session' or 'always'"
    )
    created_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        comment="Approver who chose the scope",
    )
    source_approval_request_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approval_request.id", ondelete="SET NULL"),
        nullable=True,
        comment="Approval whose decision created the grant",
    )
    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, comment="Set when the grant was revoked"
    )
