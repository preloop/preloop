"""Approval request model for tool execution approvals."""

import secrets
import uuid
from datetime import datetime
from typing import ClassVar, Optional, TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    String,
    DateTime,
    Text,
    ForeignKey,
    Enum as SQLEnum,
    Index,
    Integer,
    inspect,
    null,
    text,
    false as sa_false,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from preloop.utils.approval_origin import hook_recorded_tool_origin, is_own_tool

from .account import Account
from .tool_configuration import ApprovalWorkflow, ToolConfiguration

from .base import Base

if TYPE_CHECKING:
    from .approval_event import ApprovalEvent


#: Said wherever an approved call waits for its polling agent.
CALL_NOT_RUN_YET = (
    "Approved. The call has not run yet: it runs when the agent asks again."
)


class ApprovalRequestStatus(str):
    """Status of an approval request."""

    PENDING = "pending"
    APPROVED = "approved"
    DECLINED = "declined"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class AutoApprovedReason(str):
    """Why a request was approved without a human looking at it.

    Every value here means "no person judged this call". Surfaces must render
    these distinctly from human decisions, and statistics must never count
    them as approvals (see ``ApprovalRequestResponse.decided_by_human``).
    """

    #: A time-boxed :class:`ApprovalBypass` was in force. Carries a
    #: non-NULL ``auto_approval_bypass_id`` pointing at the authorizing row.
    BYPASS = "bypass"
    TIMEOUT = "timeout"

    #: The managed agent's subject-governance config sets
    #: ``native_tool_approvals: "off"``. This is a *standing configured*
    #: bypass rather than a time-boxed one, so ``auto_approval_bypass_id``
    #: is NULL: no ApprovalBypass row authorizes it, the account's own
    #: governance config does. Recorded identically in every other respect
    #: so the audit trail still shows what ran unsupervised.
    NATIVE_TOOL_APPROVALS_OFF = "native_tool_approvals_off"

    #: An approver earlier chose "allow for this session" or "always allow"
    #: for this tool on this agent (an :class:`ApprovalScopeGrant`).
    APPROVAL_SCOPE = "approval_scope"

    #: A persistent flow's ``agent_config.approval_policy`` covered the call
    #: (#1671). Bound to one execution and one native session; the flow is
    #: the approver of record and ``auto_approval_bypass_id`` is NULL.
    FLOW_APPROVAL_POLICY = "flow_approval_policy"

    #: ``claude_code_prompts: "auto"``: a prompt Claude Code raised itself was
    #: approved at once by the agent's or account's standing setting. No
    #: ApprovalBypass row authorizes it.
    CLAUDE_CODE_PROMPTS_AUTO = "claude_code_prompts_auto"

    #: Nobody answered a question in time and the option its agent named as the
    #: default was applied. A person's later answer replaces it and clears this.
    QUESTION_DEFAULT = "question_default"


class ApprovalRequest(Base):
    """Approval request for tool execution.

    An approval request is created when a tool requiring approval is called.
    The MCP tool execution pauses and waits for approval/decline via webhook link.
    """

    UNKNOWN_LEGACY_REQUESTER: ClassVar[str] = "unknown-before-upgrade"

    __tablename__ = "approval_request"

    timeout_decision: Mapped[str] = mapped_column(
        String(7), nullable=False, default="decline", server_default="decline"
    )
    wake_state: Mapped[str | None] = mapped_column(String(16))
    wake_url_encrypted: Mapped[str | None] = mapped_column(Text, deferred=True)
    wake_attempts: Mapped[int | None] = mapped_column(Integer)
    wake_next_at: Mapped[datetime | None] = mapped_column(DateTime)

    __table_args__ = (
        Index(
            "ix_approval_wake_account",
            "account_id",
            postgresql_where=text("wake_next_at IS NOT NULL"),
        ),
        Index(
            "ix_approval_wake_due",
            "wake_next_at",
            postgresql_where=text("wake_next_at IS NOT NULL AND status <> 'pending'"),
        ),
        Index(
            "ix_approval_request_account_status_requested",
            "account_id",
            "status",
            "requested_at",
            postgresql_ops={"requested_at": "DESC"},
        ),
        Index(
            "ix_approval_request_native_warning",
            "account_id",
            "id",
            postgresql_where=text(
                "(tool_args ->> '_preloop_native_delivery_warning') IS NOT NULL"
            ),
        ),
        # The live activity worker reads decided approvals incrementally
        # across every account by decision time (#1889).
        Index(
            "ix_approval_request_resolved_at",
            "resolved_at",
            postgresql_where=text("resolved_at IS NOT NULL"),
        ),
        Index(
            "ix_approval_request_external_notifications",
            "id",
            postgresql_where=text("external_handoff_state = 'notify'"),
        ),
        # The "Needs you" list: a user's open items by kind and due date.
        Index(
            "ix_approval_request_human_items",
            "account_id",
            "status",
            "item_kind",
            "due_at",
            postgresql_where=text("item_kind IS NOT NULL"),
        ),
        # One pending security-maintenance request per work item. Concurrent
        # creators race past the advisory lock; this partial unique index is
        # the durable control. Crash/retry binds the surviving row.
        Index(
            "uq_sm_pending_approval_item",
            "account_id",
            text("(tool_args->>'item_id')"),
            unique=True,
            postgresql_where=text(
                "tool_name = 'security_maintenance' "
                "AND status = 'pending' "
                "AND COALESCE(tool_args->>'item_id', '') <> ''"
            ),
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="The account this approval request belongs to",
    )

    tool_configuration_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tool_configuration.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Reference to the tool configuration",
    )

    approval_workflow_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approval_workflow.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Reference to the approval workflow",
    )

    execution_id: Mapped[str] = mapped_column(
        String(255),
        nullable=True,
        index=True,
        comment="Flow execution ID (if applicable)",
    )

    # Managed-agent / runtime-session linkage. Populated when an approval is
    # raised for an onboarded agent's tool call (e.g. a Claude Code PreToolUse
    # hook routed through /api/v1/agents/permission-check) so operator surfaces
    # (mobile/watch) can show WHICH agent is asking. Nullable + un-constrained
    # to stay backward compatible with flow/MCP-originated approvals.
    managed_agent_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Managed agent that requested approval (if applicable)",
    )

    runtime_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Runtime session the approval was raised in (if applicable)",
    )

    managed_agent_name: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        comment="Denormalized managed-agent display name for operator surfaces",
    )

    # Which credential the call authenticated with. Every approval reaches the
    # platform through an authenticated caller, so this is the one attribution
    # fact that is always knowable; agent, session and flow run are not.
    # ON DELETE SET NULL: revoking a key must not erase the approval history
    # that key produced.
    api_key_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_key.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="API key the requesting caller authenticated with (if known)",
    )

    requester_session_digest: Mapped[Optional[str]] = mapped_column(
        # Current writers send the credential or NULL for a system request.
        # The database default identifies rows written by older versions.
        String(64).evaluates_none(),
        nullable=True,
        default=null(),
        server_default=UNKNOWN_LEGACY_REQUESTER,
    )

    tool_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        comment="Name of the tool being executed",
    )

    tool_args: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        comment="Arguments passed to the tool",
    )

    agent_reasoning: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        comment="Agent's reasoning for the tool call",
    )

    # Why this request exists: the matched ToolAccessRule (id, name, condition
    # expression, priority) or, when no rule fired, a plain statement of the
    # gating that did. Snapshotted at creation time rather than recomputed at
    # read time, so editing or deleting a rule later cannot rewrite the reason
    # a past approval was asked for. NULL for approvals raised without rule
    # evaluation (the request_approval builtin) and for rows created before
    # this column existed; surfaces omit the block rather than guess.
    # Shape is built by services/approval_rule_context.py.
    # Internal workflows may append server-owned bindings (desktop_control,
    # note_facts). These are stamped by the service, never from tool arguments.
    rule_context: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
        default=None,
        comment="Snapshot of the policy rule that required this approval",
    )

    external_reference: Mapped[Optional[str]] = mapped_column(
        String(512), nullable=True
    )
    external_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    external_result: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    external_handoff_state: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True
    )
    correlation_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    server_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    summary: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        comment="User-facing plain-language ask for this approval",
    )

    tool_result: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
        default=None,
        comment="Cached result of tool execution after approval (for async mode)",
    )

    status: Mapped[str] = mapped_column(
        SQLEnum(
            "pending",
            "approved",
            "declined",
            "expired",
            "cancelled",
            name="approval_request_status",
        ),
        nullable=False,
        default=ApprovalRequestStatus.PENDING,
        index=True,
        comment="Current status of the approval request",
    )

    requested_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        index=True,
        comment="When the approval was requested",
    )

    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
        comment="When the approval was resolved (approved/declined)",
    )

    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
        comment="When the approval request expires",
    )

    approver_comment: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        comment="Comment from the approver",
    )

    # The answer to a structured question, as JSON validated against the
    # ``input_schema`` the asking tool call carried in ``tool_args``. Kept out
    # of ``approver_comment`` on purpose: that column is a sentence for
    # humans (timelines, notification bodies) and this one is data the agent
    # applies, and squeezing the second into the first is exactly the "type
    # JSON in the text box" the form replaced. NULL for every request without
    # a form, which is most of them.
    structured_answer: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
        default=None,
        comment="Validated form answer for a structured question (input_schema)",
    )

    # Quorum tracking: stores individual votes
    # Format: [{"user_id": "uuid", "decision": "approved"|"declined", "comment": "...", "timestamp": "iso"}]
    responses: Mapped[Optional[list]] = mapped_column(
        JSONB,
        nullable=True,
        default=None,
        comment="Individual approval/decline responses for quorum tracking",
    )

    # Escalation tracking
    escalation_triggered_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
        comment="When escalation was triggered (if applicable)",
    )

    webhook_posted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
        comment="When the webhook notification was posted",
    )

    webhook_error: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        comment="Error message if webhook posting failed",
    )

    approval_token: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
        default=lambda: secrets.token_urlsafe(32),
        comment="Secure token for public approval links",
    )

    # AI decision tracking fields
    decided_by_ai: Mapped[bool] = mapped_column(
        nullable=False,
        default=False,
        server_default="false",
        comment="Whether this request was decided by AI",
    )
    ai_model: Mapped[Optional[str]] = mapped_column(
        String(100),
        nullable=True,
        comment="AI model that made the decision (if decided_by_ai=True)",
    )
    ai_confidence: Mapped[Optional[float]] = mapped_column(
        nullable=True,
        comment="AI confidence score for the decision (0.0-1.0)",
    )
    ai_reasoning: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        comment="AI's reasoning for the approval/denial decision",
    )

    # Bypass tracking. Set when the request was resolved without a human because
    # a time-boxed ApprovalBypass was in force. Kept distinct from decided_by_ai:
    # an AI *judged* the call, a bypass merely *skipped* judging it. Surfaces
    # must render these differently and must never count them as human
    # approvals in approval-rate statistics.
    approval_scope: Mapped[Optional[str]] = mapped_column(
        String(16),
        nullable=True,
        comment=(
            "Scope of a human approval: once, session or always. NULL for "
            "requests decided before scopes existed or not approved by a human"
        ),
    )

    auto_approved_reason: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        index=True,
        comment="Why this request was auto-approved without a human (e.g. 'bypass')",
    )

    auto_approval_bypass_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approval_bypass.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="The ApprovalBypass that auto-approved this request",
    )

    # Derived legal-hold enforcement flag (see models/legal_hold.py). The
    # account-visible record with actor and reason is a legal_hold row; this
    # column is what the retention purge tests so a batch DELETE stays a
    # single table query.
    legal_hold: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa_false(),
        index=True,
        comment="True while a legal hold blocks this approval from purge",
    )

    # --- Human items ("Needs you") ----------------------------------------
    # Set only for questions filed by an account with ``human_items_enabled``
    # (see services/human_items.py). Approvals and legacy rows keep NULL in
    # every column below. Model-supplied text (blocks, source, continuation,
    # default_option, apply_default_at_due) stays in ``tool_args``.
    item_kind: Mapped[Optional[str]] = mapped_column(
        String(16), nullable=True, comment="decide | act | provide"
    )
    urgency: Mapped[Optional[str]] = mapped_column(
        String(16), nullable=True, comment="Declared urgency: now | today | whenever"
    )
    due_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, comment="When the asking agent needs the answer"
    )
    repo_key: Mapped[Optional[str]] = mapped_column(
        String(512), nullable=True, comment="Repository the item was filed from"
    )
    last_polled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, comment="Last token-bearing read by the waiter"
    )
    answered_via: Mapped[Optional[str]] = mapped_column(
        String(16),
        nullable=True,
        comment="Where the decision was recorded, including the chat provider",
    )
    dialog_shown: Mapped[Optional[bool]] = mapped_column(
        Boolean, nullable=True, comment="A terminal dialog showed the question"
    )
    picked_up_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, comment="A session acknowledged the answer"
    )
    defaulted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, comment="The declared default was applied"
    )
    terminal_token_hash: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, comment="SHA-256 of the one-time item token"
    )
    held_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, comment="An overdue act/provide item was held"
    )
    delivery_stale_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, comment="Nobody picked the answer up in time"
    )
    # Redacted facts behind each decision, frozen when the vote lands so a
    # later rule edit cannot rewrite why the call was held. Versioned: readers
    # check ``version`` and treat an unknown one as missing evidence.
    decision_evidence: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
        comment="Versioned, redacted rule snapshot and votes behind the decision",
    )
    argument_edits: Mapped[Optional[list]] = mapped_column(
        JSONB,
        nullable=True,
        comment="Corrections made to tool_args, oldest first, with both values",
    )
    edit_binding: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
        comment="How a corrected call can run; NULL when it cannot be corrected",
    )

    # Relationships
    account: Mapped["Account"] = relationship(
        "Account", back_populates="approval_requests"
    )
    tool_configuration: Mapped[Optional["ToolConfiguration"]] = relationship(
        "ToolConfiguration", back_populates="approval_requests"
    )
    approval_workflow: Mapped["ApprovalWorkflow"] = relationship(
        "ApprovalWorkflow", back_populates="approval_requests"
    )
    events: Mapped[list["ApprovalEvent"]] = relationship(
        "ApprovalEvent",
        back_populates="approval_request",
        cascade="all, delete-orphan",
        order_by="ApprovalEvent.timestamp",
    )

    @property
    def timeout_approval_notice(self) -> Optional[str]:
        """Describe the automatic deadline while the approval is pending."""
        from preloop.services.approval_window import timeout_approval_notice

        if self.status == ApprovalRequestStatus.PENDING:
            return timeout_approval_notice(self) or None
        return None

    @property
    def arguments_version(self) -> int:
        """How often a person corrected the arguments. Zero is what was asked."""
        return len(self.argument_edits or [])

    @property
    def argument_changes(self) -> list[dict]:
        """What differs from the call the agent sent, redacted for display."""
        from preloop.services.approval_edit import shown_changes

        return shown_changes(self)

    @property
    def argument_history(self) -> list[dict]:
        """Every correction: who, when and both values, redacted for display."""
        from preloop.services.approval_edit import shown_history

        return shown_history(self)

    @property
    def edit_refusal(self) -> Optional[str]:
        """Why the arguments cannot be corrected, or None when they can."""
        from preloop.services.approval_edit import edit_refusal

        return edit_refusal(self)

    @property
    def can_edit_arguments(self) -> bool:
        """Whether a person who may approve can correct the arguments first."""
        return self.edit_refusal is None

    @property
    def asks_question(self) -> bool:
        """Whether this is a question of Preloop's own ``ask_user``."""
        return self.tool_name == "ask_user" and is_own_tool(
            self.tool_args, self.rule_context
        )

    @property
    def did_not_run(self) -> bool:
        """Whether an approval came after the caller of this call had gone.

        The waiting MCP call is the only thing that can run it, so nothing
        did. A question is no call: its answer is delivered later.
        """
        return (
            self.status == "approved"
            and self.item_kind is None
            and not self.asks_question
            and self.tool_result is None
            and bool((self.rule_context or {}).get("caller_stopped_at"))
        )

    @property
    def awaiting_poll(self) -> bool:
        """Whether this call runs only when its agent asks again, and has not.

        The agent already has the answer "pending". It has not given up, so
        this is not ``did_not_run``. Its next request for the status starts
        an approved call.
        """
        return (
            self.status in ("pending", "approved")
            and self.item_kind is None
            and not self.asks_question
            and self.tool_result is None
            and (self.rule_context or {}).get("mcp_execution") == "poll"
            and not (self.rule_context or {}).get("caller_stopped_at")
        )

    @property
    def execution_notice(self) -> Optional[str]:
        """Describe how the caller can act on a human decision."""
        context = self.rule_context or {}
        if context.get("connection_note_review") is True:
            if self.status == "pending":
                return "Approval applies the note even if the agent disconnects."
            if self.status == "approved" and self.tool_result:
                return self.tool_result.get("_error") or self.tool_result.get("message")
        if context.get("caller_stopped_at"):
            if self.status == "approved":
                return "Approved, not executed: agent stopped."
            if self.status == "pending":
                # Approving cannot resume a call whose caller has gone, and
                # a retry raises a new request, so the vote is a record only.
                return (
                    "The agent stopped waiting, so this call will not run. "
                    "Approving or denying only records your decision; if the "
                    "agent tries the call again, it asks for a new approval."
                )
        if context.get("wait_ended_at") and self.status in ("pending", "approved"):
            if self.asks_question:
                return (
                    "The agent has stopped waiting. It can collect your answer "
                    "when it asks again."
                )
            if hook_recorded_tool_origin(self.tool_args) and self.tool_result is None:
                if (self.tool_args or {}).get("_permission_prompt_consumed"):
                    return None
                return (
                    "The agent has stopped waiting. Approval alone does not run "
                    "the call. The agent must ask again in the same session."
                )
        if self.awaiting_poll:
            if self.status == "pending" and context.get("handed_off_at"):
                return (
                    "The agent has stopped waiting. If you approve, the call "
                    "runs when the agent asks again."
                )
            if self.status == "pending" and context.get("caller_left_at"):
                return (
                    "The caller disconnected. If you approve, the call runs when "
                    "the agent asks again."
                )
            if self.status == "pending":
                return (
                    "The agent is not waiting on the line. If you approve, the "
                    "call runs when the agent asks again."
                )
            return CALL_NOT_RUN_YET
        if context.get("mcp_execution") == "poll" and self.tool_result is None:
            # What is left is a question: its answer is delivered, not run.
            if self.status == "pending":
                return "The agent gets the answer when the agent asks again."
            if self.status == "approved":
                return (
                    "The agent has not collected the answer yet. It gets it "
                    "when the agent asks again."
                )
        return None

    def __repr__(self) -> str:
        """Describe loaded state without lazy reads during exception formatting."""
        state = inspect(self)
        identity = state.dict.get("id")
        if identity is None and state.identity:
            identity = state.identity[0]
        return (
            f"<ApprovalRequest(id={identity}, "
            f"tool_name={state.dict.get('tool_name', '<unloaded>')}, "
            f"status={state.dict.get('status', '<unloaded>')})>"
        )
