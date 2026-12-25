"""Provider billing relationships, their seats and the stored logins on each seat."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ProviderSubscription(Base):
    """One billing relationship in an account."""

    __tablename__ = "provider_subscription"
    __table_args__ = (
        CheckConstraint("price_amount >= 0", name="ck_provider_price_nonnegative"),
        CheckConstraint("seats_purchased >= 1", name="ck_provider_purchased_positive"),
        CheckConstraint("ended_on >= started_on", name="ck_provider_dates"),
        UniqueConstraint(
            "account_id",
            "provider",
            "external_ref",
            name="uq_provider_subscription_ref",
        ),
        CheckConstraint(
            "provider IN ('anthropic', 'openai', 'github_copilot', 'cursor', 'other')",
            name="ck_provider_subscription_provider",
        ),
        CheckConstraint(
            "plan_source IN ('provider', 'device', 'manual', 'unknown')",
            name="ck_provider_subscription_plan_source",
        ),
        CheckConstraint(
            "price_basis IN ('flat', 'per_seat')",
            name="ck_provider_subscription_price_basis",
        ),
        CheckConstraint(
            "price_source IN ('list', 'manual', 'none')",
            name="ck_provider_subscription_price_source",
        ),
        CheckConstraint(
            "billing_period IN ('monthly', 'annual')",
            name="ck_provider_subscription_billing_period",
        ),
        CheckConstraint(
            "origin IN ('detected', 'manual')", name="ck_provider_subscription_origin"
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(32))
    plan_key: Mapped[str | None] = mapped_column(String(64))
    plan_label: Mapped[str | None] = mapped_column(String(128))
    plan_source: Mapped[str] = mapped_column(String(16), server_default="unknown")
    external_ref: Mapped[str | None] = mapped_column(String(128))
    price_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    price_basis: Mapped[str] = mapped_column(String(16), server_default="flat")
    price_source: Mapped[str] = mapped_column(String(16), server_default="none")
    currency: Mapped[str] = mapped_column(String(3), server_default="USD")
    billing_period: Mapped[str] = mapped_column(String(16), server_default="monthly")
    seats_purchased: Mapped[int | None] = mapped_column(Integer())
    started_on: Mapped[date | None] = mapped_column(Date())
    ended_on: Mapped[date | None] = mapped_column(Date())
    assignment_edited: Mapped[bool] = mapped_column(Boolean, server_default="false")
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    origin: Mapped[str] = mapped_column(String(16), server_default="detected")
    note: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ProviderSubscriptionSeat(Base):
    """One provider identity in a subscription."""

    __tablename__ = "provider_subscription_seat"
    __table_args__ = (
        CheckConstraint("price_amount >= 0", name="ck_provider_seat_nonnegative"),
        Index(
            "uq_provider_manual_email",
            "subscription_id",
            text("lower(email)"),
            unique=True,
            postgresql_where=text("identity_source = 'manual'"),
        ),
        UniqueConstraint("id", "account_id", name="uq_provider_seat_account"),
        UniqueConstraint(
            "subscription_id", "external_account_ref", name="uq_provider_seat_ref"
        ),
        CheckConstraint(
            "identity_source IN ('provider_profile', 'token_claims', 'device', 'manual', 'none')",
            name="ck_provider_subscription_seat_identity_source",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    subscription_id: Mapped[UUID] = mapped_column(
        ForeignKey("provider_subscription.id", ondelete="CASCADE"), index=True
    )
    external_account_ref: Mapped[str | None] = mapped_column(String(128))
    email: Mapped[str | None] = mapped_column(String(320))
    seat_tier: Mapped[str | None] = mapped_column(String(32))
    price_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    assignment_edited: Mapped[bool] = mapped_column(Boolean, server_default="false")
    assigned_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    identity_source: Mapped[str] = mapped_column(String(24))
    last_reading: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ProviderSubscriptionLogin(Base):
    """A stored credential attached to a seat."""

    __tablename__ = "provider_subscription_login"
    __table_args__ = (
        UniqueConstraint("secret_reference_id", name="uq_provider_login_secret"),
        CheckConstraint(
            "identity_status IN ('resolved', 'unresolved', 'failed')",
            name="ck_provider_subscription_login_identity_status",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    seat_id: Mapped[UUID] = mapped_column(
        ForeignKey("provider_subscription_seat.id", ondelete="CASCADE"), index=True
    )
    secret_reference_id: Mapped[UUID] = mapped_column(
        ForeignKey("secret_reference.id", ondelete="CASCADE")
    )
    identity_status: Mapped[str] = mapped_column(String(16))
    identity_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    resolved_subscription_ref: Mapped[str | None] = mapped_column(String(128))
    resolved_member_ref: Mapped[str | None] = mapped_column(String(128))
    pending_hint: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True)
    )
    identity_failures: Mapped[int] = mapped_column(Integer(), server_default="0")
    #: Bounded code for why the last lookup did not resolve; never a token or body.
    identity_failure_reason: Mapped[str | None] = mapped_column(String(32))
    secret_version: Mapped[int] = mapped_column(Integer(), server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


QuotaSource = Literal["gateway_headers", "device", "provider_api", "derived"]


class ProviderSeatQuotaWindow(Base):
    """The latest observation of one allowance window for a provider seat."""

    __tablename__ = "provider_seat_quota_window"
    __table_args__ = (
        UniqueConstraint("seat_id", "window_key", name="uq_provider_seat_window"),
        ForeignKeyConstraint(
            ["seat_id", "account_id"],
            ["provider_subscription_seat.id", "provider_subscription_seat.account_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "source IN ('gateway_headers', 'device', 'provider_api', 'derived')",
            name="ck_provider_seat_window_source",
        ),
    )
    account_id: Mapped[UUID] = mapped_column(index=True)
    seat_id: Mapped[UUID]
    window_key: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(64))
    used_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    resets_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_minutes: Mapped[int | None]
    status: Mapped[str | None] = mapped_column(String(64))
    scope_ref: Mapped[str | None] = mapped_column(String(64))
    at_limit: Mapped[bool | None]
    source: Mapped[QuotaSource] = mapped_column(String(24))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
