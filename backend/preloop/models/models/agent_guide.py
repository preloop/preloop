"""Guided console steps the Preloop agent proposed, and public issue titles."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AgentGuideStep(Base):
    """One stored step. Only the server's own records can finish it."""

    __tablename__ = "agent_guide_step"
    __table_args__ = (
        UniqueConstraint("batch", "position", name="uq_agent_guide_step_position"),
        CheckConstraint(
            "state IN ('waiting', 'open', 'done', 'expired', 'replaced')",
            name="ck_agent_guide_step_state",
        ),
        Index("ix_agent_guide_step_thread", "conversation_id", "created_at"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow_conversation.id", ondelete="CASCADE")
    )
    turn: Mapped[int] = mapped_column(Integer)
    # The steps of one proposal, in order.
    batch: Mapped[UUID]
    position: Mapped[int] = mapped_column(Integer)
    destination: Mapped[str] = mapped_column(String(60))
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Kinds of value the person did not type, so the form opens them empty.
    withheld: Mapped[list[str]] = mapped_column(JSONB, default=list)
    # The agent's own words. Shown as plain text beside the card.
    sentence: Mapped[str] = mapped_column(String(300))
    state: Mapped[str] = mapped_column(String(10), default="waiting")
    # Set when the person could first act on the step. Only later events count.
    offered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What the server's record calls the finished object, for the done line.
    done_name: Mapped[str | None] = mapped_column(String(80))
    # The turn that told the agent about the finished step.
    told_turn: Mapped[int | None] = mapped_column(Integer)


class PublicIssueList(Base):
    """The open issue titles of one public repository, replaced as a whole."""

    __tablename__ = "public_issue_list"
    __table_args__ = (UniqueConstraint("repository", name="uq_public_issue_list"),)

    repository: Mapped[str] = mapped_column(String(100))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # A list of {"number": int, "title": str}. Public text, never account data.
    issues: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
