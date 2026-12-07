"""CRUD for extension load evidence from Claude Code telemetry (issue #2869).

Rows are written only by the OTLP receiver, one upsert per (seat,
extension) per batch, and read by the extension inventory API as a
"loaded in the last 90 days" signal and for extensions that only telemetry
has seen.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional, cast

from sqlalchemy import Table, and_, case, delete, func, literal, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models

ExtensionLoadEvidence = models.ExtensionLoadEvidence

#: Evidence older than this, by ``last_loaded_at``, is purged and not shown.
EVIDENCE_RETENTION = timedelta(days=90)
#: Extension id stored when Claude Code withheld the name.
REDACTED_ID = "redacted"

ExtensionKey = tuple[str, str, str]


@dataclass(frozen=True)
class EvidenceLoad:
    """One (seat, extension) load folded from a batch of events.

    Attributes:
        seat_email: Lowercased seat email, or ``None``.
        agent_kind: Agent kind, ``claude_code``.
        extension_kind: ``plugin``, ``skill``, ``hook`` or ``mcp_server``.
        extension_id: Extension id or :data:`REDACTED_ID`.
        version: Reported version.
        scope: Reported scope.
        first_loaded_at: Earliest load in the batch.
        last_loaded_at: Latest load in the batch.
        session_id: Session of the latest newly counted load, else of the
            latest load.
        new_sessions: Sessions in the batch not counted before.
    """

    seat_email: Optional[str]
    agent_kind: str
    extension_kind: str
    extension_id: str
    version: Optional[str]
    scope: Optional[str]
    first_loaded_at: datetime
    last_loaded_at: datetime
    session_id: Optional[str]
    new_sessions: int


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class CRUDExtensionLoadEvidence:
    """Reads and writes of ``extension_load_evidence``."""

    def upsert_many(
        self,
        db: Session,
        *,
        account_id: Any,
        connection_id: Any,
        loads: Iterable[EvidenceLoad],
    ) -> int:
        """Insert or fold loads into their rows. Caller commits.

        ``session_count`` grows by the sessions not counted before
        (``new_sessions``), less one when the latest of them is already the
        row's ``last_session_id``, so a re-sent batch changes nothing.

        Args:
            db: Database session.
            account_id: Owning account.
            connection_id: Connection of the ingest key, or ``None``.
            loads: Loads, at most one per (seat, extension).

        Returns:
            Rows inserted or updated.
        """
        table = cast(Table, ExtensionLoadEvidence.__table__)
        written = 0
        for load in loads:
            stmt = insert(table).values(
                id=models.ExtensionLoadEvidence.generate_id(),
                account_id=account_id,
                connection_id=connection_id,
                seat_email=load.seat_email,
                agent_kind=load.agent_kind,
                extension_kind=load.extension_kind,
                extension_id=load.extension_id,
                version=load.version,
                scope=load.scope,
                first_loaded_at=_aware(load.first_loaded_at),
                last_loaded_at=_aware(load.last_loaded_at),
                session_count=max(1, load.new_sessions),
                last_session_id=load.session_id,
            )
            excluded = stmt.excluded
            repeat = table.c.last_session_id == excluded.last_session_id
            increment = case(
                (repeat, max(0, load.new_sessions - 1)), else_=load.new_sessions
            )
            counted = and_(literal(load.new_sessions > 0), ~repeat)
            newer = excluded.last_loaded_at >= table.c.last_loaded_at
            stmt = stmt.on_conflict_do_update(
                constraint="uq_extension_load_evidence",
                set_={
                    "first_loaded_at": func.least(
                        table.c.first_loaded_at, excluded.first_loaded_at
                    ),
                    "last_loaded_at": func.greatest(
                        table.c.last_loaded_at, excluded.last_loaded_at
                    ),
                    "session_count": table.c.session_count + increment,
                    "last_session_id": case(
                        (
                            and_(counted, newer) | table.c.last_session_id.is_(None),
                            excluded.last_session_id,
                        ),
                        else_=table.c.last_session_id,
                    ),
                    "version": case(
                        (and_(newer, excluded.version.is_not(None)), excluded.version),
                        else_=table.c.version,
                    ),
                    "scope": case(
                        (and_(newer, excluded.scope.is_not(None)), excluded.scope),
                        else_=table.c.scope,
                    ),
                    "updated_at": func.now(),
                },
            )
            db.execute(stmt)
            written += 1
        return written

    @staticmethod
    def _cutoff(now: Optional[datetime]) -> datetime:
        return _aware(now or datetime.now(timezone.utc)) - EVIDENCE_RETENTION

    def has_any(self, db: Session, *, account_id: Any) -> bool:
        """Whether the account has any evidence row at all.

        Args:
            db: Database session.
            account_id: Account.

        Returns:
            True when telemetry evidence has ever arrived and was not purged.
        """
        found = db.execute(
            select(ExtensionLoadEvidence.id)
            .where(ExtensionLoadEvidence.account_id == account_id)
            .limit(1)
        ).first()
        return found is not None

    def loaded_by_key(
        self,
        db: Session,
        *,
        account_id: Any,
        keys: Optional[Iterable[ExtensionKey]] = None,
        now: Optional[datetime] = None,
    ) -> dict[ExtensionKey, dict[str, Any]]:
        """Seats and latest load per extension, within the retention window.

        Args:
            db: Database session.
            account_id: Account.
            keys: Restrict to these (agent kind, extension kind, id) keys.
            now: Clock, for tests.

        Returns:
            ``{key: {"seats": int, "last_loaded_at": datetime}}``.
        """
        model = ExtensionLoadEvidence
        columns = (model.agent_kind, model.extension_kind, model.extension_id)
        query = select(
            *columns,
            func.count(func.distinct(func.coalesce(model.seat_email, ""))),
            func.max(model.last_loaded_at),
        ).where(
            model.account_id == account_id,
            model.last_loaded_at >= self._cutoff(now),
        )
        if keys is not None:
            wanted = list(set(keys))
            if not wanted:
                return {}
            query = query.where(tuple_(*columns).in_(wanted))
        rows = db.execute(query.group_by(*columns)).all()
        return {
            (agent, kind, ext_id): {"seats": int(seats), "last_loaded_at": last}
            for agent, kind, ext_id, seats, last in rows
        }

    def evidence_only(
        self,
        db: Session,
        *,
        account_id: Any,
        agent_kind: Optional[str] = None,
        extension_kind: Optional[str] = None,
        extension_id: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 200,
        now: Optional[datetime] = None,
    ) -> list[dict[str, Any]]:
        """Extensions seen in telemetry that no device inventory lists.

        Args:
            db: Database session.
            account_id: Account.
            agent_kind: Filter.
            extension_kind: Filter.
            extension_id: Filter.
            q: Case-insensitive substring of the extension id.
            limit: Most rows returned.
            now: Clock, for tests.

        Returns:
            Dicts with the key, ``versions``, ``seats``, ``first_loaded_at``
            and ``last_loaded_at``, ordered by kind and id.
        """
        model = ExtensionLoadEvidence
        inventory = models.DiscoveredExtension
        columns = (model.agent_kind, model.extension_kind, model.extension_id)
        listed = (
            select(inventory.id)
            .where(
                inventory.account_id == account_id,
                inventory.present.is_(True),
                inventory.agent_kind == model.agent_kind,
                inventory.extension_kind == model.extension_kind,
                inventory.extension_id == model.extension_id,
            )
            .exists()
        )
        filters = [
            model.account_id == account_id,
            model.last_loaded_at >= self._cutoff(now),
            ~listed,
        ]
        for column, value in (
            (model.agent_kind, agent_kind),
            (model.extension_kind, extension_kind),
            (model.extension_id, extension_id),
        ):
            if value is not None:
                filters.append(column == value)
        if q and q.strip():
            filters.append(model.extension_id.icontains(q.strip(), autoescape=True))
        rows = db.execute(
            select(
                *columns,
                func.array_remove(func.array_agg(func.distinct(model.version)), None),
                func.count(func.distinct(func.coalesce(model.seat_email, ""))),
                func.min(model.first_loaded_at),
                func.max(model.last_loaded_at),
            )
            .where(*filters)
            .group_by(*columns)
            .order_by(model.extension_kind, model.extension_id, model.agent_kind)
            .limit(limit)
        ).all()
        return [
            {
                "agent_kind": agent,
                "extension_kind": kind,
                "extension_id": ext_id,
                "versions": sorted(versions or []),
                "seats": int(seats),
                "first_loaded_at": first,
                "last_loaded_at": last,
            }
            for agent, kind, ext_id, versions, seats, first, last in rows
        ]

    def purge_expired(self, db: Session, *, now: Optional[datetime] = None) -> int:
        """Delete rows not loaded within the retention window. Caller commits.

        Args:
            db: Database session.
            now: Clock, for tests.

        Returns:
            Rows deleted.
        """
        result = db.execute(
            delete(ExtensionLoadEvidence).where(
                ExtensionLoadEvidence.last_loaded_at < self._cutoff(now)
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)
