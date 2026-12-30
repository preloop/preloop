"""Opt-in console collection and reader. Legacy clients use their own contracts."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from preloop.schemas.session_search import MAX_QUERY_CHARS

State = Literal["live", "idle", "ended"]


class SessionViewFilters(BaseModel):
    """Portable criteria. A saved view never includes a cursor or selection."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: Literal[2]
    state: State | None = None
    can_continue: bool = False
    model: str | None = Field(None, min_length=1, max_length=256)
    agent_id: UUID | None = None
    agent_kind: str | None = Field(None, min_length=1, max_length=64)
    source: str | None = Field(None, min_length=1, max_length=64)
    workspace_id: str | None = Field(None, min_length=1, max_length=256)
    has_artifacts: str | None = Field(None, min_length=1, max_length=64)
    start_date: AwareDatetime | None = None
    end_date: AwareDatetime | None = None
    relative_minutes: int | None = Field(None, ge=1, le=5256000)
    sort: Literal["live", "started", "last_activity", "cost", "requests"] = "live"

    @model_validator(mode="after")
    def valid_range(self) -> "SessionViewFilters":
        """Resolve relative dates at read time, never when saving."""
        if self.has_artifacts and self.has_artifacts != "any":
            from preloop.services.artifact_media import ARTIFACT_KINDS

            if self.has_artifacts not in ARTIFACT_KINDS:
                raise ValueError("Unknown artifact kind")
        if self.relative_minutes and (self.start_date or self.end_date):
            raise ValueError("Choose either a relative or absolute range")
        if self.start_date and self.end_date and self.start_date >= self.end_date:
            raise ValueError("End must follow start")
        return self

    def restricts_results(self) -> bool:
        """A sort alone cannot make an empty question meaningful."""
        return any(self.model_dump(exclude={"version", "sort"}).values())


class QueryFilters(SessionViewFilters):
    """Unsaved requests use the current version by default."""

    version: Literal[2] = 2


class SessionQuery(BaseModel):
    """One combined name and transcript search, or an unfiltered collection."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field("", max_length=MAX_QUERY_CHARS)
    filters: QueryFilters = Field(
        default_factory=lambda: QueryFilters.model_validate({})
    )
    limit: int = Field(50, ge=1, le=50)
    cursor: str | None = Field(None, max_length=2048)
    count_only: bool = False
    include_snippet_text: bool = True
    nest: bool = Field(
        False,
        description="Leave out a subagent whose parent also matches. The parent "
        "counts it, and ``parent_id`` reads it.",
    )
    parent_id: UUID | None = Field(
        None, description="Only the sessions this session started itself."
    )
    find_scope: str | None = Field(
        None,
        min_length=64,
        max_length=64,
        description="Console Find scope. Match session names only and rank exact titles first.",
    )


class SessionControl(BaseModel):
    """Current admission and observed controller, scoped to this reader."""

    version: str
    delivery: Literal["send", "queue", "blocked"]
    mode: str | None = None
    turn_state: str | None = None
    controller: Literal["you", "other", "local", "unknown"] = "unknown"
    can_release: bool = False
    herdr: bool = False
    blocked_reason: str | None = None
    offline_reason: str | None = None
    queued_prompts: int = 0
    remaining_turns: int | None = None
    idle_deadline: datetime | None = None
    owner: bool = False


class TabLabel(BaseModel):
    """Only the authorized part of a terminal location needed for the title."""

    multiplexer: Literal["herdr"] = "herdr"
    tab_label: str


class SessionParent(BaseModel):
    """The session that started this one, when the reader may see it."""

    id: str
    title: str


class SubagentCounts(BaseModel):
    """Every session below this one, at any depth, that the reader may see."""

    total: int
    running: int
    finished: int


class SessionSubscription(BaseModel):
    """Requests a subscription paid for. They add nothing to the estimate."""

    request_count: int
    covered_requests: int | None = Field(
        default=None,
        description="Those with a list price. Null while it is not counted.",
    )
    api_equivalent_cost: float | None = Field(
        default=None,
        description="What those would cost at list price, in USD. Not a bill.",
    )


class SessionRow(BaseModel):
    """One canonical interaction, including optional hosted routing."""

    id: str
    runtime_session_id: UUID | None = None
    conversation_id: UUID | None = None
    execution_id: UUID | None = None
    flow_id: UUID | None = None
    title: str
    owner_name: str | None = None
    controller_name: str | None = None
    machine: str | None = None
    same_owner_as_parent: bool = False
    same_controller_as_parent: bool = False
    same_machine_as_parent: bool = False
    display_title: str
    terminal_location: TabLabel | None = None
    source: str
    agent_id: UUID | None = None
    agent_kind: str | None = None
    agent_name: str | None = None
    model: str | None = None
    state: State
    started_at: datetime
    last_activity_at: datetime
    last_exchange_at: datetime | None = None
    duration_seconds: int
    turn_count: int
    request_count: int
    estimated_cost: float | None = None
    cost_withheld: bool
    currency: str | None = None
    #: Requests that used tokens and have no price. A refused one is not here.
    unpriced_requests: int | None = None
    #: Requests that ended in an error, whatever they cost.
    failed_requests: int | None = None
    subscription: SessionSubscription | None = None
    can_continue: bool
    control: SessionControl
    is_subagent: bool = False
    parent: SessionParent | None = None
    subagents: SubagentCounts | None = None
    match_id: str | None = None
    excerpt: str | None = None


class SessionPage(BaseModel):
    """A stable page and independent size of the visible filtered collection."""

    cost_withheld: bool
    items: list[SessionRow]
    total: int
    nested: int = Field(
        0, description="Matching subagents left out of ``total`` by ``nest``."
    )
    next_cursor: str | None = None
    snapshot: datetime
    coverage: Literal["indexed", "names_only"] | None = None


class ToolMarker(BaseModel):
    """Bounded decision evidence, without inputs or outputs."""

    id: UUID
    name: str | None
    decision: Literal["allowed", "held", "denied", "unknown"]


class Turn(BaseModel):
    """One turn with bounded speaker previews and event markers."""

    id: UUID
    timestamp: datetime
    last_gateway_id: UUID | None = None
    next_timestamp: datetime | None = None
    prompt: str | None = None
    #: A person prompted, and no text of it was recorded.
    prompt_missing: bool = False
    answer: str | None = None
    model: str | None = None
    total_tokens: int | None = None
    estimated_cost: float | None = None
    currency: str | None = None
    unpriced_requests: int | None = None
    #: Requests of the turn a subscription paid for; None when some request
    #: has no usage record, so nobody can say.
    covered_requests: int | None = None
    #: Requests of the turn, covered or not.
    request_count: int | None = None
    tools: list[ToolMarker] = Field(default_factory=list)
    tool_count: int = 0
    status: str | None = None
    turn: int | None = None
    execution_id: UUID | None = None
    truncated: bool = False


class TurnWindow(BaseModel):
    """Chronological turns, plus the independent live and control positions."""

    cost_withheld: bool
    items: list[Turn]
    total: int
    next_before: str | None = None
    next_after: str | None = None
    watermark: int
    latest_seq: int = 0
    control: SessionControl
    reset: bool = False
