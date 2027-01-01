"""Pydantic schemas for approval requests."""

import re
from datetime import datetime, timezone
from typing import Any, Dict, Literal, Optional
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    computed_field,
    model_validator,
)

from preloop.models.schemas.external_approval import ExternalApprovalResult
from preloop.route_fields import RouteFields
from preloop.utils.approval_origin import (
    is_asking_tool,
    is_own_tool,
    shown_tool_name,
)

# `Notification via {channel} to {recipients} ({status})` as stored for the
# authenticated console timeline. Recipients may be emails or usernames.
_NOTIFICATION_DETAIL = re.compile(
    r"^(Notification via (?:Slack channel|Slack DM|\S+))(?: to (.+))? \(([^)]+)\)$"
)
_VOTE_DETAIL = re.compile(
    r"^(Approved|Declined) by .+?((?: \(\d+(?:/\d+| decline\(s\))\))?"
    r"(?: via [\w-]+)?)$",
    re.DOTALL,
)
_EMAIL_RE = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.IGNORECASE)
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_MORE_RECIPIENTS = re.compile(r"\+(\d+) more")


def utc_isoformat(value: Optional[datetime]) -> Optional[str]:
    """ISO 8601 with a UTC offset; naive values are stored UTC by convention."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _as_utc(value: datetime) -> datetime:
    """Attach UTC to a naive value; convert an aware one to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _recipient_count(recipients: str) -> int:
    """Count listed recipients, including a trailing '(+N more)' suffix."""
    extra_match = _MORE_RECIPIENTS.search(recipients)
    extra = int(extra_match.group(1)) if extra_match else 0
    listed = recipients
    if extra_match:
        listed = recipients[: extra_match.start()]
        listed = re.sub(r"\s*\($", "", listed).rstrip(" ,")
    names = [part.strip() for part in listed.split(",") if part.strip()]
    return max(len(names) + extra, 1)


def public_event_detail(event_type: str, detail: str) -> str:
    """Render a timeline detail that is safe to return on a token link.

    The console timeline may include recipient emails and actor ids; the
    public token page must not. Notification rows become a channel +
    recipient count. Vote rows drop the voter id. Any leftover email- or
    UUID-shaped text is stripped.
    """
    text = detail or ""
    if event_type == "approval_requested":
        # Token holders cannot look up the caller on the private timeline.
        text = text.partition(" from agent '")[0]
    if event_type == "notification_sent":
        match = _NOTIFICATION_DETAIL.match(text)
        if match:
            prefix, recipients, status = match.group(1), match.group(2), match.group(3)
            if not recipients:
                return f"{prefix} ({status})"
            count = _recipient_count(recipients)
            noun = "recipient" if count == 1 else "recipients"
            return f"{prefix} to {count} {noun} ({status})"
    if event_type == "arguments_edited":
        _who, separator, names = text.partition(": ")
        text = "Arguments changed by an approver" + (f": {names}" if separator else "")
    if event_type == "vote_received":
        match = _VOTE_DETAIL.match(text)
        if match:
            action, rest = match.groups()
            text = f"{action} by an approver{rest}"
    text = _UUID_RE.sub("[redacted]", text)
    return _EMAIL_RE.sub("[redacted]", text)


# Whole words of a tool name. Commands are free text and keep the wider list.
_DANGER_WORDS = frozenset(
    {
        "push",
        "deploy",
        "redeploy",
        "deployment",
        "rm",
        "delete",
        "drop",
        "force",
        "prod",
        "production",
        "stripe",
        "charge",
        "transfer",
    }
)
# An acronym before a capitalized word, then plain and capitalized words.
_NAME_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_DANGER_TOKENS = (
    "push",
    "deploy",
    "rm ",
    "rm\t",
    "delete",
    "drop ",
    "force",
    "prod",
    "production",
    "stripe",
    "charge",
    "transfer",
)


def names_danger(
    tool_name: Optional[str], tool_args: Optional[Dict[str, Any]] = None
) -> bool:
    """Whether the call itself names something hard to undo.

    Unlike ``classify_approval_risk`` this says nothing about an unknown tool:
    it reports only what the tool name or its command states. A name is read
    word by word, split at every sign and at camelCase, so "product" does not
    count as "prod".

    Args:
        tool_name: The called tool.
        tool_args: Its arguments; only a shell command is read.

    Returns:
        True when the name or command carries a known danger word.
    """
    name = (tool_name or "").lower()
    args = tool_args if isinstance(tool_args, dict) else {}
    command = str(args.get("command") or args.get("cmd") or "").lower()
    if any(
        word.lower() in _DANGER_WORDS for word in _NAME_WORD_RE.findall(tool_name or "")
    ) or any(token in command for token in _DANGER_TOKENS):
        return True
    return name in {"bash", "shell"} and any(
        token in command for token in ("rm", "git push", "kubectl", "terraform")
    )


def classify_approval_risk(
    tool_name: Optional[str],
    tool_args: Optional[Dict[str, Any]] = None,
    rule_context: Optional[Dict[str, Any]] = None,
) -> str:
    """Describe an unmatched hook escalation as unassessed on all surfaces."""
    if (rule_context or {}).get("source") == "agent_permission_hook":
        return "unassessed"
    if names_danger(tool_name, tool_args):
        return "danger"
    name = (tool_name or "").lower()
    if name in {"read", "glob", "grep", "ls", "list_dir"}:
        return "low"
    return "danger"


class ApprovalAgentSummary(BaseModel):
    """The managed agent that raised the request."""

    id: UUID
    name: str
    kind: Optional[str] = Field(
        None, description="Agent kind, e.g. 'claude_code' or 'cursor'"
    )

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("id")
    def serialize_id(self, value: UUID) -> str:
        """Serialize UUID to string."""
        return str(value)


class ApprovalApiKeySummary(BaseModel):
    """The API key the requesting caller authenticated with."""

    id: UUID
    name: str

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("id")
    def serialize_id(self, value: UUID) -> str:
        """Serialize UUID to string."""
        return str(value)


class ApprovalSessionSummary(BaseModel):
    """The runtime session the gated call was made in."""

    id: UUID
    subject: Optional[str] = Field(
        None, description="What the session is about (title or reference)"
    )

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("id")
    def serialize_id(self, value: UUID) -> str:
        """Serialize UUID to string."""
        return str(value)


class ApprovalFlowExecutionSummary(BaseModel):
    """The flow run the gated call belonged to."""

    id: str
    flow_id: Optional[UUID] = None
    flow_name: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("flow_id")
    def serialize_flow_id(self, value: Optional[UUID]) -> Optional[str]:
        """Serialize UUID to string."""
        return str(value) if value else None


class ApprovalRequestBase(RouteFields):
    """Base schema for approval requests."""

    tool_name: str = Field(..., description="Name of the tool being executed")
    tool_args: Dict[str, Any] = Field(
        default_factory=dict, description="Arguments passed to the tool"
    )
    agent_reasoning: Optional[str] = Field(
        None, description="Agent's reasoning for the tool call"
    )
    summary: Optional[str] = Field(
        None,
        description="User-facing plain-language ask (LLM or ask_user question)",
    )
    execution_id: Optional[str] = Field(
        None, description="Flow execution ID (if applicable)"
    )


class ApprovalRequestCreate(ApprovalRequestBase):
    """Schema for creating a new approval request."""

    account_id: str
    tool_configuration_id: UUID
    approval_workflow_id: UUID
    expires_at: Optional[datetime] = None


class ApprovalRequestUpdate(RouteFields):
    """Schema for updating an approval request."""

    external_reference: Optional[str] = None
    external_url: Optional[str] = None
    external_result: Optional[Dict[str, Any]] = None
    external_handoff_state: Optional[str] = None
    status: Optional[str] = None
    summary: Optional[str] = None
    approver_comment: Optional[str] = None
    structured_answer: Optional[Dict[str, Any]] = None
    resolved_at: Optional[datetime] = None
    webhook_posted_at: Optional[datetime] = None
    webhook_error: Optional[str] = None
    approval_workflow_id: Optional[UUID] = None
    # AI decision tracking fields
    decided_by_ai: Optional[bool] = None
    ai_model: Optional[str] = None
    ai_confidence: Optional[float] = None
    ai_reasoning: Optional[str] = None
    # Bypass tracking (auto-approved without a human under a time-boxed bypass)
    auto_approved_reason: Optional[str] = None
    approval_scope: Optional[str] = None
    auto_approval_bypass_id: Optional[UUID] = None
    # Human items: the surface that recorded the decision.
    answered_via: Optional[str] = None
    picked_up_at: Optional[datetime] = None
    defaulted_at: Optional[datetime] = None


#: The one tool that asks a person a question. ``ask_user`` calls and filed
#: agent items are both stored under it.
QUESTION_TOOL = "ask_user"


def is_question_tool(tool_name: Any, tool_args: Any, rule_context: Any) -> bool:
    """Tell whether a request is a question, not a call to approve.

    Preloop's own ``ask_user`` decides. An ``is_question`` argument does not,
    nor does another program's tool of that name: an answer would then approve
    the call.

    Args:
        tool_name: The request's tool name.
        tool_args: Its stored arguments, with the server's stamps.
        rule_context: Its stored rule context.

    Returns:
        True for Preloop's question tool only.
    """
    return tool_name == QUESTION_TOOL and is_own_tool(tool_args, rule_context)


def approval_question_context(
    tool_name: str,
    tool_args: Optional[Dict[str, Any]],
    rule_context: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Describe the question or form carried by an approval request.

    On a call of any other tool, arguments named ``question``, ``options``,
    ``items`` or ``input_schema`` are the tool's own.

    Args:
        tool_name: The request's builtin or tool name.
        tool_args: Its display-safe arguments, with the server's stamps.
        rule_context: Its stored rule context, which says whose tool it is.

    Returns:
        The question fields shared by the read API and realtime messages.
    """
    args = (
        tool_args
        if isinstance(tool_args, dict)
        and is_asking_tool(tool_name, tool_args, rule_context)
        else {}
    )
    schema = args.get("input_schema")
    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        schema = None
    prompt = args.get("question")
    options = args.get("options")
    items = args.get("items")
    return {
        "is_question": is_question_tool(tool_name, tool_args, rule_context),
        "question": prompt if isinstance(prompt, str) else None,
        "question_options": [str(option) for option in options]
        if isinstance(options, list)
        else [],
        "allow_free_text": bool(args.get("allow_free_text", True)),
        "question_items": [item for item in items if isinstance(item, dict)]
        if isinstance(items, list)
        else [],
        "question_schema": schema,
        "has_answer_form": schema is not None,
    }


#: What a decision can do next (services/continuation).
ContinuationAction = Literal[
    "reply", "prompt", "prompt_parent", "resume", "start", "hold"
]


class IfDecidedAlternative(BaseModel):
    """One other way a decision can continue the work."""

    action: ContinuationAction
    session_id: Optional[UUID] = Field(
        None, description="The session it reaches, resumes or prompts, if one"
    )
    name: Optional[str] = Field(
        None, description="The session, the agent and machine, or 'Record only'"
    )


class IfDecided(IfDecidedAlternative):
    """What a decision does next, shown before the person decides."""

    host: Optional[str] = Field(None, description="The machine it happens on")
    reason: Optional[str] = Field(
        None, description="Why this is the default, in words for a person"
    )
    until: Optional[str] = Field(
        None,
        description="For hold: until when the decision is kept (ISO 8601)",
        json_schema_extra={"format": "date-time"},
    )
    alternatives: list[IfDecidedAlternative] = Field(
        default_factory=list,
        description="The other ways, any of which continue_with may name",
    )


class ContinuationReceipt(BaseModel):
    """What a decision did next. A repeated decision returns the first one."""

    action: ContinuationAction
    session_id: Optional[UUID] = None
    name: Optional[str] = None
    host: Optional[str] = None
    state: Literal["sent", "queued", "started", "failed"] = Field(
        ...,
        description=(
            "sent: a session has it. queued: it waits for a turn, a machine or "
            "the next session. started: a session was resumed or started. "
            "failed: nothing could be delivered and the item is open again."
        ),
    )
    reason: Optional[str] = None
    fallback_from: list[ContinuationAction] = Field(
        default_factory=list,
        description="The actions tried first that failed, in order",
    )
    until: Optional[str] = Field(
        None,
        description="Until when a kept decision waits (ISO 8601)",
        json_schema_extra={"format": "date-time"},
    )
    command_id: Optional[str] = Field(
        None, description="The stored prompt or note, when one was written"
    )


class ArgumentChange(BaseModel):
    """One argument a person changed, with the redaction of the arguments."""

    name: str
    before: Any = Field(None, description="Value before; null when it was added")
    after: Any = Field(None, description="Value now; null when it was removed")
    added: bool = False
    removed: bool = False


class ArgumentEdit(BaseModel):
    """One correction of a held call."""

    version: int = Field(..., description="Version of the arguments it made")
    at: Optional[str] = Field(None, description="When, in UTC")
    by: Optional[str] = Field(None, description="Id of the person")
    by_name: Optional[str] = None
    channel: Optional[str] = None
    sent_to_other_approvers: bool = Field(
        False,
        description="The rules ask other people about the changed call",
    )
    changes: list[ArgumentChange] = Field(default_factory=list)


class ApprovalEditForm(BaseModel):
    """The arguments of a waiting call, as a person can change them."""

    request_id: str
    arguments_version: int = Field(
        ..., description="Send it back with the changes; another version is refused"
    )
    arguments: Dict[str, Any] = Field(..., description="Current values, unredacted")
    schema_: Dict[str, Any] = Field(
        ...,
        alias="schema",
        description=(
            "JSON schema of the arguments: the tool's own, or for a call the "
            "agent runs itself, the types of the values it sent"
        ),
    )
    fixed: Dict[str, str] = Field(
        default_factory=dict, description="Arguments that stay, with the reason"
    )
    changes: list[ArgumentChange] = Field(
        default_factory=list, description="What differs from the agent's call"
    )

    model_config = ConfigDict(populate_by_name=True)


class ApprovalRequestResponse(ApprovalRequestBase):
    """Schema for approval request response."""

    id: UUID
    account_id: UUID  # Changed from str to UUID for validation, serializer converts to str for JSON
    tool_configuration_id: Optional[UUID]
    tool_source: str | None = None
    called_name: Optional[str] = Field(
        None,
        description=(
            "The tool's own name, when tool_name is written differently. An "
            "agent or MCP tool that is itself named ask_user is sent as "
            "agent/ask_user or mcp/ask_user, so that no client takes the call "
            "for a question."
        ),
    )
    approval_workflow_id: UUID
    require_reason: bool = False
    execution_notice: Optional[str] = None
    # The agent already has the answer pending: the call runs when it asks again.
    awaiting_poll: bool = False
    timeout_approval_notice: Optional[str] = None
    external_reference: Optional[str] = None
    external_url: Optional[str] = None
    external_result: Optional[Dict[str, Any]] = None
    external_handoff_state: Optional[str] = None
    status: str
    wake_state: str | None = None
    delivery: list[dict[str, str | None]] = Field(default_factory=list)
    unreachable: bool = False
    chat_delivery_status: Literal["sent", "failed", "late"] | None = None
    requested_at: datetime
    resolved_at: Optional[datetime]
    expires_at: Optional[datetime]
    approver_comment: Optional[str]
    # The validated form answer, once somebody filled it. Surfaces render the
    # recorded answer on a resolved request instead of a sentence about it.
    structured_answer: Optional[Dict[str, Any]] = None
    webhook_posted_at: Optional[datetime]
    webhook_error: Optional[str]
    # Managed-agent linkage (populated for onboarded-agent tool approvals).
    # Operator surfaces (mobile/watch) show managed_agent_name to identify
    # WHICH agent is asking.
    managed_agent_id: Optional[UUID] = None
    runtime_session_id: Optional[UUID] = None
    managed_agent_name: Optional[str] = None
    # The credential the requesting caller authenticated with. Always known
    # for API-authenticated callers, which is every creation path except a
    # flow raising an approval on its own orchestrator session.
    api_key_id: Optional[UUID] = None
    # AI decision tracking fields
    decided_by_ai: bool = False
    human_decision_recorded: bool = Field(
        False,
        description="A terminal human decision has a stored vote response or event",
    )
    ai_model: Optional[str] = None
    ai_confidence: Optional[float] = None
    ai_reasoning: Optional[str] = None
    # Bypass tracking. Set when a time-boxed ApprovalBypass resolved this
    # request instead of a human. Surfaces MUST render these distinctly and
    # MUST NOT count them as human approvals in approval-rate stats.
    timeout_decision: Literal["decline", "approve"] = "decline"
    auto_approved_reason: Optional[str] = None
    approval_scope: Optional[str] = None
    scope_limit: Optional[Literal["once", "session", "always"]] = Field(
        None,
        description=(
            "The widest scope that the approvals so far allow while the request "
            "waits for more approvers. A wider choice counts as this one. Null "
            "until somebody approves."
        ),
    )
    auto_approval_bypass_id: Optional[UUID] = None
    # Why this request exists: the rule that gated the call, snapshotted at
    # creation time. Optional for backward compatibility: rows created before
    # this field existed, and approvals raised without rule evaluation (the
    # request_approval builtin), carry None and surfaces must omit the block
    # rather than fabricate a reason. Shape is documented in
    # services/approval_rule_context.py.
    rule_context: Optional[Dict[str, Any]] = None
    # Attribution, resolved from the ids above so surfaces can name and link
    # what asked instead of printing a truncated UUID or a generic label.
    # Populated by services/approval_attribution.attach_attribution; a part is
    # omitted when its id is unset or the row it points at is gone.
    agent: Optional[ApprovalAgentSummary] = None
    api_key: Optional[ApprovalApiKeySummary] = None
    session: Optional[ApprovalSessionSummary] = None
    flow_execution: Optional[ApprovalFlowExecutionSummary] = None
    # The calling user's own vote on this request ("approved" or "declined"),
    # or None if they have not voted. With several approvers a single vote
    # (Deny, or Dismiss on a question) can leave the request pending for the
    # others; surfaces use this to stop asking the same person again.
    decline_count: int = 0
    remaining_approver: str | None = None
    my_decision: Optional[Literal["approved", "declined"]] = None
    # Human items ("Needs you"). NULL for approvals and for accounts without
    # ``human_items_enabled``; see services/human_items.py.
    item_kind: Optional[str] = None
    urgency: Optional[str] = None
    due_at: Optional[datetime] = None
    repo_key: Optional[str] = None
    last_polled_at: Optional[datetime] = None
    answered_via: Optional[str] = None
    dialog_shown: Optional[bool] = None
    picked_up_at: Optional[datetime] = None
    defaulted_at: Optional[datetime] = None
    held_at: Optional[datetime] = None
    # Display name of the person who decided a human item. None for anything
    # that is not a human item, and for a terminal answer or an applied
    # default, where no identified person stands behind the answer. Set by
    # services/approval_attribution.attach_attribution.
    answered_by: Optional[str] = None
    requester_name: Optional[str] = None
    server_name: Optional[str] = None
    # What a decision does next, for the reader. Set on the single-request
    # read of an open request; None on lists, and when a decision continues
    # nothing by itself (a flow run). Shape: services/continuation.Plan.
    if_decided: Optional[IfDecided] = None
    # What the first decision did next: action, session_id, name, host,
    # state (sent, queued, started, failed), reason. None when it continued
    # nothing. A repeated decision returns this same receipt.
    continuation: Optional[ContinuationReceipt] = None
    can_dismiss: bool = Field(
        False,
        description=(
            "Only on the single request: the caller may close it without a "
            "decision, with POST /console/inbox/dismiss."
        ),
    )
    revision: Optional[str] = Field(
        None, description="Only on the single request: the revision to dismiss."
    )
    closed_reason: Optional[Literal["dismissed", "session_ended"]] = Field(
        None, description="Why the request ended without a decision."
    )
    dismissed_by: Optional[str] = Field(
        None,
        description="Only on the single request: who dismissed it, if known.",
    )
    arguments_version: int = Field(
        0,
        description=(
            "How often a person changed the arguments. Send it with an approval, "
            "so that a change you have not seen is never approved."
        ),
    )
    argument_changes: list[ArgumentChange] = Field(
        default_factory=list,
        description=(
            "How tool_args differs from the call the agent sent. The rest is as sent."
        ),
    )
    argument_history: list[ArgumentEdit] = Field(
        default_factory=list, description="Every change of the arguments, oldest first"
    )
    can_edit_arguments: bool = Field(
        False,
        description="An approver can change the arguments: see the edit-form route",
    )
    edit_refusal: Optional[str] = Field(
        None, description="Why the arguments cannot be changed"
    )
    # Read from the row to derive ``delivery_stale``; never serialized.
    delivery_stale_at: Optional[datetime] = Field(None, exclude=True)

    @computed_field
    def delivery_stale(self) -> bool:
        """True when nobody picked the answer up within the delivery window."""
        return self.delivery_stale_at is not None

    @computed_field
    def effective_urgency(self) -> Optional[str]:
        """``now`` only while a waiter read the item in the last 45 seconds.

        Declared urgency is what the agent asked for; this is what the
        console should draw. None for anything that is not a human item.
        """
        from preloop.services.human_items import effective_urgency

        return effective_urgency(self.item_kind, self.last_polled_at, self.urgency)

    @model_validator(mode="after")
    def name_the_tool(self) -> "ApprovalRequestResponse":
        """Keep a tool that is not Preloop's from passing for a question."""
        shown = shown_tool_name(self.tool_name, self.tool_args, self.rule_context)
        if shown != self.tool_name:
            self.called_name = self.tool_name
            self.tool_name = shown
        return self

    @field_validator("timeout_decision", mode="before")
    @classmethod
    def default_unset_timeout_decision(cls, value: Any) -> Any:
        """Read an approval without a populated timeout choice as Decline."""
        return "decline" if value is None else value

    @computed_field
    def risk_level(self) -> str:
        """Display risk for the request, including unassessed hook escalations."""
        return classify_approval_risk(
            self.called_name or self.tool_name, self.tool_args, self.rule_context
        )

    @computed_field
    def was_bypassed(self) -> bool:
        """True when a bypass auto-approved this request without a human."""
        # Nobody answered in time is not a bypass.
        return self.auto_approved_reason not in (None, "timeout", "question_default")

    @computed_field
    def decided_by_human(self) -> bool:
        """True only when a person actually made this decision.

        The single field every statistic should filter on. A request is a human
        decision only if it reached a terminal decided state without an AI
        or another automatic decision path.
        """
        if self.status not in ("approved", "declined"):
            return False
        return not self.decided_by_ai and self.auto_approved_reason is None

    # Computed fields for backward compatibility
    @computed_field
    def approval_policy_id(self) -> str:
        """Alias for backward compatibility with older mobile app versions."""
        return str(self.approval_workflow_id)

    # --- Question ("ask the user") surface -------------------------------
    # ask_user stores its prompt in tool_args (no schema migration needed).
    # These computed fields expose it so console/mobile can render a question
    # with option buttons and/or a free-text answer field instead of a plain
    # approve/decline gate.
    @property
    def _question_context(self) -> Dict[str, Any]:
        return approval_question_context(
            self.called_name or self.tool_name, self.tool_args, self.rule_context
        )

    @computed_field
    def is_question(self) -> bool:
        """True when this request is an ask_user question, not a gate."""
        return self._question_context["is_question"]

    @computed_field
    def question(self) -> Optional[str]:
        """The question text the agent is asking (ask_user only)."""
        return self._question_context["question"]

    @computed_field
    def question_options(self) -> list[str]:
        """Ordered answer options the agent offered (may be empty)."""
        return self._question_context["question_options"]

    @computed_field
    def allow_free_text(self) -> bool:
        """Whether the user may type a free-text answer (default True)."""
        return self._question_context["allow_free_text"]

    @computed_field
    def question_items(self) -> list[Dict[str, Any]]:
        """Rows the question is about, e.g. one per unwaived finding.

        Each row is {id, title, description?, severity?, badges?, href?,
        fields?}. The
        console renders them as a table with a checkbox per row, so a human
        picks findings instead of transcribing ids. Empty for every question
        that has no rows, which surfaces render as before.
        """
        return self._question_context["question_items"]

    @computed_field
    def question_schema(self) -> Optional[Dict[str, Any]]:
        """The answer form, in the subset documented in question_schema.py.

        None means there is no form and the legacy options + free-text path
        applies. Present on questions AND on approvals whose decision needs
        structured input (request_approval also accepts input_schema). Never
        on a call of another tool, whose input_schema is its own argument.
        """
        return self._question_context["question_schema"]

    @computed_field
    def has_answer_form(self) -> bool:
        """True when this request must be decided through a form."""
        return self._question_context["has_answer_form"]

    model_config = ConfigDict(from_attributes=True)

    @field_serializer(
        "id", "account_id", "tool_configuration_id", "approval_workflow_id"
    )
    def serialize_uuid(self, value: Optional[UUID]) -> Optional[str]:
        """Serialize UUID to string."""
        return str(value) if value else None

    @field_serializer("requested_at")
    def serialize_requested_at(self, value: datetime) -> datetime:
        """Emit the stored naive UTC time as an aware UTC date-time.

        Without the offset, browsers parse the value as local time and an
        approval seconds old reads as hours old in any non-UTC timezone. The
        model keeps the naive value, so server-side arithmetic is unchanged.
        """
        return _as_utc(value)

    @field_serializer("resolved_at", "expires_at")
    def serialize_optional_utc(self, value: Optional[datetime]) -> Optional[datetime]:
        """Same as ``requested_at`` for the optional timestamps."""
        return _as_utc(value) if value is not None else None


class ApprovalEventResponse(BaseModel):
    """One entry in an approval request's workflow-history timeline."""

    id: UUID = Field(..., description="Event ID")
    event_type: str = Field(
        ...,
        description=(
            "approval_requested, notification_sent, viewed, vote_received, "
            "escalation_triggered, approval_complete, expired, ..."
        ),
    )
    detail: str = Field(..., description="Human-readable description of the event")
    comment: Optional[str] = Field(
        None, description="Approver comment attached to the event"
    )
    actor_id: Optional[UUID] = Field(
        None, description="User who triggered the event (None for system/token)"
    )
    actor_email: Optional[str] = Field(
        None,
        description="Resolved display identity of the actor, when known",
    )
    timestamp: datetime = Field(..., description="When the event occurred")

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("id", "actor_id")
    def serialize_uuid(self, value: Optional[UUID]) -> Optional[str]:
        """Serialize UUID to string."""
        return str(value) if value else None


class ApprovalEventPublic(BaseModel):
    """Timeline entry for the public (token) approval page.

    Deliberately excludes actor ids/emails: a token link is a bearer secret
    and must not leak other approvers' identities. ``detail`` is redacted
    on construction so notification recipient emails and vote actor ids
    cannot leak through.
    """

    event_type: str = Field(..., description="Timeline event type")
    detail: str = Field(..., description="Human-readable description of the event")
    comment: Optional[str] = Field(
        None, description="Approver comment attached to the event"
    )
    timestamp: datetime = Field(..., description="When the event occurred")

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def redact_identities(self) -> "ApprovalEventPublic":
        """Strip recipient emails and actor ids from public timeline text."""
        self.detail = public_event_detail(self.event_type, self.detail)
        return self


class ContinueWith(BaseModel):
    """How a decision continues the work, when not by the item's default."""

    action: ContinuationAction = Field(
        ...,
        description=(
            "One of the actions the item lists in if_decided. 'hold' with no "
            "session records the decision only: nothing is resumed or started."
        ),
    )
    session_id: Optional[UUID] = Field(
        None, description="The session that action names in if_decided, if any"
    )


class ApprovalDecision(BaseModel):
    """Schema for an approval decision or a question answer."""

    result: Optional[ExternalApprovalResult] = None

    approved: Optional[bool] = Field(
        None,
        description=(
            "Required on /decide. Optional on /approve and /decline, where the "
            "path already names the decision; if sent there it must agree with it."
        ),
    )
    comment: Optional[str] = Field(None, description="Comment from the approver")
    reason: Optional[str] = Field(
        None,
        description="Deprecated alias for comment, used when comment is not set.",
        json_schema_extra={"deprecated": True},
    )
    selected_option: Optional[str] = Field(
        None, description="For ask_user questions: the option the user chose"
    )
    answer_text: Optional[str] = Field(
        None, description="For ask_user questions: a free-text answer the user typed"
    )
    answer: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "For questions carrying an input_schema: the filled form, as JSON. "
            "Validated against that schema server-side; x-autofill fields "
            "(author, date) are stamped by the platform and anything sent for "
            "them is ignored."
        ),
    )

    scope: Literal["once", "session", "always"] = Field(
        default="once",
        description=(
            "On /approve: also approve later calls of this tool by this agent, "
            "for the rest of this session ('session') or until revoked "
            "('always'). Default 'once' approves this call only."
        ),
    )
    arguments_version: Optional[int] = Field(
        None,
        ge=0,
        description=(
            "On an approval: the version of the arguments you saw. When somebody "
            "changed them since, nothing is decided and the answer is 409. An "
            "approval without it is refused once when the arguments were changed."
        ),
    )
    edited_arguments: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Approve with changes: new values for some of the arguments. The "
            "others stay as they are. Needs arguments_version. The changed call "
            "is checked against the tool's definition and the rules, and is the "
            "only one that runs."
        ),
    )
    removed_arguments: Optional[list[str]] = Field(
        None, description="Approve with changes: arguments to leave out of the call"
    )
    continue_with: Optional[ContinueWith] = Field(
        None,
        description=(
            "How the decision continues the work. Omit it for the default the "
            "item shows in if_decided. A value the item does not list is "
            "refused with 422."
        ),
    )

    @model_validator(mode="after")
    def _reason_is_comment(self) -> "ApprovalDecision":
        """Fold the legacy ``reason`` key into ``comment`` (older CLI builds)."""
        if self.comment is None and self.reason:
            self.comment = self.reason
        return self

    @property
    def changes_arguments(self) -> bool:
        """Whether the person changed the arguments before approving."""
        return bool(self.edited_arguments or self.removed_arguments)

    @property
    def effective_comment(self) -> Optional[str]:
        """The text to persist/return: answer for questions, else the comment.

        A typed free-text answer wins over a picked option, which wins over a
        plain comment — so a single field carries the human's response back to
        the agent regardless of how they replied.
        """
        return self.answer_text or self.selected_option or self.comment


#: Most requests one batch decision may carry. The console lists one page of
#: 100 requests, so a batch can never need more than that; a larger body is a
#: mistake or an abuse, and both are better refused than looped over.
MAX_BATCH_DECISION_IDS = 100


class ApprovalBatchDecision(BaseModel):
    """One decision applied to several pending requests."""

    ids: list[UUID] = Field(
        ...,
        min_length=1,
        max_length=MAX_BATCH_DECISION_IDS,
        description="Approval request ids to decide, in the order they were picked",
    )
    approved: bool = Field(
        ..., description="Whether every listed request is approved or declined"
    )
    comment: Optional[str] = Field(
        None, description="Comment recorded on every request in the batch"
    )
    arguments_versions: Dict[UUID, int] = Field(
        default_factory=dict,
        max_length=MAX_BATCH_DECISION_IDS,
        description=(
            "By request id: the arguments_version you saw. A request whose "
            "arguments somebody changed since is not approved."
        ),
    )

    @property
    def unique_ids(self) -> list[UUID]:
        """The ids with duplicates removed, keeping the caller's order."""
        seen: set[UUID] = set()
        ordered: list[UUID] = []
        for request_id in self.ids:
            if request_id in seen:
                continue
            seen.add(request_id)
            ordered.append(request_id)
        return ordered


class ApprovalBatchItemResult(BaseModel):
    """What happened to one request in a batch decision."""

    id: UUID = Field(..., description="The approval request this result is for")
    ok: bool = Field(..., description="True when the decision was recorded")
    status: Optional[str] = Field(
        None, description="Status of the request after the decision, when known"
    )
    error: Optional[str] = Field(
        None,
        description=(
            "Why this request was not decided: not found, not yours, or "
            "already resolved. Null when ok is true."
        ),
    )

    @field_serializer("id")
    def serialize_id(self, value: UUID) -> str:
        """Ids travel as strings, like every other approval id."""
        return str(value)


class ApprovalBatchResponse(BaseModel):
    """Per-request results for a batch decision.

    A batch never fails as a whole. One request that is already resolved (or
    belongs to somebody else) must not cost the operator the other nineteen
    decisions they just made, so every id gets its own result and the caller
    reports the failures by name.
    """

    results: list[ApprovalBatchItemResult] = Field(
        ..., description="One result per requested id, in request order"
    )

    @computed_field
    def succeeded(self) -> int:
        """How many requests took the decision."""
        return sum(1 for result in self.results if result.ok)

    @computed_field
    def failed(self) -> int:
        """How many requests did not."""
        return sum(1 for result in self.results if not result.ok)
