"""Rotation of console refresh tokens."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from sqlalchemy import delete, event, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, SessionTransaction

from ..models.console_session import ConsoleSession

logger = logging.getLogger(__name__)

# How long a replaced refresh token still works once its replacement is in
# use. Covers tabs and app processes that renew the same token together.
REUSE_GRACE = timedelta(seconds=60)

_USED_QUEUE = "console_session_used"
# Token ids this process has already reported as used. Bounded: an entry that
# falls out costs one extra UPDATE that matches nothing.
_MAX_SEEN = 10_000


def utcnow() -> datetime:
    """Return the current time; tests replace it."""
    return datetime.now(UTC)


class CRUDConsoleSession:
    """Rotation state of console sign-ins."""

    def __init__(self) -> None:
        self._seen: dict[str, None] = {}

    def forget_seen(self) -> None:
        """Drop the process-local record of used tokens (tests)."""
        self._seen.clear()

    def rotate(
        self,
        db: Session,
        *,
        session_id: uuid.UUID,
        user_id: uuid.UUID,
        presented_jti: str,
        new_jti: str,
        expires_at: datetime,
    ) -> Optional[str]:
        """Accept a refresh token and say which token id to issue.

        The current token is replaced by ``new_jti``. The token it replaced
        is answered with the current id again, so requests that present it
        together all end with the same token. It is refused ``REUSE_GRACE``
        after the current pair was first used. The row lock makes parallel
        requests take turns.

        Args:
            db: Database session; committed here.
            session_id: The sign-in the token belongs to.
            user_id: The user the token was issued to.
            presented_jti: Id of the presented token.
            new_jti: Id to issue when the presented token is current.
            expires_at: Expiry of the token about to be issued.

        Returns:
            The id to issue, or None when the presented token was used before.
        """
        now = utcnow()
        db.execute(
            delete(ConsoleSession).where(
                ConsoleSession.user_id == user_id,
                ConsoleSession.expires_at < now,
                ConsoleSession.id != session_id,
            )
        )
        db.execute(
            insert(ConsoleSession)
            .values(
                id=session_id,
                user_id=user_id,
                refresh_jti=presented_jti,
                expires_at=expires_at,
            )
            .on_conflict_do_nothing(index_elements=[ConsoleSession.id])
        )
        row = db.execute(
            select(ConsoleSession)
            .where(ConsoleSession.id == session_id, ConsoleSession.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        issued: Optional[str] = None
        if row is not None and row.refresh_jti == presented_jti:
            row.previous_jti = presented_jti
            row.refresh_jti = new_jti
            row.replacement_used_at = None
            row.expires_at = expires_at
            issued = new_jti
        elif (
            row is not None
            and row.previous_jti == presented_jti
            and (
                row.replacement_used_at is None
                or now - row.replacement_used_at <= REUSE_GRACE
            )
        ):
            row.expires_at = expires_at
            issued = row.refresh_jti
        db.commit()
        return issued

    def note_used(self, db: Session, *, session_id: uuid.UUID, jti: str) -> None:
        """Record that a client holds the pair issued with ``jti``.

        Called for every authenticated request; only the first one in this
        process writes. The write never joins or commits the caller's work,
        and a failure only leaves the replaced token usable for longer.

        Args:
            db: The request's session.
            session_id: The sign-in the access token belongs to.
            jti: Refresh token id issued together with the access token.
        """
        if jti in self._seen:
            return
        bind = db.get_bind()
        if isinstance(bind, Connection):
            # An external transaction keeps its connection; join it.
            self._mark_used(bind, session_id, jti)
        elif isinstance(bind, Engine):
            # Never check out a second pooled connection while holding one.
            if not event.contains(db, "after_transaction_end", self._flush_used):
                event.listen(db, "after_transaction_end", self._flush_used)
            db.info.setdefault(_USED_QUEUE, set()).add((bind, session_id, jti))

    def _flush_used(self, db: Session, transaction: SessionTransaction) -> None:
        """Write once the outer transaction has released its connection."""
        if transaction.parent is None:
            for bind, session_id, jti in db.info.pop(_USED_QUEUE, ()):
                self._mark_used(bind, session_id, jti)

    def _mark_used(self, bind: Any, session_id: uuid.UUID, jti: str) -> None:
        """Stamp the first use of the current pair in its own transaction."""
        try:
            with (
                Session(bind=bind, join_transaction_mode="create_savepoint") as own,
                own.begin(),
            ):
                own.execute(
                    update(ConsoleSession)
                    .where(
                        ConsoleSession.id == session_id,
                        ConsoleSession.refresh_jti == jti,
                        ConsoleSession.replacement_used_at.is_(None),
                    )
                    .values(replacement_used_at=utcnow())
                    .execution_options(synchronize_session=False)
                )
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("Could not record token use: %s", type(exc).__name__)
            return
        while len(self._seen) >= _MAX_SEEN:
            self._seen.pop(next(iter(self._seen)), None)
        self._seen[jti] = None


crud_console_session = CRUDConsoleSession()
