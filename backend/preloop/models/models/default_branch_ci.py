"""Observed changes to a repository's default-branch CI."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class DefaultBranchCiTransition(Base):
    """The start of a state or head change, plus its latest confirmation."""

    __tablename__ = "default_branch_ci_transition"
    __table_args__ = (
        Index(
            "ix_default_branch_ci_repo_time",
            "tracker_id",
            "repository",
            "observed_at",
            unique=True,
        ),
    )

    tracker_id: Mapped[UUID] = mapped_column(
        ForeignKey("tracker.id", ondelete="CASCADE")
    )
    repository: Mapped[str] = mapped_column(String(512))
    branch: Mapped[str] = mapped_column(String(255))
    head_sha: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
