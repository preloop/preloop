"""Server-side reservation of a hosted reviewer's events per repository."""

from uuid import UUID

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ReviewScope(Base):
    """One reviewer owns one normalized event on one repository.

    The unique key is checked inside the transaction that creates the reviewer,
    so two administrators enabling the same repository cannot both succeed.
    """

    __tablename__ = "review_scope"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "tracker_id",
            "project_id",
            "event",
            name="uq_review_scope_event",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    tracker_id: Mapped[UUID] = mapped_column(
        ForeignKey("tracker.id", ondelete="CASCADE")
    )
    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE")
    )
    event: Mapped[str] = mapped_column(String(64))
    flow_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow.id", ondelete="CASCADE"), index=True
    )
    request_id: Mapped[UUID]
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
