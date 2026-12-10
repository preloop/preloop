"""Observed MCP usage across token rotations for a signed-in client."""

from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class OAuthMCPUsage(Base):
    """One usage counter per account, membership and OAuth client registration."""

    __tablename__ = "oauth_mcp_usage"
    __table_args__ = (UniqueConstraint("account_id", "user_id", "client_id"),)

    tool_set_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "tool_set.id", ondelete="NO ACTION", deferrable=True, initially="DEFERRED"
        ),
        index=True,
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    client_id: Mapped[str] = mapped_column(String(255))
    tool_calls: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
