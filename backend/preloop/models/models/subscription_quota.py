"""Latest observed quota windows for one subscription credential.

One row per stored subscription-OAuth credential (``SecretReference``). The
model gateway overwrites it from the quota headers of each proxied response,
so it always holds the provider's most recent statement of how much of each
usage window (5-hour, weekly, ...) the login has spent. Several AI models can
share one credential; they all update the same row.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class SubscriptionQuota(Base):
    """Most recent quota observation for one subscription credential."""

    __tablename__ = "subscription_quota"

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    secret_reference_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("secret_reference.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    # ``anthropic`` or ``openai-codex``.
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    # Where the windows came from; ``gateway_headers`` today.
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    # Provider's overall verdict, e.g. ``allowed`` / ``allowed_warning``.
    status: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # List of {key, label, used_percent, resets_at, window_minutes, status}.
    windows: Mapped[List[Dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    details: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    # The request that produced the observation: which model, person and
    # agent were using the credential at the time.
    last_ai_model_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ai_model.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_agent_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
