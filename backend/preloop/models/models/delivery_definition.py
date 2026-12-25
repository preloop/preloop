"""One versioned delivery definition per account."""

from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class DeliveryDefinition(Base):
    """Only rule discriminators and source selectors are stored."""

    __tablename__ = "delivery_definition"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), unique=True
    )
    revision: Mapped[int]
    rules: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    updated_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
