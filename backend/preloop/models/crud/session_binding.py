"""Only a recorded execution id may bind a runtime to a hosted thread."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Nullable, Select, String, and_, cast, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.flow_conversation import ordinary_conversation
from preloop.models.crud.spend_visibility import ordinary_sessions


def bind_run(db: Session, account_id: UUID, execution_id: str) -> None:
    """Bind idempotently when either side of an explicit run link arrives."""
    run = models.FlowExecution
    thread = models.FlowConversation
    message = models.FlowConversationMessage
    runtime = models.RuntimeSession
    binding = models.SessionBinding
    source = (
        select(
            thread.account_id,
            thread.id,
            runtime.id,
            message.execution_id,
            func.min(message.turn),
        )
        .select_from(thread)
        .join(message, message.conversation_id == thread.id)
        .join(run, run.id == message.execution_id)
        .join(runtime, runtime.account_id == thread.account_id)
        .where(
            thread.account_id == account_id,
            run.flow_id == thread.flow_id,
            runtime.session_source_type == "flow_execution",
            runtime.session_source_id == execution_id,
            cast(run.id, String) == runtime.session_source_id,
        )
        .group_by(thread.account_id, thread.id, runtime.id, message.execution_id)
    )
    db.execute(
        insert(binding)
        .from_select(
            [
                "account_id",
                "conversation_id",
                "runtime_session_id",
                "execution_id",
                "first_turn",
            ],
            source,
        )
        .on_conflict_do_nothing()
    )


MAX_BATCH = 500


@dataclass(frozen=True)
class RepairBatch:
    """One page of unbound execution runtimes, including skipped sources."""

    examined: int
    eligible: int
    inserted: int
    next_after: UUID | None


def reconcile(
    db: Session,
    *,
    account_id: UUID,
    after: UUID | None = None,
    limit: int = 100,
    apply: bool = False,
) -> RepairBatch:
    """Recover ordinary aliases missed while legacy writers were active.

    Args:
        db: Caller-owned transaction. Commit before advancing the cursor.
        account_id: Only consider sources in this account.
        after: Exclusive runtime id from the preceding page.
        limit: Maximum unbound sources to examine.
        apply: Lock and recheck eligible links before inserting them.

    Returns:
        Counts and a continuation when another source remains.

    Raises:
        ValueError: The batch size is outside the supported range.
    """
    if not 1 <= limit <= MAX_BATCH:
        raise ValueError(f"Limit must be between 1 and {MAX_BATCH}")
    runtime, binding = models.RuntimeSession, models.SessionBinding
    thread, message = models.FlowConversation, models.FlowConversationMessage
    # Filter out standalone executions before paging. Otherwise a large
    # inventory of unrelated runtimes would require repeated empty batches.
    pending = (
        select(runtime.id)
        .select_from(thread)
        .join(message, message.conversation_id == thread.id)
        .join(runtime, runtime.session_source_id == cast(message.execution_id, String))
        .where(
            thread.account_id == account_id,
            ordinary_conversation(),
            runtime.account_id == account_id,
            runtime.session_source_type == "flow_execution",
            ~select(binding.id)
            .where(
                binding.account_id == account_id,
                binding.runtime_session_id == runtime.id,
            )
            .exists(),
        )
        .distinct()
    )
    if after is not None:
        pending = pending.where(runtime.id > after)
    ids = list(db.scalars(pending.order_by(runtime.id).limit(limit + 1)))
    if not ids:
        return RepairBatch(0, 0, 0, None)
    cursor = ids[limit - 1] if len(ids) > limit else None
    ids = ids[:limit]

    run, flow, owner = models.FlowExecution, models.Flow, models.User
    source = _repair_source(account_id, ids)
    if not apply:
        return RepairBatch(len(ids), len(db.execute(source).all()), 0, cursor)

    # Fail the batch on contention, without skipping a locked row behind
    # the cursor. Lock the run against new FK claims and check a fresh snapshot
    # after locking. Both unique constraints protect existing bindings.
    locked = db.execute(
        source.with_for_update(
            of=(thread, message, run, flow, owner, runtime), nowait=True
        )
    ).all()
    if not locked:
        return RepairBatch(len(ids), 0, 0, cursor)
    checked = source.where(
        tuple_(thread.id, runtime.id, run.id, message.turn).in_(locked)
    )
    inserted = db.scalars(
        insert(binding)
        .from_select(
            [
                "conversation_id",
                "runtime_session_id",
                "execution_id",
                "first_turn",
                "account_id",
                "id",
            ],
            checked.add_columns(thread.account_id, func.gen_random_uuid()),
        )
        .on_conflict_do_nothing()
        .returning(binding.id)
    ).all()
    return RepairBatch(len(ids), len(locked), len(inserted), cursor)


def _repair_source(
    account_id: UUID, ids: list[UUID]
) -> Select[tuple[UUID, UUID, UUID, int]]:
    """Select the unique explicit thread and first turn for each safe source."""
    runtime, binding = models.RuntimeSession, models.SessionBinding
    run, flow, owner = models.FlowExecution, models.Flow, models.User
    thread, message = models.FlowConversation, models.FlowConversationMessage
    # Count claims before filtering by owner, flow or account. Even an invalid
    # second claimant makes an execution ambiguous. A resumed conversation
    # can have many runs, so its current execution is not the historical link.
    claims = (
        select(
            message.execution_id,
            message.conversation_id,
            func.min(message.turn).label("first_turn"),
            func.count().over(partition_by=message.execution_id).label("claimants"),
        )
        .join(runtime, runtime.session_source_id == cast(message.execution_id, String))
        .where(
            runtime.id.in_(ids),
            runtime.account_id == account_id,
            runtime.session_source_type == "flow_execution",
        )
        .group_by(message.execution_id, message.conversation_id)
        .subquery()
    )
    details = run.trigger_event_details
    usage = models.ApiUsage
    # Binding changes where runtime receipts appear. Never move conflicting
    # spend onto an owned thread, even if both executions are ordinary.
    conflict = (
        select(usage.id)
        .where(
            usage.runtime_session_id == runtime.id,
            or_(
                usage.account_id.is_distinct_from(account_id),
                usage.user_id != owner.id,
                usage.flow_id != flow.id,
                usage.flow_execution_id != run.id,
            ),
        )
        .exists()
    )
    source = (
        select(thread.id, runtime.id, run.id, message.turn)
        .select_from(claims)
        .join(thread, thread.id == claims.c.conversation_id)
        .join(
            message,
            and_(
                message.conversation_id == thread.id,
                message.turn == claims.c.first_turn,
            ),
        )
        .join(run, run.id == claims.c.execution_id)
        .join(flow, flow.id == run.flow_id)
        .join(owner, owner.id == thread.owner_user_id)
        .join(runtime, runtime.account_id == thread.account_id)
        .where(
            claims.c.claimants == 1,
            message.execution_id == run.id,
            message.turn.between(1, thread.turns),
            thread.account_id == account_id,
            owner.account_id == account_id,
            flow.account_id == account_id,
            flow.id == thread.flow_id,
            ordinary_conversation(),
            runtime.id.in_(ids),
            runtime.session_source_type == "flow_execution",
            runtime.session_source_id == cast(run.id, String),
            or_(
                and_(
                    runtime.runtime_principal_type.is_(None),
                    runtime.runtime_principal_id.is_(None),
                ),
                and_(
                    runtime.runtime_principal_type == "flow_execution",
                    runtime.runtime_principal_id == runtime.session_source_id,
                ),
            ),
            runtime.id.in_(
                ordinary_sessions(
                    account_id, select(Nullable(runtime.id)).where(runtime.id.in_(ids))
                )
            ),
            ~conflict,
            ~select(binding.id)
            .where(
                or_(
                    binding.runtime_session_id == runtime.id,
                    binding.execution_id == run.id,
                )
            )
            .exists(),
        )
    )
    # Some earlier runs have only the explicit turn link. Any recorded
    # conversation and membership witnesses must agree with it.
    for key, identity in (
        ("_conversation_id", thread.id),
        ("_session_thread_id", thread.id),
        ("_conversation_owner_user_id", owner.id),
    ):
        source = source.where(
            or_(details[key].is_(None), details[key].astext == cast(identity, String))
        )

    return source
