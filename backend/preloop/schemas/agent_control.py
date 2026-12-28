"""Shared schemas for managed-agent control-plane messages."""

from datetime import datetime
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator


AgentControlEnvelopeType = Literal["command", "event", "presence", "ack", "error"]
AgentControlInboundType = Literal["event", "status", "presence", "heartbeat"]
AgentControlInputMode = Literal["text", "voice_transcript"]
AgentControlSessionMode = Literal["existing", "new", "current"]


class AgentControlEnvelope(BaseModel):
    """Typed envelope exchanged over the shared managed-agent control plane."""

    type: AgentControlEnvelopeType
    name: str
    message_id: str
    account_id: UUID
    managed_agent_id: UUID
    runtime_session_id: Optional[UUID] = None
    session_source_type: str
    session_source_id: str
    timestamp: datetime
    expires_at: Optional[datetime] = None
    payload: dict[str, Any] = Field(default_factory=dict)


class AgentControlInboundEnvelope(BaseModel):
    """Minimal agent-to-Preloop message accepted by the control WebSocket."""

    type: AgentControlInboundType
    name: Optional[str] = Field(default=None, max_length=128)
    message_id: Optional[str] = Field(default=None, max_length=128)
    payload: dict[str, Any] = Field(default_factory=dict)


class AgentControlSendMessageRequest(BaseModel):
    """Operator request for routing a prompt to an online managed agent."""

    message: str = Field(..., min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    # Metadata only the server sets: what ties a prompt to the decision it
    # carries. Never read from a request body.
    _server_metadata: dict[str, Any] = PrivateAttr(default_factory=dict)
    target_session_id: Optional[UUID] = None
    start_new_session: bool = False
    working_directory: Optional[str] = Field(default=None, max_length=1024)
    consent_request_id: Optional[UUID] = None
    input_mode: AgentControlInputMode = "text"
    voice: dict[str, Any] = Field(default_factory=dict)
    spawn_worktree: bool = False
    interrupt: bool = False
    #: Uploaded attachment ids sent with this prompt.
    attachment_ids: list[str] = Field(default_factory=list, max_length=5)

    #: Alias of ``target_session_id`` used by the remote control contract.
    runtime_session_id: Optional[UUID] = None
    #: A confirmed claim this prompt depends on. A release invalidates it.
    takeover_command_id: Optional[str] = Field(
        default=None, min_length=1, max_length=64
    )
    #: Chosen by the client before it sends. A retry with the same id returns
    #: the first receipt instead of a second prompt; a different message or
    #: target under the same id is a conflict.
    client_request_id: Optional[UUID] = None

    @model_validator(mode="after")
    def validate_session_target(self) -> "AgentControlSendMessageRequest":
        if self.runtime_session_id is not None:
            if (
                self.target_session_id is not None
                and self.target_session_id != self.runtime_session_id
            ):
                raise ValueError(
                    "runtime_session_id and target_session_id name different sessions"
                )
            self.target_session_id = self.runtime_session_id
        if self.start_new_session and self.target_session_id is not None:
            raise ValueError(
                "Use either start_new_session or target_session_id, not both"
            )
        return self


class AgentControlSessionSettingRequest(BaseModel):
    """Change the model or mode of a session; applied before the next turn."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["set_model", "set_mode"]
    runtime_session_id: Optional[UUID] = None
    model: Optional[str] = Field(default=None, min_length=1, max_length=200)
    mode: Optional[str] = Field(default=None, min_length=1, max_length=100)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_value(self) -> "AgentControlSessionSettingRequest":
        field = "model" if self.type == "set_model" else "mode"
        if not getattr(self, field):
            raise ValueError(f"{self.type} needs {field}")
        return self


class AgentControlVoiceTranscriptRequest(BaseModel):
    """Mobile-friendly request for routing a spoken prompt transcript."""

    transcript: str = Field(..., min_length=1)
    takeover_command_id: Optional[str] = Field(
        default=None, min_length=1, max_length=64
    )
    client_request_id: Optional[UUID] = None
    attachment_ids: list[str] = Field(default_factory=list, max_length=5)
    metadata: dict[str, Any] = Field(default_factory=dict)
    voice: dict[str, Any] = Field(default_factory=dict)
    target_session_id: Optional[UUID] = None
    start_new_session: bool = False
    working_directory: Optional[str] = Field(default=None, max_length=1024)
    consent_request_id: Optional[UUID] = None


class AgentControlSessionActionRequest(BaseModel):
    """Takeover or release a Claude Code (or other) session."""

    client_request_id: Optional[UUID] = None

    target_session_id: Optional[UUID] = None
    start_new_session: bool = False
    consent_request_id: Optional[UUID] = None
    spawn_worktree: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_session_target(self) -> "AgentControlSessionActionRequest":
        if self.start_new_session and self.target_session_id is not None:
            raise ValueError(
                "Use either start_new_session or target_session_id, not both"
            )
        return self


class AgentControlReceipt(BaseModel):
    """Payload-free admission and delivery evidence for a single operator."""

    command_id: str
    target_session_id: UUID | None
    action: Literal["send_message", "request_takeover", "release"]
    state: Literal[
        "pending", "queued", "confirmed", "failed", "cancelled", "expired", "uncertain"
    ]


class AgentControlCommandResponse(BaseModel):
    """Result of routing an operator command to a managed agent."""

    command_id: str
    note_id: Optional[str] = None
    delivery_message: Optional[str] = None
    managed_agent_id: UUID
    runtime_session_id: Optional[UUID] = None
    target_session_id: Optional[UUID] = None
    session_source_id: Optional[str] = None
    session_reference: Optional[str] = None
    session_mode: AgentControlSessionMode
    subject: Optional[str] = None
    local_delivery: bool = False
    published: bool = False
    # Durable persistence state: pending|delivered|acked|failed|expired.
    command_status: Optional[str] = None
    # Absolute expiry for pending redelivery, and the configured TTL used.
    expires_at: Optional[datetime] = None
    command_ttl_seconds: Optional[int] = None
    command_envelope: AgentControlEnvelope
    #: ``immediate`` when the prompt starts a turn now; ``queued`` when it
    #: runs after the current turn or after the agent reconnects.
    delivery: Literal["immediate", "queued"] = "immediate"
    #: 1-based place among this session's queued prompts, when queued.
    queue_position: Optional[int] = None
    #: Why the agent is offline, when the prompt waits for a reconnect.
    control_offline_reason: Optional[str] = None
    #: True when this answers a retry of an already admitted client request.
    deduplicated: bool = False
    receipt: AgentControlReceipt | None = None


AgentControlDeliveryState = Literal[
    "queued", "delivered", "started", "finished", "failed", "expired", "cancelled"
]


class AgentControlCommandStatusResponse(BaseModel):
    """Delivery state of one operator command (#1150).

    ``delivery_state`` is what an operator sees: queued (persisted, not yet
    on the agent's connection), delivered (sent on the connection), started
    (the agent acknowledged it), then finished, failed, expired or
    cancelled. ``status`` is the stored row status it is derived from.
    """

    runtime_session_id: Optional[UUID] = None
    command_id: str
    managed_agent_id: UUID
    status: str
    delivery_state: AgentControlDeliveryState
    terminal: bool
    prompt_delivery: Optional[Literal["queued", "sent"]] = None
    result_status: Optional[str] = None
    last_error: Optional[str] = None
    created_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None
    acked_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None


class DeliveryPreview(BaseModel):
    """Describe how the next line will reach the selected session."""

    state: Literal[
        "delivered_now", "next_step", "resumes_session", "queued", "unavailable"
    ]
    description: str


class RuntimeSessionControlResponse(BaseModel):
    """Whether a line typed on an attached session starts a new turn (#1150).

    ``mode`` is ``command`` when the session is run by an active managed
    agent with a verified Agent Control plugin and a live control
    connection: send the line with POST
    ``/agents/{managed_agent_id}/control/prompts`` and ``target_session_id``
    set to this session. Otherwise ``mode`` is ``note`` and ``reason`` says
    why, in words fit to show the operator.
    """

    runtime_session_id: UUID
    delivery_preview: DeliveryPreview
    herdr: bool = False
    mode: Literal["command", "note"]
    reason_code: Optional[
        Literal[
            "session_ended",
            "not_managed",
            "unsupported_kind",
            "agent_inactive",
            "no_control_plugin",
            "control_offline",
            "terminal_session",
            "turn_in_progress",
            "agent_blocked",
            "herdr_unavailable",
            "session_owner_unknown",
            "session_directory_unknown",
            "sidecar_update_required",
            "session_unavailable",
            # Command mode (#1509): the runner hosting a remote session is
            # asleep or offline; a turn is held until it reconnects.
            "runner_away",
        ]
    ] = None
    reason: Optional[str] = None
    #: ``turn`` when a line starts an agent turn (command mode), ``note``
    #: when it is an operator note the session reads at its next hook.
    delivery: Literal["turn", "note"] = "note"
    #: Where a command-mode line is POSTed as ``{"text": ...}`` when the
    #: session is not run by a managed agent. Set for runner-hosted sessions
    #: (``agent_kind="runner_session"``, #1482):
    #: ``/api/v1/runner-sessions/{runtime_session_id}/turns``, keyed by this
    #: response's ``runtime_session_id``. Absent otherwise.
    send_path: Optional[str] = None
    managed_agent_id: Optional[UUID] = None
    agent_name: Optional[str] = None
    agent_kind: Optional[str] = None
