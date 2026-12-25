"""Pseudonymous links between memberships and browser login sessions."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class BrowserObservation(Base):
    """One successful signup or authenticated login session per browser and user."""

    __tablename__ = "browser_observation"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "browser_key", "session_key", name="uq_browser_session"
        ),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    browser_key: Mapped[str] = mapped_column(String(64), index=True)
    session_key: Mapped[str] = mapped_column(String(64))
    registration: Mapped[bool]
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
