"""CRUD for seats whose Claude organization plugin could not run (#2872)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models

from .base import CRUDBase

Failure = models.ClaudeOrgPluginInstallFailure

#: How long a report counts. Older rows are deleted on the next report.
WINDOW = timedelta(days=7)
#: Seats kept per connection. The host reference is chosen by the client and
#: the enrollment key is readable by every member, so a new seat beyond this
#: is not stored (known seats are still refreshed).
MAX_SEATS_PER_CONNECTION = 5000


@dataclass(frozen=True)
class FailureSummary:
    """Seats of one connection whose plugin was missing, by reason.

    Attributes:
        read_only: Seats whose plugins directory cannot be written.
        not_installed: Seats where a session started before the plugin was
            installed.
        last_seen_at: The latest report of either kind.
    """

    read_only: int
    not_installed: int
    last_seen_at: Optional[datetime]


class CRUDClaudeOrgPluginInstall(CRUDBase[Failure]):
    """Reads and writes of ``claude_org_plugin_install_failure`` rows."""

    def record(
        self,
        db: Session,
        *,
        account_id: Any,
        connection_id: Any,
        host_ref: str,
        reason: str,
        claude_code_version: Optional[str],
        now: datetime,
    ) -> bool:
        """Insert or refresh the row of one seat (not committed).

        Rows of the connection last seen before :data:`WINDOW` are deleted
        first, so ephemeral containers do not grow the table for good.

        Args:
            db: Database session.
            account_id: Owning account.
            connection_id: The connection the enrollment key belongs to.
            host_ref: Anonymous host reference.
            reason: ``read_only`` or ``not_installed``.
            claude_code_version: Version the seat reported, if any.
            now: Report time.

        Returns:
            False when the seat is new and the connection already holds
            :data:`MAX_SEATS_PER_CONNECTION` seats, so nothing was stored.
        """
        db.execute(
            delete(Failure).where(
                Failure.connection_id == connection_id,
                Failure.last_seen_at < now - WINDOW,
            )
        )
        known = db.scalar(
            select(Failure.id).where(
                Failure.connection_id == connection_id,
                Failure.host_ref == host_ref,
            )
        )
        if known is None:
            seats = db.scalar(
                select(func.count())
                .select_from(Failure)
                .where(Failure.connection_id == connection_id)
            )
            if (seats or 0) >= MAX_SEATS_PER_CONNECTION:
                return False
        statement = insert(Failure).values(
            account_id=account_id,
            connection_id=connection_id,
            host_ref=host_ref,
            reason=reason,
            claude_code_version=claude_code_version,
            report_count=1,
            first_seen_at=now,
            last_seen_at=now,
        )
        db.execute(
            statement.on_conflict_do_update(
                constraint="uq_claude_org_plugin_install_host",
                set_={
                    "reason": statement.excluded.reason,
                    "claude_code_version": statement.excluded.claude_code_version,
                    "last_seen_at": statement.excluded.last_seen_at,
                    "report_count": Failure.report_count + 1,
                },
            )
        )
        return True

    def clear_not_installed(
        self, db: Session, *, connection_id: Any, before: datetime
    ) -> int:
        """Drop ``not_installed`` rows of a connection after a seat enrolled.

        ``not_installed`` is the first session of a seat, before Claude Code
        installed the plugin; the next session claims a device. The report
        and the claim carry unrelated anonymous refs, so the claim clears
        every pending ``not_installed`` row of the connection: a seat that
        is still without the plugin reports again at its next session start.
        ``read_only`` rows are kept, since that condition does not resolve
        itself. Not committed.

        Args:
            db: Database session.
            connection_id: The connection a device just claimed on.
            before: Only rows last seen at or before this are deleted.

        Returns:
            Rows deleted.
        """
        result = db.execute(
            delete(Failure).where(
                Failure.connection_id == connection_id,
                Failure.reason == "not_installed",
                Failure.last_seen_at <= before,
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    def summaries(
        self,
        db: Session,
        *,
        account_id: Any,
        connection_ids: list[Any],
        since: datetime,
    ) -> dict[str, FailureSummary]:
        """Seats per connection reported since a time, by reason.

        Args:
            db: Database session.
            account_id: Owning account.
            connection_ids: Connections to summarize.
            since: Ignore rows last seen before this.

        Returns:
            Summaries keyed by connection id (string); connections without
            reports are absent.
        """
        if not connection_ids:
            return {}
        rows = db.execute(
            select(
                Failure.connection_id,
                Failure.reason,
                func.count(),
                func.max(Failure.last_seen_at),
            )
            .where(
                Failure.account_id == account_id,
                Failure.connection_id.in_(connection_ids),
                Failure.last_seen_at >= since,
            )
            .group_by(Failure.connection_id, Failure.reason)
        ).all()
        counts: dict[str, dict[str, Any]] = {}
        for connection_id, reason, count, latest in rows:
            entry = counts.setdefault(
                str(connection_id),
                {"read_only": 0, "not_installed": 0, "last": None},
            )
            entry[reason] = int(count)
            if entry["last"] is None or latest > entry["last"]:
                entry["last"] = latest
        return {
            key: FailureSummary(
                read_only=value["read_only"],
                not_installed=value["not_installed"],
                last_seen_at=value["last"],
            )
            for key, value in counts.items()
        }
