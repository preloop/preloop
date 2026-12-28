"""Response schemas for the Subscriptions settings page."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, computed_field

from preloop.models import models
from preloop.services.provider_plans import Price

IDLE_AFTER_DAYS = 14
WindowState = Literal["current", "recent", "stale", "reset"]
SeatUsageStatus = Literal["routed", "no_usage_routed"]
SeatSource = Literal["gateway", "claude_org"]


class SubscriptionQuotaWindow(BaseModel):
    """One usage window as the provider last reported it."""

    key: str = Field(..., description="Provider's window key, e.g. '5h', '7d'.")
    label: str = Field(..., description="Human label, e.g. '5-hour', 'Weekly'.")
    observed_at: datetime = Field(description="When this window was last reported.")
    scope_ref: Optional[str] = Field(
        None, description="Opaque provider scope identifier."
    )
    at_limit: Optional[bool] = None
    source: models.QuotaSource
    remaining_percent: float | None
    state: WindowState
    used_percent: Optional[float] = Field(None, description="0 to 100.")
    resets_at: Optional[datetime] = None
    window_minutes: Optional[int] = None
    status: Optional[str] = Field(
        None, description="Provider verdict for this window, when sent."
    )


class SubscriptionQuotaRead(BaseModel):
    """Latest seat reading, also returned on each attached login."""

    source: str = Field(..., description="Source of the latest seat reading.")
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


class SubscriptionIdentity(BaseModel):
    """Identity evidence for one login."""

    email: str | None
    source: str
    status: str


class ProviderSeatRead(BaseModel):
    """A provider identity and the credentials attached to it."""

    id: str
    email: str | None
    assigned_user: SubscriptionPerson | None
    identity_source: str
    tier: str | None = None
    price_override: Decimal | None = None
    price: Price | None = None
    windows: list[SubscriptionQuotaWindow] = Field(default_factory=list)
    login_ids: list[str] = Field(
        default_factory=list, description="Credential secret reference ids."
    )
    source: SeatSource = Field(
        default="gateway",
        description=(
            "'gateway' when learned from a stored login or proxied traffic; "
            "'claude_org' when known only from devices enrolled through a "
            "Claude organization connection."
        ),
    )
    usage_status: SeatUsageStatus = Field(
        default="routed",
        description=(
            "'no_usage_routed' when the seat is known but none of its usage "
            "passes through the gateway, so no quota can be read."
        ),
    )
    device_count: int = Field(
        default=0,
        description="Enrolled Claude organization devices claiming this seat.",
    )


class ProviderSubscriptionRead(BaseModel):
    """A provider billing relationship within the current account."""

    id: str
    provider: str = Field(
        description=(
            "Billing provider key. For ChatGPT, this is 'openai'. The corresponding "
            "login rows and provider coverage entries use the legacy key 'openai-codex'. "
            "Match logins to groups by subscription_id or seat login_ids."
        )
    )
    provider_label: str
    plan_label: str | None
    plan_source: str
    plan_key: str | None = None
    price: Price | None = None
    monthly_cost: Decimal | None = None
    monthly_cost_reason: str | None = None
    catalog_date: date | None = None
    seats_purchased: int | None = None
    seats_seen: int = 0
    started_on: date | None = None
    ended_on: date | None = None
    note: str | None = None
    origin: str
    unresolved_reason: str | None = None
    owner: SubscriptionPerson | None
    seats: list[ProviderSeatRead] = Field(default_factory=list)


class SubscriptionRead(BaseModel):
    """One subscription login stored on the account."""

    id: str = Field(..., description="Credential secret reference id.")
    provider: str
    provider_label: str
    plan: Optional[str] = Field(
        None, description="Plan name; null when the provider does not say."
    )
    subscription_id: str
    seat_id: str
    identity: SubscriptionIdentity
    credential_status: str
    sign_in: Literal["required", "available"] | None = Field(
        None,
        description=(
            "Whether a person can sign this login in again from the console. "
            "`required`: it ended. `available`: it still works, but its last "
            "renewal was refused. Null when there is nothing to do here."
        ),
    )
    owners: List[SubscriptionPerson]
    models: List[SubscriptionModel]
    agents: List[SubscriptionAgent]
    quota: Optional[SubscriptionQuotaRead] = None
    created_at: Optional[datetime] = None
    last_reading_at: Optional[datetime] = None
    last_used_at: datetime | None = None
    stale: bool = False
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


class SubscriptionSignIn(BaseModel):
    """A code to enter on the provider's own sign-in page."""

    verification_url: str
    user_code: str
    interval: int = Field(..., description="Seconds between two checks.")
    expires_at: datetime
    handle: str = Field(..., description="Opaque state for the check request.")


class SubscriptionSignInCheck(BaseModel):
    """Ask whether the person has entered the code."""

    handle: str = Field(..., max_length=4000)


class SubscriptionSignInState(BaseModel):
    """Progress of one sign-in."""

    status: Literal["pending", "done"]


class SubscriptionProviderNote(BaseModel):
    """What the console can and cannot know about one provider."""

    provider: str
    label: str
    tracked: bool = Field(
        ..., description="Whether Preloop can show quota windows for it."
    )
    subscriptions: int
    note: str
    href: str | None = Field(None, description="Where the note says to go, if any.")
    href_label: str | None = None


class ParentHint(BaseModel):
    """Only shown for an accessible parent on an empty account."""

    name: str
    count: int


class SubscriptionOverview(BaseModel):
    """Account-wide active totals, independent of filters or pagination."""

    active: int = 0
    seats: int = 0
    unpriced: int = 0
    monthly: dict[str, Decimal] = Field(default_factory=dict)
    parent: ParentHint | None = None


class SubscriptionListResponse(BaseModel):
    """Every subscription on the account, plus per-provider coverage."""

    overview: SubscriptionOverview | None = None
    provider_subscriptions: list[ProviderSubscriptionRead]
    subscriptions: List[SubscriptionRead]
    providers: List[SubscriptionProviderNote]


class SubscriptionMergeRequest(BaseModel):
    """Applying requires the surviving login and revision from the preview."""

    dry_run: bool = True
    keep_login_id: UUID | None = None
    preview_revision: str | None = Field(
        default=None, max_length=64, description="Required when dry_run is false."
    )


class SubscriptionMergeLogin(BaseModel):
    """Display names and affected routes for one stored login."""

    id: UUID
    name: str
    models: list[SubscriptionModel]
    agents: list[SubscriptionModel]


class SubscriptionMergePlan(BaseModel):
    """The login to keep and all routing changes produced by a seat merge."""

    keep_login_id: UUID
    keep: SubscriptionMergeLogin
    retire: list[SubscriptionMergeLogin]
    revision: str


class SubscriptionLoginIdentity(BaseModel):
    """Display labels and an exact comparison with the device's seat."""

    masked_email: str | None
    subscription_label: str | None
    matches_local: bool | None
