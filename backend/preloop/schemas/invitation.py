"""User invitation schemas for request and response validation."""

from datetime import datetime
from typing import List, Optional
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_serializer,
    model_validator,
)

from preloop.route_fields import RouteFields

# role_ids/team_ids are stored comma-separated in String(500) columns:
# 13 UUIDs (13 * 36 + 12 commas = 480 chars) fit, 14 do not.
MAX_INVITATION_IDS = 13


class InvitationCreate(RouteFields):
    """Schema for creating a user invitation."""

    seat_confirmation: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "After reviewing a seat_confirmation_required response, send its "
            "confirmation to approve the quoted recurring cost for this invitation."
        ),
    )
    email: EmailStr
    role_ids: Optional[List[UUID]] = Field(
        default_factory=list, max_length=MAX_INVITATION_IDS
    )
    team_ids: Optional[List[UUID]] = Field(
        default_factory=list, max_length=MAX_INVITATION_IDS
    )
    # Exact mode: the reviewed tool set applied when the user is created.
    tool_set_id: Optional[UUID] = None
    # Explicit "No tools": use (or create) the account's empty deny-all set.
    no_tools: bool = False
    # Approver intent: the invitee joins this workflow's approvers.
    workflow_id: Optional[UUID] = None


class ReviewedInvitationCreate(InvitationCreate):
    """Require a single explicit tool scope, including for approvers."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def require_scope(self) -> "ReviewedInvitationCreate":
        """Prevent the reviewed route from issuing a legacy invitation."""
        if (self.tool_set_id is not None) == self.no_tools:
            raise ValueError("Choose either tool_set_id or no_tools")
        return self


class InvitationAccept(BaseModel):
    """Schema for accepting an invitation."""

    token: str
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=8, max_length=72)
    full_name: Optional[str] = Field(None, max_length=255)


class InvitationJoin(BaseModel):
    """Redeem an invitation without supplying new credentials."""

    model_config = ConfigDict(extra="forbid")
    token: str


class InvitationSsoAccept(InvitationJoin):
    """Redeem an invitation before SSO sign-in."""


class InvitationResponse(RouteFields):
    """Invitation metadata; redemption credentials are delivered by email."""

    id: UUID
    account_id: UUID
    email: EmailStr
    status: str
    role_ids: Optional[str]  # Comma-separated UUIDs
    team_ids: Optional[str]  # Comma-separated UUIDs
    invited_by: Optional[UUID]
    created_at: datetime
    accepted_at: Optional[datetime]
    expires_at: datetime
    accepted_by: Optional[UUID] = None
    # Planned scope; all None for legacy invitations.
    tool_set_id: Optional[UUID] = None
    tool_set_name: Optional[str] = None
    workflow_id: Optional[UUID] = None
    workflow_name: Optional[str] = None
    team_names: List[str] = Field(default_factory=list)
    scope_digest: Optional[str] = None

    @field_serializer("id", "account_id")
    def serialize_uuid(self, value: UUID) -> str:
        """Serialize UUID to string for JSON response."""
        return str(value)

    @field_serializer("invited_by", "accepted_by", "tool_set_id", "workflow_id")
    def serialize_invited_by(self, value: Optional[UUID]) -> Optional[str]:
        """Serialize UUID to string for JSON response."""
        return str(value) if value is not None else None

    model_config = ConfigDict(from_attributes=True)


class InvitationEmailDelivery(BaseModel):
    """Whether the invitation email reached the mail server.

    The invitation exists either way. ``email_error`` contains configuration
    guidance or a bounded SMTP data rejection with configured SMTP credentials
    and sender address redacted.
    """

    email_sent: bool = True
    email_error: Optional[str] = None


class InvitationCreated(InvitationResponse, InvitationEmailDelivery):
    """A new invitation and the outcome of its email."""


class ReviewedInvitationCreated(InvitationCreated):
    """Confirm the scope, including a server-resolved No tools selection."""

    no_tools: bool
    tool_set_id: UUID
    scope_digest: str


class InvitationResendResult(InvitationEmailDelivery):
    """The resent invitation, unchanged, and the outcome of its email."""

    id: UUID | None = None


class InvitationLink(BaseModel):
    """The join address of a pending invitation, for a server without email."""

    url: str
    expires_at: datetime


class InvitationListResponse(BaseModel):
    """Response schema for paginated invitation list."""

    invitations: List[InvitationResponse]
    total: int
    skip: int
    limit: int


class InvitationPublicInfo(RouteFields):
    """Public information about an invitation (for accept page)."""

    email: Optional[EmailStr] = None
    organization_name: Optional[str]
    expires_at: datetime
    is_valid: bool
    sso_available: bool = False
    tool_set_name: str | None = None
    workflow_name: str | None = None
    existing_account: bool = False
    error_message: Optional[str] = None
    role_names: Optional[List[str]] = Field(default_factory=list)
    team_names: Optional[List[str]] = Field(default_factory=list)
