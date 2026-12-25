"""Request and response shapes for one account's session summary setting."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from preloop.services.runtime_session_summary import MODEL_HELP_TEXT


class SessionSummaryModelOption(BaseModel):
    """A model that can write this account's summaries."""

    id: uuid.UUID
    name: str
    provider_name: Optional[str] = None


class SessionSummarySettingResponse(BaseModel):
    """Whether summaries are on, which model writes them, and what stopped them."""

    model_config = ConfigDict(protected_namespaces=())

    enabled: bool = Field(..., description="Whether session summaries are on.")
    off_since: Optional[datetime] = Field(
        None, description="When summaries were turned off; null while they are on."
    )
    auto_disabled: bool = Field(
        False, description="True when repeated failures switched summaries off."
    )
    off_reason: Optional[str] = Field(
        None, description="Why summaries are off, in plain words."
    )
    last_failure_model: Optional[str] = Field(
        None, description="Model of the last failed attempt since it was turned on."
    )
    failure_threshold: int = Field(
        ..., description="Failed attempts in a row that switch summaries off."
    )
    ai_model_id: Optional[uuid.UUID] = Field(
        None, description="The chosen model; null uses the account's default model."
    )
    model_state: Literal["default", "chosen", "deleted", "unavailable"] = Field(
        ...,
        description=(
            "default: no model was chosen. chosen: the chosen model writes "
            "summaries. deleted, unavailable: it cannot, so the account's "
            "default model does."
        ),
    )
    chosen_model_name: Optional[str] = Field(
        None, description="Name of the chosen model, also after it was deleted."
    )
    effective_model_name: Optional[str] = Field(
        None, description="Model that writes summaries now; null when none can."
    )
    default_model_name: Optional[str] = Field(
        None, description="The account's default model."
    )
    model_help: str = Field(
        MODEL_HELP_TEXT, description="How the choice relates to agents' model lists."
    )
    can_edit: bool = Field(
        False, description="Whether the caller may change this setting."
    )
    models: list[SessionSummaryModelOption] = Field(
        default_factory=list,
        description="Models to choose from. Empty for callers who cannot change it.",
    )


class SessionSummarySettingUpdate(BaseModel):
    """What to change. Absent fields are left alone."""

    model_config = ConfigDict(extra="forbid")

    enabled: Optional[bool] = Field(
        None,
        description="Turn summaries on or off. On resets the count of failures.",
    )
    ai_model_id: Optional[uuid.UUID] = Field(
        None,
        description="Model that writes summaries. Null is the account's default.",
    )

    @model_validator(mode="after")
    def _says_something(self) -> SessionSummarySettingUpdate:
        """Refuse a save that changes nothing."""
        if not self.model_fields_set:
            raise ValueError("the update must change at least one field")
        if "enabled" in self.model_fields_set and self.enabled is None:
            raise ValueError("enabled must be true or false")
        return self
