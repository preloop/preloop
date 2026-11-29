"""Per-user state of the Overview guide: onboarding intent and dismissals."""

import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Boolean, DateTime

from .base import Base

#: The onboarding intents the get-started wizard records.
GUIDE_INTENTS = ("govern", "flows", "explore")


class UserGuidePreference(Base):
    """What one user chose in the get-started wizard and what they dismissed.

    The table holds presentation state only: which onboarding path the user
    picked, whether the get-started takeover and the Next steps card are
    hidden, and which steps were skipped. It is 1:1 with ``user``, and a row
    exists only once the user has written something.

    Attributes:
        user_id: The user (unique, 1:1).
        intent: ``govern``, ``flows`` or ``explore``; ``None`` until chosen.
        welcome_dismissed_at: When the get-started takeover was dismissed or
            finished.
        next_steps_hidden: The whole Next steps card is hidden.
        skipped_steps: ``{step_id: fingerprint}``. A skip lapses when the
            step's fingerprint changes.
        legacy_migrated_at: When the browser-only dismissal keys were moved
            here.
    """

    __tablename__ = "user_guide_preference"
    __table_args__ = (
        CheckConstraint(
            "intent IN ('govern','flows','explore')",
            name="ck_user_guide_preference_intent",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    intent: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    welcome_dismissed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_steps_hidden: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    skipped_steps: Mapped[Dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    legacy_migrated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
