"""Per-account enterprise single sign-on configuration.

These tables hold what console sign-in through a customer's identity provider
needs: the IdP connections (OIDC or SAML), the email domains an account has
proven it owns, the account's enforcement policy, IdP group mappings, SCIM
bearer tokens (hashed), a replay guard for single-use protocol ids, and the
configuration and per-member state of a directory sync.

The processing (sign-in, provisioning, the admin API) lives in the EE
``enterprise_sso`` plugin; the models are core so the schema is the same on
every edition.

Database-level invariants:

* A domain is verified by at most one account
  (``uq_account_verified_domain_verified``, partial on ``verified_at``).
* Neither a connection's default role nor a group mapping can be ``owner``.
* A replay guard id is accepted once per connection.
* A connection has at most one directory sync, and a member at most one
  directory state per connection.

Secrets (OIDC client secret, SAML SP signing key, directory credential) are never stored here; the
rows point at ``secret_reference`` rows.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

SSO_PROTOCOL_OIDC = "oidc"
SSO_PROTOCOL_SAML = "saml"
SSO_PROTOCOLS = (SSO_PROTOCOL_OIDC, SSO_PROTOCOL_SAML)
DEFAULT_SSO_ROLE = "member"
DEFAULT_OIDC_SCOPES = ["openid", "email", "profile"]
#: Role that SSO configuration may never grant.
SSO_FORBIDDEN_ROLE = "owner"

#: Sources that may claim a role or team assignment in the grant ledger.
SSO_GRANT_SOURCES = ("oidc", "saml", "scim", "directory")
SSO_DIRECTORY_PROVIDERS = ("google",)
#: ``preview`` computes a plan only; ``enforce`` lets the sync apply it.
SSO_DIRECTORY_MODES = ("preview", "enforce")
SSO_DIRECTORY_MEMBER_STATES = (
    "active",
    "suspended",
    "archived",
    "deleted",
    "unmatched",
)
#: ``secret_reference.secret_kind`` of a directory credential.
SSO_DIRECTORY_SECRET_KIND = "sso_directory_credential"
DEFAULT_DIRECTORY_INTERVAL_SECONDS = 900
DEFAULT_DIRECTORY_STALE_AFTER_SECONDS = 86400


def _utc_now() -> datetime:
    """Naive UTC now, matching the ``DateTime`` columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AccountSsoConnection(Base):
    """One identity provider an account signs its members in with.

    Attributes:
        account_id: Owning account; the connection only ever provisions or
            signs in to this account.
        protocol: ``oidc`` or ``saml``.
        name: Admin label, unique per account.
        enabled: Disabled connections are ignored by sign-in.
        oidc_issuer: Exact tenant-specific issuer, ``https://`` only.
        oidc_client_id: OAuth client id registered at the IdP.
        oidc_client_secret_ref_id: ``secret_reference`` holding the secret.
        oidc_scopes: Scopes requested at the authorization endpoint.
        groups_claim: Claim (OIDC) or attribute (SAML) holding groups.
        saml_idp_entity_id: IdP entity id.
        saml_idp_sso_url: IdP single sign-on (redirect or POST) URL.
        saml_idp_metadata_url: Optional IdP metadata URL.
        saml_idp_certs: PEM signing certificates; several allow rotation.
        saml_sp_signing_key_ref_id: ``secret_reference`` holding the SP key.
        saml_sp_certificate: Public certificate paired with the SP private key.
        saml_want_assertions_signed: Require signed assertions.
        default_role: Role given to JIT-provisioned members; never ``owner``.
        jit_enabled: Create a membership on first sign-in.
        attribute_mapping: Claim or attribute names for email, names.
        created_by_user_id: Admin who created the connection.
        updated_by_user_id: Admin who last changed it.
    """

    __tablename__ = "account_sso_connection"
    __table_args__ = (
        UniqueConstraint("account_id", "name", name="uq_account_sso_connection_name"),
        CheckConstraint(
            "protocol IN ('oidc', 'saml')", name="ck_account_sso_connection_protocol"
        ),
        CheckConstraint(
            "lower(btrim(default_role)) <> 'owner'",
            name="ck_account_sso_connection_not_owner",
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    protocol: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    oidc_issuer: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    oidc_client_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    oidc_client_secret_ref_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("secret_reference.id", ondelete="SET NULL"),
        nullable=True,
    )
    oidc_scopes: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=lambda: list(DEFAULT_OIDC_SCOPES)
    )
    groups_claim: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    saml_idp_entity_id: Mapped[Optional[str]] = mapped_column(
        String(512), nullable=True
    )
    saml_idp_sso_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    saml_idp_metadata_url: Mapped[Optional[str]] = mapped_column(
        String(1024), nullable=True
    )
    saml_idp_certs: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    saml_sp_signing_key_ref_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("secret_reference.id", ondelete="SET NULL"),
        nullable=True,
    )
    saml_sp_certificate: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    saml_want_assertions_signed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    default_role: Mapped[str] = mapped_column(
        String(64), nullable=False, default=DEFAULT_SSO_ROLE
    )
    jit_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    attribute_mapping: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    created_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    updated_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )

    def __repr__(self) -> str:
        """Return a short representation without configuration values."""
        return f"<AccountSsoConnection {self.id} protocol={self.protocol}>"


class AccountVerifiedDomain(Base):
    """An email domain an account claims, proven by a DNS TXT record.

    Attributes:
        account_id: Claiming account.
        domain: Lowercase domain name.
        challenge_token: Value expected in ``preloop-verification=<token>``.
        verified_at: When the TXT record was last found; null while pending.
        last_checked_at: When verification was last attempted.
    """

    __tablename__ = "account_verified_domain"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "domain", name="uq_account_verified_domain_account"
        ),
        Index(
            "uq_account_verified_domain_verified",
            "domain",
            unique=True,
            postgresql_where=text("verified_at IS NOT NULL"),
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    domain: Mapped[str] = mapped_column(String(253), nullable=False)
    challenge_token: Mapped[str] = mapped_column(String(128), nullable=False)
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AccountSsoPolicy(Base):
    """Whether an account requires SSO, and who keeps break-glass access.

    Attributes:
        account_id: The account (one policy row per account).
        enforce: Members on a verified domain must sign in through SSO.
        break_glass_owner_ids: Owner user ids that keep password and passkey
            sign-in; null means every owner.
        session_max_age_seconds: Optional cap on SSO session age.
        updated_by_user_id: Admin who last changed the policy.
    """

    __tablename__ = "account_sso_policy"

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    enforce: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    break_glass_owner_ids: Mapped[Optional[list[str]]] = mapped_column(
        JSONB, nullable=True
    )
    session_max_age_seconds: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    updated_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )


class SsoGroupMapping(Base):
    """Maps one IdP group to a team, a role, or both.

    Attributes:
        connection_id: Connection whose groups claim carries ``idp_group``.
        idp_group: Group name or id as the IdP sends it.
        team_id: Team (same account as the connection) members join.
        role: Role members receive; never ``owner``.
    """

    __tablename__ = "sso_group_mapping"
    __table_args__ = (
        CheckConstraint(
            "team_id IS NOT NULL OR role IS NOT NULL",
            name="ck_sso_group_mapping_target",
        ),
        CheckConstraint(
            "role IS NULL OR lower(btrim(role)) <> 'owner'",
            name="ck_sso_group_mapping_not_owner",
        ),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account_sso_connection.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    idp_group: Mapped[str] = mapped_column(String(512), nullable=False)
    team_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("team.id", ondelete="CASCADE"), nullable=True
    )
    role: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class ScimToken(Base):
    """A per-account SCIM bearer token; only its SHA-256 hash is stored.

    Attributes:
        account_id: The only account the token may read or provision.
        name: Admin label.
        token_hash: Hex SHA-256 of the token.
        prefix: First characters of the token, shown to admins.
        created_by_user_id: Admin who created it.
        last_used_at: Last successful SCIM request.
        revoked_at: Set when revoked; revoked tokens never authenticate.
    """

    __tablename__ = "scim_token"

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    connection_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account_sso_connection.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    rate_window_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    rate_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class SsoReplayGuard(Base):
    """A consumed single-use id (OIDC state or nonce, SAML assertion id).

    Attributes:
        connection_id: Connection the id was consumed on.
        guard_id: The consumed id.
        expires_at: After this the row may be purged; the protocol message
            it guards is no longer valid anyway.
    """

    __tablename__ = "sso_replay_guard"
    __table_args__ = (
        UniqueConstraint(
            "connection_id", "guard_id", name="uq_sso_replay_guard_connection_id"
        ),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account_sso_connection.id", ondelete="CASCADE"),
        nullable=False,
    )
    guard_id: Mapped[str] = mapped_column(String(512), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)


class SsoProvisioningGrant(Base):
    """A connection/source claim on a physical role or team assignment.

    No IdP group names or assertion contents are retained. Physical-row foreign
    keys prevent an old claim from removing a manually replaced assignment.
    """

    __tablename__ = "sso_provisioning_grant"
    __table_args__ = (
        CheckConstraint(
            "(user_role_id IS NOT NULL) <> (team_membership_id IS NOT NULL)",
            name="ck_sso_provisioning_grant_target",
        ),
        CheckConstraint(
            "source IN ('oidc', 'saml', 'scim', 'directory')",
            name="ck_sso_grant_source",
        ),
        UniqueConstraint(
            "connection_id", "source", "user_role_id", name="uq_sso_grant_role"
        ),
        UniqueConstraint(
            "connection_id", "source", "team_membership_id", name="uq_sso_grant_team"
        ),
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account_sso_connection.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    user_role_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_role.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    team_membership_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("team_membership.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )


class ScimResource(Base):
    """Connection-local provisioning profile, independent of canonical identity.

    User resources reference physical memberships. Group resources reference
    existing configured team mappings; neither resource grants human credentials.
    Deleting a resource keeps its membership, which can be provisioned again.
    """

    __tablename__ = "scim_resource"
    __table_args__ = (
        UniqueConstraint(
            "connection_id", "kind", "name_normalized", name="uq_scim_resource_name"
        ),
        UniqueConstraint(
            "connection_id", "kind", "external_id", name="uq_scim_resource_external"
        ),
        UniqueConstraint("connection_id", "user_id", name="uq_scim_resource_user"),
        UniqueConstraint(
            "connection_id", "mapping_id", name="uq_scim_resource_mapping"
        ),
        CheckConstraint(
            "(kind = 'Users' AND user_id IS NOT NULL AND mapping_id IS NULL) OR (kind = 'Groups' AND mapping_id IS NOT NULL AND user_id IS NULL)",
            name="ck_scim_resource_target",
        ),
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account_sso_connection.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=True,
    )
    mapping_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sso_group_mapping.id", ondelete="CASCADE"),
        nullable=True,
    )
    name_normalized: Mapped[str] = mapped_column(String(512), nullable=False)
    external_id: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    profile: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class ScimGroupMember(Base):
    """Desired SCIM membership; source claims are reconciled from all groups."""

    __tablename__ = "scim_group_member"
    __table_args__ = (
        UniqueConstraint("group_id", "member_id", name="uq_scim_group_member"),
    )
    group_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("scim_resource.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("scim_resource.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class SsoDirectorySync(Base):
    """Directory read configured on one connection, with its last outcome.

    The row stores settings and results. Reading the provider and deciding
    what a result means happen outside the core.

    Attributes:
        connection_id: Connection whose account the sync serves (one row each).
        provider: Directory provider; ``google``.
        enabled: Disabled rows are never leased.
        mode: ``preview`` (plan only) or ``enforce``.
        customer_id: The provider's id of the customer's directory.
        credential_ref_id: ``secret_reference`` holding the service account key.
        service_account_email: Read from the key and shown to admins.
        service_account_key_id: Public id of the key, shown to admins.
        delegated_subject: Optional admin address the service account acts for.
        interval_seconds: Time between passes, 300 to 3600.
        stale_after_seconds: Age at which the data counts as stale, 3600 to
            259200.
        require_mapped_group: Only members of a mapped group may sign in.
        next_run_at: The next pass is due at this time.
        lease_expires_at: End of the running pass's lease; also its token.
        last_attempt_at: When a pass last took the lease.
        last_success_at: When a pass last completed.
        last_error_code: Fixed reason code of the last failed pass.
        consecutive_failures: Failed passes since the last good one.
        last_result: Integer counts of the last good pass.
        hold_reason: Why a plan waits for an admin; null when not held.
        stale_applied_at: When the stale window was acted on.
        preview: Last stored plan summary, for display.
        preview_at: When ``preview`` was computed.
    """

    __tablename__ = "sso_directory_sync"
    __table_args__ = (
        UniqueConstraint("connection_id", name="uq_sso_directory_sync_connection"),
        CheckConstraint("provider IN ('google')", name="ck_sso_directory_provider"),
        CheckConstraint("mode IN ('preview', 'enforce')", name="ck_sso_directory_mode"),
        CheckConstraint(
            "interval_seconds BETWEEN 300 AND 3600",
            name="ck_sso_directory_interval",
        ),
        CheckConstraint(
            "stale_after_seconds BETWEEN 3600 AND 259200",
            name="ck_sso_directory_stale_after",
        ),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account_sso_connection.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(
        String(16), nullable=False, default="google", server_default="google"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="preview", server_default="preview"
    )
    customer_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    credential_ref_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("secret_reference.id", ondelete="SET NULL"),
        nullable=True,
    )
    service_account_email: Mapped[Optional[str]] = mapped_column(
        String(320), nullable=True
    )
    service_account_key_id: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True
    )
    delegated_subject: Mapped[Optional[str]] = mapped_column(String(320), nullable=True)
    interval_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_DIRECTORY_INTERVAL_SECONDS,
        server_default="900",
    )
    stale_after_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_DIRECTORY_STALE_AFTER_SECONDS,
        server_default="86400",
    )
    require_mapped_group: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    next_run_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utc_now, index=True
    )
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True
    )
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_result: Mapped[dict[str, int]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    hold_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    stale_applied_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True
    )
    preview: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    preview_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    def __repr__(self) -> str:
        """Return a short representation without configuration values."""
        return f"<SsoDirectorySync {self.id} mode={self.mode}>"


class SsoDirectoryMember(Base):
    """What a connection's directory last said about one member.

    Attributes:
        connection_id: Connection whose directory was read.
        user_id: Membership in the connection's account.
        external_id: The directory's stable id of the person.
        state: ``active``, ``suspended``, ``archived``, ``deleted`` or
            ``unmatched``.
        state_changed_at: When ``state`` last took a different value.
        last_seen_at: When the directory last returned the person.
        offboarded_at: Set while the sync, not an admin, ended the access.
    """

    __tablename__ = "sso_directory_member"
    __table_args__ = (
        UniqueConstraint(
            "connection_id", "user_id", name="uq_sso_directory_member_user"
        ),
        CheckConstraint(
            "state IN ('active', 'suspended', 'archived', 'deleted', 'unmatched')",
            name="ck_sso_directory_member_state",
        ),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account_sso_connection.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    external_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    state_changed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    offboarded_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
