"""Server-side rotation state of one console sign-in.

Console refresh tokens carry the row id as ``fam`` and their own id as
``jti``. The row is written by the first refresh, so no sign-in path has to
create it. A refresh token from before these claims existed is identified by a
digest of its signed content.

A CLI login without a ``cli_session`` has a row here too, from its one move to
a session, so the old token can be retried when the reply was lost.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ConsoleSession(Base):
    """The refresh tokens one console sign-in may still use.

    Attributes:
        user_id: The user who signed in.
        refresh_jti: ``jti`` of the current refresh token.
        previous_jti: ``jti`` of the token it replaced.
        replacement_used_at: When the current pair was first used. The
            previous token is accepted until shortly after this time; null
            means the client may never have received the current pair.
        expires_at: When the last refresh token issued here expires.
    """

    __tablename__ = "console_session"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    refresh_jti: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_jti: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    replacement_used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
