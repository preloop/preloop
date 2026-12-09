"""Response schemas for the Subscriptions settings page."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, computed_field

IDLE_AFTER_DAYS = 14


class SubscriptionQuotaWindow(BaseModel):
    """One usage window as the provider last reported it."""

    key: str = Field(..., description="Provider's window key, e.g. '5h', '7d'.")
    label: str = Field(..., description="Human label, e.g. '5-hour', 'Weekly'.")
    observed_at: datetime = Field(description="When this window was last reported.")
    scope_ref: Optional[str] = Field(
        None, description="Opaque provider scope identifier."
    )
    at_limit: Optional[bool] = None
    state: Literal["current", "reset"]
    used_percent: Optional[float] = Field(None, description="0 to 100.")
    resets_at: Optional[datetime] = None
    window_minutes: Optional[int] = None
    status: Optional[str] = Field(
        None, description="Provider verdict for this window, when sent."
    )


class SubscriptionQuotaRead(BaseModel):
    """Latest quota observation for one credential."""

    source: str = Field(..., description="'gateway_headers'.")
    status: Optional[str] = None
    windows: List[SubscriptionQuotaWindow]
    details: Dict[str, Any] = Field(default_factory=dict)
    observed_at: datetime
    last_model_name: Optional[str] = None
    last_user_name: Optional[str] = None
    last_agent_name: Optional[str] = None


class SubscriptionPerson(BaseModel):
    """A user referenced from a subscription row."""

    id: str
    name: str


class SubscriptionAgent(BaseModel):
    """An active agent bound to one of the credential's models."""

    id: str
    name: str
    hostname: Optional[str] = None
    owner: Optional[SubscriptionPerson] = None
    last_seen_at: Optional[datetime] = None


class SubscriptionModel(BaseModel):
    """A model row that authenticates with the credential."""

    id: str
    name: str


class SubscriptionRead(BaseModel):
    """One subscription login stored on the account."""

    id: str = Field(..., description="Credential secret reference id.")
    provider: str
    provider_label: str
    plan: Optional[str] = Field(
        None, description="Plan name; null when the provider does not say."
    )
    credential_status: str
    owners: List[SubscriptionPerson]
    models: List[SubscriptionModel]
    agents: List[SubscriptionAgent]
    quota: Optional[SubscriptionQuotaRead] = None
    created_at: Optional[datetime] = None
    last_reading_at: Optional[datetime] = None
    idle_days: Optional[int] = Field(
        None,
        description=(
            "Whole days since the last reading, or creation if unread. "
            "Null under one day."
        ),
    )

    @computed_field
    @property
    def is_idle(self) -> bool:
        """Whether the login sorts after active logins and shows the idle badge."""
        return self.idle_days is not None and self.idle_days >= IDLE_AFTER_DAYS


class SubscriptionProviderNote(BaseModel):
    """What the console can and cannot know about one provider."""

    provider: str
    label: str
    tracked: bool = Field(
        ..., description="Whether Preloop can show quota windows for it."
    )
    subscriptions: int
    note: str


class SubscriptionListResponse(BaseModel):
    """Every subscription on the account, plus per-provider coverage."""

    subscriptions: List[SubscriptionRead]
    providers: List[SubscriptionProviderNote]
