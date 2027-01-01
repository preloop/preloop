"""Results of the risk check of extension text, and the work still to do."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ExtensionRiskCheck(Base):
    """One check of one stored text against one approved version.

    A row belongs to the stored text: it goes when the text is deleted, and it
    is deleted when better text replaces it. The plain columns hold fixed
    words only. The model's sentence and the quoted lines are derived from the
    text, so they are encrypted like it and read under the same audit.
    """

    __tablename__ = "extension_risk_check"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "extension_kind",
            "content_hash",
            "baseline_hash",
            "check_version",
            name="uq_extension_risk_check_key",
        ),
        CheckConstraint(
            "status IN ('waiting','running','done','failed')",
            name="ck_extension_risk_check_status",
        ),
        CheckConstraint(
            "risk IS NULL OR risk IN ('none','look','high')",
            name="ck_extension_risk_check_risk",
        ),
        CheckConstraint(
            "coverage IS NULL OR coverage IN ('full','partial','none')",
            name="ck_extension_risk_check_coverage",
        ),
        Index(
            "ix_extension_risk_check_open",
            "account_id",
            "created_at",
            postgresql_where="status IN ('waiting', 'running')",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    content_id: Mapped[UUID] = mapped_column(
        ForeignKey("extension_content.id", ondelete="CASCADE"), index=True
    )
    extension_kind: Mapped[str] = mapped_column(String(16))
    content_hash: Mapped[str] = mapped_column(String(80))
    #: The approved version it was compared with. Empty for a new item.
    baseline_hash: Mapped[str] = mapped_column(String(80), server_default="")
    check_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), server_default="waiting")
    risk: Mapped[str | None] = mapped_column(String(8))
    coverage: Mapped[str | None] = mapped_column(String(8))
    #: Fixed category names, see ``preloop.services.extension_risk``.
    categories: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), server_default="{}"
    )
    destination: Mapped[str | None] = mapped_column(String(64))
    model_name: Mapped[str | None] = mapped_column(String(255))
    #: Encrypted sentence, findings and list of what was not read.
    ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    failure_reason: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    requested_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    #: Renewed while a worker reads. An old one means the worker is gone.
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
