"""Count attempts with a stopped key, in one row for each key."""

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from sqlalchemy import Connection, Engine, delete, event, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, SessionTransaction

from preloop.models import models

from .base import CRUDBase

logger = logging.getLogger(__name__)

_QUEUE = "preloop.refused_credentials"

#: Refusals that follow from a stop, by the text authentication answers with.
STOPPED = {
    "API key is inactive": "key_inactive",
    "API key has expired": "key_expired",
    "Managed agent is not active": "agent_inactive",
    "Runtime session has ended": "session_ended",
}
DELETED = "key_deleted"


def _agent_id(key: models.ApiKey) -> Optional[uuid.UUID]:
    """Read the agent a key was issued to."""
    context = key.context_data if isinstance(key.context_data, dict) else {}
    try:
        return uuid.UUID(str(context["managed_agent_id"]))
    except (KeyError, ValueError):
        return None


class CRUDRefusedCredential(CRUDBase[models.RefusedCredential]):
    """CRUD operations for the counters of stopped keys."""

    def keep_deleted(self, db: Session, key: models.ApiKey) -> None:
        """Remember whose key this was, before it is deleted.

        Args:
            db: Database session. The caller commits.
            key: The key about to be deleted.
        """
        if not key.key_hash:
            return
        now = datetime.now(timezone.utc)
        db.execute(
            insert(models.RefusedCredential)
            .values(**self._facts(key), deleted_at=now, refused_count=0)
            .on_conflict_do_update(
                index_elements=["key_hash"],
                set_={
                    "deleted_at": now,
                    "refused_count": 0,
                    "first_refused_at": None,
                    "last_refused_at": None,
                },
            )
        )

    @staticmethod
    def _facts(key: models.ApiKey) -> dict[str, Any]:
        """What a row says about its key."""
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return {
            "id": uuid.uuid4(),
            "created_at": now,
            "updated_at": now,
            "account_id": key.account_id,
            "key_hash": key.key_hash,
            "api_key_id": key.id,
            "key_name": key.name,
            "user_id": key.user_id,
            "managed_agent_id": _agent_id(key),
        }

    def record(
        self,
        db: Session,
        key: models.ApiKey,
        *,
        detail: Any,
        resolve_agent: Optional[Callable[[], Optional[models.ManagedAgent]]] = None,
    ) -> None:
        """Count an attempt that was refused because the key was stopped.

        Never commits or fails the caller's work.

        Args:
            db: The session that authenticates the request.
            key: The refused key.
            detail: Why authentication refused it. Other reasons count nothing.
            resolve_agent: Finds the agent of an older key that does not name it.
        """
        reason = STOPPED.get(detail) if isinstance(detail, str) else None
        if reason is None or not isinstance(getattr(key, "key_hash", None), str):
            return
        facts = self._facts(key)
        if facts["managed_agent_id"] is None and resolve_agent is not None:
            agent = resolve_agent()
            facts["managed_agent_id"] = agent.id if agent is not None else None
        self._later(db, {**facts, "reason": reason})

    def record_unknown(self, db: Session, token: str) -> None:
        """Count an attempt with a key that was deleted.

        Any other unknown token matches no row and leaves nothing behind.

        Args:
            db: The session that authenticates the request.
            token: The presented token.
        """
        from .api_key import CRUDApiKey

        self._later(db, {"key_hash": CRUDApiKey.build_key_hash(token)})

    def _later(self, db: Session, facts: dict[str, Any]) -> None:
        """Write once the request's own connection is free again."""
        bind = db.get_bind()
        if isinstance(bind, Connection):
            self._persist(bind, facts)
        elif isinstance(bind, Engine):
            if not event.contains(db, "after_transaction_end", self._flush):
                event.listen(db, "after_transaction_end", self._flush)
            db.info.setdefault(_QUEUE, []).append((bind, facts))

    def _flush(self, db: Session, transaction: SessionTransaction) -> None:
        """Drain once after the outer transaction releases its connection."""
        if transaction.parent is None:
            for bind, facts in db.info.pop(_QUEUE, ()):
                self._persist(bind, facts)

    def _persist(self, bind: Engine | Connection, facts: dict[str, Any]) -> None:
        """Count one attempt, and put the first one in the audit log."""
        row = models.RefusedCredential
        now = datetime.now(timezone.utc)
        counted = {
            "refused_count": row.refused_count + 1,
            "first_refused_at": func.coalesce(row.first_refused_at, now),
            "last_refused_at": now,
        }
        try:
            with (
                Session(bind=bind, join_transaction_mode="create_savepoint") as db,
                db.begin(),
            ):
                if "account_id" in facts:
                    statement: Any = insert(row).values(
                        **facts,
                        refused_count=1,
                        first_refused_at=now,
                        last_refused_at=now,
                    )
                    statement = statement.on_conflict_do_update(
                        index_elements=["key_hash"],
                        set_={**counted, "reason": facts["reason"]},
                    )
                else:
                    statement = (
                        update(row)
                        .where(
                            row.key_hash == facts["key_hash"],
                            row.deleted_at.is_not(None),
                        )
                        .values(**counted, reason=DELETED)
                        .execution_options(synchronize_session=False)
                    )
                refused = db.scalars(statement.returning(row)).one_or_none()
                if refused is not None and refused.refused_count == 1:
                    self._audit_first(db, refused)
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("Could not count a refused key: %s", type(exc).__name__)

    @staticmethod
    def _audit_first(db: Session, refused: models.RefusedCredential) -> None:
        """One audit row for each stop. Later attempts only count."""
        from . import crud_audit_log

        crud_audit_log.log_action(
            db,
            account_id=refused.account_id,
            user_id=None,
            action="stopped_key_refused",
            resource_type="api_key",
            resource_id=str(refused.api_key_id),
            status="denied",
            details={
                "key_name": refused.key_name,
                "reason": refused.reason,
                "managed_agent_id": str(refused.managed_agent_id)
                if refused.managed_agent_id
                else None,
                "message": (
                    "The first attempt with this key after it was stopped. Later "
                    "attempts are counted on the key or agent, not listed here."
                ),
            },
            commit=False,
        )

    def clear_agent(
        self, db: Session, *, account_id: Any, managed_agent_id: Any
    ) -> None:
        """Start again from zero once the agent may work again.

        Args:
            db: Database session. The caller commits.
            account_id: Account of the agent.
            managed_agent_id: The agent.
        """
        row = models.RefusedCredential
        db.execute(
            delete(row)
            .where(
                row.account_id == account_id,
                row.managed_agent_id == managed_agent_id,
                row.deleted_at.is_(None),
            )
            .execution_options(synchronize_session=False)
        )

    def for_agent(
        self, db: Session, *, account_id: Any, managed_agent_id: Any
    ) -> Optional[dict[str, Any]]:
        """Attempts of one agent since it was stopped, over all of its keys.

        Args:
            db: Database session.
            account_id: Account of the agent.
            managed_agent_id: The agent.

        Returns:
            ``count``, ``first_at`` and ``last_at``, or None without attempts.
        """
        row = models.RefusedCredential
        count, first, last = db.execute(
            select(
                func.coalesce(func.sum(row.refused_count), 0),
                func.min(row.first_refused_at),
                func.max(row.last_refused_at),
            ).where(
                row.account_id == account_id,
                row.managed_agent_id == managed_agent_id,
            )
        ).one()
        return (
            {"count": int(count), "first_at": first, "last_at": last} if count else None
        )

    def deleted_in_use(
        self, db: Session, *, account_id: Any, user_id: Any, limit: int = 20
    ) -> list[models.RefusedCredential]:
        """A person's deleted keys that something still tries, latest first.

        Args:
            db: Database session.
            account_id: Account of the person.
            user_id: The person.
            limit: The most rows to return.

        Returns:
            The counters.
        """
        row = models.RefusedCredential
        return list(
            db.scalars(
                select(row)
                .where(
                    row.account_id == account_id,
                    row.user_id == user_id,
                    row.deleted_at.is_not(None),
                    row.refused_count > 0,
                )
                .order_by(row.last_refused_at.desc())
                .limit(limit)
            )
        )


crud_refused_credential = CRUDRefusedCredential(models.RefusedCredential)
