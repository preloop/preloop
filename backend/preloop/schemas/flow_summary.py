"""Flow catalogue metadata for list views and name selectors."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from preloop.models.schemas.flow import FlowModelHealth


class FlowSummaryResponse(BaseModel):
    """A flow row without prompts, agent configuration or tool definitions."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    account_id: UUID | None = None
    name: str
    description: str | None = None
    icon: str | None = None
    created_at: datetime
    updated_at: datetime
    trigger_event_source: str | None = None
    trigger_event_types: list[str] | None = None
    ai_model_id: UUID | None = None
    ai_model_name: str | None = None
    #: Null when the flow selects no model; see ``FlowModelHealth``.
    model_health: FlowModelHealth | None = None
    revision: int | None = Field(
        default=None, validation_alias=AliasChoices("revision", "config_revision")
    )
    agent_type: str
    is_enabled: bool
    is_preset: bool
    source_preset_id: UUID | None = None
    prompt_customized: bool
    tools_customized: bool
    preset_update_available: bool
    schedule_state: dict[str, Any] | None = None
    #: Set when the flow is retired; retired flows are listed only on request.
    retired_at: datetime | None = None
    execution_stats: dict[str, Any] | None = None
    #: True for a read-only review flow, which only its restricted CI
    #: identity may start; a person's trigger is refused with 409.
    ci_only: bool = False

    @model_validator(mode="before")
    @classmethod
    def derive_ci_only(cls, data: Any) -> Any:
        """Derive ``ci_only`` from the row's SQL-derived publication mode.

        The lightweight list query selects ``publication_mode`` (one JSON key
        extracted in SQL) instead of the clone config itself.
        """
        if isinstance(data, dict):
            if "ci_only" not in data:
                return {
                    **data,
                    "ci_only": data.get("publication_mode") == "read_only",
                }
            return data
        if getattr(data, "publication_mode", None) != "read_only":
            return data
        fields = {
            name: getattr(data, name)
            for name in cls.model_fields
            if name != "ci_only" and hasattr(data, name)
        }
        return {
            "revision": getattr(data, "config_revision", None),
            **fields,
            "ci_only": True,
        }
