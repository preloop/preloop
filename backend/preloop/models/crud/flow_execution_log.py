import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import String, case, cast, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.utils.secret_scrubbing import scrub_secrets, scrub_structure
from .base import CRUDBase
from .gateway_call_body import crud_gateway_call_body

#: Longest message stored for one log line. Agent streams can emit one huge
#: line of binary garbage on a disconnect; the tail is not useful.
MAX_LOG_MESSAGE_CHARS = 65536
_TRUNCATION_MARKER = " [truncated]"


def docker_log_id(execution_id: str, container_id: str, ordinal: int) -> str:
    """Identify a Docker log frame across live delivery and terminal replay."""
    return str(uuid.uuid5(uuid.UUID(execution_id), f"docker:{container_id}:{ordinal}"))


def _written_at(log_data: dict) -> datetime:
    """When the runtime wrote a line that carries its own id, otherwise now.

    Rows of one batch are read back by time, so the time keeps their order.
    """
    at = log_data.get("timestamp")
    if log_data.get("log_id") and isinstance(at, str):
        try:
            written = datetime.fromisoformat(at)
        except ValueError:
            written = None
        if written is not None and written.tzinfo is not None:
            return written
    return datetime.now(timezone.utc)


def _clean_text(value: str) -> str:
    """Replace NUL, which PostgreSQL text and JSONB reject, and cap length."""
    if "\x00" in value:
        value = value.replace("\x00", "\ufffd")
    if len(value) > MAX_LOG_MESSAGE_CHARS:
        keep = MAX_LOG_MESSAGE_CHARS - len(_TRUNCATION_MARKER)
        value = value[:keep] + _TRUNCATION_MARKER
    return value


def _clean_structure(value: Any) -> Any:
    """Apply :func:`_clean_text` to every string key and value."""
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, dict):
        return {
            _clean_text(k) if isinstance(k, str) else k: _clean_structure(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_clean_structure(item) for item in value]
    return value


def storable_log_message(message: Any, account_id: Any = None) -> Any:
    """Scrub secrets, drop NUL and cap the length of one log message.

    The single persistence gate for log messages (#173, #1196). With an
    ``account_id`` the account's redact rules run after the credential
    scrub (#1123).
    """
    message = scrub_secrets(message)
    if account_id is not None and isinstance(message, str) and message:
        from preloop.services.sensitive_data.storage import apply_storage_redaction

        message = apply_storage_redaction(account_id, message)
    return _clean_text(message) if isinstance(message, str) else message


def storable_log_metadata(metadata: Any, account_id: Any = None) -> Any:
    """Scrub secrets, drop NUL and cap every string in log metadata."""
    if not metadata:
        return None
    scrubbed = scrub_structure(metadata)
    if account_id is not None:
        from preloop.services.sensitive_data.storage import apply_storage_redaction

        scrubbed = apply_storage_redaction(account_id, scrubbed)
    return _clean_structure(scrubbed)


_execution_accounts: Dict[str, Optional[str]] = {}
_EXECUTION_ACCOUNT_CACHE_LIMIT = 4096


def _account_for_execution(db: Session, execution_id: Any) -> Optional[str]:
    """Account that owns a flow execution, cached per process.

    Log rows carry only the execution id; the owning account never changes,
    so one lookup per execution is enough.
    """
    key = str(execution_id)
    cached = _execution_accounts.get(key)
    if cached is not None:
        return cached
    account_id: Optional[str] = None
    try:
        # The execution row carries no account; its flow does.
        row = db.execute(
            select(models.Flow.account_id)
            .join(models.FlowExecution, models.FlowExecution.flow_id == models.Flow.id)
            .where(models.FlowExecution.id == uuid.UUID(key))
        ).first()
        if row is not None and row[0] is not None:
            account_id = str(row[0])
    except Exception:  # noqa: BLE001 - redaction degrades, the log is kept
        account_id = None
    if account_id is None:
        # A miss or a transient error is retried on the next log line; only
        # a successful lookup is remembered.
        return None
    if len(_execution_accounts) >= _EXECUTION_ACCOUNT_CACHE_LIMIT:
        _execution_accounts.clear()
    _execution_accounts[key] = account_id
    return account_id


def stored_log_metadata(
    db: Session, execution_id: Any, log_type: Any, metadata: Any
) -> Any:
    """Return the metadata a log row keeps, content of a model call excepted.

    Args:
        db: Database session. The content is written in its transaction.
        execution_id: Execution the row belongs to.
        log_type: Type of the row.
        metadata: The metadata after :func:`storable_log_metadata`.
    """
    if log_type != "model_gateway_call":
        return metadata
    return crud_gateway_call_body.store(
        db,
        metadata,
        account_id=_account_for_execution(db, execution_id),
        occurred_at=datetime.now(timezone.utc),
        flow_execution_id=execution_id,
    )


class CRUDFlowExecutionLog(CRUDBase[models.FlowExecutionLog]):
    def __init__(self) -> None:
        super().__init__(model=models.FlowExecutionLog)

    def count_tool_events_and_parsed_copies(
        self,
        db: Session,
        *,
        execution_ids: Sequence[uuid.UUID],
        log_types: Sequence[str],
    ) -> dict[str, tuple[int, int]]:
        """Count distinct stream calls and copies present in parsed JSON.

        The two stores can contain the same native or MCP event. Matching an
        explicit call ID avoids subtracting unrelated anonymous tool rows.
        """
        if not execution_ids:
            return {}
        call_id = self.model.metadata_["call_id"].astext
        event_key = func.coalesce(call_id, cast(self.model.id, String))
        parsed_copy_id = case(
            (
                models.FlowExecution.mcp_usage_logs.contains(
                    func.jsonb_build_array(func.jsonb_build_object("call_id", call_id))
                ),
                call_id,
            ),
            else_=None,
        )
        rows = (
            db.query(
                self.model.execution_id,
                func.count(func.distinct(event_key)),
                func.count(func.distinct(parsed_copy_id)),
            )
            .join(
                models.FlowExecution, models.FlowExecution.id == self.model.execution_id
            )
            .filter(
                self.model.execution_id.in_(execution_ids),
                self.model.log_type.in_(log_types),
            )
            .group_by(self.model.execution_id)
            .all()
        )
        return {
            str(execution_id): (int(count), int(copies))
            for execution_id, count, copies in rows
        }

    def list_by_type(
        self,
        db: Session,
        *,
        execution_id: uuid.UUID,
        log_type: str,
        limit: int = 200,
    ) -> List[models.FlowExecutionLog]:
        """Log rows of one kind for one execution, oldest first.

        Small, bounded and typed, because some log rows are state a later
        turn reads back (a refused delegation is the first: it creates no
        execution row, so the parent's timeline is where it lives).
        """
        query = (
            select(models.FlowExecutionLog)
            .filter(
                models.FlowExecutionLog.execution_id == execution_id,
                models.FlowExecutionLog.log_type == log_type,
            )
            .order_by(
                models.FlowExecutionLog.timestamp.asc(),
                models.FlowExecutionLog.id.asc(),
            )
            .limit(max(1, limit))
        )
        return list(db.execute(query).scalars().all())

    def get_by_execution_id(
        self,
        db: Session,
        execution_id: uuid.UUID,
        tail: Optional[int] = None,
        desc: bool = False,
        skip: int = 0,
        limit: Optional[int] = None,
        log_types: Optional[Sequence[str]] = None,
        exclude_log_types: Optional[Sequence[str]] = None,
        before: Optional[tuple[datetime, uuid.UUID]] = None,
    ) -> List[models.FlowExecutionLog]:
        """Return the execution's log rows, oldest first.

        Args:
            before: Keyset cursor ``(timestamp, id)``: only rows strictly
                older than that row are returned. Rows are ordered by
                timestamp and then id, so ties on the timestamp do not make
                a page skip or repeat a row.
        """
        query = select(models.FlowExecutionLog).filter(
            models.FlowExecutionLog.execution_id == execution_id,
        )
        # Full tool-evidence chunks have a separate paginated scoped contract.
        # They must never inflate console history or websocket startup payloads.
        query = query.filter(
            or_(
                models.FlowExecutionLog.log_type.is_(None),
                models.FlowExecutionLog.log_type != "execution_tool_evidence",
            )
        )
        if log_types is not None:
            # Filter in SQL so the tail counts only the requested rows: a long
            # run's agent log lines must not push its model calls out of it.
            query = query.filter(models.FlowExecutionLog.log_type.in_(log_types))
        if exclude_log_types:
            # A NULL log_type is a plain log line, never an excluded type.
            query = query.filter(
                or_(
                    models.FlowExecutionLog.log_type.is_(None),
                    models.FlowExecutionLog.log_type.not_in(exclude_log_types),
                )
            )

        if before is not None:
            query = query.filter(
                tuple_(models.FlowExecutionLog.timestamp, models.FlowExecutionLog.id)
                < tuple_(*before)
            )

        if desc:
            query = query.order_by(
                models.FlowExecutionLog.timestamp.desc(),
                models.FlowExecutionLog.id.desc(),
            )
        else:
            query = query.order_by(
                models.FlowExecutionLog.timestamp.asc(),
                models.FlowExecutionLog.id.asc(),
            )

        if skip > 0:
            query = query.offset(skip)

        if tail:
            query = query.limit(tail)
        elif limit is not None:
            query = query.limit(limit)

        rows = db.execute(query).scalars().all()

        # If descending order was used (typically for tail), reverse to maintain chronological order
        if tail and desc:
            rows = list(reversed(rows))

        return list(rows)

    def get_agent_log_page(
        self,
        db: Session,
        execution_id: uuid.UUID,
        *,
        after: Optional[tuple[datetime, uuid.UUID]] = None,
        limit: int = 500,
    ) -> List[models.FlowExecutionLog]:
        """Read one bounded raw-log page, using an execution-scoped keyset cursor.

        Timestamp ties use row identity, so a page boundary cannot skip another
        line with the same timestamp. Derived metrics/events are never replayed.
        """
        query = select(models.FlowExecutionLog).where(
            models.FlowExecutionLog.execution_id == execution_id,
            models.FlowExecutionLog.log_type == "agent_log_line",
        )
        if after is not None:
            query = query.where(
                tuple_(models.FlowExecutionLog.timestamp, models.FlowExecutionLog.id)
                > after
            )
        query = query.order_by(
            models.FlowExecutionLog.timestamp.asc(), models.FlowExecutionLog.id.asc()
        ).limit(max(1, min(limit, 1000)))
        return list(db.execute(query).scalars().all())

    def count_by_execution_id(
        self,
        db: Session,
        execution_id: uuid.UUID,
        log_types: Sequence[str],
    ) -> int:
        """Count the execution's rows of the given log types."""
        query = select(func.count(models.FlowExecutionLog.id)).filter(
            models.FlowExecutionLog.execution_id == execution_id,
            models.FlowExecutionLog.log_type.in_(log_types),
        )
        return int(db.execute(query).scalar_one())

    def get_event_by_id(
        self,
        db: Session,
        execution_id: uuid.UUID,
        event_id: uuid.UUID,
    ) -> Optional[models.FlowExecutionLog]:
        query = select(models.FlowExecutionLog).filter(
            models.FlowExecutionLog.execution_id == execution_id,
            models.FlowExecutionLog.id == event_id,
        )
        return db.execute(query).scalar_one_or_none()

    def gateway_call_batch(
        self,
        db: Session,
        *,
        min_stored_bytes: int,
        limit: int,
        after: Optional[tuple[datetime, Any]] = None,
    ) -> list[models.FlowExecutionLog]:
        """Return one keyset page of uncompacted model gateway call rows.

        Used by the gateway activity maintenance pass. Rows are walked oldest
        first on ``(timestamp, id)`` so a caller can resume from the last row
        it saw. ``pg_column_size`` reads the stored (compressed) size without
        detoasting, so rows that are already small are skipped cheaply. Rows
        that already carry a ``body_compaction`` marker, and rows of an
        execution under legal hold, are never returned.

        Args:
            db: Database session.
            min_stored_bytes: Only rows whose stored metadata is larger.
            limit: Page size.
            after: ``(timestamp, id)`` of the last row of the previous page.

        Returns:
            Up to ``limit`` rows, oldest first.
        """
        model = self.model
        filters: list[Any] = [
            model.log_type == "model_gateway_call",
            func.pg_column_size(model.metadata_) > min_stored_bytes,
            ~model.metadata_.has_key("body_compaction"),
            ~model.execution_id.in_(
                select(models.FlowExecution.id).where(
                    models.FlowExecution.legal_hold.is_(True)
                )
            ),
        ]
        if after is not None:
            filters.append(tuple_(model.timestamp, model.id) > tuple_(*after))
        return list(
            db.execute(
                select(model)
                .where(*filters)
                .order_by(model.timestamp.asc(), model.id.asc())
                .limit(max(1, int(limit)))
            )
            .scalars()
            .all()
        )

    def append_logs(self, db: Session, batch: list[tuple[str, dict]]) -> None:
        """Insert a scrubbed batch atomically with stable IDs for safe retries.

        Callers retain each entry's ``_persistence_id`` across retries, including
        retries after an ambiguous commit failure. Conflicting IDs are already
        persisted and must not create duplicate events. NUL bytes are
        replaced and long messages capped so one bad line cannot fail the
        whole batch.
        """
        if not batch:
            return
        from preloop.models.crud.execution_credentials import for_execution

        rows = []
        maskers = {}
        for execution_id, log_data in batch:
            if execution_id not in maskers:
                maskers[execution_id] = for_execution(db, execution_id)
            log_data = maskers[execution_id].mask(log_data)
            payload = log_data.get("payload") or {}
            message = (
                log_data.get("message") or payload.get("line") or payload.get("message")
            )
            metadata = payload or log_data.get("metadata") or log_data.get("data")
            if log_data.get("type") == "agent_log_line":
                from preloop.models.crud.execution_tool_evidence import (
                    persist_native_command_evidence,
                )

                persist_native_command_evidence(
                    db, execution_id=execution_id, line=message
                )
            rows.append(
                {
                    "id": uuid.UUID(log_data["_persistence_id"]),
                    "execution_id": uuid.UUID(execution_id),
                    "timestamp": _written_at(log_data),
                    "log_type": log_data.get("type", "log"),
                    "message": storable_log_message(
                        message, _account_for_execution(db, execution_id)
                    ),
                    "metadata": storable_log_metadata(
                        metadata, _account_for_execution(db, execution_id)
                    ),
                }
            )
        statement = insert(models.FlowExecutionLog.__table__).values(rows)
        db.execute(statement.on_conflict_do_nothing(index_elements=["id"]))
        db.commit()

    def append_log(
        self, db: Session, execution_id: str, log_data: dict, *, commit: bool = True
    ) -> models.FlowExecutionLog:
        """Append a log entry.

        Moved from crud_flow_execution.append_log for better grouping.

        Both the message and the metadata payload are scrubbed of known
        credential formats here. This is the last gate before persistence, so
        it also covers producers that did not scrub at the source (issue #173).
        """
        from preloop.models.crud.execution_credentials import for_execution

        log_data = for_execution(db, execution_id).mask(log_data)
        payload = log_data.get("payload") or {}
        message = (
            log_data.get("message") or payload.get("line") or payload.get("message")
        )
        metadata = payload or log_data.get("metadata") or log_data.get("data")
        if log_data.get("type") == "agent_log_line":
            from preloop.models.crud.execution_tool_evidence import (
                persist_native_command_evidence,
            )

            persist_native_command_evidence(db, execution_id=execution_id, line=message)

        log_entry = models.FlowExecutionLog(
            execution_id=execution_id,
            log_type=log_data.get("type", "log"),
            message=storable_log_message(
                message, _account_for_execution(db, execution_id)
            ),
            metadata_=stored_log_metadata(
                db,
                execution_id,
                log_data.get("type"),
                storable_log_metadata(
                    metadata, _account_for_execution(db, execution_id)
                ),
            ),
        )
        db.add(log_entry)
        if commit:
            db.commit()
            db.refresh(log_entry)
        return log_entry


crud_flow_execution_log = CRUDFlowExecutionLog()
