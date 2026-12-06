"""Files attached to a remote-control prompt (images and other files).

A client uploads the file first and then names its id on the prompt. The
bytes are kept only until the agent's plugin has fetched them or the
attachment expires (24 hours), so this is a hand-off buffer, not storage.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, deferred, mapped_column

from .base import Base


class AgentControlAttachment(Base):
    """One uploaded file waiting to be delivered with a prompt."""

    __tablename__ = "agent_control_attachment"

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    managed_agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("managed_agent.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Agent the file was uploaded for; only its plugin may fetch it",
    )
    created_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(127), nullable=False)
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="'image' or 'file'"
    )
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[bytes] = deferred(mapped_column(LargeBinary, nullable=False))
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
