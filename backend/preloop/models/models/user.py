"""User model for individual users within accounts."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship, query_expression
from sqlalchemy.types import Boolean

from .base import Base

if TYPE_CHECKING:
    from .account import Account
    from .api_key import ApiKey
    from .api_usage import ApiUsage
    from .audit_log import AuditLog
    from .team import TeamMembership
    from .permission import UserRole
    from .notification_preferences import NotificationPreferences
    from .event import Event
    from .github_oauth_token import OAuthToken
    from .person import Person


class UserSource(str):
    """Source of user authentication."""

    LOCAL = "local"
    LDAP = "ldap"
    AD = "ad"
    SAML = "saml"
    OAUTH = "oauth"


MEMBERSHIP_DIRECT = "direct"
MEMBERSHIP_INHERITED = "inherited"
MEMBERSHIP_KINDS = (MEMBERSHIP_DIRECT, MEMBERSHIP_INHERITED)


class User(Base):
    """User model for individual users within an account.

    In the multi-user system, Users belong to Accounts. Each User can have
    different roles and permissions within their Account.

    Attributes:
        id: Unique identifier for the user.
        account_id: The account this user belongs to.
        username: Unique username for the user.
        email: User's email address.
        email_verified: Whether the email has been verified.
        full_name: User's full name.
        hashed_password: Hashed password (null for external auth).
        is_active: Whether the user account is active.
        is_superuser: Whether the user has superuser/admin privileges (platform-wide access).
        user_source: Source of authentication ('local', 'ldap', 'ad', 'saml', 'oauth').
        oauth_provider: OAuth provider if user_source is 'oauth'.
        oauth_id: OAuth provider's user ID.
        external_id: External system's user ID (for LDAP/AD/SAML).
        last_login: When the user last logged in.
        plan_choice_made_at: When this user chose a plan (on the pricing
            page before signing up, on the first-login plan choice, or by
            completing a checkout). Null means the choice is still open.
        onboarding_claim_hash: SHA-256 of the outstanding single-use token
            that claims a checkout-created account (null when none is
            outstanding).
        auth_generation: Integer carried in JWT ``gen`` claims. Bumping it
            rejects every outstanding access and refresh token for this user.
        person_id: The person this membership row belongs to. One person may
            hold one row per account (UNIQUE ``(person_id, account_id)``).
        membership_kind: ``direct`` for an ordinary member, ``inherited`` for
            a row created by an account access grant from a parent account.
        access_grant_id: The grant that created an ``inherited`` row (NULL
            exactly when the row is ``direct``).
        created_at: When the user was created.
        updated_at: When the user was last updated.
    """

    __tablename__ = "user"

    hidden_mcp_servers: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), default=list, server_default="{}"
    )

    tool_set_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tool_set.id", deferrable=True, initially="IMMEDIATE"), index=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE", name="fk_user_account"),
        nullable=False,
        index=True,
        comment="The account this user belongs to",
    )

    # Populated only by account-scoped display queries, never persisted.
    display_name: Mapped[str | None] = query_expression()

    # User details
    username: Mapped[str] = mapped_column(
        String(255), nullable=False, unique=True, index=True, comment="Unique username"
    )
    email: Mapped[str] = mapped_column(
        String(255), nullable=False, index=True, comment="User's email address"
    )
    email_verified: Mapped[bool] = mapped_column(
        Boolean, default=False, comment="Whether the email has been verified"
    )
    full_name: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, comment="User's full name"
    )

    # Authentication
    hashed_password: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, comment="Hashed password (null for external auth)"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, comment="Whether the user account is active"
    )
    offboarded_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    is_superuser: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        comment="Whether the user has superuser/admin privileges",
    )

    # External authentication
    user_source: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=UserSource.LOCAL,
        index=True,
        comment="Source of authentication: 'local', 'ldap', 'ad', 'saml', 'oauth'",
    )
    oauth_provider: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True, comment="OAuth provider if user_source is 'oauth'"
    )
    oauth_id: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, comment="OAuth provider's user ID"
    )
    external_id: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        index=True,
        comment="External system's user ID (for LDAP/AD/SAML)",
    )

    # Profile image
    avatar_url: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        comment="Profile image URL or base64 data URI",
    )
    avatar_source: Mapped[Optional[str]] = mapped_column(
        String(20),
        nullable=True,
        comment="Avatar provenance: 'sso' or 'manual'",
    )

    # Timestamps
    last_login: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When the user last logged in"
    )

    # Onboarding state. The plan choice is made once per person, so it has to
    # survive a new browser and a cleared cache: it belongs to the user, not
    # to localStorage. Null means the question is still open, which is the
    # only state in which the first-login plan choice is shown. It is stamped
    # by whichever door the person came through: the pricing page (carried
    # into registration), a completed checkout, or the choice screen itself.
    # The timestamp is the whole record: which plan they picked is already
    # written down as a subscription, or as its absence.
    plan_choice_made_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="When this user chose a plan (null while the choice is open)",
    )

    # SHA-256 of the single-use claim token minted when a completed checkout
    # creates this account. It is the credential the welcome page presents to
    # set the first password, so only a fingerprint is stored and it is
    # cleared the moment it is spent. Null means there is no claim
    # outstanding, which is the state of every ordinary user.
    onboarding_claim_hash: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        comment="SHA-256 of the outstanding single-use onboarding claim token",
    )

    # Per-user generation for JWT session revocation. Tokens carry this
    # value as ``gen``. Incrementing it (POST /auth/sessions/revoke-all)
    # makes every outstanding access and refresh token fail the generation
    # check. Tokens minted before the claim existed are treated as gen 0.
    auth_generation: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="Incremented to revoke all outstanding JWT sessions",
    )

    # Selective SSO enforcement revokes only non-SSO sessions for this membership.
    non_sso_auth_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    # Passkey-only sign-in (#2281). While true, password, email-link, chat
    # and social sign-in are refused for this membership; passkey and SSO
    # sign-in are unchanged. Set through crud_user.set_passkey_only only.
    passkey_only: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="Refuse password, email-link, chat and social sign-in",
    )

    # Account hierarchy (#986). One membership is one user row; a person
    # links the rows of one human. Rows created without a person get one in
    # the session hook (preloop.models.models.hierarchy), so no caller has to
    # know about persons yet.
    person_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("person.id", ondelete="RESTRICT", name="fk_user_person"),
        nullable=False,
        comment="The person this membership row belongs to",
    )
    membership_kind: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=MEMBERSHIP_DIRECT,
        server_default=MEMBERSHIP_DIRECT,
        comment="direct | inherited (created by an account access grant)",
    )
    access_grant_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "account_access_grant.id",
            ondelete="RESTRICT",
            name="fk_user_access_grant",
            use_alter=True,
        ),
        nullable=True,
        index=True,
        comment="Grant that created an inherited membership",
    )

    # Relationships
    account: Mapped["Account"] = relationship(
        "Account", back_populates="users", foreign_keys="[User.account_id]"
    )
    person: Mapped["Person"] = relationship(
        "Person", back_populates="memberships", foreign_keys="[User.person_id]"
    )
    api_keys: Mapped[List["ApiKey"]] = relationship(
        "ApiKey", back_populates="creator", passive_deletes="all"
    )
    # No delete cascade: usage rows must survive user deletion so account
    # cost history stays intact (the DB FK is ON DELETE SET NULL); the ORM
    # nulls user_id instead of deleting rows.
    api_usages: Mapped[List["ApiUsage"]] = relationship(
        "ApiUsage", back_populates="user"
    )
    team_memberships: Mapped[List["TeamMembership"]] = relationship(
        "TeamMembership",
        back_populates="user",
        cascade="all, delete-orphan",
        foreign_keys="[TeamMembership.user_id]",
    )
    roles: Mapped[List["UserRole"]] = relationship(
        "UserRole",
        back_populates="user",
        cascade="all, delete-orphan",
        foreign_keys="[UserRole.user_id]",
    )
    # No delete cascade: audit logs must survive user deletion (the DB FK is
    # ON DELETE SET NULL); the ORM nulls user_id instead of deleting rows.
    audit_logs: Mapped[List["AuditLog"]] = relationship(
        "AuditLog", back_populates="user"
    )
    notification_preferences: Mapped[Optional["NotificationPreferences"]] = (
        relationship(
            "NotificationPreferences",
            back_populates="user",
            uselist=False,  # 1:1 relationship
            cascade="all, delete-orphan",
        )
    )
    # No delete cascade: events must survive user deletion (the DB FK is
    # ON DELETE SET NULL); the ORM nulls user_id instead of deleting rows.
    events: Mapped[List["Event"]] = relationship(
        "Event",
        back_populates="user",
        foreign_keys="[Event.user_id]",
    )
    oauth_tokens: Mapped[List["OAuthToken"]] = relationship(
        "OAuthToken", back_populates="user", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("person_id", "account_id", name="uq_user_person_account"),
        CheckConstraint(
            "membership_kind IN ('direct', 'inherited')",
            name="ck_user_membership_kind",
        ),
        CheckConstraint(
            "(membership_kind = 'inherited') = (access_grant_id IS NOT NULL)",
            name="ck_user_inherited_has_grant",
        ),
    )

    def __repr__(self) -> str:
        """String representation."""
        return f"<User(username={self.username}, email={self.email}, account_id={self.account_id})>"

    @property
    def is_local_user(self) -> bool:
        """Check if user uses local authentication."""
        return self.user_source == UserSource.LOCAL

    @property
    def is_external_user(self) -> bool:
        """Check if user uses external authentication."""
        return self.user_source != UserSource.LOCAL
