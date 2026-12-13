"""CRUD for devices enrolled through a Claude organization (issue #2864).

Rows only: the credentials that point at a row (``api_key_id``) are minted
and retired by :mod:`preloop.services.claude_org_devices`, which calls this
module and ``crud_api_key``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models import models

from .base import CRUDBase

ClaudeOrgDevice = models.ClaudeOrgDevice

#: A device asked to offboard that never confirms is forced after this long.
OFFBOARD_FORCE_AFTER = timedelta(days=30)

#: Rows in these bootstrap states no longer count against a cap.
_RETIRED = ("offboarded",)
#: Bootstrap reason for devices offboarded because their connection was
#: disabled or deleted; a claim on the re-enabled connection starts over.
OFFBOARD_CONNECTION_RETIRED = "connection_retired"


class CRUDClaudeOrgDevice(CRUDBase[ClaudeOrgDevice]):
    """Reads and writes of ``claude_org_device`` rows."""

    def get_by_unique(
        self,
        db: Session,
        *,
        connection_id: Any,
        plugin_device_ref: str,
        user_ref: str,
        for_update: bool = False,
    ) -> Optional[ClaudeOrgDevice]:
        """Return the row for one (connection, device, OS user).

        Args:
            db: Database session.
            connection_id: Connection id.
            plugin_device_ref: Plugin device reference (hex).
            user_ref: OS user reference (hex).
            for_update: Lock the row for the rest of the transaction.

        Returns:
            The device, or ``None``.
        """
        query = select(ClaudeOrgDevice).where(
            ClaudeOrgDevice.connection_id == connection_id,
            ClaudeOrgDevice.plugin_device_ref == plugin_device_ref,
            ClaudeOrgDevice.user_ref == user_ref,
        )
        if for_update:
            query = query.with_for_update()
        return db.execute(query).scalar_one_or_none()

    def get_in_connection(
        self,
        db: Session,
        *,
        device_id: Any,
        connection_id: Any,
        for_update: bool = False,
    ) -> Optional[ClaudeOrgDevice]:
        """Return one device when it belongs to ``connection_id``.

        Args:
            db: Database session.
            device_id: Device id.
            connection_id: Connection id.
            for_update: Lock the row for the rest of the transaction.

        Returns:
            The device, or ``None``.
        """
        query = select(ClaudeOrgDevice).where(
            ClaudeOrgDevice.id == device_id,
            ClaudeOrgDevice.connection_id == connection_id,
        )
        if for_update:
            query = query.with_for_update()
        return db.execute(query).scalar_one_or_none()

    def get_by_api_key(
        self, db: Session, *, api_key_id: Any, for_update: bool = False
    ) -> Optional[ClaudeOrgDevice]:
        """Return the device whose current token is ``api_key_id``.

        Args:
            db: Database session.
            api_key_id: Device token id.
            for_update: Serialize device writes, including the reporter handoff.

        Returns:
            The device, or ``None`` (a replaced token matches nothing).
        """
        query = select(ClaudeOrgDevice).where(ClaudeOrgDevice.api_key_id == api_key_id)
        if for_update:
            query = query.with_for_update()
        return db.execute(query).scalar_one_or_none()

    def capacity_counts(
        self, db: Session, *, account_id: Any, connection_id: Any
    ) -> tuple[int, int]:
        """Return active and email-less active counts in one snapshot."""
        active, unidentified = db.execute(
            select(
                func.count(),
                func.count().filter(ClaudeOrgDevice.seat_email.is_(None)),
            ).where(
                ClaudeOrgDevice.account_id == account_id,
                ClaudeOrgDevice.connection_id == connection_id,
                ClaudeOrgDevice.bootstrap_state.not_in(_RETIRED),
            )
        ).one()
        return int(active), int(unidentified)

    def count_active(
        self,
        db: Session,
        *,
        connection_id: Any,
        seat_email: Optional[str] = None,
        exclude_id: Any = None,
    ) -> int:
        """Count devices that hold a place under the caps.

        Args:
            db: Database session.
            connection_id: Connection id.
            seat_email: Count only this seat (case-insensitive) when given.
            exclude_id: A row not to count (the one being claimed again).

        Returns:
            Devices not yet offboarded.
        """
        query = select(func.count(ClaudeOrgDevice.id)).where(
            ClaudeOrgDevice.connection_id == connection_id,
            ClaudeOrgDevice.bootstrap_state.not_in(_RETIRED),
        )
        if seat_email is not None:
            query = query.where(
                func.lower(ClaudeOrgDevice.seat_email) == seat_email.lower()
            )
        if exclude_id is not None:
            query = query.where(ClaudeOrgDevice.id != exclude_id)
        return int(db.execute(query).scalar_one())

    def verified_block_fingerprints(self, db: Session, *, account_id: Any) -> set[str]:
        """Linked workstations with verified org identity and a reported block."""
        connection = models.ClaudeOrgConnection
        return set(
            db.scalars(
                select(ClaudeOrgDevice.workstation_fingerprint)
                .join(connection, connection.id == ClaudeOrgDevice.connection_id)
                .where(
                    connection.account_id == account_id,
                    connection.enabled.is_(True),
                    ClaudeOrgDevice.account_id == account_id,
                    ClaudeOrgDevice.identity_state == "verified",
                    ClaudeOrgDevice.bootstrap_state != "offboarded",
                    ClaudeOrgDevice.workstation_fingerprint.is_not(None),
                    ClaudeOrgDevice.last_report_at.is_not(None),
                    ClaudeOrgDevice.policy_revision.is_not(None),
                )
            )
        )

    def bootstrap_counts(self, db: Session, *, connection_id: Any) -> dict[str, int]:
        """Count devices in each bootstrap state across all pages."""
        states = db.execute(
            select(ClaudeOrgDevice.bootstrap_state, func.count())
            .where(ClaudeOrgDevice.connection_id == connection_id)
            .group_by(ClaudeOrgDevice.bootstrap_state)
        )
        return {state: count for state, count in states}

    def revision_counts(
        self, db: Session, *, connection_id: Any, revision: str
    ) -> dict[str, int]:
        """Count live devices by whether they report a block revision.

        Rejected and offboarded devices are left out.

        Args:
            db: Database session.
            connection_id: Connection id.
            revision: The current composed block revision.

        Returns:
            ``current``, ``older`` and ``unknown`` (no revision reported yet).
        """
        rows = db.execute(
            select(ClaudeOrgDevice.policy_revision, func.count(ClaudeOrgDevice.id))
            .where(
                ClaudeOrgDevice.connection_id == connection_id,
                ClaudeOrgDevice.bootstrap_state.not_in(_RETIRED),
                ClaudeOrgDevice.identity_state != "rejected",
            )
            .group_by(ClaudeOrgDevice.policy_revision)
        ).all()
        counts = {"current": 0, "older": 0, "unknown": 0}
        for value, count in rows:
            if value is None:
                counts["unknown"] += int(count)
            elif value == revision:
                counts["current"] += int(count)
            else:
                counts["older"] += int(count)
        return counts

    def record_claim(
        self,
        db: Session,
        *,
        device: Optional[ClaudeOrgDevice],
        account_id: Any,
        connection_id: Any,
        plugin_device_ref: str,
        user_ref: str,
        fields: dict[str, Any],
        now: datetime,
    ) -> ClaudeOrgDevice:
        """Create the row, or refresh it on a repeated claim.

        A repeated claim keeps the identity state (a claim never upgrades
        or clears it) and the first-seen time.

        Args:
            db: Database session.
            device: The existing row for the unique key, if any.
            account_id: Owning account.
            connection_id: Connection id.
            plugin_device_ref: Plugin device reference.
            user_ref: OS user reference.
            fields: ``seat_email``, ``member_user_id``, ``os``, ``arch``,
                ``plugin_version``, ``last_session_id``.
            now: Current time.

        Returns:
            The flushed row.
        """
        if device is None:
            device = ClaudeOrgDevice(
                account_id=account_id,
                connection_id=connection_id,
                plugin_device_ref=plugin_device_ref,
                user_ref=user_ref,
                identity_state="claimed",
                bootstrap_state="none",
                first_seen_at=now,
            )
        for key in (
            "seat_email",
            "member_user_id",
            "os",
            "arch",
            "plugin_version",
            "last_session_id",
            "enrollment_hostname",
            "enrollment_os_user",
        ):
            if key in fields:
                setattr(device, key, fields[key])
        device.last_seen_at = now
        if device.bootstrap_state == "offboarded" or (
            device.bootstrap_state == "offboarding"
            and device.bootstrap_reason == OFFBOARD_CONNECTION_RETIRED
        ):
            # A device an admin offboarded that claims again starts over, as
            # does one whose connection was disabled and is enabled again. An
            # admin's pending offboard still stands.
            device.bootstrap_state = "none"
            device.bootstrap_reason = None
            device.offboard_requested_at = None
        db.add(device)
        db.flush()
        return device

    def mark_verified(
        self,
        db: Session,
        *,
        device: ClaudeOrgDevice,
        via: str,
        now: datetime,
        member_user_id: Any = None,
    ) -> ClaudeOrgDevice:
        """Move a device to ``verified``; the one place that does.

        Args:
            db: Database session.
            device: Device to verify.
            via: ``gateway`` or ``admin``.
            now: Current time.
            member_user_id: Member looked up again at verification time.

        Returns:
            The flushed row.

        Raises:
            ValueError: ``via`` is not a known path.
        """
        if via not in ("gateway", "admin"):
            raise ValueError(f"unknown verification path: {via}")
        device.identity_state = "verified"
        device.verified_via = via
        device.verified_at = now
        device.member_user_id = member_user_id
        db.add(device)
        db.flush()
        return device

    def mark_rejected(self, db: Session, *, device: ClaudeOrgDevice) -> ClaudeOrgDevice:
        """Set ``rejected`` and drop the token reference.

        Args:
            db: Database session.
            device: Device to reject.

        Returns:
            The flushed row.
        """
        from .claude_org_seat import clear_rejected_owner, credit_runner

        clear_rejected_owner(db, device)
        device.member_user_id = None
        device.identity_state = "rejected"
        device.verified_via = None
        device.verified_at = None
        device.api_key_id = None
        db.add(device)
        # The runner goes back to the connecting admin with the claim.
        credit_runner(db, device)
        db.flush()
        return device

    @staticmethod
    def can_request_offboard(device: ClaudeOrgDevice, *, reason: Optional[str]) -> bool:
        """Check whether an offboard request would change the device.

        Args:
            device: Device to offboard.
            reason: Bootstrap reason (``None`` for an explicit admin request).

        Returns:
            Whether the device can start offboarding or the admin can take over
            an offboard started by connection retirement.
        """
        if device.bootstrap_state == "offboarding":
            return (
                reason is None
                and device.bootstrap_reason == OFFBOARD_CONNECTION_RETIRED
            )
        return device.bootstrap_state != "offboarded"

    def request_offboard(
        self,
        db: Session,
        *,
        devices: list[ClaudeOrgDevice],
        now: datetime,
        reason: Optional[str] = None,
    ) -> int:
        """Ask devices to remove themselves at their next contact.

        Args:
            db: Database session.
            devices: Devices to offboard; already offboarded ones are skipped.
            now: Current time.
            reason: Why, stored as ``bootstrap_reason`` (``None`` for an admin).

        Returns:
            How many rows changed.
        """
        changed = 0
        for device in devices:
            if not self.can_request_offboard(device, reason=reason):
                continue
            if device.bootstrap_state != "offboarding":
                device.bootstrap_state = "offboarding"
                device.offboard_requested_at = now
            device.bootstrap_reason = reason
            db.add(device)
            changed += 1
        db.flush()
        return changed

    def complete_offboard(
        self, db: Session, *, device: ClaudeOrgDevice
    ) -> ClaudeOrgDevice:
        """Record the device as offboarded and drop its credentials.

        Args:
            db: Database session.
            device: Device that confirmed, or whose 30 days ran out.

        Returns:
            The flushed row.
        """
        device.bootstrap_state = "offboarded"
        device.api_key_id = None
        device.runner_id = None
        db.add(device)
        db.flush()
        return device

    def stale_offboarding(
        self, db: Session, *, connection_id: Any, now: datetime
    ) -> list[ClaudeOrgDevice]:
        """Devices asked to offboard more than 30 days ago.

        Args:
            db: Database session.
            connection_id: Connection id.
            now: Current time.

        Returns:
            Rows to force to ``offboarded``.
        """
        return list(
            db.execute(
                select(ClaudeOrgDevice).where(
                    ClaudeOrgDevice.connection_id == connection_id,
                    ClaudeOrgDevice.bootstrap_state == "offboarding",
                    ClaudeOrgDevice.offboard_requested_at <= now - OFFBOARD_FORCE_AFTER,
                )
            ).scalars()
        )

    def list_for_connection(
        self,
        db: Session,
        *,
        connection_id: Any,
        identity_state: Optional[str] = None,
        bootstrap_state: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[ClaudeOrgDevice], int]:
        """One page of a connection's devices, most recently seen first.

        Args:
            db: Database session.
            connection_id: Connection id.
            identity_state: Filter on identity state.
            bootstrap_state: Filter on bootstrap state.
            limit: Page size.
            offset: Rows to skip.

        Returns:
            The page and the total matching count.
        """
        where = [ClaudeOrgDevice.connection_id == connection_id]
        if identity_state is not None:
            where.append(ClaudeOrgDevice.identity_state == identity_state)
        if bootstrap_state is not None:
            where.append(ClaudeOrgDevice.bootstrap_state == bootstrap_state)
        total = int(
            db.execute(
                select(func.count(ClaudeOrgDevice.id)).where(*where)
            ).scalar_one()
        )
        rows = list(
            db.execute(
                select(ClaudeOrgDevice)
                .where(*where)
                .order_by(ClaudeOrgDevice.last_seen_at.desc(), ClaudeOrgDevice.id)
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
        return rows, total

    def all_for_connection(
        self, db: Session, *, connection_id: Any, for_update: bool = False
    ) -> list[ClaudeOrgDevice]:
        """Return every device of a connection.

        Args:
            db: Database session.
            connection_id: Connection id.
            for_update: Lock the rows for the rest of the transaction.

        Returns:
            All rows.
        """
        query = select(ClaudeOrgDevice).where(
            ClaudeOrgDevice.connection_id == connection_id
        )
        if for_update:
            query = query.order_by(ClaudeOrgDevice.id).with_for_update()
        return list(db.execute(query).scalars())

    def find_claimed_by_session(
        self, db: Session, *, connection_id: Any, session_id: str
    ) -> list[ClaudeOrgDevice]:
        """Claimed devices whose last session is ``session_id``.

        One indexed query on ``(connection_id, last_session_id)``.

        Args:
            db: Database session.
            connection_id: Connection id.
            session_id: Claude Code session id from the gateway request.

        Returns:
            Matching ``claimed`` rows (normally zero or one).
        """
        return list(
            db.execute(
                select(ClaudeOrgDevice).where(
                    ClaudeOrgDevice.connection_id == connection_id,
                    ClaudeOrgDevice.last_session_id == session_id,
                    ClaudeOrgDevice.identity_state == "claimed",
                )
            ).scalars()
        )

    def touch(
        self,
        db: Session,
        *,
        device: ClaudeOrgDevice,
        now: datetime,
        fields: Optional[dict[str, Any]] = None,
    ) -> ClaudeOrgDevice:
        """Record contact from the device and apply reported fields.

        Args:
            db: Database session.
            device: Device row.
            now: Current time.
            fields: Columns to set (only known device columns are applied).

        Returns:
            The flushed row.
        """
        for key, value in (fields or {}).items():
            if key in _TOUCHABLE:
                setattr(device, key, value)
        device.last_seen_at = now
        db.add(device)
        db.flush()
        return device


#: Columns a device contact may set through :meth:`CRUDClaudeOrgDevice.touch`.
_TOUCHABLE = frozenset(
    {
        "bootstrap_state",
        "bootstrap_reason",
        "cli_version",
        "plugin_version",
        "policy_revision",
        "last_session_id",
        "last_report_at",
        "stateless",
        "bootstrap_changed_at",
        "decision_revision",
        "os",
        "arch",
    }
)
