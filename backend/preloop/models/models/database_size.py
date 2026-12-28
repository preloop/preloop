"""One physical storage observation per UTC day."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class DatabaseSizeSample(Base):
    """Top relations and the full gateway storage budget at sampling time."""

    __tablename__ = "database_size_sample"

    day: Mapped[date] = mapped_column(unique=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_bytes: Mapped[int] = mapped_column(BigInteger)
    budget_bytes: Mapped[int] = mapped_column(BigInteger)
    relations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    gateway_calls: Mapped[int | None] = mapped_column(BigInteger)
