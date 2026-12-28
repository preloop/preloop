"""A private proposal, its signed review and verified public outcome."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


# What the background pass looks at: a publication whose public state is
# followed, and anything that waits and can time out.
WATCHED = (
    "publication_pending",
    "opened",
    "closed",
    "declined",
    "merged",
    "released",
    "available",
    "change_ready",
    "authorizing",
    "confirmed",
    "running",
)
_WATCHED = "confirmed_at IS NOT NULL AND status IN ({})".format(
    ", ".join(f"'{status}'" for status in WATCHED)
)


class Contribution(Base):
    """Only the result may change after human confirmation."""

    __tablename__ = "contribution"
    __table_args__ = (
        Index("ix_contribution_owner", "account_id", "user_id", "updated_at"),
        Index("ix_contribution_thread", "conversation_id", "confirmed_at", "id"),
        # A person's limits are counted over a window of these two moments.
        Index(
            "ix_contribution_published",
            "account_id",
            "user_id",
            "published_at",
            postgresql_where=text("published_at IS NOT NULL"),
        ),
        Index(
            "ix_contribution_run",
            "account_id",
            "user_id",
            "run_at",
            postgresql_where=text("run_at IS NOT NULL"),
        ),
        Index("ix_contribution_watched", "id", postgresql_where=text(_WATCHED)),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow_conversation.id", ondelete="CASCADE")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[str]
    review: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str]
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Copies of two moments in ``result``, kept by ``crud.contribution.save``.
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
