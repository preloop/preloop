"""CRUD for outcome definitions and the events that matched them.

Every read is scoped to one account. ``crud_outcome_event.record`` inserts
with ``ON CONFLICT (definition_id, source_ref) DO NOTHING`` so live matching
and backfill can both run over the same call or run without counting it
twice.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional, Sequence

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.execution_outcome import recorded_project

#: Most definitions one account may hold.
MAX_DEFINITIONS_PER_ACCOUNT = 50


class OutcomeDefinitionLimitError(ValueError):
    """The account already holds ``MAX_DEFINITIONS_PER_ACCOUNT`` definitions."""


class CRUDOutcomeDefinition:
    """Account-scoped reads and writes of ``OutcomeDefinition``."""

    model = models.OutcomeDefinition

    def list_for_account(
        self, db: Session, *, account_id: Any
    ) -> list[models.OutcomeDefinition]:
        """All of the account's definitions, oldest first."""
        d = self.model
        return list(
            db.scalars(
                select(d).where(d.account_id == account_id).order_by(d.created_at, d.id)
            )
        )

    def get_for_account(
        self, db: Session, *, account_id: Any, definition_id: Any
    ) -> Optional[models.OutcomeDefinition]:
        """One definition, or None when it is not the account's."""
        d = self.model
        return db.scalars(
            select(d).where(d.id == definition_id, d.account_id == account_id)
        ).first()

    def enabled_for_account(
        self, db: Session, account_id: Any
    ) -> list[models.OutcomeDefinition]:
        """The account's enabled definitions (at most 50)."""
        d = self.model
        return list(
            db.scalars(
                select(d)
                .where(d.account_id == account_id, d.is_enabled.is_(True))
                .order_by(d.created_at, d.id)
                .limit(MAX_DEFINITIONS_PER_ACCOUNT)
            )
        )

    def create(
        self, db: Session, *, account_id: Any, values: dict[str, Any]
    ) -> models.OutcomeDefinition:
        """Add one definition under the per-account limit.

        The account row is locked first so two concurrent creates cannot
        both pass the count. The caller commits.

        Args:
            db: Database session.
            account_id: Owning account.
            values: Column values.

        Returns:
            The flushed definition.

        Raises:
            OutcomeDefinitionLimitError: The account is at the limit.
            sqlalchemy.exc.IntegrityError: A duplicate name or reported type.
        """
        db.execute(
            select(models.Account.id)
            .where(models.Account.id == account_id)
            .with_for_update()
        )
        count = db.scalar(
            select(func.count())
            .select_from(self.model)
            .where(self.model.account_id == account_id)
        )
        if int(count or 0) >= MAX_DEFINITIONS_PER_ACCOUNT:
            raise OutcomeDefinitionLimitError("outcome_definition_limit")
        definition = self.model(account_id=account_id, **values)
        db.add(definition)
        db.flush()
        return definition

    def update(
        self,
        db: Session,
        *,
        definition: models.OutcomeDefinition,
        values: dict[str, Any],
    ) -> models.OutcomeDefinition:
        """Apply ``values`` and flush. The caller commits."""
        for key, value in values.items():
            setattr(definition, key, value)
        db.flush()
        return definition

    def delete(self, db: Session, *, definition: models.OutcomeDefinition) -> None:
        """Remove one definition; its events cascade. The caller commits."""
        db.delete(definition)
        db.flush()

    def set_backfill(
        self,
        db: Session,
        *,
        definition_id: Any,
        status: str,
        count: Optional[int],
        completed_at: Optional[datetime],
    ) -> None:
        """Record a backfill's state. The caller commits."""
        db.execute(
            update(self.model)
            .where(self.model.id == definition_id)
            .values(
                backfill_status=status,
                backfill_count=count,
                backfill_completed_at=completed_at,
            )
        )


class CRUDOutcomeEvent:
    """Writes and windowed reads of ``OutcomeEvent``."""

    model = models.OutcomeEvent

    def record(
        self,
        db: Session,
        *,
        definition: Any,
        source_ref: str,
        object_key: str,
        occurred_at: datetime,
        subject: str,
        summary: Optional[str] = None,
        agent_name: Optional[str] = None,
        runtime_session_id: Any = None,
        flow_execution_id: Any = None,
        activity_id: Any = None,
        self_reported: bool = False,
        approval_request_id: Any = None,
        via_backfill: bool = False,
    ) -> Optional[models.OutcomeEvent]:
        """Insert one event unless this source already met this definition.

        Args:
            db: Database session. The caller commits.
            definition: The definition met (anything with ``id`` and
                ``account_id``).
            source_ref: ``activity:<uuid>`` or ``execution:<uuid>``.
            object_key: The dedupe key's value.
            occurred_at: When the call or run happened.
            subject: Row title, at most 300 characters.
            summary: Redacted summary, at most 500 characters.
            agent_name: Session principal or flow name.
            runtime_session_id: Session that produced it.
            flow_execution_id: Flow run that produced it.
            activity_id: Tool-call activity row that produced it.
            self_reported: The agent reported it with no approval behind it.
            approval_request_id: The approved request behind a report.
            via_backfill: Written by a backfill rather than live matching.

        Returns:
            The new row, or None when ``(definition, source_ref)`` existed.
        """
        new_id = uuid.uuid4()
        inserted = db.execute(
            insert(self.model)
            .values(
                id=new_id,
                account_id=definition.account_id,
                definition_id=definition.id,
                source_ref=source_ref[:80],
                object_key=object_key[:300],
                occurred_at=occurred_at,
                subject=subject[:300],
                summary=summary[:500] if summary else None,
                agent_name=agent_name[:255] if agent_name else None,
                runtime_session_id=runtime_session_id,
                flow_execution_id=flow_execution_id,
                activity_id=activity_id,
                self_reported=self_reported,
                approval_request_id=approval_request_id,
                via_backfill=via_backfill,
            )
            .on_conflict_do_nothing(index_elements=["definition_id", "source_ref"])
            .returning(self.model.id)
        ).scalar()
        if inserted is None:
            return None
        return db.get(self.model, inserted)

    def get_by_source(
        self, db: Session, *, definition_id: Any, source_ref: str
    ) -> Optional[models.OutcomeEvent]:
        """The event this source wrote for this definition, if any."""
        e = self.model
        return db.scalars(
            select(e).where(
                e.definition_id == definition_id, e.source_ref == source_ref
            )
        ).first()

    def exists_since(
        self, db: Session, *, definition_id: Any, object_key: str, since: datetime
    ) -> bool:
        """Whether this definition already counted ``object_key`` since then."""
        e = self.model
        return (
            db.scalar(
                select(e.id)
                .where(
                    e.definition_id == definition_id,
                    e.object_key == object_key,
                    e.occurred_at >= since,
                )
                .limit(1)
            )
            is not None
        )

    def link_activity(
        self,
        db: Session,
        *,
        account_id: Any,
        pending_ref: str,
        activity_id: Any,
    ) -> int:
        """Point events written under ``pending_ref`` at their activity row.

        ``report_outcome`` writes its event before the call's activity row
        exists, under ``correlation:<id>``; the activity hook moves it to
        ``activity:<id>`` once the row is written.

        Returns:
            Rows updated.
        """
        e = self.model
        result = db.execute(
            update(e)
            .where(e.account_id == account_id, e.source_ref == pending_ref)
            .values(source_ref=f"activity:{activity_id}", activity_id=activity_id)
        )
        return int(getattr(result, "rowcount", 0) or 0)

    def delete_for_definition(self, db: Session, *, definition_id: Any) -> int:
        """Drop a definition's events (before a re-backfill). Caller commits."""
        result = db.execute(
            delete(self.model).where(self.model.definition_id == definition_id)
        )
        return int(getattr(result, "rowcount", 0) or 0)

    def window_rows(
        self,
        db: Session,
        *,
        account_id: Any,
        since: datetime,
        until: datetime,
        limit: int,
    ) -> Sequence[Any]:
        """Events of enabled definitions in ``[since, until)``, newest first.

        Served by ``ix_outcome_event_account_occurred``; the join to the
        account's (at most 50) definitions drops disabled ones.
        """
        e, d = self.model, models.OutcomeDefinition
        return db.execute(
            select(
                e.id,
                e.definition_id,
                e.object_key,
                e.occurred_at,
                e.subject,
                e.agent_name,
                e.runtime_session_id,
                e.flow_execution_id,
                e.activity_id,
                e.self_reported,
                d.matcher_type,
                d.name.label("definition_name"),
            )
            .join(
                d,
                and_(
                    d.id == e.definition_id,
                    d.account_id == account_id,
                    d.is_enabled.is_(True),
                ),
            )
            .where(
                e.account_id == account_id,
                e.occurred_at >= since,
                e.occurred_at < until,
            )
            .order_by(e.occurred_at.desc(), e.id.desc())
            .limit(limit)
        ).all()


def execution_project_id(db: Session, *, execution_id: Any) -> Optional[str]:
    """The project an execution belongs to (``execution_outcome`` rule)."""
    run = models.FlowExecution
    value = db.scalar(select(recorded_project()).where(run.id == execution_id))
    return str(value) if value else None


def backfill_tool_call_rows(
    db: Session,
    *,
    account_id: Any,
    tool_name: str,
    server_name: Optional[str],
    project_id: Any,
    since: datetime,
    until: datetime,
    limit: int,
) -> Sequence[Any]:
    """Succeeded calls of one tool in ``[since, until)`` with no ``work_ref``.

    One statement per slice, bounded by the account and the timestamp, so a
    backfill never scans its whole window at once.
    """
    a, s = models.RuntimeSessionActivity, models.RuntimeSession
    statement = (
        select(
            a.id,
            a.timestamp,
            a.runtime_session_id,
            a.flow_execution_id,
            a.summary,
            s.runtime_principal_name.label("agent"),
        )
        .join(s, and_(s.id == a.runtime_session_id, s.account_id == account_id))
        .where(
            a.account_id == account_id,
            a.activity_type == "tool_call",
            a.status == "succeeded",
            a.tool_name == tool_name,
            a.timestamp >= since,
            a.timestamp < until,
            ~a.metadata_.has_key("work_ref"),
        )
        .order_by(a.timestamp, a.id)
        .limit(limit)
    )
    if server_name is not None:
        statement = statement.where(a.server_name == server_name)
    if project_id is not None:
        run = models.FlowExecution
        statement = statement.join(run, run.id == a.flow_execution_id).where(
            recorded_project() == str(project_id)
        )
    return db.execute(statement).all()


def backfill_flow_executions(
    db: Session, *, flow_id: Any, since: datetime, limit: int
) -> list[models.FlowExecution]:
    """One flow's runs created since ``since`` (``ix_flow_execution_flow_created``)."""
    run = models.FlowExecution
    return list(
        db.scalars(
            select(run)
            .where(
                run.flow_id == flow_id,
                run.created_at >= since,  # type: ignore[arg-type]
            )
            .order_by(run.created_at, run.id)
            .limit(limit)
        )
    )


REPORT_OUTCOME_SEED_KEY = "report_outcome_seed_v1"


def seed_report_outcome_tool(db: Session, *, account_id: Any) -> bool:
    """Turn ``report_outcome`` on once, when an account first defines a type.

    Same once-only marker pattern as the note policy seed: the account row
    is locked, then the builtin ``ToolConfiguration`` is read again. With no
    row, an enabled one is added under the marker. An existing row,
    including an explicit disable, keeps its ``is_enabled``. The caller
    commits.

    Args:
        db: Database session.
        account_id: Account defining its first reported outcome.

    Returns:
        True when this call added the row.
    """

    def current() -> Optional[models.ToolConfiguration]:
        return (
            db.query(models.ToolConfiguration)
            .filter_by(
                account_id=account_id,
                tool_name="report_outcome",
                tool_source="builtin",
                managed_agent_id=None,
            )
            .populate_existing()
            .first()
        )

    if current() is not None:
        return False
    db.execute(
        select(models.Account.id)
        .where(models.Account.id == account_id)
        .with_for_update()
    )
    if current() is not None:
        return False
    db.add(
        models.ToolConfiguration(
            account_id=account_id,
            tool_name="report_outcome",
            tool_source="builtin",
            is_enabled=True,
            custom_config={REPORT_OUTCOME_SEED_KEY: True},
        )
    )
    db.flush()
    return True


crud_outcome_definition = CRUDOutcomeDefinition()
crud_outcome_event = CRUDOutcomeEvent()

__all__ = [
    "MAX_DEFINITIONS_PER_ACCOUNT",
    "OutcomeDefinitionLimitError",
    "backfill_flow_executions",
    "backfill_tool_call_rows",
    "crud_outcome_definition",
    "crud_outcome_event",
    "execution_project_id",
    "seed_report_outcome_tool",
]
