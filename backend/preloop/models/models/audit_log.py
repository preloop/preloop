"""Audit log model for security-sensitive operations."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import BigInteger, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import DateTime, String

from .base import Base

if TYPE_CHECKING:
    from .account import Account
    from .user import User


#: Rows that share a timeline line with others. Keep in step with
#: ``audit_events._linked`` so the planner can prove the partial index.
LINKED_PREDICATE = (
    "change_id IS NOT NULL OR (details ->> 'approval_id') IS NOT NULL "
    "OR (details ->> 'correlation_id') IS NOT NULL"
)

#: The agent an event is about, as the activity feed shows it. Keep in step
#: with ``briefing_activity._agent_of`` so an agent's own index can be used.
ACTIVITY_AGENT = (
    "COALESCE(details ->> 'managed_agent_id', acting_agent_id, "
    "CASE WHEN (details ->> 'runtime_principal_type') = 'managed_agent' "
    "THEN details ->> 'runtime_principal_id' END, "
    "CASE WHEN action IN ('query', 'read') "
    "THEN details ->> 'actor_managed_agent_id' END)"
)
#: Statuses that count as an error on Home. The partial index below holds
#: only these rows, so a new status needs a new index.
ACTIVITY_ERROR_STATUSES = (
    "failed",
    "upstream_error",
    "declined",
    "expired",
    "failure",
    "error",
    "denied",
    "blocked",
    "FAILED",
    "TIMEOUT",
    "TIMED_OUT",
    "budget_denied",
    "refused",
)


class AuditLog(Base):
    """Audit log model for tracking security-sensitive operations.

    This model records all important security events including:
    - Permission checks (allowed/denied)
    - User authentication events
    - Role assignments and changes
    - Data access and modifications
    - Administrative actions

    Attributes:
        id: The unique identifier for the audit log entry.
        account_id: The account this audit log belongs to.
        user_id: The user who performed the action (nullable for system actions).
        action: The action performed (e.g., 'permission_check', 'role_assigned').
        resource_type: The type of resource affected (e.g., 'issue', 'user', 'team').
        resource_id: The ID of the specific resource affected (nullable).
        status: The result of the action ('success', 'denied', 'failure').
        ip_address: The IP address of the request (nullable).
        user_agent: The user agent string (nullable).
        details: JSON field with additional context (e.g., permission name, old/new values).
        timestamp: When the action occurred.
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        *(
            Index(
                name,
                "account_id",
                text(f"({expression})"),
                text("timestamp DESC"),
                text("id DESC"),
                postgresql_where=text(f"({expression}) IS NOT NULL"),
            )
            for name, expression in {
                "ix_audit_case_flow_execution_id": "details ->> 'flow_execution_id'",
                "ix_audit_case_runtime_session_id": "details ->> 'runtime_session_id'",
                "ix_audit_case_runtime_principal_id": "details ->> 'runtime_principal_id'",
                "ix_audit_case_server": "COALESCE(details ->> 'mcp_server_id', details -> 'grant' ->> 'server_id', details ->> 'server_id', details -> 'upstream_identity' ->> 'server_id')",
                # A shared connection names its server as the owner, a personal
                # one only itself. Tools > server reads both forms.
                "ix_audit_case_identity": "COALESCE(details -> 'upstream_identity' ->> 'connection_id', CASE WHEN details -> 'upstream_identity' ->> 'owner_kind' = 'server' THEN details -> 'upstream_identity' ->> 'owner_id' END)",
            }.items()
        ),
        Index("ix_audit_log_account_time_id", "account_id", "timestamp", "id"),
        # A person's calls from a signed-in app or personal key, by time. They
        # have no session, so People can read them only here.
        Index(
            "ix_audit_log_member_call",
            "account_id",
            "user_id",
            "timestamp",
            "id",
            postgresql_where=text(
                "action = 'tool_call' AND user_id IS NOT NULL AND "
                "(details ->> 'runtime_session_id') IS NULL AND "
                "(details ->> 'preview') IS NULL "
                "AND COALESCE(NULLIF(details ->> 'runtime_principal_type', ''), "
                "CASE WHEN (details ->> 'managed_agent_id') IS NULL THEN 'user' END) "
                "IN ('user', 'api_key', 'mcp_oauth')"
            ),
        ),
        # The few rows a timeline groups with others (a change, an approval or
        # a call), by time. A busy day has tens of thousands of unlinked rows;
        # without it every timeline page reads each of them to find these.
        Index(
            "ix_audit_log_linked_time",
            "account_id",
            "timestamp",
            "id",
            postgresql_where=text(LINKED_PREDICATE),
        ),
        *(
            Index(
                f"ix_audit_log_{field}",
                "account_id",
                field,
                unique=field == "change_id",
                postgresql_where=text(f"{field} IS NOT NULL"),
            )
            for field in ("acting_agent_id", "conversation_id", "plan_id", "change_id")
        ),
        # The chain walk is "give me this account's rows in sequence order",
        # and the sealer's own query is "the next unsealed rows for this
        # account". One composite index serves both; NULLs sort last in
        # Postgres, so the unsealed tail sits at the end of it.
        Index("ix_audit_log_account_chain_seq", "account_id", "chain_seq"),
        # Chain status counts the unsealed tail on every Audit and Records
        # load (#1693). The tail is small; a partial index keeps that count
        # off the account's whole history.
        Index(
            "ix_audit_log_account_unsealed",
            "account_id",
            postgresql_where=text("chain_seq IS NULL"),
        ),
        # The Overview's Fleet activity histogram counts an account's tool
        # calls per bucket by status and tool. Covering and partial, so a
        # month reads only that month's tool calls, from the index alone.
        Index(
            "ix_audit_log_tool_call_account_ts",
            "account_id",
            "timestamp",
            postgresql_include=["status", "resource_id"],
            postgresql_where=text("action = 'tool_call'"),
        ),
        # Home's activity feed for one agent, and its errors. Both are a small
        # part of an account's events: without these, choosing either read
        # the account's whole period, or every account's failures.
        Index(
            "ix_audit_log_activity_agent",
            "account_id",
            text(f"({ACTIVITY_AGENT})"),
            "timestamp",
            postgresql_where=text(f"({ACTIVITY_AGENT}) IS NOT NULL"),
        ),
        Index(
            "ix_audit_log_activity_errors",
            "account_id",
            "timestamp",
            postgresql_where=text(
                "status IN ("
                + ", ".join(f"'{status}'" for status in ACTIVITY_ERROR_STATUSES)
                + ")"
            ),
        ),
        Index(
            "ix_audit_log_account_grant_consent",
            "account_id",
            text("(details -> 'grant' ->> 'consent_ref')"),
            postgresql_where=text("(details -> 'grant' ->> 'consent_ref') IS NOT NULL"),
        ),
        Index(
            "ix_audit_log_account_last_consent",
            "account_id",
            text("(details -> 'grant' ->> 'last_known_consent_ref')"),
            postgresql_where=text(
                "(details -> 'grant' ->> 'last_known_consent_ref') IS NOT NULL"
            ),
        ),
        Index(
            "ix_audit_log_server_consent_history",
            "account_id",
            text("(details -> 'grant' ->> 'server_id')"),
            text("(details -> 'grant' ->> 'server_revision')"),
            text("timestamp DESC"),
            text("id DESC"),
            postgresql_where=text("(details -> 'grant' ->> 'consent_ref') IS NOT NULL"),
        ),
        Index(
            "ix_audit_log_account_reason_code",
            "account_id",
            text("(details ->> 'reason_code')"),
            postgresql_where=text("(details ->> 'reason_code') IS NOT NULL"),
        ),
        Index(
            "ix_audit_log_account_error_code",
            "account_id",
            text("(details ->> 'error_code')"),
            postgresql_where=text("(details ->> 'error_code') IS NOT NULL"),
        ),
        Index(
            "ix_audit_log_grant_reference",
            "account_id",
            text("((details -> 'external_result') ->> 'grant_reference')"),
            postgresql_where=text(
                "((details -> 'external_result') ->> 'grant_reference') IS NOT NULL"
            ),
        ),
        # The grouped timeline resolves one page's tool calls and approval
        # lifecycle by account and JSON identifiers, without scanning details
        # of every audit row in that account.
        Index(
            "ix_audit_log_account_correlation",
            "account_id",
            text("(details ->> 'correlation_id')"),
            postgresql_where=text("(details ->> 'correlation_id') IS NOT NULL"),
        ),
        Index(
            "ix_audit_log_account_approval",
            "account_id",
            text("(details ->> 'approval_id')"),
            postgresql_where=text("(details ->> 'approval_id') IS NOT NULL"),
        ),
    )

    # Foreign keys
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Keep user_id as the person even when an agent acted for them.
    acting_agent_id: Mapped[Optional[str]] = mapped_column(String(255))
    conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    plan_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    change_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))

    # Action details
    action: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    resource_type: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True, index=True
    )
    resource_id: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True
    )  # success, denied, failure

    # Request context. Composite index
    # ``ix_audit_log_account_action_status_ts_ip`` covers CLI activity
    # aggregations (``get_cli_activity_stats`` COUNT DISTINCT ip_address).
    ip_address: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Additional details (JSON)
    details: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    # Timestamp
    timestamp: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, index=True
    )

    # Hash chain (issue #558). Nullable on purpose, in both directions: every
    # row written before this feature existed has no chain position and never
    # will, and a freshly written row is unsealed until the sealer reaches it.
    # Chaining inline would mean holding a per-account lock until the caller's
    # transaction commits, and ``model_gateway_request`` writes one of these
    # rows per gateway call. See preloop.services.audit_chain.
    chain_seq: Mapped[Optional[int]] = mapped_column(
        BigInteger,
        nullable=True,
        comment="Position in this account's hash chain. NULL means unsealed.",
    )
    prev_hash: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        comment="row_hash of the row at chain_seq - 1, or the genesis hash",
    )
    row_hash: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        comment="sha256 over the canonical serialisation of this row, "
        "prev_hash included",
    )
    sealed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="When the sealer chained this row, which is later than "
        "timestamp by up to one sealer interval",
    )

    # Retroactive redaction (#2133). ``row_hash`` stays what the chain
    # committed to; these record the hash of the rewritten content and the
    # ``redaction_applied`` row that lists the rewrite. Deliberately outside
    # ``canonical_row``: they change after sealing by design, and the
    # verifier checks them against the tombstone instead.
    redacted_row_hash: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        comment="row hash over the redacted content, same seq and prev_hash",
    )
    redaction_event_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
        comment="The redaction_applied audit row that lists this rewrite",
    )
    redacted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    account: Mapped["Account"] = relationship("Account", back_populates="audit_logs")
    user: Mapped[Optional["User"]] = relationship("User", back_populates="audit_logs")

    def __repr__(self) -> str:
        """Return a string representation of the audit log entry.

        Returns:
            String representation of the audit log.
        """
        user_info = f"user {self.user_id}" if self.user_id else "system"
        return f"<AuditLog {self.action} by {user_info} at {self.timestamp} - {self.status}>"
