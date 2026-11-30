"""Requests and responses of ``/outcomes/definitions``."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Optional, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
)

#: Most filter entries one matcher may carry.
MAX_FILTER_KEYS = 5
#: Longest string a filter may compare against.
MAX_FILTER_STRING = 200
BACKFILL_WINDOW_DAYS = 30

#: A filter value: compared by type, so ``true`` never equals ``1``.
FilterValue = Union[StrictBool, StrictInt, StrictStr]
FlowStatus = Literal["SUCCEEDED", "FAILED", "STOPPED", "TIMEOUT", "CANCELLED"]
BuiltinKind = Literal["pull_request", "merge_request", "issue", "artifact"]
BackfillStatus = Literal["pending", "complete", "truncated", "not_available", "failed"]


def _check_filters(value: dict[str, FilterValue]) -> dict[str, FilterValue]:
    """At most 5 top-level keys; string values at most 200 characters."""
    if len(value) > MAX_FILTER_KEYS:
        raise ValueError(f"At most {MAX_FILTER_KEYS} filters")
    for name, item in value.items():
        if not name or len(name) > 120:
            raise ValueError("Filter names are 1 to 120 characters")
        if isinstance(item, str) and len(item) > MAX_FILTER_STRING:
            raise ValueError(f"Filter values are at most {MAX_FILTER_STRING} chars")
    return value


class ToolCallMatcher(BaseModel):
    """A successful governed MCP call of one tool."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["tool_call"]
    server_name: Optional[str] = Field(
        default=None,
        max_length=255,
        description="MCP server name as recorded on the call; null = any.",
    )
    tool_name: str = Field(min_length=1, max_length=255)
    argument_filters: dict[str, FilterValue] = Field(
        default_factory=dict,
        description="Top-level argument equality, at most 5 entries.",
    )

    _filters = field_validator("argument_filters")(_check_filters)


class FlowResultMatcher(BaseModel):
    """A finished run of one flow."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["flow_result"]
    flow_id: uuid.UUID
    statuses: list[FlowStatus] = Field(default_factory=lambda: ["SUCCEEDED"])  # type: ignore[arg-type]
    result_filters: dict[str, FilterValue] = Field(
        default_factory=dict,
        description="Equality on top-level keys of the run's result.",
    )

    _filters = field_validator("result_filters")(_check_filters)

    @field_validator("statuses")
    @classmethod
    def _statuses(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("List at least one status")
        return list(dict.fromkeys(value))


class ReportedMatcher(BaseModel):
    """An outcome an agent reports with the ``report_outcome`` tool."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["reported"]
    reported_type: str = Field(pattern=r"^[a-z0-9_]{1,64}$")


Matcher = Annotated[
    Union[ToolCallMatcher, FlowResultMatcher, ReportedMatcher],
    Field(discriminator="type"),
]


class OutcomeValue(BaseModel):
    """What one outcome is worth."""

    amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="ISO 4217.")


class OutcomeDefinitionIn(BaseModel):
    """A new outcome definition."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    unit_label: str = Field(
        min_length=1,
        max_length=40,
        description='Printed after the count, e.g. "tickets resolved".',
    )
    project_id: Optional[uuid.UUID] = Field(
        default=None, description="Count only runs of this project; null = all."
    )
    matcher: Matcher
    dedupe_key: str = Field(
        min_length=1,
        max_length=80,
        description=(
            "call or arg:<name> (tool_call), execution or result:<key> "
            "(flow_result), reference (reported)."
        ),
    )
    value: Optional[OutcomeValue] = None
    is_enabled: bool = True


class OutcomeDefinitionPatch(BaseModel):
    """A partial update; a given ``matcher`` replaces the stored one whole."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    unit_label: Optional[str] = Field(default=None, min_length=1, max_length=40)
    project_id: Optional[uuid.UUID] = None
    matcher: Optional[Matcher] = None
    dedupe_key: Optional[str] = Field(default=None, min_length=1, max_length=80)
    value: Optional[OutcomeValue] = None
    is_enabled: Optional[bool] = None


class OutcomeBackfill(BaseModel):
    """How much history a definition counted when it was created or changed."""

    status: BackfillStatus
    count: Optional[int] = None
    completed_at: Optional[datetime] = None
    window_days: int = BACKFILL_WINDOW_DAYS


class OutcomeDefinitionOut(BaseModel):
    """A stored outcome definition."""

    id: uuid.UUID
    name: str
    unit_label: str
    project_id: Optional[uuid.UUID] = None
    matcher: Matcher
    dedupe_key: str
    value: Optional[OutcomeValue] = None
    is_enabled: bool
    backfill: OutcomeBackfill
    created_at: datetime
    updated_at: datetime


class BuiltinOutcome(BaseModel):
    """A kind of delivered work Preloop counts without a definition."""

    kind: BuiltinKind
    label: str


class OutcomeDefinitionList(BaseModel):
    """Built-in kinds (read only) and the account's definitions."""

    builtin: list[BuiltinOutcome]
    items: list[OutcomeDefinitionOut]


class OutcomeDefinitionDraft(BaseModel):
    """A definition prefilled from one audited tool call."""

    name: str
    unit_label: str
    matcher: ToolCallMatcher
    dedupe_key: Literal["call"] = "call"
    candidate_arguments: dict[str, FilterValue] = Field(
        default_factory=dict,
        description="Top-level scalar arguments of the call, blanked ones left out.",
    )
