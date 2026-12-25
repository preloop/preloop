"""Branches interactive sessions pushed, waiting for their pull request."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class PushedBranch(Base):
    """One session's push that no pull request has been confirmed for yet.

    The table is a queue: a row is deleted once the forge names the pull
    request of the branch, or when the search is given up.
    """

    __tablename__ = "pushed_branch"
    __table_args__ = (
        UniqueConstraint(
            "runtime_session_id", "host", "repo", "branch", name="uq_pushed_branch"
        ),
        Index("ix_pushed_branch_due", "due_at"),
        Index("ix_pushed_branch_lookup", "account_id", "host", "repo", "branch"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    runtime_session_id: Mapped[UUID] = mapped_column(
        ForeignKey("runtime_session.id", ondelete="CASCADE")
    )
    # The recorded tool call that receives the link. Not a foreign key: a
    # constraint would add a probe to every activity deletion.
    activity_id: Mapped[UUID]
    host: Mapped[str] = mapped_column(String(255))
    repo: Mapped[str] = mapped_column(String(300))
    branch: Mapped[str] = mapped_column(String(255))
    pushed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
