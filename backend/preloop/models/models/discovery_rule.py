"""One opt-in account rule, independent of the managed settings overlay."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class DiscoveryRule(Base):
    """The reviewed scope and start of the active discovery window."""

    __tablename__ = "discovery_rule"
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), unique=True
    )
    revision: Mapped[int]
    enabled: Mapped[bool]
    mode: Mapped[str] = mapped_column(String(12))
    agent_kinds: Mapped[list[str]] = mapped_column(JSONB)
    extension_kinds: Mapped[list[str]] = mapped_column(JSONB)
    include_backlog: Mapped[bool]
    workflow_id: Mapped[UUID | None]
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
