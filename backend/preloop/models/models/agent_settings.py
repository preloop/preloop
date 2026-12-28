"""Private, account-scoped governance for the hosted Preloop agent."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import ForeignKey, Numeric, false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AgentSettings(Base):
    """Only this binding designates the system flow, regardless of its name."""

    __tablename__ = "agent_settings"
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), unique=True
    )
    flow_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("flow.id", deferrable=True, initially="IMMEDIATE"), unique=True
    )
    enabled: Mapped[bool] = mapped_column(default=False)
    daily_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    tools: Mapped[list[str]] = mapped_column(JSONB)
    held: Mapped[list[str]] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(default=0)
    # People of this account may publish to the public Preloop repository under
    # their own GitHub name. Each publication still needs their approval.
    publish: Mapped[bool] = mapped_column(default=False, server_default=false())
