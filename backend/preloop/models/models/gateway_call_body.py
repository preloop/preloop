"""The one place the content of a model gateway call is stored."""

import json
import uuid
from datetime import date, datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    event,
    inspect,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, synonym

from .base import Base

#: ``expires_month`` of rows that no partition drop may remove: unlimited
#: retention, or a legal hold. They live in the default partition.
KEEP_MONTH = date(9999, 12, 1)


class GatewayRequestContext(Base):
    """Tool definitions or a system prompt, stored once per distinct value.

    A session sends the same definitions with every call. ``sha256`` finds the
    stored copy again. A row whose body was rewritten (redaction) loses its
    hash, so no later call can be pointed at a value it did not send.
    """

    __tablename__ = "gateway_request_context"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "sha256", name="uq_gateway_request_context_account_sha"
        ),
        Index("ix_gateway_request_context_last_seen", "last_seen", "id"),
    )

    # first_seen and last_seen replace the inherited timestamps.
    created_at = None  # type: ignore[assignment]
    updated_at = None  # type: ignore[assignment]

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
    )
    sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    #: ``tools`` or ``system``.
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    #: The request fields as sent, for example ``{"tools": [...]}``.
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    first_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class GatewayCallBody(Base):
    """Message content of one gateway call, keyed by its ``api_usage`` id.

    The row belongs to the runtime session or to the flow execution whose
    activity or log row points at it, and is deleted with it. Partitioned by
    the month its retention ends, so expired months are dropped, not deleted.
    """

    __tablename__ = "gateway_call_body"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(runtime_session_id, flow_execution_id) = 1",
            name="ck_gateway_call_body_owner",
        ),
        Index("ix_gateway_call_body_session", "runtime_session_id", "occurred_at"),
        Index("ix_gateway_call_body_execution", "flow_execution_id"),
        Index(
            "ix_gateway_call_body_account_ts",
            "account_id",
            "occurred_at",
            "api_usage_id",
        ),
        Index("ix_gateway_call_body_tools", "tools_context_id"),
        Index("ix_gateway_call_body_system", "system_context_id"),
        Index(
            "ix_gateway_call_body_prompt",
            "prompt_sha256",
            postgresql_where=text("prompt_sha256 IS NOT NULL"),
        ),
        {"postgresql_partition_by": "RANGE (expires_month)"},
    )

    created_at = None  # type: ignore[assignment]
    updated_at = None  # type: ignore[assignment]

    # Named ``id`` as well, so code that walks any model by id covers this one.
    id: Mapped[uuid.UUID] = mapped_column(
        "api_usage_id", UUID(as_uuid=True), primary_key=True
    )
    api_usage_id = synonym("id")
    expires_month: Mapped[date] = mapped_column(Date, primary_key=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
    )
    runtime_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runtime_session.id", ondelete="CASCADE"),
        nullable=True,
    )
    flow_execution_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("flow_execution.id", ondelete="CASCADE"),
        nullable=True,
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: What the call added to the request, and the readable response.
    body: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    #: The capped transcript form that list pages read without ``body``.
    preview: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    # Context in use cannot be deleted on its own. Deleting the account removes
    # both rows and checks these keys at commit.
    tools_context_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "gateway_request_context.id", deferrable=True, initially="IMMEDIATE"
        ),
        nullable=True,
    )
    system_context_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "gateway_request_context.id", deferrable=True, initially="IMMEDIATE"
        ),
        nullable=True,
    )
    #: Identifies the user prompt stored in this row. NULL when another row has
    #: it, and after a rewrite, so later calls store the prompt again.
    prompt_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    #: The row that has the user prompt, when this one only has an excerpt. Not
    #: a foreign key: that row can expire first.
    prompt_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    has_request: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    has_tools: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    has_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    #: Roles in the stored request, plus ``assistant`` for a stored response.
    request_roles: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'")
    )
    #: JSON size of ``body`` and ``preview``, for readers with a byte budget.
    content_bytes: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    #: JSON size of the shared context a full read adds.
    context_bytes: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )


def json_bytes(value: Any) -> int:
    """Return the UTF-8 length of ``value`` as JSON, 0 for None."""
    if value is None:
        return 0
    return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))


@event.listens_for(GatewayCallBody, "before_update")
def _measure_rewritten_body(
    _mapper: Any, _connection: Any, target: GatewayCallBody
) -> None:
    state = inspect(target).attrs
    if state.body.history.has_changes() or state.preview.history.has_changes():
        target.content_bytes = json_bytes(target.body) + json_bytes(target.preview)
        target.prompt_sha256 = None


@event.listens_for(GatewayRequestContext, "before_update")
def _forget_rewritten_hash(
    _mapper: Any, _connection: Any, target: GatewayRequestContext
) -> None:
    if inspect(target).attrs.body.history.has_changes():
        target.sha256 = None
