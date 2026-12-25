"""CRUD for the directory sync of a single sign-on connection.

The functions here store configuration, leases, results and what a directory
said about each member. They do not read a directory and do not change any
member's access. Every function flushes and leaves the commit to the caller.

Admin reads and writes take the account id and reach the row through its
connection, so an id from another account behaves like an unknown id. A
background pass works on one leased row; ``lease`` is the ``lease_expires_at``
value ``take_lease`` returned. Once another replica took the lease over, a
write to the sync row changes nothing and returns ``False``, and a write to a
member raises ``DirectoryLeaseLostError`` so the caller's transaction, with any
access change in it, rolls back.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Mapping, Optional, Sequence

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..models.enterprise_sso import (
    SSO_DIRECTORY_MEMBER_STATES,
    SSO_DIRECTORY_SECRET_KIND,
    AccountSsoConnection,
    SsoDirectoryMember,
    SsoDirectorySync,
)
from ..models.secret_reference import SecretReference
from ..models.user import User
from .enterprise_sso import (
    CrossAccountReferenceError,
    _AccountScopedCRUD,
    _ThroughConnection,
    utc_now,
)

#: Settings an admin write may change; everything else is sync state.
DIRECTORY_CONFIG_FIELDS = frozenset(
    {
        "enabled",
        "mode",
        "customer_id",
        "credential_ref_id",
        "service_account_email",
        "service_account_key_id",
        "delegated_subject",
        "interval_seconds",
        "stale_after_seconds",
        "require_mapped_group",
    }
)
#: Rows kept in a stored preview; the total is stored beside them.
MAX_PREVIEW_ROWS = 200


class DirectoryLeaseLostError(RuntimeError):
    """The pass no longer holds the lease; roll its transaction back."""


def _require_lease(
    db: Session, *, connection_id: Any, lease: Optional[datetime]
) -> None:
    """Lock the leased row until commit, so no replica takes over in between.

    Args:
        db: Database session.
        connection_id: Connection the pass works on.
        lease: ``lease_expires_at`` from ``take_lease``, or ``None`` for a
            write that is not part of a pass, which needs no lease.

    Raises:
        DirectoryLeaseLostError: ``lease`` is not the current lease.
    """
    if lease is None:
        return
    held = db.scalar(
        select(SsoDirectorySync.id)
        .where(
            SsoDirectorySync.connection_id == connection_id,
            SsoDirectorySync.lease_expires_at == lease,
        )
        .with_for_update()
    )
    if held is None:
        raise DirectoryLeaseLostError("Directory sync lease was lost")


def _connection_in_account(
    db: Session, *, connection_id: Any, account_id: Any
) -> AccountSsoConnection:
    """Return the account's connection.

    Raises:
        CrossAccountReferenceError: The connection is not the account's.
    """
    connection = db.execute(
        select(AccountSsoConnection).where(
            AccountSsoConnection.id == connection_id,
            AccountSsoConnection.account_id == account_id,
        )
    ).scalar_one_or_none()
    if connection is None:
        raise CrossAccountReferenceError("connection_id")
    return connection


class CRUDSsoDirectorySync(_ThroughConnection, _AccountScopedCRUD[SsoDirectorySync]):
    """One directory sync per connection: settings, lease, outcome, preview."""

    def get_for_connection(
        self, db: Session, *, connection_id: Any, account_id: Any
    ) -> Optional[SsoDirectorySync]:
        """Return the sync of the account's connection, if one is configured."""
        return db.execute(
            select(SsoDirectorySync)
            .join(
                AccountSsoConnection,
                AccountSsoConnection.id == SsoDirectorySync.connection_id,
            )
            .where(
                SsoDirectorySync.connection_id == connection_id,
                AccountSsoConnection.account_id == account_id,
            )
        ).scalar_one_or_none()

    def upsert_config(
        self,
        db: Session,
        *,
        connection_id: Any,
        account_id: Any,
        fields: Mapping[str, Any],
    ) -> SsoDirectorySync:
        """Create or change the settings atomically; the caller commits.

        A single ``INSERT ... ON CONFLICT`` so two concurrent first writes
        cannot both insert. Lease, result and preview are left as they are.

        Args:
            db: Database session.
            connection_id: Connection to configure.
            account_id: Account the caller administers.
            fields: Values for keys in ``DIRECTORY_CONFIG_FIELDS``.

        Returns:
            The stored row.

        Raises:
            CrossAccountReferenceError: The connection, or the credential, is
                not the account's, or the secret is not a directory credential.
            ValueError: ``fields`` names something that is not a setting.
            IntegrityError: A value is outside its allowed range.
        """
        unknown = set(fields) - DIRECTORY_CONFIG_FIELDS
        if unknown:
            raise ValueError(f"Not a directory setting: {', '.join(sorted(unknown))}")
        _connection_in_account(db, connection_id=connection_id, account_id=account_id)
        secret_id = fields.get("credential_ref_id")
        if secret_id is not None:
            secret = db.get(SecretReference, secret_id)
            if (
                secret is None
                or str(secret.account_id) != str(account_id)
                or secret.secret_kind != SSO_DIRECTORY_SECRET_KIND
            ):
                raise CrossAccountReferenceError("credential_ref_id")
        db.execute(
            insert(SsoDirectorySync)
            .values(id=uuid.uuid4(), connection_id=connection_id, **fields)
            .on_conflict_do_update(
                constraint="uq_sso_directory_sync_connection",
                set_={**fields, "updated_at": func.now()},
            )
        )
        row = self.get_for_connection(
            db, connection_id=connection_id, account_id=account_id
        )
        if row is None:  # pragma: no cover - the upsert just wrote it
            raise RuntimeError("Directory sync upsert returned no row")
        db.refresh(row)
        return row

    def remove_config(
        self, db: Session, *, connection_id: Any, account_id: Any
    ) -> Optional[SsoDirectorySync]:
        """Delete the sync and its member states; the caller commits.

        Grants with source ``directory`` and the stored credential are not
        touched here. The returned row still carries ``credential_ref_id``.

        Returns:
            The removed row, or ``None`` when nothing was configured.
        """
        row = self.get_for_connection(
            db, connection_id=connection_id, account_id=account_id
        )
        if row is None:
            return None
        for member in db.scalars(
            select(SsoDirectoryMember).where(
                SsoDirectoryMember.connection_id == row.connection_id
            )
        ):
            db.delete(member)
        db.delete(row)
        db.flush()
        return row

    # --- scheduling ---------------------------------------------------------

    def list_due(
        self, db: Session, *, now: Optional[datetime] = None, limit: int = 50
    ) -> list[uuid.UUID]:
        """Ids of enabled, unleased syncs that are due, across all accounts.

        For the background scheduler only. Another replica may take a listed
        row first, so ``take_lease`` decides who runs it.
        """
        now = now or utc_now()
        return list(
            db.scalars(
                select(SsoDirectorySync.id)
                .where(*self._due(now))
                .order_by(SsoDirectorySync.next_run_at)
                .limit(limit)
            )
        )

    @staticmethod
    def _due(now: datetime) -> tuple[Any, ...]:
        """Conditions under which a pass may start."""
        return (
            SsoDirectorySync.enabled.is_(True),
            SsoDirectorySync.next_run_at <= now,
            or_(
                SsoDirectorySync.lease_expires_at.is_(None),
                SsoDirectorySync.lease_expires_at < now,
            ),
        )

    def take_lease(
        self,
        db: Session,
        *,
        sync_id: Any,
        lease_seconds: int,
        now: Optional[datetime] = None,
    ) -> Optional[SsoDirectorySync]:
        """Claim one due sync with a single ``UPDATE``; the caller commits.

        Args:
            db: Database session.
            sync_id: Sync to run.
            lease_seconds: How long the pass may take before another replica
                may start one; longer than the pass's own deadline.
            now: Current naive UTC time.

        Returns:
            The leased row, or ``None`` when it is disabled, not due or leased.
        """
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        now = now or utc_now()
        return db.scalar(
            update(SsoDirectorySync)
            .where(SsoDirectorySync.id == sync_id, *self._due(now))
            .values(
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                last_attempt_at=now,
            )
            .returning(SsoDirectorySync)
            .execution_options(populate_existing=True, synchronize_session=False)
        )

    def _write_leased(
        self, db: Session, *, sync_id: Any, lease: datetime, values: dict[str, Any]
    ) -> bool:
        """Update a row only while ``lease`` is still the current lease."""
        row = db.scalar(
            update(SsoDirectorySync)
            .where(
                SsoDirectorySync.id == sync_id,
                SsoDirectorySync.lease_expires_at == lease,
            )
            .values(**values)
            .returning(SsoDirectorySync)
            .execution_options(populate_existing=True, synchronize_session=False)
        )
        return row is not None

    def release_lease(
        self,
        db: Session,
        *,
        sync_id: Any,
        lease: datetime,
        next_run_at: Optional[datetime] = None,
    ) -> bool:
        """End a pass without recording an outcome; the caller commits.

        Args:
            db: Database session.
            sync_id: Leased sync.
            lease: ``lease_expires_at`` returned by ``take_lease``.
            next_run_at: New due time; unchanged when omitted.

        Returns:
            Whether the lease was still held.
        """
        values: dict[str, Any] = {"lease_expires_at": None}
        if next_run_at is not None:
            values["next_run_at"] = next_run_at
        return self._write_leased(db, sync_id=sync_id, lease=lease, values=values)

    def finish_success(
        self,
        db: Session,
        *,
        sync_id: Any,
        lease: datetime,
        next_run_at: datetime,
        result: Mapping[str, int],
        now: Optional[datetime] = None,
    ) -> bool:
        """Store a good pass's counts and release its lease; the caller commits.

        Returns:
            Whether the lease was still held; nothing is stored otherwise.
        """
        return self._write_leased(
            db,
            sync_id=sync_id,
            lease=lease,
            values={
                "lease_expires_at": None,
                "next_run_at": next_run_at,
                "last_success_at": now or utc_now(),
                "last_error_code": None,
                "consecutive_failures": 0,
                "last_result": dict(result),
            },
        )

    def finish_failure(
        self,
        db: Session,
        *,
        sync_id: Any,
        lease: datetime,
        next_run_at: datetime,
        error_code: str,
    ) -> bool:
        """Store a failed pass's code and release its lease; the caller commits.

        The last good counts and ``last_success_at`` are kept.

        Returns:
            Whether the lease was still held; nothing is stored otherwise.
        """
        return self._write_leased(
            db,
            sync_id=sync_id,
            lease=lease,
            values={
                "lease_expires_at": None,
                "next_run_at": next_run_at,
                "last_error_code": error_code,
                "consecutive_failures": SsoDirectorySync.consecutive_failures + 1,
            },
        )

    def request_run(
        self,
        db: Session,
        *,
        connection_id: Any,
        account_id: Any,
        min_interval_seconds: int = 60,
        now: Optional[datetime] = None,
    ) -> bool:
        """Make the account's sync due now; the caller commits.

        Returns:
            ``False`` when it is missing, disabled, running, or was attempted
            less than ``min_interval_seconds`` ago.
        """
        now = now or utc_now()
        row = self.get_for_connection(
            db, connection_id=connection_id, account_id=account_id
        )
        if row is None:
            return False
        updated = db.scalar(
            update(SsoDirectorySync)
            .where(
                SsoDirectorySync.id == row.id,
                SsoDirectorySync.enabled.is_(True),
                or_(
                    SsoDirectorySync.lease_expires_at.is_(None),
                    SsoDirectorySync.lease_expires_at < now,
                ),
                or_(
                    SsoDirectorySync.last_attempt_at.is_(None),
                    SsoDirectorySync.last_attempt_at
                    <= now - timedelta(seconds=min_interval_seconds),
                ),
            )
            .values(next_run_at=func.least(SsoDirectorySync.next_run_at, now))
            .returning(SsoDirectorySync)
            .execution_options(populate_existing=True, synchronize_session=False)
        )
        return updated is not None

    # --- plan, hold and staleness ---------------------------------------------

    def store_preview(
        self,
        db: Session,
        *,
        sync_id: Any,
        lease: datetime,
        counts: Mapping[str, int],
        rows: Sequence[Mapping[str, Any]],
        now: Optional[datetime] = None,
    ) -> bool:
        """Replace the stored plan summary; the caller commits.

        For display only: at most ``MAX_PREVIEW_ROWS`` rows are kept, so a
        plan must be computed again before it is applied.

        Args:
            db: Database session.
            sync_id: Leased sync.
            lease: ``lease_expires_at`` returned by ``take_lease``.
            counts: Totals over the whole plan.
            rows: JSON-serialisable rows, in display order.
            now: Current naive UTC time.

        Returns:
            Whether the lease was still held; nothing is stored otherwise.
        """
        return self._write_leased(
            db,
            sync_id=sync_id,
            lease=lease,
            values={
                "preview": {
                    "counts": dict(counts),
                    "rows": [dict(row) for row in rows[:MAX_PREVIEW_ROWS]],
                    "rows_total": len(rows),
                },
                "preview_at": now or utc_now(),
            },
        )

    def set_hold(
        self, db: Session, *, sync_id: Any, lease: datetime, reason: Optional[str]
    ) -> bool:
        """Hold the pass's plan for ``reason``, or clear it; caller commits.

        Returns:
            Whether the lease was still held; nothing is stored otherwise.
        """
        return self._write_leased(
            db, sync_id=sync_id, lease=lease, values={"hold_reason": reason}
        )

    def release_hold(self, db: Session, *, connection_id: Any, account_id: Any) -> bool:
        """Clear a hold on an admin's request; the caller commits.

        Returns:
            Whether the account's sync was on hold.
        """
        row = self.get_for_connection(
            db, connection_id=connection_id, account_id=account_id
        )
        if row is None:
            return False
        released = db.scalar(
            update(SsoDirectorySync)
            .where(
                SsoDirectorySync.id == row.id,
                SsoDirectorySync.hold_reason.is_not(None),
            )
            .values(hold_reason=None)
            .returning(SsoDirectorySync)
            .execution_options(populate_existing=True, synchronize_session=False)
        )
        return released is not None

    def set_stale_applied(
        self, db: Session, *, sync_id: Any, lease: datetime, at: Optional[datetime]
    ) -> bool:
        """Record when the pass acted on the stale window, or clear it.

        Returns:
            Whether the lease was still held; nothing is stored otherwise.
        """
        return self._write_leased(
            db, sync_id=sync_id, lease=lease, values={"stale_applied_at": at}
        )


class CRUDSsoDirectoryMember(
    _ThroughConnection, _AccountScopedCRUD[SsoDirectoryMember]
):
    """What the directory last said about each member of the account."""

    def list_for_connection(
        self,
        db: Session,
        *,
        connection_id: Any,
        account_id: Any,
        state: Optional[str] = None,
    ) -> list[SsoDirectoryMember]:
        """List a connection's member states; empty for another account."""
        query = (
            select(SsoDirectoryMember)
            .join(
                AccountSsoConnection,
                AccountSsoConnection.id == SsoDirectoryMember.connection_id,
            )
            .where(
                SsoDirectoryMember.connection_id == connection_id,
                AccountSsoConnection.account_id == account_id,
            )
            .order_by(SsoDirectoryMember.user_id)
        )
        if state is not None:
            query = query.where(SsoDirectoryMember.state == state)
        return list(db.scalars(query))

    def get_for_user(
        self, db: Session, *, connection_id: Any, account_id: Any, user_id: Any
    ) -> Optional[SsoDirectoryMember]:
        """Return one member's state on the account's connection."""
        return db.execute(
            select(SsoDirectoryMember)
            .join(
                AccountSsoConnection,
                AccountSsoConnection.id == SsoDirectoryMember.connection_id,
            )
            .where(
                SsoDirectoryMember.connection_id == connection_id,
                SsoDirectoryMember.user_id == user_id,
                AccountSsoConnection.account_id == account_id,
            )
        ).scalar_one_or_none()

    def upsert_state(
        self,
        db: Session,
        *,
        connection_id: Any,
        account_id: Any,
        user_id: Any,
        state: str,
        lease: Optional[datetime],
        external_id: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> tuple[SsoDirectoryMember, bool]:
        """Record what the directory says about one member; the caller commits.

        ``state_changed_at`` moves only when ``state`` differs from the stored
        value, ``last_seen_at`` only when the directory returned the person
        (any state but ``unmatched``). A known ``external_id`` is kept when
        none is given. ``lease`` has no default: a pass gives its lease, a
        write outside a pass (such as a sign-in) states ``None``.

        Returns:
            The row, and whether it is new or its state changed.

        Raises:
            CrossAccountReferenceError: The connection or the member is not
                the account's.
            DirectoryLeaseLostError: The pass no longer holds its lease.
            ValueError: ``state`` is not a known state.
        """
        if state not in SSO_DIRECTORY_MEMBER_STATES:
            raise ValueError(f"Unknown directory state: {state}")
        _require_lease(db, connection_id=connection_id, lease=lease)
        _connection_in_account(db, connection_id=connection_id, account_id=account_id)
        if (
            db.scalar(
                select(User.id).where(User.id == user_id, User.account_id == account_id)
            )
            is None
        ):
            raise CrossAccountReferenceError("user_id")
        now = now or utc_now()
        seen = None if state == "unmatched" else now
        created = db.scalar(
            insert(SsoDirectoryMember)
            .values(
                id=uuid.uuid4(),
                connection_id=connection_id,
                user_id=user_id,
                external_id=external_id,
                state=state,
                state_changed_at=now,
                last_seen_at=seen,
            )
            .on_conflict_do_nothing(constraint="uq_sso_directory_member_user")
            .returning(SsoDirectoryMember)
        )
        if created is not None:
            return created, True
        row = db.execute(
            select(SsoDirectoryMember)
            .where(
                SsoDirectoryMember.connection_id == connection_id,
                SsoDirectoryMember.user_id == user_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        changed = row.state != state
        if changed:
            row.state = state
            row.state_changed_at = now
        if external_id is not None:
            row.external_id = external_id
        if seen is not None:
            row.last_seen_at = seen
        db.flush()
        return row, changed

    def set_offboarded(
        self,
        db: Session,
        *,
        member: SsoDirectoryMember,
        at: Optional[datetime],
        lease: Optional[datetime],
    ) -> SsoDirectoryMember:
        """Record that the sync ended this member's access, or clear it.

        Raises:
            DirectoryLeaseLostError: The pass no longer holds its lease.
        """
        _require_lease(db, connection_id=member.connection_id, lease=lease)
        member.offboarded_at = at
        db.flush()
        return member
