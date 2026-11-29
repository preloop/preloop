"""Rules that say what counts as delivered work on the Overview.

A rule names a work ``kind`` (the series it adds to), the ``source`` it reads,
a ``match`` over that source and the ``label`` shown for it. Built-in rules
have no account and ship with the migration that created this table; an
account rule with the same ``key`` replaces the built-in for that account, so
an account can switch one off (``enabled = false``) or narrow its match.

Sources the evaluator understands (``preloop.models.crud.overview_bands``):

* ``tool_call``: classified tool calls. ``match`` is ``{"work_ref": {"kind":
  ..., "actions": [...]}}`` over the stored ``work_ref``, or ``{"tool_names":
  [...]}`` for tools without a classifier (a future "email sent" rule).
* ``forge``: pull and merge requests known from forge webhooks and sync.
  ``match`` is ``{"event": "opened" | "merged"}``.
* ``tracker``: issues synced from a tracker. ``match`` is ``{"events":
  ["created", "updated"]}``.
* ``session_artifact``: artifacts stored for runtime sessions. ``match`` is
  ``{"kinds": [...]}``; an empty list matches every kind.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from sqlalchemy import Boolean, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

#: Sources a rule can read. Kept in step with the evaluator.
WORK_RULE_SOURCES = ("tool_call", "forge", "tracker", "session_artifact")


class WorkRule(Base):
    """One rule for counting delivered work."""

    __tablename__ = "work_rule"
    __table_args__ = (
        UniqueConstraint("account_id", "key", name="uq_work_rule_account_key"),
        # NULLs are distinct in a unique constraint, so the built-in rows
        # need their own guard.
        Index(
            "uq_work_rule_builtin_key",
            "key",
            unique=True,
            postgresql_where=text("account_id IS NULL"),
        ),
    )

    #: NULL for a built-in rule.
    account_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    #: Stable identity, e.g. ``builtin.pull_request_opened.forge``.
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    #: The series the rule adds to, e.g. ``pull_request_merged``.
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    match: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    #: Display label of the kind, e.g. ``PRs merged``.
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    builtin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
