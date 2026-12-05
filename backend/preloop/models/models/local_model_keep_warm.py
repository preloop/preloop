"""Keep-warm state of a local model (#2779).

One row per local model that the keep-warm ping has tried. It holds no
prompt or reply text: only when the last ping ran, whether it worked, how
long it took and, on failure, a short reason code.
"""

from datetime import datetime
from typing import Optional
import uuid

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from preloop.models.models.base import Base


class LocalModelKeepWarm(Base):
    """Last keep-warm ping of one local model, and its in-flight lease.

    ``lease_until`` is set when a process claims the model for a ping and
    cleared when the ping ends, so at most one ping per model is in flight
    across processes. A lease left by a crashed process expires on its own.
    """

    __tablename__ = "local_model_keep_warm"

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ai_model_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ai_model.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    lease_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="Set while a ping is in flight; expires if the pinger dies",
    )
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_success_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failure_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failure_reason: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, comment="Reason code, never text"
    )
    last_latency_ms: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True, comment="Wall time of the last ping"
    )
