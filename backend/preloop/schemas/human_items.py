"""Request and response shapes for human items ("Needs you").

A human item is an ``ask_user`` question with a kind, an urgency, a due date
and a declared continuation. These models are the wire contract of the
``/agents/items`` routes the CLI's local MCP bridge calls; see
``services/human_items.py`` for the rules behind each field.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from preloop.api.endpoints.agent_permission import AgentPermissionRepository
from preloop.route_fields import RouteFields

ItemKind = Literal["decide", "act", "provide"]
Urgency = Literal["now", "today", "whenever"]
AnsweredVia = Literal[
    "console",
    "mobile",
    "slack",
    "mattermost",
    "discord",
    "teams",
    "email",
    "cli",
    "terminal",
    "default",
]


class HumanItemContinuation(BaseModel):
    """What the asking agent does while the question is open.

    ``waiting`` (default): the caller blocks for the answer, as ``ask_user``
    always did. ``resume``: the caller goes on with other work and the answer
    is delivered to a later session of the same user in the same repository.
    ``record``: the answer is only recorded. ``dispatch`` is not supported yet.
    """

    model_config = ConfigDict(extra="forbid")

    mode: str = Field("waiting", description="waiting | resume | record")
    brief: Optional[str] = Field(
        None,
        description=(
            "The asking agent's own plan for when the answer arrives, at most "
            "1,500 characters. Delivered back as the agent's own notes."
        ),
    )


class HumanItemArguments(RouteFields):
    """The ``ask_user`` arguments, today's and the human-item ones."""

    model_config = ConfigDict(extra="forbid")

    question: str
    options: Optional[List[str]] = None
    allow_free_text: bool = True
    context: Optional[str] = None
    items: Optional[List[Dict[str, Any]]] = None
    input_schema: Optional[Dict[str, Any]] = None
    approval_workflow: Optional[str] = None
    timeout_seconds: Optional[int] = None
    kind: Optional[str] = Field(None, description="decide (default) | act | provide")
    urgency: Optional[str] = Field(None, description="now | today | whenever")
    due: Optional[str] = Field(
        None, description="ISO 8601 date-time the answer is needed by"
    )
    default_option: Optional[str] = None
    apply_default_at_due: Optional[bool] = None
    blocks: Optional[str] = Field(
        None, description="What this question blocks, in one sentence"
    )
    source: Optional[str] = Field(
        None, description="Where the question came from (file, ticket, step)"
    )
    continuation: Optional[HumanItemContinuation] = None


class HumanItemCreate(HumanItemArguments):
    """Body of ``POST /agents/items``: file an item without blocking."""

    repository: Optional[AgentPermissionRepository] = Field(
        None,
        description=(
            "Repository identity the CLI observed from its cwd, the same "
            "shape /agents/permission-check takes. Never a model parameter."
        ),
    )
    dialog_shown: bool = Field(
        False, description="The bridge is showing the question in a terminal dialog"
    )


class HumanItemFiled(BaseModel):
    """Response of ``POST /agents/items``."""

    id: UUID
    token: str = Field(
        ...,
        description=(
            "One-time secret for this item. Present it in the "
            "X-Preloop-Item-Token header to read the item, and in the body of "
            "terminal-answer. Only its hash is stored; it is never shown again."
        ),
    )
    terminal_answer_allowed: bool
    status: str
    warnings: List[str] = Field(default_factory=list)


class HumanItemState(BaseModel):
    """One item as the bridge and ``preloop needs`` see it."""

    id: UUID
    status: str
    tool_name: str
    question: Optional[str] = None
    options: List[str] = Field(default_factory=list)
    kind: Optional[ItemKind] = None
    urgency: Optional[Urgency] = None
    effective_urgency: Optional[Urgency] = None
    due_at: Optional[datetime] = None
    repo_key: Optional[str] = None
    requested_at: datetime
    resolved_at: Optional[datetime] = None
    answer: Optional[str] = Field(
        None, description="The answer text, once the item is answered"
    )
    structured_answer: Optional[Dict[str, Any]] = None
    answered_via: Optional[AnsweredVia] = None
    answered_by: Optional[str] = None
    outcome: Optional[Literal["answered", "done", "skipped", "dismissed"]] = Field(
        None,
        description=(
            "How a decided item ended. A declined act or provide item is "
            "'skipped' (the person chose not to do it or gave no value), not "
            "a declined approval; a declined decide item is 'dismissed'."
        ),
    )
    unverified: bool = Field(
        False, description="True for an answer typed into a terminal dialog"
    )
    picked_up_at: Optional[datetime] = None
    defaulted_at: Optional[datetime] = None
    held_at: Optional[datetime] = None
    last_polled_at: Optional[datetime] = None
    delivery_stale: bool = False


class HumanItemList(BaseModel):
    """Response of ``GET /agents/items``."""

    items: List[HumanItemState]


class HumanItemTerminalAnswer(BaseModel):
    """Body of ``POST /agents/items/{id}/terminal-answer``."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=1, max_length=256)
    answer: str = Field(..., max_length=8192)


class HumanItemConflict(BaseModel):
    """409 body: the item was already answered; this is who won."""

    code: Literal["already_answered"] = "already_answered"
    status: str
    answer: Optional[str] = None
    answered_via: Optional[AnsweredVia] = None
    answered_by: Optional[str] = None


class HumanItemExpireResult(BaseModel):
    """Response of ``POST /agents/items/expire``."""

    defaulted: List[UUID] = Field(default_factory=list)
    held: List[UUID] = Field(default_factory=list)
    overdue: List[UUID] = Field(default_factory=list)
