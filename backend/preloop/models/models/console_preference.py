"""Frame choice and independently scoped console presentation state."""

from typing import Any, Literal
from uuid import UUID

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base
from .person import Person


class ConsolePreference(Base):
    """The initial or chosen frame shared by all memberships of one person."""

    __tablename__ = "console_preference"

    person_id: Mapped[UUID] = mapped_column(
        ForeignKey("person.id", ondelete="CASCADE"), unique=True
    )
    person: Mapped[Person] = relationship()
    new_console: Mapped[bool | None]
    revision: Mapped[int] = mapped_column(default=0, server_default="0")


class ConsoleAccountPreference(Base):
    """Presentation within an account, independent of the frame's lifetime."""

    __tablename__ = "console_account_preference"
    __table_args__ = (
        UniqueConstraint("person_id", "account_id", name="uq_console_person_account"),
    )

    person_id: Mapped[UUID] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"))
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    revealed: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    # Entries this person moved to More, sorted. Only the person changes it.
    hidden: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    show_everything: Mapped[bool] = mapped_column(default=False, server_default="false")
    sections: Mapped[dict[str, bool]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    home_tab: Mapped[Literal["map", "briefing"] | None] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(default=0, server_default="0")
    views: Mapped[dict[str, dict[str, Any]]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
