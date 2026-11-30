"""Account-defined outcomes: units of delivered work and the events that met them.

An ``OutcomeDefinition`` says what counts as one delivered unit beyond the
built-in kinds (pull and merge requests, issues, published files): a
successful tool call, a finished flow run, or an outcome an agent reported
with the ``report_outcome`` tool. Matching happens when the call or run
happens, and each match is stored as one ``OutcomeEvent``; the Overview
reads the events back by account and time.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

#: Matcher types an outcome definition can use.
MATCHER_TYPES = ("tool_call", "flow_result", "reported")
#: Terminal flow-run statuses a ``flow_result`` definition can list.
FLOW_TERMINAL_STATUSES = ("SUCCEEDED", "FAILED", "STOPPED", "TIMEOUT", "CANCELLED")
#: Backfill states of a definition.
BACKFILL_STATUSES = ("pending", "complete", "truncated", "not_available", "failed")


class OutcomeDefinition(Base):
    """One account-defined unit of delivered work."""

    __tablename__ = "outcome_definition"
    __table_args__ = (
        UniqueConstraint("account_id", "name", name="uq_outcome_definition_name"),
        Index(
            "uq_outcome_definition_reported_type",
            "account_id",
            "reported_type",
            unique=True,
            postgresql_where=text("reported_type IS NOT NULL"),
        ),
        CheckConstraint(
            "matcher_type IN ('tool_call', 'flow_result', 'reported')",
            name="ck_outcome_definition_matcher_type",
        ),
        CheckConstraint(
            "(value_amount IS NULL) = (value_currency IS NULL)",
            name="ck_outcome_definition_value_pair",
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    #: None applies the definition to the whole account.
    project_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("project.id", ondelete="CASCADE"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Noun phrase printed after the count, e.g. "tickets resolved".
    unit_label: Mapped[str] = mapped_column(String(40), nullable=False)
    matcher_type: Mapped[str] = mapped_column(String(16), nullable=False)
    #: ``tool_call`` only; equals ``RuntimeSessionActivity.server_name``.
    #: None matches any server.
    tool_server_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    tool_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    #: ``tool_call`` only: top-level argument equality, at most 5 keys.
    argument_filters: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONB, nullable=True
    )
    flow_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("flow.id", ondelete="CASCADE"),
        nullable=True,
    )
    flow_statuses: Mapped[Optional[list[str]]] = mapped_column(
        ARRAY(String(16)), nullable=True
    )
    #: ``flow_result`` only: equality on top-level keys of the run's result.
    result_filters: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONB, nullable=True
    )
    reported_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    #: ``call``, ``execution``, ``reference``, ``arg:<name>`` or
    #: ``result:<key>``.
    dedupe_key: Mapped[str] = mapped_column(String(80), nullable=False)
    value_amount: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    value_currency: Mapped[Optional[str]] = mapped_column(String(3), nullable=True)
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    backfill_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    backfill_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    backfill_completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )


class OutcomeEvent(Base):
    """One delivered unit that met an outcome definition."""

    __tablename__ = "outcome_event"
    __table_args__ = (
        # Live matching and backfill insert with ON CONFLICT DO NOTHING on
        # this pair, which makes both idempotent.
        UniqueConstraint("definition_id", "source_ref", name="uq_outcome_event_source"),
        Index(
            "ix_outcome_event_account_occurred",
            "account_id",
            text("occurred_at DESC"),
        ),
        # The retention purge deletes sessions (and their activity rows) in
        # bulk; without these the cascades would scan this table per row.
        Index(
            "ix_outcome_event_runtime_session",
            "runtime_session_id",
            postgresql_where=text("runtime_session_id IS NOT NULL"),
        ),
        Index(
            "ix_outcome_event_activity",
            "activity_id",
            postgresql_where=text("activity_id IS NOT NULL"),
        ),
        Index(
            "ix_outcome_event_flow_execution",
            "flow_execution_id",
            postgresql_where=text("flow_execution_id IS NOT NULL"),
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
    )
    definition_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("outcome_definition.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: ``activity:<uuid>`` or ``execution:<uuid>``.
    source_ref: Mapped[str] = mapped_column(String(80), nullable=False)
    #: The dedupe key's value: one output per object key per window.
    object_key: Mapped[str] = mapped_column(String(300), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: CASCADE: the retention purge removes the event with its session.
    runtime_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runtime_session.id", ondelete="CASCADE"),
        nullable=True,
    )
    flow_execution_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("flow_execution.id", ondelete="CASCADE"),
        nullable=True,
    )
    activity_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runtime_session_activity.id", ondelete="CASCADE"),
        nullable=True,
    )
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    #: At most 500 chars, after storage redaction and secret scrubbing.
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    agent_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    self_reported: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    approval_request_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approval_request.id", ondelete="SET NULL"),
        nullable=True,
    )
    via_backfill: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


__all__ = [
    "BACKFILL_STATUSES",
    "FLOW_TERMINAL_STATUSES",
    "MATCHER_TYPES",
    "OutcomeDefinition",
    "OutcomeEvent",
]
