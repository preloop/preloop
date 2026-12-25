"""Public inputs for manually managed provider plans and seats."""

from datetime import date
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

from preloop.services.provider_plans import Amount, Basis, Period, Provider

# ISO 4217 alphabetic codes. List prices are always USD.
CURRENCIES = frozenset(
    """
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BOV
BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUP CVE CZK
DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL
HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT
LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR
MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF
SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP
TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV WST XAF XAG XAU
XBA XBB XBC XBD XCD XCG XDR XOF XPD XPF XPT XSU XUA YER ZAR ZMW ZWG
""".split()
)


class SubscriptionEdit(BaseModel):
    """Omitted fields are left unchanged. Null clears an optional field."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    plan_key: str | None = Field(None, min_length=1, max_length=64)
    plan_label: str | None = Field(None, min_length=1, max_length=128)
    price_amount: Amount | None = None
    price_basis: Basis | None = None
    billing_period: Period = "monthly"
    currency: str = "USD"
    seats_purchased: int | None = Field(None, ge=1, le=2147483647, strict=True)
    started_on: date | None = None
    ended_on: date | None = None
    owner_user_id: UUID | None = None
    note: str | None = Field(None, max_length=512)

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        """Reject unknown currencies and explicit null for a required basis."""
        if self.currency not in CURRENCIES:
            raise ValueError("Choose an ISO 4217 currency")
        if "price_basis" in self.model_fields_set and not self.price_basis:
            raise ValueError("Choose a price basis")
        return self


class SubscriptionCreate(SubscriptionEdit):
    """A provider is immutable once a subscription exists."""

    provider: Provider
    external_ref: str | None = Field(None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def check_plan(self) -> Self:
        """Require a plan and restrict external labels to Copilot organizations."""
        if not (self.plan_key or self.plan_label):
            raise ValueError("Choose a plan or enter a label")
        if self.external_ref and self.provider != "github_copilot":
            raise ValueError("Organization applies only to GitHub Copilot")
        return self


class SeatEdit(BaseModel):
    """An assignment can point to any member of the owning account."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    email: EmailStr | None = None
    seat_tier: str | None = Field(None, min_length=1, max_length=32)
    assigned_user_id: UUID | None = None
    price_amount: Amount | None = None


class SubscriptionChange(BaseModel):
    """Resource identifiers for a completed write."""

    id: UUID
    subscription_id: UUID
