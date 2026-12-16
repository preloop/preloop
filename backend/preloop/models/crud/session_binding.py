"""Only a recorded execution id may bind a runtime to a hosted thread."""

from uuid import UUID

from sqlalchemy import String, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models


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
