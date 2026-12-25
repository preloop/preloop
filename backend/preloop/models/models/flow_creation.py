"""One durable receipt per confirmed New flow request."""

from uuid import UUID

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class FlowCreation(Base):
    """Keep deduplication after deletion without retaining any draft fields."""

    __tablename__ = "flow_creation"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "user_id", "request_id", name="uq_flow_creation_request"
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    request_id: Mapped[UUID]
    digest: Mapped[str] = mapped_column(String(64))
    flow_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("flow.id", ondelete="SET NULL"), index=True
    )
