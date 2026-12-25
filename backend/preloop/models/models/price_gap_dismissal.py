"""Per-person dismissal of an unpriced-model advisory."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from preloop.models.gateway_usage import PRICE_GAP_ITEM_ID_MAX_LENGTH
from preloop.models.models.base import Base


class PriceGapDismissal(Base):
    """One person's decision to stop seeing one price gap.

    A price gap is the set of past gateway requests for one model alias that
    have no estimate. Unlike :class:`AttentionDismissal`, which silences an
    item for the whole account, this row belongs to one person: dismissing a
    gap never hides it from a colleague.

    ``fingerprint`` is the server's scoped summary of the gap (account,
    alias, providers, model ids and the diagnosed cause). ``dismissed_through``
    is the time of the latest unpriced request the person saw. The gap stays
    hidden only while the fingerprint is unchanged and no unpriced request is
    newer than that watermark, so a new gap is reported again. The usage rows
    themselves are never touched.
    """

    __tablename__ = "price_gap_dismissal"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "user_id",
            "item_id",
            name="uq_price_gap_dismissal_account_user_item",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
    )
    item_id: Mapped[str] = mapped_column(
        String(PRICE_GAP_ITEM_ID_MAX_LENGTH),
        nullable=False,
        comment="Inbox item id of the gap: 'price:<model alias>'",
    )
    fingerprint: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="Scoped digest of the gap; a change shows it again",
    )
    dismissed_through: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="Latest unpriced request seen; a newer one shows it again",
    )

    def __repr__(self) -> str:
        return (
            f"<PriceGapDismissal {self.item_id} "
            f"user={str(self.user_id)[:8]} through={self.dismissed_through}>"
        )
