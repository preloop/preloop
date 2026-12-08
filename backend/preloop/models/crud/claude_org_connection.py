"""CRUD for Claude organizations connected to the Anthropic gateway."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models import models

from .base import CRUDBase

ClaudeOrgConnection = models.ClaudeOrgConnection

#: Fields an update may set directly on the connection row.
UPDATABLE_FIELDS = frozenset(
    {
        "name",
        "auto_invite",
        "invite_claimed",
        "seat_invitation_role_id",
        "seat_inviter_id",
        "seat_invitation_domains",
        "claude_organization_uuid",
        "allowed_email_domains",
        "enabled",
        "discovery_enabled",
        "max_devices",
        "bootstrap_mode",
        "hook_fail_mode",
        "allow_device_opt_out",
        "decision_max_age_seconds",
        "block_sections",
        "block_copied_revision",
        "telemetry_tool_details",
    }
)


class CRUDClaudeOrgConnection(CRUDBase[ClaudeOrgConnection]):
    """Account-scoped reads and writes; the hot path reads by org UUID."""

    def list_for_account(
        self, db: Session, *, account_id: Any
    ) -> list[ClaudeOrgConnection]:
        """List an account's connections by name.

        Args:
            db: Database session.
            account_id: Owning account.

        Returns:
            The account's connections.
        """
        return list(
            db.execute(
                select(ClaudeOrgConnection)
                .where(ClaudeOrgConnection.account_id == account_id)
                .order_by(ClaudeOrgConnection.name)
            ).scalars()
        )

    def get_in_account(
        self,
        db: Session,
        *,
        connection_id: Any,
        account_id: Any,
        for_update: bool = False,
    ) -> Optional[ClaudeOrgConnection]:
        """Return one connection when it belongs to ``account_id``.

        Args:
            db: Database session.
            connection_id: Connection id.
            account_id: Owning account.

        Returns:
            The connection, or ``None``.
        """
        query = select(ClaudeOrgConnection).where(
            ClaudeOrgConnection.id == connection_id,
            ClaudeOrgConnection.account_id == account_id,
        )
        if for_update:
            query = query.with_for_update()
        return db.execute(query).scalar_one_or_none()

    def get_for_account_org(
        self, db: Session, *, account_id: Any, claude_organization_uuid: str
    ) -> Optional[ClaudeOrgConnection]:
        """The account's connection for a Claude organization, if any.

        Args:
            db: Database session.
            account_id: Owning account.
            claude_organization_uuid: Claude organization UUID (lowercase).

        Returns:
            The connection, or ``None``.
        """
        return db.execute(
            select(ClaudeOrgConnection).where(
                ClaudeOrgConnection.account_id == account_id,
                ClaudeOrgConnection.claude_organization_uuid
                == claude_organization_uuid,
            )
        ).scalar_one_or_none()

    def enabled_elsewhere(
        self,
        db: Session,
        *,
        account_id: Any,
        claude_organization_uuid: str,
        created_before: Optional[datetime] = None,
    ) -> list[ClaudeOrgConnection]:
        """Enabled connections of the same Claude organization in other accounts.

        Args:
            db: Database session.
            account_id: The account to leave out.
            claude_organization_uuid: Claude organization UUID.
            created_before: Only connections created before this moment.

        Returns:
            The connections, oldest first.
        """
        query = select(ClaudeOrgConnection).where(
            ClaudeOrgConnection.account_id != account_id,
            func.lower(ClaudeOrgConnection.claude_organization_uuid)
            == claude_organization_uuid.lower(),
            ClaudeOrgConnection.enabled.is_(True),
        )
        if created_before is not None:
            query = query.where(ClaudeOrgConnection.created_at < created_before)
        return list(db.scalars(query.order_by(ClaudeOrgConnection.created_at)))

    def create_for_account(
        self,
        db: Session,
        *,
        account_id: Any,
        api_key_id: Any,
        fields: dict[str, Any],
        commit: bool = True,
    ) -> ClaudeOrgConnection:
        """Create a connection.

        Args:
            db: Database session.
            account_id: Owning account.
            api_key_id: Binding key id.
            fields: Values for :data:`UPDATABLE_FIELDS`.
            commit: Commit when true, otherwise only flush.

        Returns:
            The new connection.

        Raises:
            sqlalchemy.exc.IntegrityError: The organization or binding key is
                already connected.
        """
        connection = ClaudeOrgConnection(
            account_id=account_id,
            api_key_id=api_key_id,
            **{k: v for k, v in fields.items() if k in UPDATABLE_FIELDS},
        )
        db.add(connection)
        db.flush()
        if commit:
            db.commit()
            db.refresh(connection)
        return connection

    def update_connection(
        self,
        db: Session,
        *,
        connection: ClaudeOrgConnection,
        fields: dict[str, Any],
        commit: bool = True,
    ) -> ClaudeOrgConnection:
        """Apply ``fields`` to a connection.

        Args:
            db: Database session.
            connection: Connection to change.
            fields: Values for :data:`UPDATABLE_FIELDS`.
            commit: Commit when true, otherwise only flush.

        Returns:
            The updated connection.
        """
        for key, value in fields.items():
            if key in UPDATABLE_FIELDS:
                setattr(connection, key, value)
        db.add(connection)
        db.flush()
        if commit:
            db.commit()
            db.refresh(connection)
        return connection

    def store_enrollment_key(
        self, db: Session, connection: ClaudeOrgConnection, key: str | None
    ) -> None:
        """Stage the encrypted composer copy in the issuing or revoking transaction."""
        connection.enrollment_key_sealed = key
        db.add(connection)

    def store_telemetry_key(
        self, db: Session, connection: ClaudeOrgConnection, key: str | None
    ) -> None:
        """Stage the sealed telemetry ingest key for the composed block (#2869)."""
        connection.telemetry_key_sealed = key
        db.add(connection)

    def delete_connection(
        self, db: Session, *, connection: ClaudeOrgConnection, commit: bool = True
    ) -> None:
        """Delete a connection. Subjects stay with the binding key.

        Args:
            db: Database session.
            connection: Connection to delete.
            commit: Commit when true, otherwise only flush.
        """
        from .extension_load_evidence import CRUDExtensionLoadEvidence

        CRUDExtensionLoadEvidence().detach_connection(db, connection_id=connection.id)
        db.delete(connection)
        db.flush()
        if commit:
            db.commit()
