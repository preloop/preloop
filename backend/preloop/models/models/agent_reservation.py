"""Gateway holds charged to the UTC day on which dispatch was admitted."""

from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import ForeignKey, Index, Numeric
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AgentReservation(Base):
    """Reserve once per attempt, and settle when that attempt ends.

    A row left without a measurement (its gateway process died) holds its bound
    only for ``crud.agent_reservation.HOLD_SECONDS``.
    """

    __tablename__ = "agent_reservation"
    __table_args__ = (Index("ix_agent_day", "account_id", "owner_user_id", "day"),)
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    owner_user_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    # Absent for the request that reads a message before its run exists.
    execution_id: Mapped[UUID | None]
    flow_id: Mapped[UUID]
    day: Mapped[date]
    maximum: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    measured: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
