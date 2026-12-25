"""Per account switch and model choice for automatic session summaries.

An account without a row has summaries on, written by its default model. The
row also carries the run of failed attempts across all sessions of the
account, so summaries can switch themselves off when their model stops
answering.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class SessionSummarySetting(Base):
    """One account's answer to "write session summaries, and with what model"."""

    __tablename__ = "session_summary_setting"

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    #: The chosen model. NULL uses the account's default model.
    ai_model_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ai_model.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    #: Name of the chosen model. It outlives the model, so the setting can say
    #: which one was deleted. NULL when the default model was chosen.
    ai_model_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    #: Set when a person turned summaries on. Attempts that started before it
    #: do not count toward the next run of failures.
    enabled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    disabled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: True when repeated failures switched summaries off, not a person.
    auto_disabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    #: Short code, see ``preloop.services.runtime_session_summary``.
    last_failure_reason: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    last_failure_model: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    last_failure_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
