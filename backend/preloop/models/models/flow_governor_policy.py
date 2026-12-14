"""Account-level flow governor policy (#2542), one row per account.

The governor is a shared rule set the pre-check engine evaluates before a
flow's own checks. A flow whose pre-check says ``governor: obey`` is held
(recorded as a ``SKIPPED`` execution with reason ``held``) while any rule
matches. No row, or ``enabled`` false, means no flow is ever held.
"""

from __future__ import annotations

import uuid
from typing import Any, List, Optional

from sqlalchemy import Boolean, ForeignKey, Integer
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base


class FlowGovernorPolicy(Base):
    """The governor rules of one account."""

    __tablename__ = "flow_governor_policy"

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    # Off means no flow is held, whatever its pre-check says.
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    # Validated list of rules (``preloop.models.schemas.flow_governor``).
    rules: Mapped[List[Any]] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )
    # A hold older than this raises one attention item; null turns it off.
    escalate_after_hours: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Optimistic concurrency token, incremented on every replace.
    revision: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    updated_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )

    account = relationship("Account")
