"""API contracts for the risk check of extension text."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from preloop.schemas.discovered_extension import HASH_PATTERN, ExtensionIdentity
from preloop.schemas.extension_content import ContentKind


class RiskCounts(BaseModel):
    """Waiting items by the state of their check. Each item counts once."""

    unchecked: int
    checking: int
    #: The whole text was read and no risk was found.
    clear: int
    look: int
    high: int
    #: No risk was found in the part that could be read.
    partial: int
    failed: int
    #: No text is stored, so nothing can be checked.
    unreadable: int
    #: An agent type, or several open versions: no single version to check.
    no_version: int
    #: Hooks that Preloop installed. They need no check.
    own: int = 0


class RiskOverview(BaseModel):
    """What a person sees before starting a check, and how it goes on."""

    auto_check: bool
    #: Whether this person may turn automatic checks on.
    can_change_auto: bool
    model_id: UUID | None = None
    model_name: str | None = None
    #: The call counts toward the plan's model allowance, not an own key.
    included_model: bool = False
    counts: RiskCounts
    #: Items with text and no result.
    to_check: int
    input_tokens: int
    output_tokens: int
    #: None when the model has no known price.
    cost_usd: float | None = None
    problem: str | None = None
    last_failure: str | None = None


class RiskKey(BaseModel):
    """One version, compared with the approved one."""

    model_config = ConfigDict(extra="forbid")

    extension_kind: ContentKind
    content_hash: str = Field(pattern=HASH_PATTERN)
    baseline_hash: str | None = Field(default=None, pattern=HASH_PATTERN)


class RiskStart(BaseModel):
    """Start checks. ``model_id`` is the model the person was shown."""

    model_config = ConfigDict(extra="forbid")

    model_id: UUID
    #: Also check new and changed items from now on.
    auto_check: bool = False
    items: list[RiskKey] | None = Field(default=None, max_length=10000)
    inventory: bool = False
    confirmation: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class RiskFinding(BaseModel):
    """One quoted line and what it does."""

    category: str
    label: str
    file: str
    line: int
    quote: str
    why: str = ""
    by: Literal["model", "code"]


class RiskUnread(BaseModel):
    """Something the model did not receive."""

    name: str
    reason: str


class RiskRead(BaseModel):
    """A result with quoted text. Reading it is audited like the text."""

    status: Literal["waiting", "running", "done", "failed"]
    risk: Literal["none", "look", "high"] | None = None
    coverage: Literal["full", "partial", "none"] | None = None
    model_name: str | None = None
    checked_at: str | None = None
    failure: str | None = None
    summary: str = ""
    findings: list[RiskFinding] = Field(default_factory=list)
    unread: list[RiskUnread] = Field(default_factory=list)
    redacted: bool = False
    baseline_missing: bool = False


class RiskModelOption(BaseModel):
    """A model that can check for this account."""

    id: UUID
    name: str
    provider_name: str


class RiskSettingsResponse(BaseModel):
    """The account's choice of model and automatic checks."""

    auto_check: bool
    ai_model_id: UUID | None = None
    #: ``default``: nobody chose. ``unavailable``: the chosen model is gone or
    #: cannot be used, so the default model checks.
    model_state: Literal["default", "chosen", "unavailable"]
    chosen_model_name: str | None = None
    effective_model_name: str | None = None
    default_model_name: str | None = None
    can_edit: bool
    #: Checks run as the person who turns them on, who must be able to review.
    can_turn_on: bool
    models: list[RiskModelOption] = Field(default_factory=list)


class RiskSettingsUpdate(BaseModel):
    """Change what is sent. ``ai_model_id: null`` returns to the default."""

    model_config = ConfigDict(extra="forbid")

    auto_check: bool | None = None
    ai_model_id: UUID | None = None


class RiskInventoryRequest(BaseModel):
    """Omit selection to preview every present extension on the account."""

    model_config = ConfigDict(extra="forbid")
    selection: list[ExtensionIdentity] | None = Field(default=None, max_length=10000)


class InventoryCheck(BaseModel):
    """Status only. Quotes remain behind the audited result endpoint."""

    status: str
    risk: str | None
    coverage: str | None
    categories: list[str]
    model: str | None
    checked_at: str | None
    failure: str | None
    clear: bool
    #: Every command of this hook was read and is one that Preloop installs.
    own: bool = False


class RiskEntry(ExtensionIdentity):
    """A present version, even when it has no stored text or decision."""

    content_hash: str | None
    baseline_hash: str
    skill_origin: str | None
    check: InventoryCheck
    problem: str | None


class RiskEstimate(RiskModelOption):
    """One usable destination with its own price for the exact versions."""

    included_model: bool
    cost_usd: float | None
    confirmation: str


class RiskInventory(BaseModel):
    """The results and the exact batch that a person can confirm."""

    entries: list[RiskEntry]
    items: list[RiskKey]
    models: list[RiskEstimate]
    model_id: UUID | None
    input_tokens: int
    output_tokens: int
    problem: str | None
