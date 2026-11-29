"""CRUD for Claude organizations connected to the Anthropic gateway."""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.claude_org_connection import ClaudeOrgConnection
from .base import CRUDBase

#: Fields an update may set directly on the connection row.
UPDATABLE_FIELDS = frozenset(
    {"name", "claude_organization_uuid", "allowed_email_domains", "enabled"}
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
        self, db: Session, *, connection_id: Any, account_id: Any
    ) -> Optional[ClaudeOrgConnection]:
        """Return one connection when it belongs to ``account_id``.

        Args:
            db: Database session.
            connection_id: Connection id.
            account_id: Owning account.

        Returns:
            The connection, or ``None``.
        """
        return db.execute(
            select(ClaudeOrgConnection).where(
                ClaudeOrgConnection.id == connection_id,
                ClaudeOrgConnection.account_id == account_id,
            )
        ).scalar_one_or_none()

    def get_by_org_uuid(
        self, db: Session, *, claude_organization_uuid: str
    ) -> Optional[ClaudeOrgConnection]:
        """The connection for a Claude organization, in any account.

        Args:
            db: Database session.
            claude_organization_uuid: Claude organization UUID (lowercase).

        Returns:
            The connection, or ``None``.
        """
        return db.execute(
            select(ClaudeOrgConnection).where(
                ClaudeOrgConnection.claude_organization_uuid == claude_organization_uuid
            )
        ).scalar_one_or_none()

    def any_enabled(self, db: Session) -> bool:
        """Whether any account has an enabled connection.

        The gateway asks Anthropic about a seat token only when this is true,
        so instances that never connect a Claude organization make no call.

        Args:
            db: Database session.

        Returns:
            ``True`` when at least one enabled connection exists.
        """
        return (
            db.execute(
                select(ClaudeOrgConnection.id)
                .where(ClaudeOrgConnection.enabled.is_(True))
                .limit(1)
            ).first()
            is not None
        )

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

    def delete_connection(
        self, db: Session, *, connection: ClaudeOrgConnection, commit: bool = True
    ) -> None:
        """Delete a connection. Subjects stay with the binding key.

        Args:
            db: Database session.
            connection: Connection to delete.
            commit: Commit when true, otherwise only flush.
        """
        db.delete(connection)
        db.flush()
        if commit:
            db.commit()
