"""CRUD operations for RuntimeSessionActivity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Collection, Optional, Sequence
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Float,
    Integer,
    Text,
    and_,
    case,
    cast,
    column,
    func,
    null,
    or_,
    select,
    text,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, JSONPATH, aggregate_order_by
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import flow_visibility
from preloop.models.crud.session_supervision import _owned_sessions
from preloop.schemas.browser_step import BrowserStepIn
from preloop.utils.redaction import redact_dict
from ...utils.jsonb_sanitize import sanitize_for_jsonb
from .base import CRUDBase
from .gateway_call_body import (
    GatewayCallRow,
    body_ref_id,
    crud_gateway_call_body,
)

ManagedAgent = models.ManagedAgent
ApiKey = models.ApiKey
RuntimeSession = models.RuntimeSession
RuntimeSessionActivity = models.RuntimeSessionActivity

COMPACTION_SCAN_ROWS = 4096
MAX_AGENT_CONTROL_MESSAGE_SUMMARY_LEN = 2000
# Bound the memory used by a worker materializing captured request bodies.
MAX_ANALYSIS_BYTES = 32 * 1024 * 1024

# One governed tool call now records ``succeeded``/``refused``/``failed``.
# ``success`` is kept in the success set so rows written before the outcome
# split still aggregate as successes.
TOOL_CALL_SUCCESS_STATUSES = ("success", "succeeded")

# Timestamps the harness hooks report (#1889). They carry no content.
HOOK_TURN_ACTIVITY_TYPES = ("user_prompt", "turn_end", "session_end")
# Content-light hook signals that move the session's turn state: a tool
# call finished (PostToolUse, PostToolUseFailure) and the harness waits for
# the operator (Notification idle_prompt). Kept out of the history list
# like the turn timestamps.
HOOK_SIGNAL_ACTIVITY_TYPES = ("tool_end", "waiting_for_input")
HOOK_ACTIVITY_TYPES = HOOK_TURN_ACTIVITY_TYPES + HOOK_SIGNAL_ACTIVITY_TYPES
HOOK_EVENT_DEDUPE_SECONDS = 2.0


def _tool_call_failure_count_expr(status_column: Any) -> Any:
    """Count non-success tool-call statuses, treating NULL like the legacy CASE.

    ``status != 'success'`` is not true when status is NULL, so the old
    aggregates left NULL out of both success and failure. Keep that behaviour
    while accepting both ``success`` and ``succeeded``.
    """
    return func.coalesce(
        func.sum(
            case(
                (
                    and_(
                        status_column.isnot(None),
                        ~status_column.in_(TOOL_CALL_SUCCESS_STATUSES),
                    ),
                    1,
                ),
                else_=0,
            )
        ),
        0,
    )


def _redact_browser_text(value: str | None) -> tuple[str | None, bool]:
    """Mask credential-shaped text, leaving ``None`` and empty values alone."""
    if not value:
        return value, False
    from preloop.services.session_search_index import redact_text

    return redact_text(value)


def _browser_step_metadata(step: BrowserStepIn) -> dict[str, Any]:
    """Build the stored metadata for one browser step.

    Field names are redacted first, then the free-text URL, target and
    reasoning are masked. ``screenshot`` stays ``None`` until capture
    exists. ``source`` and ``source_step_id`` are left intact so a retry
    still matches the idempotency key.
    """
    metadata = redact_dict(
        {
            "source": step.source,
            "source_step_id": step.source_step_id,
            "step_index": step.step_index,
            "action": step.action,
            "url": step.url,
            "target": step.target,
            "reasoning": step.reasoning,
            "extra": step.extra,
            "screenshot": None,
        }
    )
    for key in ("url", "target", "reasoning"):
        value = metadata.get(key)
        if isinstance(value, str) and value:
            metadata[key] = _redact_browser_text(value)[0]
    return metadata


def _mask_activity(db: Session, activity: models.RuntimeSessionActivity) -> None:
    """Mask every captured field before persistence and search indexing."""
    from preloop.models.crud.execution_credentials import for_execution, for_session

    masker = (
        for_execution(db, activity.flow_execution_id)
        if activity.flow_execution_id
        else for_session(db, activity.runtime_session_id)
    )
    for field in ("summary", "metadata_", "server_name", "tool_name"):
        setattr(activity, field, masker.mask(getattr(activity, field)))


def _utc_timestamp(value: datetime) -> datetime:
    """Normalize database and supplied timestamps for history comparisons."""
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


#: Activity rows that carry conversation text, prompt or reply.
CONVERSATION_MESSAGE_TYPES = ("transcript_message", "agent_control_message")


def prompt_boundary() -> Any:
    """User-authored boundaries shared by session counts and turn pages."""
    row = models.RuntimeSessionActivity
    return or_(
        row.activity_type == "user_prompt",
        and_(
            row.activity_type == "transcript_message",
            row.metadata_["role"].astext == "user",
        ),
        and_(
            row.activity_type == "agent_control_message",
            row.metadata_["kind"].astext == "operator_command",
            row.metadata_["role"].astext.is_distinct_from("assistant"),
            row.metadata_["source"].astext.is_distinct_from("agent_control_progress"),
        ),
    )


#: Documents whose text no reader may see.
WITHHELD_STATES = ("withheld", "metadata_only")


def text_withheld() -> Any:
    """The text of this event may not be shown to a reader."""
    event = models.RuntimeSessionActivity
    doc = models.SessionSearchDocument
    return (
        select(doc.id)
        .where(
            doc.account_id == event.account_id,
            doc.runtime_session_id == event.runtime_session_id,
            doc.source_id == cast(event.id, Text),
            doc.redaction_state.in_(WITHHELD_STATES),
        )
        .correlate(event)
        .exists()
    )


def sessions_with_withheld_prompt(session_ids: Any) -> Any:
    """Which of these sessions have a prompt whose text is withheld.

    A request or a search document can hold the same text under an id of its
    own. Nothing links the two, so neither may stand in for the prompt.

    Args:
        session_ids: Session ids, or a select of them.

    Returns:
        A select of session ids. It reads the withheld documents once, rather
        than once for each prompt of a long session.
    """
    event = models.RuntimeSessionActivity
    doc = models.SessionSearchDocument
    withheld = (
        select(doc.source_id)
        .where(
            doc.runtime_session_id.in_(session_ids),
            doc.redaction_state.in_(WITHHELD_STATES),
        )
        .cte("withheld_text")
        .prefix_with("MATERIALIZED")
    )
    return select(event.runtime_session_id).where(
        event.runtime_session_id.in_(session_ids),
        prompt_boundary(),
        cast(event.id, Text).in_(select(withheld.c.source_id)),
    )


#: Calls after a prompt that can carry it: harness side requests come first.
PROMPT_CALLS = 4
#: What a harness writes in the user role. Keep in step with the console's
#: ``INJECTED_SEGMENT_PATTERNS`` and ``CONTEXT_PATTERNS``.
INJECTED_TEXT = (
    r"^\s*(\[Preloop\]|Caveat: The messages below|\[Request interrupted"
    r"|This session is being continued from a previous conversation"
    r"|You are Codex\M|#\s*AGENTS\.md instructions\M|<instructions>"
    r"|<(environment_context|user_instructions|permissions instructions"
    r"|developer_instructions|system)\M)"
    r"|<command-name>|<local-command-stdout>|<system-reminder>"
)
#: The console's ``HARNESS_SIDE_REQUEST_PREFIXES``.
SIDE_REQUESTS = (
    "Describe your most recent action in 3-5 words",
    "Please write a 5-10 word title for the following conversation",
    "Analyze if this message indicates a new conversation topic",
)


class CRUDRuntimeSessionActivity(CRUDBase[RuntimeSessionActivity]):
    """CRUD helpers for normalized runtime-session activity."""

    def _touch_runtime_session_and_agent(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        activity_timestamp: datetime,
    ) -> None:
        """Update session last-activity and linked managed-agent presence."""
        runtime_session = db.get(RuntimeSession, runtime_session_id)
        if runtime_session is None:
            return

        runtime_session.last_activity_at = activity_timestamp
        db.add(runtime_session)

        if (
            not runtime_session.runtime_principal_type
            or not runtime_session.runtime_principal_id
        ):
            return

        managed_agent = (
            db.query(ManagedAgent)
            .filter(
                ManagedAgent.account_id == account_id,
                ManagedAgent.session_source_type
                == runtime_session.runtime_principal_type,
                ManagedAgent.session_source_id == runtime_session.runtime_principal_id,
            )
            .first()
        )
        if managed_agent is None or managed_agent.lifecycle_state != "active":
            return

        managed_agent.runtime_session_id = runtime_session.id
        managed_agent.last_seen_at = activity_timestamp
        db.add(managed_agent)

    def log_tool_call(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        server_name: Optional[str],
        tool_name: Optional[str],
        status: str,
        summary: Optional[str] = None,
        flow_execution_id: Optional[Any] = None,
        api_key_id: Optional[Any] = None,
        metadata: Optional[dict[str, Any]] = None,
        timestamp: Optional[datetime] = None,
        commit: bool = True,
    ) -> RuntimeSessionActivity:
        """Persist one normalized tool-call activity item."""
        activity_timestamp = timestamp or datetime.now(timezone.utc)
        db_obj = RuntimeSessionActivity(
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            flow_execution_id=flow_execution_id,
            api_key_id=api_key_id,
            activity_type="tool_call",
            server_name=server_name,
            tool_name=tool_name,
            status=status,
            summary=summary,
            metadata_=sanitize_for_jsonb(metadata),
            timestamp=activity_timestamp,
        )
        _mask_activity(db, db_obj)
        db.add(db_obj)
        self._touch_runtime_session_and_agent(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_timestamp=activity_timestamp,
        )

        if commit:
            db.commit()
            db.refresh(db_obj)

        self._index_tool_call_chunks(db, activity=db_obj, commit=commit)
        return db_obj

    def log_session_warning(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        code: str,
        summary: str,
        commit: bool = True,
    ) -> RuntimeSessionActivity:
        """Record a configuration warning on the session timeline.

        Used when a runtime-session token is minted with a restriction that
        leaves it no tools, so the managed agent page shows why the agent
        sees nothing.
        """
        db_obj = RuntimeSessionActivity(
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_type="session_warning",
            status="warning",
            summary=summary,
            metadata_=sanitize_for_jsonb({"code": code}),
            timestamp=datetime.now(timezone.utc),
        )
        _mask_activity(db, db_obj)
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def log_artifact_evicted(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        artifact_id: Any,
        kind: str,
        commit: bool = True,
    ) -> RuntimeSessionActivity:
        """Record that an artifact's bytes were dropped for the account budget.

        Args:
            db: Database session.
            account_id: Owning account.
            runtime_session_id: Session the artifact belonged to.
            artifact_id: Artifact whose ciphertext was cleared.
            kind: ``screenshot`` or ``recording``.
            commit: When True, commit the row. When False, only flush.

        Returns:
            The new ``artifact_evicted`` activity.
        """
        activity_timestamp = datetime.now(timezone.utc)
        db_obj = RuntimeSessionActivity(
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_type="artifact_evicted",
            summary="Session artifact evicted for the account storage budget",
            metadata_=sanitize_for_jsonb(
                {
                    "artifact_id": str(artifact_id),
                    "kind": kind,
                    "reason": "account_budget",
                }
            ),
            timestamp=activity_timestamp,
        )
        _mask_activity(db, db_obj)
        db.add(db_obj)
        self._touch_runtime_session_and_agent(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_timestamp=activity_timestamp,
        )
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def find_by_correlation(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        correlation_id: str,
    ) -> Optional[RuntimeSessionActivity]:
        """The tool-call row of one call, found within its session.

        Bounded by the ``runtime_session_id`` index: only that session's
        rows are read.

        Args:
            db: Database session.
            account_id: Owning account.
            runtime_session_id: Session the call ran in.
            correlation_id: The call's correlation id.

        Returns:
            The newest matching tool-call row, or None.
        """
        a = RuntimeSessionActivity
        return (
            db.query(a)
            .filter(
                a.account_id == account_id,
                a.runtime_session_id == runtime_session_id,
                a.activity_type == "tool_call",
                a.metadata_["correlation_id"].astext == str(correlation_id),
            )
            .order_by(a.timestamp.desc())
            .first()
        )

    def set_browser_step_screenshot_availability(
        self,
        db: Session,
        *,
        account_id: Any,
        activity_id: Any,
        availability: str,
        commit: bool = True,
    ) -> bool:
        """Set ``metadata.screenshot.availability`` on a browser-step activity.

        Args:
            db: Database session.
            account_id: Account the caller is allowed to update.
            activity_id: Activity the artifact illustrates.
            availability: New availability, for example ``evicted``.
            commit: When True, commit the update. When False, only flush.

        Returns:
            True when a ``browser_step`` row in this account was updated.
        """
        from sqlalchemy.orm.attributes import flag_modified

        row = (
            db.query(self.model)
            .filter(
                self.model.id == activity_id,
                self.model.account_id == account_id,
                self.model.activity_type == "browser_step",
            )
            .one_or_none()
        )
        if row is None:
            return False
        metadata = dict(row.metadata_ or {})
        screenshot = metadata.get("screenshot")
        if not isinstance(screenshot, dict):
            screenshot = {}
        metadata["screenshot"] = {**screenshot, "availability": availability}
        row.metadata_ = sanitize_for_jsonb(metadata)
        flag_modified(row, "metadata_")
        if commit:
            db.commit()
        else:
            db.flush()
        return True

    def log_artifact(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        api_key_id: Optional[Any],
        title: str,
        producer: str,
        tool_name: Optional[str],
        metadata: dict[str, Any],
        commit: bool = True,
    ) -> RuntimeSessionActivity:
        """Add the timeline row for one stored artifact.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Session the artifact belongs to.
            api_key_id: Credential that deposited it, if any.
            title: Timeline title, ``"{kind} {name}"``.
            producer: Ingest path, stored as ``server_name``.
            tool_name: Tool that produced the artifact, when known.
            metadata: Row metadata, ``{"artifact": {...}}``.
            commit: Whether to commit. The deposit service passes ``False``
                and commits the artifact and this row together.

        Returns:
            The new activity row.
        """
        now = datetime.now(timezone.utc)
        db_obj = RuntimeSessionActivity(
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            api_key_id=api_key_id,
            activity_type="artifact",
            server_name=producer,
            tool_name=tool_name,
            status="success",
            summary=title,
            metadata_=sanitize_for_jsonb(metadata),
            timestamp=now,
        )
        _mask_activity(db, db_obj)
        db.add(db_obj)
        db.flush()
        self._touch_runtime_session_and_agent(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_timestamp=now,
        )
        if commit:
            db.commit()
            db.refresh(db_obj)
        return db_obj

    def log_browser_step(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        api_key_id: Optional[Any],
        step: BrowserStepIn,
        recorded_at: datetime | None = None,
        commit: bool = True,
    ) -> tuple[RuntimeSessionActivity, bool]:
        """Persist one browser step, or return the existing row.

        Idempotency is ``(runtime_session_id, source, source_step_id)``
        among ``browser_step`` rows. A repeat returns that row unchanged
        and does not touch the session again. A concurrent insert that
        wins the unique index is treated the same way.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Session the step is attached to.
            api_key_id: Credential that reported the step, if any.
            step: Validated ``BrowserStepIn``.
            commit: Whether to commit this row. Batch ingestion passes
                ``False`` and commits once for the batch.

        Returns:
            The stored row and whether this call created it.
        """
        existing = self._find_browser_step(
            db,
            runtime_session_id=runtime_session_id,
            source=step.source,
            source_step_id=step.source_step_id,
        )
        if existing is not None:
            return existing, False

        from preloop.services.sensitive_data.storage import apply_storage_redaction

        # Field names, credentials, then the account's redact rules (#1123).
        metadata = apply_storage_redaction(account_id, _browser_step_metadata(step))
        metadata["recorded_at"] = (
            recorded_at or datetime.now(timezone.utc)
        ).isoformat()
        metadata["occurred_at"] = (
            step.occurred_at.isoformat() if step.occurred_at else None
        )
        locator = metadata.get("url") or metadata.get("target") or ""
        summary = apply_storage_redaction(
            account_id, _redact_browser_text(f"{step.action} {locator}")[0]
        )
        activity_timestamp = step.occurred_at or datetime.now(timezone.utc)
        if activity_timestamp.tzinfo is None:
            activity_timestamp = activity_timestamp.replace(tzinfo=timezone.utc)
        db_obj = RuntimeSessionActivity(
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            api_key_id=api_key_id,
            activity_type="browser_step",
            server_name=step.source,
            tool_name=step.action,
            status=step.status,
            summary=summary,
            metadata_=sanitize_for_jsonb(metadata),
            timestamp=activity_timestamp,
        )
        savepoint = db.begin_nested()
        try:
            _mask_activity(db, db_obj)
            db.add(db_obj)
            # Flush the insert before touching the session. A conflicting
            # key fails here, instead of as an autoflush inside the touch
            # query, so the savepoint can roll the duplicate back.
            db.flush()
        except IntegrityError:
            savepoint.rollback()
            if db_obj in db:
                db.expunge(db_obj)
            with db.no_autoflush:
                raced = self._find_browser_step(
                    db,
                    runtime_session_id=runtime_session_id,
                    source=step.source,
                    source_step_id=step.source_step_id,
                )
            if raced is None:
                raise
            return raced, False
        else:
            if savepoint.is_active:
                savepoint.commit()
        self._touch_runtime_session_and_agent(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_timestamp=activity_timestamp,
        )
        if commit:
            db.commit()
            db.refresh(db_obj)
        return db_obj, True

    def next_browser_step_index(
        self,
        db: Session,
        *,
        runtime_session_id: Any,
    ) -> int:
        """Return the ``step_index`` the next derived browser step should use.

        The firewall derives one step per proxied browser tool call and has
        no adapter-side counter to lean on, so it continues from the highest
        ``metadata.step_index`` already stored on the session across every
        source. A session with no browser steps starts at 0.

        An MCP client can dispatch browser calls on one session
        concurrently, and each derivation reads then inserts in its own
        transaction. To keep the numbering consecutive, this takes a
        transaction-scoped advisory lock keyed on the session before reading;
        a concurrent caller for the same session waits until this
        transaction commits or rolls back and then sees the new row. Other
        sessions are not blocked. The caller must insert and commit in the
        same transaction for the lock to cover the insert.

        Args:
            db: Database session. The lock is released with its transaction.
            runtime_session_id: Session the step will be attached to.

        Returns:
            ``1 + max(step_index)`` over the session's ``browser_step`` rows,
            or ``0`` when there are none.
        """
        db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtext(f"browser_step_index:{runtime_session_id}")
                )
            )
        )
        step_index = self.model.metadata_["step_index"].astext
        highest = (
            db.query(func.max(cast(step_index, Integer)))
            .filter(
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "browser_step",
                step_index.op("~")(r"^\d+$"),
            )
            .scalar()
        )
        if highest is None:
            return 0
        return int(highest) + 1

    def _find_browser_step(
        self,
        db: Session,
        *,
        runtime_session_id: Any,
        source: str,
        source_step_id: str,
    ) -> Optional[RuntimeSessionActivity]:
        """Return the browser step already stored for this idempotency key."""
        return (
            db.query(self.model)
            .filter(
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "browser_step",
                self.model.metadata_["source"].astext == source,
                self.model.metadata_["source_step_id"].astext == source_step_id,
            )
            .first()
        )

    @staticmethod
    def _index_tool_call_chunks(
        db: Session, *, activity: RuntimeSessionActivity, commit: bool
    ) -> None:
        """Write the activity into the session search corpus.

        Imported here rather than at module import time because the indexing
        service imports the CRUD package. The writer swallows its own
        failures, so a broken corpus never loses a tool call.
        """
        from preloop.services.session_search_index import index_tool_call

        if activity.id is None:
            # The row id is a column default, so an uncommitted activity only
            # has one after a flush; the chunk keys on it.
            db.flush()

        index_tool_call(
            db,
            account_id=activity.account_id,
            runtime_session_id=activity.runtime_session_id,
            source_id=activity.id,
            server_name=activity.server_name,
            tool_name=activity.tool_name,
            status=activity.status,
            summary=activity.summary,
            occurred_at=activity.timestamp,
            api_key_id=activity.api_key_id,
            meta_data={"activity_type": activity.activity_type},
            commit=commit,
        )

    def log_model_gateway_call(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        status: str,
        summary: Optional[str] = None,
        flow_execution_id: Optional[Any] = None,
        api_key_id: Optional[Any] = None,
        metadata: Optional[dict[str, Any]] = None,
        timestamp: Optional[datetime] = None,
        commit: bool = True,
    ) -> RuntimeSessionActivity:
        """Persist one normalized model gateway activity item.

        The row keeps the facts of the call. Its content goes to
        ``gateway_call_body``, which :meth:`list_model_gateway_calls_for_session`
        and the other readers here put back.
        """
        activity_timestamp = timestamp or datetime.now(timezone.utc)
        db_obj = RuntimeSessionActivity(
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            flow_execution_id=flow_execution_id,
            api_key_id=api_key_id,
            activity_type="model_gateway_call",
            status=status,
            summary=summary,
            metadata_=sanitize_for_jsonb(metadata),
            timestamp=activity_timestamp,
        )
        _mask_activity(db, db_obj)
        # After masking: the content row and its shared context hold exactly
        # what this row would have held.
        db_obj.metadata_ = crud_gateway_call_body.store(
            db,
            db_obj.metadata_,
            account_id=account_id,
            occurred_at=activity_timestamp,
            runtime_session_id=runtime_session_id,
        )
        db.add(db_obj)
        self._touch_runtime_session_and_agent(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_timestamp=activity_timestamp,
        )

        if commit:
            db.commit()
            db.refresh(db_obj)
        return db_obj

    def tool_end(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        tool_use_id: str,
        since: datetime,
    ) -> Optional[RuntimeSessionActivity]:
        """Find the recorded end of one harness tool call.

        Args:
            db: Database session.
            account_id: Owning account.
            runtime_session_id: Session the call belongs to.
            tool_use_id: The harness's id of the call.
            since: Earliest end to read, which bounds the scan. Naive is UTC.

        Returns:
            The ``tool_end`` row, or None when none was reported.
        """
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        return (
            db.query(RuntimeSessionActivity)
            .filter(
                RuntimeSessionActivity.account_id == account_id,
                RuntimeSessionActivity.runtime_session_id == runtime_session_id,
                RuntimeSessionActivity.timestamp >= since,
                RuntimeSessionActivity.activity_type == "tool_end",
                RuntimeSessionActivity.metadata_["tool_use_id"].astext == tool_use_id,
            )
            .first()
        )

    def log_hook_turn_event(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        activity_type: str,
        api_key_id: Optional[Any] = None,
        metadata: Optional[dict[str, Any]] = None,
        timestamp: Optional[datetime] = None,
        dedupe_seconds: float = HOOK_EVENT_DEDUPE_SECONDS,
        commit: bool = True,
    ) -> Optional[RuntimeSessionActivity]:
        """Persist one prompt, turn-end or session-end timestamp from a hook.

        These rows carry a time and a kind only: ``summary`` is always NULL,
        so prompt text never reaches this table. A repeat of the same kind on
        the same session within ``dedupe_seconds`` is dropped, because a
        harness may run the hook twice (CLI hook and runtime plugin).

        Args:
            db: Database session.
            account_id: Owning account.
            runtime_session_id: Session the event belongs to.
            activity_type: One of :data:`HOOK_ACTIVITY_TYPES`.
            api_key_id: Hook credential that reported it.
            metadata: Source, hook event name and actor; never content.
            timestamp: Server receive time; defaults to now.
            dedupe_seconds: Window in which a repeat is dropped.
            commit: Commit when True, flush otherwise.

        Returns:
            The new row, or None when it was a duplicate.

        Raises:
            ValueError: When ``activity_type`` is not a hook turn type.
        """
        if activity_type not in HOOK_ACTIVITY_TYPES:
            raise ValueError(f"Unsupported hook activity type: {activity_type}")
        activity_timestamp = timestamp or datetime.now(timezone.utc)
        # Serialize the check and the insert per session and kind, so two
        # hooks firing together cannot both pass the dedupe.
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"hook-turn-event:{runtime_session_id}:{activity_type}"},
        )
        duplicate = (
            db.query(RuntimeSessionActivity.id)
            .filter(
                RuntimeSessionActivity.runtime_session_id == runtime_session_id,
                RuntimeSessionActivity.activity_type == activity_type,
                RuntimeSessionActivity.timestamp
                >= activity_timestamp - timedelta(seconds=dedupe_seconds),
            )
            .first()
        )
        if duplicate is not None:
            return None
        db_obj = RuntimeSessionActivity(
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            api_key_id=api_key_id,
            activity_type=activity_type,
            status=None,
            summary=None,
            metadata_=sanitize_for_jsonb(metadata),
            timestamp=activity_timestamp,
        )
        _mask_activity(db, db_obj)
        db.add(db_obj)
        session = db.get(RuntimeSession, runtime_session_id)
        if session is not None and activity_type != "session_end":
            session.last_activity_at = activity_timestamp
            db.add(session)
        if session is not None:
            from .runtime_session_turn_state import apply_activity

            apply_activity(
                session,
                activity_type,
                activity_timestamp,
                interrupted=bool((metadata or {}).get("interrupted")),
            )
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def log_agent_control_message(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        message: str,
        status: str,
        metadata: Optional[dict[str, Any]] = None,
        author_display: Optional[str] = None,
        author_auth_method: Optional[str] = None,
        timestamp: Optional[datetime] = None,
        commit: bool = True,
    ) -> RuntimeSessionActivity:
        """Persist one operator-to-agent control message with secret-free metadata.

        Args:
            author_display: Server-stamped public author label, never copied
                from arbitrary message metadata.
            author_auth_method: Server-derived credential classification, not
                a credential. These attribution fields would otherwise match
                the generic redactor's sensitive ``auth`` prefix.
        """
        if metadata and metadata.get("command_id"):
            from preloop.models.crud import crud_agent_control_command

            command = crud_agent_control_command.get_by_command_id(
                db, account_id=account_id, command_id=metadata["command_id"]
            )
            envelope = getattr(command, "envelope", None)
            if isinstance(envelope, dict) and envelope.get("_prompt_delivery") in {
                "queued",
                "sent",
            }:
                metadata = {**metadata, "prompt_delivery": envelope["_prompt_delivery"]}
        metadata = redact_dict(metadata) if metadata else metadata
        if author_display is not None or author_auth_method is not None:
            metadata = dict(metadata or {})
            if author_display is not None:
                metadata["author_display"] = author_display
            if author_auth_method is not None:
                metadata["author_auth_method"] = author_auth_method
        activity_timestamp = timestamp or datetime.now(timezone.utc)
        from preloop.models.crud.execution_credentials import for_session

        summary = for_session(db, runtime_session_id).mask(message)[
            :MAX_AGENT_CONTROL_MESSAGE_SUMMARY_LEN
        ]
        db_obj = RuntimeSessionActivity(
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_type="agent_control_message",
            status=status,
            summary=summary,
            metadata_=sanitize_for_jsonb(metadata),
            timestamp=activity_timestamp,
        )
        _mask_activity(db, db_obj)
        db.add(db_obj)
        self._touch_runtime_session_and_agent(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_timestamp=activity_timestamp,
        )

        if commit:
            db.commit()
            db.refresh(db_obj)

        self._index_control_message_chunks(db, activity=db_obj, commit=commit)
        return db_obj

    @staticmethod
    def _index_control_message_chunks(
        db: Session, *, activity: RuntimeSessionActivity, commit: bool
    ) -> None:
        """Write an operator or agent control message into the search corpus.

        Messages typed to an agent from the console, its progress lines and
        its replies are session content like a pushed transcript, so they are
        indexed as transcript messages. The stored summary is the text, so
        the corpus holds exactly what the timeline shows, masked the same way.
        The writer swallows its own failures, so a broken corpus never loses
        a message. Operator notes are skipped: the notes service owns them.

        Args:
            db: Database session.
            activity: The stored ``agent_control_message`` row.
            commit: Whether the writer commits its chunks.
        """
        from preloop.services.session_search_index import index_transcript_message

        if not activity.summary or activity.runtime_session_id is None:
            return
        if activity.id is None:
            db.flush()
        metadata = activity.metadata_ or {}
        # Delivered operator notes are indexed as ``operator_note`` chunks by
        # the notes service; indexing them here too would duplicate snippets.
        if metadata.get("kind") == "operator_note":
            return
        role = metadata.get("role")
        index_transcript_message(
            db,
            account_id=activity.account_id,
            runtime_session_id=activity.runtime_session_id,
            source_id=activity.id,
            text=activity.summary,
            role=role if isinstance(role, str) and role else "user",
            occurred_at=activity.timestamp,
            meta_data={"activity_type": activity.activity_type},
            commit=commit,
        )

    def command_message(
        self, db: Session, *, account_id: Any, command_id: str
    ) -> RuntimeSessionActivity | None:
        """Return the operator message row a command was recorded with.

        Its session is the command's tracking session: where progress and
        the reply of that command are stored.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.activity_type == "agent_control_message",
                self.model.metadata_["command_id"].astext == command_id,
                self.model.metadata_["source"].astext.is_distinct_from(
                    "agent_control_progress"
                ),
            )
            .order_by(self.model.timestamp.asc())
            .first()
        )

    def log_agent_control_progress(
        self,
        db: Session,
        *,
        account_id: Any,
        command_id: str,
        event_id: str,
        kind: str,
        summary: str,
        call_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        commit: bool = True,
    ) -> RuntimeSessionActivity | None:
        """Attach bounded progress to the server-owned command tracking session."""
        from preloop.utils.secret_scrubbing import scrub_secrets

        original = self.command_message(
            db, account_id=account_id, command_id=command_id
        )
        if original is None:
            return None
        identity = call_id if kind == "tool" and call_id else event_id
        existing = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == original.runtime_session_id,
                self.model.activity_type
                == ("tool_call" if kind == "tool" else "agent_control_message"),
                self.model.metadata_["command_id"].astext == command_id,
                self.model.metadata_["progress_id"].astext == identity,
            )
            .first()
        )
        if existing is not None:
            return existing
        if kind == "summary":
            # The turn-summary line ("Turn completed in N ms") is status, not
            # conversation: it is broadcast to live viewers but never stored.
            return original
        safe_summary = (scrub_secrets(summary) or "")[:2000]
        if kind == "assistant" and self._result_repeats_progress(
            db,
            account_id=account_id,
            command_id=command_id,
            text=safe_summary,
        ):
            # A late streaming copy of a reply that is already stored.
            return original
        metadata = {
            "command_id": command_id,
            "progress_id": identity,
            "source": "agent_control_progress",
            "role": "assistant",
        }
        if kind == "tool" and call_id and tool_name:
            source = (original.metadata_ or {}).get("source_metadata") or {}
            source = source if isinstance(source, dict) else {}
            return self.log_tool_call(
                db,
                account_id=account_id,
                runtime_session_id=original.runtime_session_id,
                server_name="native",
                tool_name=(scrub_secrets(tool_name) or "tool")[:100],
                status="detected",
                summary=safe_summary,
                metadata=metadata,
                flow_execution_id=source.get("flow_execution_id"),
                commit=commit,
            )
        return self.log_agent_control_message(
            db,
            account_id=account_id,
            runtime_session_id=original.runtime_session_id,
            message=safe_summary,
            status="running",
            metadata=metadata,
            commit=commit,
        )

    def log_agent_control_result(
        self,
        db: Session,
        *,
        account_id: Any,
        command_id: str,
        fallback_runtime_session_id: Any,
        status: str,
        message: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        timestamp: Optional[datetime] = None,
        commit: bool = True,
    ) -> RuntimeSessionActivity | None:
        """Persist a runtime result for a previously routed operator command."""
        original = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.activity_type == "agent_control_message",
                self.model.metadata_["command_id"].astext == command_id,
                self.model.metadata_["source"].astext.is_distinct_from(
                    "agent_control_progress"
                ),
            )
            .order_by(self.model.timestamp.desc())
            .first()
        )
        if original is not None and "result_status" in (original.metadata_ or {}):
            return original
        previous_result = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.metadata_["command_id"].astext == command_id,
                self.model.metadata_["source"].astext == "agent_control_result",
            )
            .first()
        )
        if previous_result is not None:
            return previous_result
        runtime_session_id = (
            original.runtime_session_id
            if original is not None
            else fallback_runtime_session_id
        )

        if original is not None:
            original.status = status
            original.metadata_ = {
                **(original.metadata_ or {}),
                "result_status": status,
            }
            db.add(original)

        if runtime_session_id is None:
            # A prompt meant to start a new session that the runtime refused
            # never got a session; the command row carries the error instead.
            if commit:
                db.commit()
            return original

        if not message:
            activity_timestamp = timestamp or datetime.now(timezone.utc)
            self._touch_runtime_session_and_agent(
                db,
                account_id=account_id,
                runtime_session_id=runtime_session_id,
                activity_timestamp=activity_timestamp,
            )
            if commit:
                db.commit()
            return original

        self._drop_progress_copies(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            command_id=command_id,
            message=message,
        )
        result_metadata = {
            **(metadata or {}),
            # Identity and deduplication markers belong to the server. Runtime
            # metadata must not disguise a result as another activity/command.
            "command_id": command_id,
            "role": "assistant",
            "direction": "agent_to_operator",
            "source": "agent_control_result",
        }
        return self.log_agent_control_message(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            message=message,
            status=status,
            metadata=result_metadata,
            timestamp=timestamp,
            commit=commit,
        )

    @staticmethod
    def _same_reply(progress_text: str, reply_text: str) -> bool:
        """Whether a stored progress line is a copy of the final reply.

        Progress lines are capped at 2000 characters, so a capped line that
        starts the reply is a copy too.
        """
        progress_text = progress_text.strip()
        reply_text = reply_text.strip()
        if not progress_text or not reply_text:
            return False
        if progress_text == reply_text:
            return True
        return len(progress_text) >= 2000 and reply_text.startswith(progress_text)

    def _result_repeats_progress(
        self, db: Session, *, account_id: Any, command_id: str, text: str
    ) -> bool:
        """Whether the command's stored reply already holds ``text``."""
        result = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.activity_type == "agent_control_message",
                self.model.metadata_["command_id"].astext == command_id,
                self.model.metadata_["source"].astext == "agent_control_result",
            )
            .first()
        )
        return result is not None and self._same_reply(text, result.summary or "")

    def _drop_progress_copies(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        command_id: str,
        message: str,
    ) -> None:
        """Delete streamed assistant lines that repeat the final reply.

        A runtime streams the reply as progress and then reports it as the
        result. Only the result is kept, so every client shows the reply once
        whatever it renders. Intermediate assistant text (between tool calls)
        differs from the reply and stays.
        """
        from preloop.models.crud import crud_session_search_document
        from preloop.models.models.session_search_document import (
            SOURCE_KIND_TRANSCRIPT_MESSAGE,
        )

        rows = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "agent_control_message",
                self.model.metadata_["command_id"].astext == command_id,
                self.model.metadata_["source"].astext == "agent_control_progress",
            )
            .all()
        )
        for row in rows:
            if not self._same_reply(row.summary or "", message):
                continue
            crud_session_search_document.delete_for_source(
                db, source_kind=SOURCE_KIND_TRANSCRIPT_MESSAGE, source_id=str(row.id)
            )
            db.delete(row)

    def first_prompts(
        self, db: Session, *, account_id: Any, runtime_session_ids: Sequence[Any]
    ) -> dict[str, str]:
        """The first prompt typed into each session, for untitled sessions.

        Args:
            db: Database session.
            account_id: Account the sessions belong to.
            runtime_session_ids: Sessions to look up.

        Returns:
            Session id to the first operator prompt or hook ``user_prompt``
            text. Agent replies, progress and interrupts are not prompts. A
            session whose first prompt is withheld is left out: a later one
            would be mistaken for the first.
        """
        wanted = [str(value) for value in runtime_session_ids]
        if not wanted:
            return {}
        role = self.model.metadata_["role"].astext
        kind = self.model.metadata_["kind"].astext
        first = (
            db.query(self.model.id)
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id.in_(wanted),
                self.model.summary.isnot(None),
                self.model.summary != "",
                or_(
                    self.model.activity_type == "user_prompt",
                    and_(
                        self.model.activity_type == "agent_control_message",
                        role.is_distinct_from("assistant"),
                        kind.is_distinct_from("interrupt"),
                        kind.is_distinct_from("operator_note"),
                    ),
                ),
            )
            .distinct(self.model.runtime_session_id)
            .order_by(self.model.runtime_session_id, self.model.timestamp.asc())
        )
        rows = db.query(self.model.runtime_session_id, self.model.summary).filter(
            self.model.id.in_(first), ~text_withheld()
        )
        return {str(session_id): summary for session_id, summary in rows}

    def list_for_runtime_session(
        self,
        db: Session,
        *,
        account_id: str,
        runtime_session_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> list[RuntimeSessionActivity]:
        """Return recent normalized activity for one runtime session."""
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
            )
            .order_by(self.model.timestamp.desc())
            .limit(limit)
            .offset(offset)
            .all()
        )

    # Keys of a model gateway call row that carry replayed conversation
    # history. The activity timeline never renders them (the console reads
    # model calls from the gateway-events endpoint), and on a long session
    # they are most of the row: 100 rows at about 70 KB each made the
    # timeline read multi-second on prod (#1586).
    GATEWAY_HISTORY_KEYS: tuple[str, ...] = (
        "conversation_preview",
        "tools",
        "tool_activity",
        "request",
        "response",
        "messages",
        "body_ref",
    )

    def list_timeline_rows_for_runtime_session(
        self,
        db: Session,
        *,
        account_id: str,
        runtime_session_id: str,
        limit: int = 100,
        operator_note_id: Optional[str] = None,
    ) -> list[Any]:
        """Return recent activity for the timeline, newest first.

        Content-free hook timestamps are excluded before the row limit. Other
        rows match ``list_for_runtime_session``, but a model gateway call
        comes back without its history keys, removed in SQL so Postgres never
        ships them. Every other activity type keeps its full metadata.
        A focused operator note adds at most one row from the same account
        and session, so older note links do not need an unbounded history read.
        """
        slim = self.model.metadata_
        for history_key in self.GATEWAY_HISTORY_KEYS:
            slim = slim.op("-")(history_key)
        metadata_column = case(
            (self.model.activity_type == "model_gateway_call", slim),
            else_=self.model.metadata_,
        ).label("metadata_")
        base_filters = (
            self.model.account_id == account_id,
            self.model.runtime_session_id == runtime_session_id,
            self.model.activity_type.notin_(HOOK_ACTIVITY_TYPES),
        )
        # Pick the newest ids first (the runtime_session_id index finds the
        # rows; the sort reads only id and timestamp), then project (and
        # strip) metadata only for those rows. Computing the slim
        # CASE before the top-N sort detoasted every row of a long session:
        # 8,178 rows and 1.78 GB of metadata took 10 s on prod (#1689).
        newest_ids = (
            db.query(self.model.id)
            .filter(*base_filters)
            .order_by(self.model.timestamp.desc())
            .limit(limit)
            .subquery()
        )
        query = db.query(
            self.model.id,
            self.model.activity_type,
            self.model.timestamp,
            self.model.tool_name,
            self.model.server_name,
            self.model.summary,
            self.model.status,
            self.model.api_key_id,
            metadata_column,
        )
        rows = (
            query.filter(self.model.id.in_(select(newest_ids.c.id)))
            .order_by(self.model.timestamp.desc())
            .all()
        )
        if operator_note_id and not any(
            (row.metadata_ or {}).get("note_id") == operator_note_id for row in rows
        ):
            focused = query.filter(
                *base_filters,
                self.model.activity_type == "agent_control_message",
                self.model.metadata_["kind"].astext == "operator_note",
                self.model.metadata_["note_id"].astext == operator_note_id,
            ).first()
            if focused is not None:
                rows.append(focused)
        return rows

    def add_transcript_messages(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        source: str,
        record: Any,
        timestamp: datetime,
        summary_limit: int,
    ) -> list[tuple[models.RuntimeSessionActivity, str]]:
        """Store a pushed transcript in source order without changing record times."""
        indexed = []
        for index, message in enumerate(record.transcript or []):
            activity = models.RuntimeSessionActivity(
                account_id=account_id,
                runtime_session_id=runtime_session_id,
                activity_type="transcript_message",
                status=message.role,
                summary=message.text[:summary_limit],
                metadata_={
                    "role": message.role,
                    "source": f"usage_ingest:{source}",
                    "external_id": record.external_id,
                    "conversation_id": record.conversation_id,
                    "message_index": index,
                },
                timestamp=message.timestamp or timestamp,
            )
            db.add(activity)
            indexed.append((activity, message.text))
        db.flush()
        return indexed

    def _timeline_order(self) -> tuple[Any, ...]:
        """Stable record order, including equal-time messages in pushed batches."""
        transcript = self.model.activity_type == "transcript_message"
        return (
            self.model.timestamp,
            case(
                (
                    transcript,
                    func.coalesce(self.model.metadata_["external_id"].astext, ""),
                ),
                else_="",
            ),
            case(
                (
                    transcript,
                    func.coalesce(
                        cast(self.model.metadata_["message_index"].astext, Integer), 0
                    ),
                ),
                else_=0,
            ),
            self.model.id,
        )

    def get_timeline_focus(
        self, db: Session, *, account_id: Any, runtime_session_id: Any, target: str
    ) -> Any:
        """Resolve a row, usage id or delivered note within the authorized session."""
        order = self._timeline_order()
        query = db.query(
            self.model.id,
            self.model.timestamp,
            order[1].label("external_id"),
            order[2].label("message_index"),
        ).filter(
            self.model.account_id == account_id,
            self.model.runtime_session_id == runtime_session_id,
        )
        try:
            activity_id = UUID(target)
        except ValueError:
            activity_id = None
        if activity_id is not None:
            row = query.filter(self.model.id == activity_id).first()
            if row is not None:
                return row
        return (
            query.filter(
                or_(
                    and_(
                        self.model.activity_type == "model_gateway_call",
                        self.model.metadata_["api_usage_id"].astext == target,
                    ),
                    and_(
                        self.model.activity_type == "agent_control_message",
                        or_(
                            self.model.metadata_["note_id"].astext == target,
                            self.model.metadata_["operator_note_id"].astext == target,
                        ),
                    ),
                )
            )
            .order_by(*order)
            .first()
        )

    def gateway_offset_around(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        target: str,
        limit: int,
        start_date: Optional[datetime] = None,
    ) -> int:
        """Locate the gateway page at a search target without walking older pages."""
        focus = self.get_timeline_focus(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            target=target,
        )
        if focus is None:
            raise ValueError("Activity target not found in this session")
        if start_date is not None and _utc_timestamp(focus.timestamp) < _utc_timestamp(
            start_date
        ):
            raise ValueError("Activity target not found in this session")
        newer = (
            db.query(self.model.id)
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "model_gateway_call",
                tuple_(self.model.timestamp, self.model.id)
                > tuple_(focus.timestamp, focus.id),
            )
            .count()
        )
        return max(0, newer - limit // 2)

    def optimization_window(
        self,
        db: Session,
        *,
        account_id: UUID,
        runtime_session_id: UUID,
        start_date: datetime | None,
        watermark: int | None,
        first: int,
        through: int | None,
        sources: Sequence[str],
        payloads: bool = False,
    ) -> dict[str, Any]:
        """Resolve retained requests against the same prompt intervals as Live.

        The reader revision excludes late arrivals, including backdated calls.
        Apply the source predicate *after* numbering the turns. On passive reads
        return aggregates only. Load request bodies only for an explicit action.
        """
        event = models.RuntimeSessionActivity
        scope = [
            event.account_id == account_id,
            event.runtime_session_id == runtime_session_id,
        ]
        if watermark is not None:
            scope.append(event.reader_revision <= watermark)
        if start_date is not None:
            scope.append(event.timestamp >= start_date)
        gateway = event.activity_type == "model_gateway_call"
        prompts, calls, end = db.execute(
            select(
                func.count().filter(prompt_boundary()),
                func.count().filter(gateway),
                func.coalesce(func.max(event.reader_revision), 0),
            ).where(*scope)
        ).one()
        total = prompts or calls
        last = total if through is None else through
        if last > total:
            raise ValueError(
                "This session has no recorded turns yet."
                if not total
                else f"This session has {total} turn{'' if total == 1 else 's'}."
            )
        if total and first > last:
            raise ValueError("From must not be after Through.")
        boundary = prompt_boundary() if prompts else gateway
        order = self._timeline_order()
        numbered = (
            select(
                event.id,
                event.timestamp,
                event.reader_revision,
                func.count().filter(boundary).over(order_by=order).label("turn"),
                case((boundary, 0), else_=1).label("position"),
            )
            .where(*scope, event.reader_revision <= end, or_(boundary, gateway))
            .subquery()
        )
        intervals = (
            select(
                numbered,
                func.first_value(numbered.c.id)
                .over(
                    partition_by=numbered.c.turn,
                    order_by=(numbered.c.position, numbered.c.timestamp, numbered.c.id),
                )
                .label("turn_id"),
            )
            .where(numbered.c.turn.between(first, last))
            .subquery()
        )
        meta = event.metadata_
        # A call stored before gateway_call_body has its request on the row.
        # For the others the content row says what the request held.
        stored = models.GatewayCallBody
        request = meta["request"]
        conditions = [
            gateway,
            or_(
                stored.has_request,
                and_(func.jsonb_typeof(request) == "object", request != {}),
            ),
            meta["capture_policy"]["content_capture_enabled"].astext.is_distinct_from(
                "false"
            ),
            meta["body_compaction"]["content_omitted_for_size"].astext.is_distinct_from(
                "true"
            ),
        ]
        if len(sources) < 5:
            kinds = {"agent": "assistant", "tool": "tool"}
            matches = [
                request[field].contains([{"role": kinds.get(source, source)}])
                for field in ("messages", "input")
                for source in sources
            ]
            roles = [kinds.get(source, source) for source in sources]
            if "tool" in sources:
                roles.append("function")
                matches.append(stored.has_tools)
            matches.append(stored.request_roles.overlap(roles))
            if "system" in sources:
                matches.extend(
                    [
                        stored.has_system,
                        request.has_key("system"),
                        request.has_key("instructions"),
                    ]
                )
            if "user" in sources:
                matches.extend(
                    [
                        request.has_key("prompt"),
                        func.jsonb_typeof(request["input"]) == "string",
                    ]
                )
            if "agent" in sources:
                matches.append(func.jsonb_typeof(meta["response"]) == "object")
            if "tool" in sources:
                matches.extend(
                    [
                        request.has_key("tools"),
                        request.has_key("functions"),
                        request["messages"].contains([{"role": "function"}]),
                        request["input"].contains([{"role": "function"}]),
                    ]
                )
            conditions.append(or_(*matches))
        join = event.id == intervals.c.id
        content = stored.id == body_ref_id(meta)
        payload_size = self.metadata_size_expression() + self.content_size_expression()
        aggregate = (
            select(
                func.count(),
                func.count(func.distinct(intervals.c.turn)),
                func.coalesce(func.sum(payload_size), 0),
                func.md5(
                    func.string_agg(
                        func.concat(
                            event.id,
                            "/",
                            event.reader_revision,
                            "/",
                            intervals.c.turn_id,
                        ),
                        aggregate_order_by(cast(",", Text), event.id),
                    )
                ),
            )
            .join_from(event, intervals, join)
            .outerjoin(stored, content)
            .where(*conditions)
        )
        count, turns, size, digest = db.execute(aggregate).one()
        too_large = size > MAX_ANALYSIS_BYTES
        fits_through = None
        if too_large and not payloads:
            # The furthest Through that keeps the selected content under the
            # limit: one turn before the first whose running total passes it.
            per_turn = (
                select(
                    intervals.c.turn.label("turn"),
                    func.sum(payload_size).label("size"),
                )
                .join_from(event, intervals, join)
                .outerjoin(stored, content)
                .where(*conditions)
                .group_by(intervals.c.turn)
                .subquery()
            )
            running = select(
                per_turn.c.turn,
                func.sum(per_turn.c.size)
                .over(order_by=per_turn.c.turn)
                .label("running"),
            ).subquery()
            over = db.execute(
                select(func.min(running.c.turn)).where(
                    running.c.running > MAX_ANALYSIS_BYTES
                )
            ).scalar()
            fits_through = (over if over is not None else last + 1) - 1
        result = dict(
            total=total,
            watermark=end,
            through=last,
            requests=count,
            turns=turns,
            digest=digest,
            too_large=too_large,
            fits_through=fits_through,
        )
        if payloads:
            if result["too_large"]:
                raise ValueError("Choose a smaller range of recorded turns.")
            rows = db.execute(
                select(
                    event.id,
                    event.timestamp,
                    event.metadata_,
                    intervals.c.turn_id,
                    intervals.c.turn,
                    event.reader_revision,
                )
                .join_from(event, intervals, join)
                .outerjoin(stored, content)
                .where(*conditions)
                .order_by(event.timestamp, event.id)
            ).all()
            if len(rows) != count:
                raise ValueError("The recorded turns changed. Review again.")
            payloads_read = crud_gateway_call_body.hydrate(
                db, [row.metadata_ for row in rows]
            )
            result["rows"] = [
                SimpleNamespace(**{**row._mapping, "metadata_": payload})
                for row, payload in zip(rows, payloads_read, strict=True)
            ]
        return result

    def turn_window(
        self,
        db: Session,
        *,
        account_id: UUID,
        runtime_session_id: UUID,
        limit: int,
        before: str | None,
        after: str | None,
        around: str | None,
        changed_since: int | None,
        count_only: bool,
        costs: bool,
        captured_since: datetime | None,
    ) -> dict[str, Any]:
        """Seek by event key and aggregate only the requested prompt intervals.

        User prompts delimit turns. Gateway-only sessions use the same fallback
        as the activity timeline. A change revision is independent of event time,
        so a late receipt invalidates the interval containing its timestamp.

        Control history is never dropped. Messages recorded before the first
        prompt open one leading turn, and a session with neither prompts nor
        model calls pages its conversation messages one per row.

        ``captured_since`` is the account's history cutoff. Text from captured
        requests older than it is left out, as the gateway event reads do.
        """
        event = models.RuntimeSessionActivity
        scope = (
            event.account_id == account_id,
            event.runtime_session_id == runtime_session_id,
        )
        conversation = event.activity_type.in_(CONVERSATION_MESSAGE_TYPES)
        prompts, calls, messages, watermark = db.execute(
            select(
                func.count().filter(prompt_boundary()),
                func.count().filter(event.activity_type == "model_gateway_call"),
                func.count().filter(conversation),
                func.coalesce(func.max(event.reader_revision), 0),
            ).where(*scope)
        ).one()
        order = self._timeline_order()
        key = tuple_(*order)
        boundary: Any
        total = prompts or calls or messages
        if prompts:
            boundary = prompt_boundary()
            lead = self._leading_message(db, scope, order)
            if lead is not None:
                boundary = or_(boundary, event.id == lead)
                total += 1
        elif calls:
            boundary = event.activity_type == "model_gateway_call"
        else:
            boundary = conversation
        result: dict[str, Any] = {
            "total": total,
            "watermark": watermark,
            "items": [],
        }
        if count_only:
            return result
        base = select(
            event.timestamp,
            order[1].label("external_id"),
            order[2].label("message_index"),
            event.id,
        ).where(*scope, boundary)
        descending = [col.desc() for col in order]
        query = base
        forward = after is not None
        if before or after or around:
            focus = self.get_timeline_focus(
                db,
                account_id=account_id,
                runtime_session_id=runtime_session_id,
                target=before or after or around or "",
            )
            if focus is None:
                raise LookupError("Turn not found")
            # A link can name an event within a turn (including a gateway usage id).
            anchor = db.execute(
                base.where(
                    key
                    <= tuple_(
                        focus.timestamp,
                        focus.external_id,
                        focus.message_index,
                        focus.id,
                    )
                )
                .order_by(*descending)
                .limit(1)
            ).first()
            if anchor is None:
                raise LookupError("Turn not found")
            if around:
                left = db.execute(
                    base.where(key <= tuple_(*anchor))
                    .order_by(*descending)
                    .limit(limit // 2 + 1)
                ).all()
                query = base.where(key >= tuple_(*left[-1]))
                forward = True
            else:
                query = base.where(
                    key > tuple_(*anchor) if after else key < tuple_(*anchor)
                )
        if changed_since is not None:
            if watermark == changed_since:
                return result
            if watermark < changed_since:
                return {**result, "reset": True}
            # Seek backwards once per changed event, without reading payloads.
            changes = (
                select(
                    event.timestamp,
                    order[1].label("external_id"),
                    order[2].label("message_index"),
                    event.id,
                )
                .where(*scope, event.reader_revision > changed_since)
                .subquery()
            )
            parent = (
                base.with_only_columns(event.id)
                .where(key <= tuple_(*changes.c))
                .correlate(changes)
                .order_by(*descending)
                .limit(1)
                .scalar_subquery()
            )
            query = base.where(event.id.in_(select(parent).select_from(changes)))
        selected = list(
            db.execute(
                query.order_by(*(order if forward else descending)).limit(limit + 1)
            )
        )
        more = len(selected) > limit
        if more:
            selected.pop()
        if not forward:
            selected.reverse()
        if not selected:
            return result
        if changed_since is not None and more:
            return {**result, "reset": True}
        if changed_since is None:
            if (not forward and more) or (
                forward
                and db.scalar(select(base.where(key < tuple_(*selected[0])).exists()))
            ):
                result["next_before"] = str(selected[0].id)
            if (forward and more) or (not forward and before):
                result["next_after"] = str(selected[-1].id)
        result["items"] = self._turn_facts(
            db,
            scope,
            base,
            order,
            selected,
            costs=costs,
            captured_since=captured_since,
        )
        return result

    def _leading_message(
        self, db: Session, scope: tuple[Any, ...], order: tuple[Any, ...]
    ) -> UUID | None:
        """The first conversation message recorded before the first prompt.

        Two keyset probes, each one row: the first prompt, then the first
        message strictly before it. ``None`` when the session opens on a
        prompt, so ordinary sessions keep exactly their prompt turns.
        """
        event = models.RuntimeSessionActivity
        key = tuple_(*order)
        first = db.execute(
            select(*order).where(*scope, prompt_boundary()).order_by(*order).limit(1)
        ).first()
        if first is None:
            return None
        return db.scalar(
            select(event.id)
            .where(
                *scope,
                event.activity_type.in_(CONVERSATION_MESSAGE_TYPES),
                key < tuple_(*first),
            )
            .order_by(*order)
            .limit(1)
        )

    def _turn_facts(
        self,
        db: Session,
        scope: tuple[Any, ...],
        base: Any,
        order: tuple[Any, ...],
        selected: list[Any],
        *,
        costs: bool,
        captured_since: datetime | None,
    ) -> list[Any]:
        """Bound each returned turn to two previews and eight tool decisions."""
        from preloop.schemas.session_reader import ToolMarker, Turn
        from preloop.services.session_search_index import redact_text

        event = models.RuntimeSessionActivity
        ids = [row.id for row in selected]
        turns = {row.id: Turn(id=row.id, timestamp=row.timestamp) for row in selected}
        # A lateral keyset probe supplies the exclusive upper boundary, even
        # for a sparse changed-turn page with non-adjacent prompts.
        starts = base.where(event.id.in_(ids)).subquery()
        key = tuple_(*order)
        ends = (
            base.where(key > tuple_(*starts.c))
            .correlate(starts)
            .order_by(*order)
            .limit(1)
            .lateral()
        )
        bounds = (
            select(
                starts,
                ends.c.timestamp.label("end_ts"),
                ends.c.external_id.label("end_ext"),
                ends.c.message_index.label("end_pos"),
                ends.c.id.label("end_id"),
            )
            .select_from(starts)
            .outerjoin(ends, true())
            .subquery()
        )
        b = bounds.c
        within = and_(
            *scope,
            event.timestamp >= b.timestamp,
            key >= tuple_(b.timestamp, b.external_id, b.message_index, b.id),
            or_(
                b.end_id.is_(None),
                key < tuple_(b.end_ts, b.end_ext, b.end_pos, b.end_id),
            ),
        )
        gateway = event.activity_type == "model_gateway_call"
        role = case(
            (event.activity_type == "tool_call", "tool"),
            (gateway, "model"),
            # A reply that opens a turn (leading or control-only history)
            # stays a reply; only a person's message reads as the prompt.
            (
                and_(
                    event.activity_type.in_(CONVERSATION_MESSAGE_TYPES),
                    event.metadata_["role"].astext == "assistant",
                ),
                "answer",
            ),
            (event.id == b.id, "prompt"),
        )
        meta = event.metadata_
        tokens = meta["total_tokens"].astext
        cost = meta["estimated_cost"].astext
        priced = and_(gateway, cost.op("~")(r"^[0-9]{1,15}(\.[0-9]{1,18})?$"))
        unit = case((priced, func.upper(func.coalesce(meta["currency"].astext, "USD"))))
        # A refused request used no tokens, so it misses no price.
        used = func.coalesce(tokens, "").op("~")("^0*[1-9][0-9]*$")
        ranked = (
            select(
                b.id.label("turn_id"),
                b.end_ts,
                event.id,
                role.label("role"),
                func.row_number()
                .over(partition_by=(b.id, role), order_by=[col.desc() for col in order])
                .label("ordinal"),
                func.count().over(partition_by=(b.id, role)).label("marker_count"),
                func.sum(
                    case(
                        (
                            and_(gateway, tokens.op("~")("^[0-9]{1,15}$")),
                            cast(tokens, BigInteger),
                        )
                    )
                )
                .over(partition_by=b.id)
                .label("tokens"),
                func.sum(case((priced, cast(cost, Float))))
                .over(partition_by=b.id)
                .label("cost"),
                func.min(unit).over(partition_by=b.id).label("low"),
                func.max(unit).over(partition_by=b.id).label("high"),
                func.count()
                .filter(gateway, priced.is_not(True), used)
                .over(partition_by=b.id)
                .label("unpriced"),
            )
            .select_from(bounds)
            .join(event, within)
            .where(role.is_not(None))
            .subquery()
        )
        r = ranked.c
        withheld = text_withheld()
        facts = (
            select(
                ranked,
                event.status,
                func.left(event.tool_name, 80).label("name"),
                case((r.role == "prompt", withheld), else_=False).label("hidden"),
                case(
                    (
                        and_(r.role.in_(("prompt", "answer")), ~withheld),
                        func.left(event.summary, 513),
                    )
                ).label("preview"),
                case(
                    (
                        r.role == "model",
                        func.left(
                            func.coalesce(
                                meta["model_alias"].astext, meta["model"].astext
                            ),
                            128,
                        ),
                    )
                ).label("model"),
                case((r.role == "tool", func.left(meta["decision"].astext, 32))).label(
                    "decision"
                ),
            )
            .join(event, event.id == r.id)
            .where(r.ordinal <= case((r.role == "tool", 8), else_=1))
            .order_by(r.ordinal.desc())
        )
        paid = self._covered_requests(db, bounds, within) if costs else {}
        # Turns that a hook opened without text, or a model call opened.
        hooked: set[UUID] = set()
        unread: set[UUID] = set()
        for item in db.execute(facts):
            turn = turns[item.turn_id]
            if item.role == "prompt" and not item.preview and not item.hidden:
                hooked.add(turn.id)
                unread.add(turn.id)
            elif item.role == "model" and item.id == turn.id:
                unread.add(turn.id)
            turn.next_timestamp = item.end_ts
            if item.role == "tool":
                turn.tool_count = item.marker_count
                turn.truncated |= item.marker_count > 8
                choice = item.decision or item.status
                decision = {
                    "allow": "allowed",
                    "approved": "allowed",
                    "allowed": "allowed",
                    "hold": "held",
                    "held": "held",
                    "pending_approval": "held",
                    "deny": "denied",
                    "refused": "denied",
                    "denied": "denied",
                    "blocked": "denied",
                }.get(choice, "unknown")
                turn.tools.append(
                    ToolMarker.model_validate(
                        {"id": item.id, "name": item.name, "decision": decision}
                    )
                )
            elif item.role == "model":
                turn.last_gateway_id = item.id
                turn.model = item.model
                turn.total_tokens = (
                    int(item.tokens) if item.tokens is not None else None
                )
                if costs:
                    requests, known, covered = paid.get(turn.id, (0, 0, 0))
                    turn.request_count = requests
                    turn.covered_requests = covered if known == requests else None
                    # A covered request has no price of its own and misses none.
                    turn.unpriced_requests = max(0, item.unpriced - covered)
                    turn.currency = (
                        (item.low or "USD") if item.low == item.high else "MIXED"
                    )
                    turn.estimated_cost = item.cost if item.low == item.high else None
            elif item.preview:
                preview = redact_text(item.preview)[0][:512]
                turn.truncated |= len(item.preview) > 512
                if item.role == "prompt":
                    turn.prompt = preview
                else:
                    turn.answer = preview
        if unread:
            captured = self._captured_prompts(
                db, bounds, within, order, unread, captured_since
            )
            for turn_id, prompt in captured.items():
                turns[turn_id].prompt = (
                    prompt if len(prompt) <= 512 else prompt[:511] + "…"
                )
        for turn_id in hooked:
            turn = turns[turn_id]
            # The first request of a running turn is stored when it ends.
            turn.prompt_missing = turn.prompt is None and bool(
                turn.last_gateway_id or turn.next_timestamp
            )
        return list(turns.values())

    def _covered_requests(
        self, db: Session, bounds: Any, within: Any
    ) -> dict[UUID, tuple[int, int, int]]:
        """Count, per turn, requests, those with a usage record and covered ones.

        A request says itself which usage record it wrote. Coverage is read
        from that record alone, by primary key, and never from the session:
        a request without a record is counted and stays unknown.
        """
        event = models.RuntimeSessionActivity
        usage = models.ApiUsage
        named = event.metadata_["api_usage_id"].astext
        record = case(
            (
                named.op("~*")("^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"),
                cast(named, PG_UUID(as_uuid=True)),
            )
        )
        rows = db.execute(
            select(
                bounds.c.id,
                func.count(event.id),
                func.count(usage.id),
                func.count(usage.id).filter(usage.cost_source == "subscription"),
            )
            .select_from(bounds)
            .join(event, and_(within, event.activity_type == "model_gateway_call"))
            .outerjoin(
                usage,
                and_(usage.id == record, usage.account_id == event.account_id),
            )
            .group_by(bounds.c.id)
        )
        return {turn: (asked, known, paid) for turn, asked, known, paid in rows}

    def _captured_prompts(
        self,
        db: Session,
        bounds: Any,
        within: Any,
        order: tuple[Any, ...],
        turn_ids: set[UUID],
        since: datetime | None,
    ) -> dict[UUID, str]:
        """The text a person typed, from the first requests of each turn.

        Hooks report that a person prompted, never the text. The captured
        request has it, masked when it was stored. The newest message of a
        request is what the call adds: a prompt, or a tool's output. One
        statement reads all turns, and a few calls of each.
        """
        from preloop.services.session_search_index import redact_text

        event = models.RuntimeSessionActivity
        meta = event.metadata_
        stored = models.GatewayCallBody
        preview = func.coalesce(
            stored.preview["conversation_preview"], meta["conversation_preview"]
        )
        calls = (
            select(
                event.timestamp.label("at"),
                event.id,
                # The newest messages only: a request can replay a long history.
                # A prompt that an earlier call stored is present as an excerpt,
                # older than every message this call added.
                func.jsonb_build_array(
                    func.jsonb_build_object(
                        "role",
                        "user",
                        "text",
                        func.jsonb_extract_path(
                            preview, "metadata", "last_user_excerpt"
                        ),
                    )
                )
                .op("||", return_type=JSONB)(
                    func.jsonb_path_query_array(
                        func.jsonb_extract_path(preview, "messages"),
                        cast("$[last - 11 to last]", JSONPATH),
                    )
                )
                .label("messages"),
                # Rows stored before the preview kept the ids of tool calls.
                func.jsonb_path_exists(
                    meta,
                    cast(
                        '$.request.messages[last].content[*] ? (@.type == "tool_result")',
                        JSONPATH,
                    ),
                ).label("tool_output"),
            )
            .select_from(event)
            .outerjoin(stored, stored.id == body_ref_id(meta))
            .where(
                within,
                event.activity_type == "model_gateway_call",
                ~text_withheld(),
                event.timestamp >= since if since is not None else true(),
            )
            .correlate(bounds)
            .order_by(*order)
            .limit(PROMPT_CALLS)
            .lateral()
        )
        entry = (
            func.jsonb_array_elements(calls.c.messages)
            .table_valued(column("value", JSONB), with_ordinality="position")
            .render_derived()
        )
        message = entry.c.value
        # A shortened message keeps what the person typed beside the text.
        typed_text = func.coalesce(message["typed_text"], message["text"])
        body = func.btrim(
            func.regexp_replace(
                case(
                    (
                        func.jsonb_typeof(typed_text) == "string",
                        typed_text.op("#>>")(cast([], ARRAY(Text))),
                    )
                ),
                "<system-reminder>.*?</system-reminder>",
                "",
                "g",
            ),
            " \t\r\n",
        )
        newest = (
            select(
                func.lower(message["role"].astext).label("role"),
                func.left(body, 1024).label("text"),
                message.has_key("tool_call_ids").label("tool_output"),
            )
            .select_from(entry)
            .where(
                message["source"].astext.is_distinct_from("response"),
                func.lower(message["role"].astext).notin_(("system", "developer")),
                body != "",
                body.op("!~")(INJECTED_TEXT),
            )
            .order_by(entry.c.position.desc())
            .limit(1)
            .lateral()
        )
        rows = db.execute(
            select(bounds.c.id, newest.c.text)
            .select_from(bounds)
            .join(calls, true())
            .join(newest, true())
            .where(
                bounds.c.id.in_(turn_ids),
                newest.c.role == "user",
                ~newest.c.tool_output,
                calls.c.tool_output.is_not(True),
            )
            .order_by(calls.c.at, calls.c.id)
        )
        found: dict[UUID, str] = {}
        for turn_id, typed in rows:
            if not typed.startswith(SIDE_REQUESTS):
                found.setdefault(turn_id, redact_text(typed)[0])
        return found

    def opening_prompts(
        self,
        db: Session,
        *,
        account_id: UUID,
        session_ids: list[UUID],
        captured_since: datetime | None,
    ) -> dict[UUID, str]:
        """What each session was asked first, from its captured requests.

        A session with a withheld prompt is left out: a request holds the same
        text under an id of its own.
        """
        event = models.RuntimeSessionActivity
        session = models.RuntimeSession
        withheld = set(db.scalars(sessions_with_withheld_prompt(session_ids)))
        session_ids = [id for id in session_ids if id not in withheld]
        if not session_ids:
            return {}
        bounds = (
            select(session.id)
            .where(session.account_id == account_id, session.id.in_(session_ids))
            .subquery()
        )
        return self._captured_prompts(
            db,
            bounds,
            and_(
                event.account_id == account_id,
                event.runtime_session_id == bounds.c.id,
            ),
            (event.timestamp, event.id),
            set(session_ids),
            captured_since,
        )

    def list_timeline_turn_page(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        limit: int,
        before: Optional[str] = None,
        after: Optional[str] = None,
        around: Optional[str] = None,
        start_date: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Read complete prompt turns, with a bounded continuation for huge turns.

        Hook prompts and pushed user messages mark turns. Sessions without either
        use model calls, then individual activity rows, as their boundaries. Only
        the selected rows have their metadata projected. Cursors are row ids in
        this account and session; inserts at the head cannot shift older pages.
        """
        order = self._timeline_order()
        order_key = tuple_(*order)

        def key(row: Any) -> tuple[Any, ...]:
            return (row.timestamp, row.external_id, row.message_index, row.id)

        base = db.query(self.model).filter(
            self.model.account_id == account_id,
            self.model.runtime_session_id == runtime_session_id,
        )
        if start_date is not None:
            base = base.filter(self.model.timestamp >= start_date)
        boundary = or_(
            self.model.activity_type == "user_prompt",
            and_(
                self.model.activity_type == "transcript_message",
                self.model.metadata_["role"].astext == "user",
            ),
        )
        if base.filter(boundary).with_entities(self.model.id).first() is None:
            boundary = self.model.activity_type == "model_gateway_call"
            if base.filter(boundary).with_entities(self.model.id).first() is None:
                boundary = self.model.activity_type.notin_(HOOK_ACTIVITY_TYPES)
        turns = base.filter(boundary).with_entities(
            self.model.timestamp,
            order[1].label("external_id"),
            order[2].label("message_index"),
            self.model.id,
        )
        focus = None
        upper = None
        if before or after or around:
            focus = self.get_timeline_focus(
                db,
                account_id=account_id,
                runtime_session_id=runtime_session_id,
                target=before or after or around,
            )
            if focus is None or (
                start_date is not None
                and _utc_timestamp(focus.timestamp) < _utc_timestamp(start_date)
            ):
                raise ValueError("Activity target not found in this session")
        if before:
            upper = key(focus)
        elif after:
            # Start at the first remaining row. When it begins a new turn,
            # counting the cursor's completed turn would yield an empty page
            # for limit=1. Hook-only boundaries cannot supply visible rows.
            first_remaining = (
                base.filter(
                    self.model.activity_type.notin_(HOOK_ACTIVITY_TYPES),
                    order_key > tuple_(*key(focus)),
                )
                .with_entities(
                    self.model.id,
                    self.model.timestamp,
                    order[1].label("external_id"),
                    order[2].label("message_index"),
                )
                .order_by(*order)
                .first()
            )
            if first_remaining is not None:
                later = (
                    turns.filter(order_key > tuple_(*key(first_remaining)))
                    .order_by(*order)
                    .limit(limit)
                    .all()
                )
                if len(later) == limit:
                    upper = key(later[-1])
        elif around:
            # Half the page follows the match; the other half precedes it.
            later = (
                turns.filter(order_key > tuple_(*key(focus)))
                .order_by(*order)
                .limit(max(limit // 2, 1))
                .all()
            )
            if len(later) == max(limit // 2, 1):
                upper = key(later[-1])
        candidates = turns
        if upper is not None:
            candidates = candidates.filter(order_key < tuple_(*upper))
        selected = (
            candidates.order_by(*(column.desc() for column in order))
            .limit(limit + 1)
            .all()
        )
        more_turns = len(selected) > limit
        selected = selected[:limit]
        lower = key(selected[-1]) if selected and more_turns else None
        timeline = base.filter(self.model.activity_type.notin_(HOOK_ACTIVITY_TYPES))
        rows_query = timeline
        if after:
            lower = key(focus)
            rows_query = rows_query.filter(order_key > tuple_(*lower))
        elif lower is not None:
            rows_query = rows_query.filter(order_key >= tuple_(*lower))
        if upper is not None:
            rows_query = rows_query.filter(order_key < tuple_(*upper))
        # An unusually long single turn still has a recoverable continuation.
        row_limit = 2000
        read_order = order if after else tuple(column.desc() for column in order)
        rebound = False
        ids = (
            rows_query.with_entities(self.model.id)
            .order_by(*read_order)
            .limit(row_limit + 1)
            .all()
        )
        truncated = len(ids) > row_limit
        if (
            around
            and not before
            and not after
            and truncated
            and focus.id not in {row.id for row in ids[:row_limit]}
        ):
            # A very long turn may push the target outside the tail cap. Bound
            # this exceptional page around the target itself instead.
            later = (
                rows_query.filter(order_key > tuple_(*key(focus)))
                .with_entities(
                    self.model.timestamp,
                    order[1].label("external_id"),
                    order[2].label("message_index"),
                    self.model.id,
                )
                .order_by(*order)
                .offset(row_limit // 2)
                .first()
            )
            if later is not None:
                rebound = True
                upper = key(later)
                rows_query = rows_query.filter(order_key < tuple_(*upper))
                ids = (
                    rows_query.with_entities(self.model.id)
                    .order_by(*(column.desc() for column in order))
                    .limit(row_limit + 1)
                    .all()
                )
        truncated = len(ids) > row_limit
        ids = ids[:row_limit]
        slim = self.model.metadata_
        for history_key in self.GATEWAY_HISTORY_KEYS:
            slim = slim.op("-")(history_key)
        rows = (
            db.query(
                self.model.id,
                self.model.activity_type,
                self.model.timestamp,
                self.model.tool_name,
                self.model.server_name,
                self.model.summary,
                self.model.status,
                self.model.api_key_id,
                case(
                    (self.model.activity_type == "model_gateway_call", slim),
                    else_=self.model.metadata_,
                ).label("metadata_"),
            )
            .filter(self.model.id.in_([row.id for row in ids]))
            .order_by(*(column.desc() for column in order))
            .all()
        )
        has_more = False
        has_newer = False
        if rows:
            edges = (
                timeline.with_entities(
                    self.model.id,
                    self.model.timestamp,
                    order[1].label("external_id"),
                    order[2].label("message_index"),
                )
                .filter(self.model.id.in_([rows[0].id, rows[-1].id]))
                .all()
            )
            edge_keys = {row.id: key(row) for row in edges}
            has_more = (
                timeline.filter(order_key < tuple_(*edge_keys[rows[-1].id]))
                .with_entities(self.model.id)
                .first()
                is not None
            )
            has_newer = (
                timeline.filter(order_key > tuple_(*edge_keys[rows[0].id]))
                .with_entities(self.model.id)
                .first()
                is not None
            )
        return {
            "rows": rows,
            "has_more": has_more,
            "next_before": str(rows[-1].id) if has_more else None,
            "has_newer": has_newer,
            "next_after": str(rows[0].id) if has_newer else None,
            "window_start": rows[-1].timestamp
            if truncated and rows
            else (lower[0] if lower else None),
            "window_end": rows[0].timestamp
            if after and truncated and rows
            else (upper[0] if upper else None),
            "partial_turn": truncated or rebound,
        }

    def list_tool_calls_page(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        before_timestamp: Optional[datetime] = None,
        before_activity_id: Optional[Any] = None,
        limit: int = 100,
    ) -> list[RuntimeSessionActivity]:
        """Return one page of a session's tool calls, newest first.

        Keyed on ``(timestamp, id)`` so a backfill can walk a long session
        across passes without an offset skipping rows written in between.
        """
        stmt = db.query(self.model).filter(
            self.model.account_id == account_id,
            self.model.runtime_session_id == runtime_session_id,
            self.model.activity_type == "tool_call",
        )
        if before_timestamp is not None and before_activity_id is not None:
            stmt = stmt.filter(
                tuple_(self.model.timestamp, self.model.id)
                < tuple_(before_timestamp, before_activity_id)
            )
        return (
            stmt.order_by(self.model.timestamp.desc(), self.model.id.desc())
            .limit(max(1, int(limit)))
            .all()
        )

    def captured_tools(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        since: Optional[datetime] = None,
        limit: int = 10,
    ) -> list[tuple[datetime, Any]]:
        """Return the stored tool entries of the newest model calls.

        Only the ``tools`` key leaves the database, not the captured bodies.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session id.
            since: Retention cutoff; older rows are not returned.
            limit: Model calls to read. The last ones often ask for no tool.

        Returns:
            Time and tool entries per model call, newest first.
        """
        event = self.model
        rows = db.query(event.timestamp, event.metadata_["tools"]).filter(
            event.account_id == account_id,
            event.runtime_session_id == runtime_session_id,
            event.activity_type == "model_gateway_call",
            event.timestamp >= since if since is not None else true(),
        )
        order = (event.timestamp.desc(), event.id.desc())
        return [(at, tools) for at, tools in rows.order_by(*order).limit(limit)]

    def newest_tool_call(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        since: Optional[datetime] = None,
    ) -> Optional[RuntimeSessionActivity]:
        """Return the newest tool call on a session's timeline, if any."""
        newest = self.list_tool_calls_page(
            db, account_id=account_id, runtime_session_id=runtime_session_id, limit=1
        )
        if not newest or (since is not None and newest[0].timestamp < since):
            return None
        return newest[0]

    def runner_tool_result(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        after: datetime,
        call_ids: Collection[str],
        id_keys: Collection[str],
    ) -> Optional[RuntimeSessionActivity]:
        """Return the result a runner session recorded for one tool call.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session id.
            after: Time of the call, which bounds the scan.
            call_ids: The harness's ids of the call.
            id_keys: Names under which the harnesses store such an id.

        Returns:
            The first result with one of the ids, or None.
        """
        if not call_ids:
            return None
        data = self.model.metadata_["payload"]["data"]
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "tool_result",
                self.model.timestamp >= after,
                or_(*(data[key].astext.in_(call_ids) for key in id_keys)),
            )
            .order_by(self.model.timestamp, self.model.id)
            .first()
        )

    def list_model_gateway_calls_for_session(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        start_date: Optional[datetime] = None,
        tail: Optional[int] = None,
        limit: int = 25,
        offset: int = 0,
        metadata_only: bool = False,
        before: Optional[tuple[datetime, Any]] = None,
        extra: int = 0,
    ) -> list[Any]:
        """Return latest-first model gateway call activities for one session.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session id.
            start_date: Retention cutoff; older rows are not returned.
            tail: Legacy alias for a latest-first page size (capped at 200).
            limit: Page size (capped at 100, or 5000 with ``metadata_only``).
            offset: Rows to skip. Ignored when ``before`` is given.
            metadata_only: Return only compact metadata fields.
            before: Keyset cursor ``(timestamp, id)``. Only rows strictly
                older than it are returned, so a page does not shift when
                new calls land at the head while an operator reads back.
            extra: Rows to read past the page size. A caller asks for one to
                learn whether an older page exists without counting the
                session.

        Returns:
            Rows of ``(id, timestamp, activity_type, metadata_)``, newest
            first, ties broken by id. Request and response are never part of
            ``metadata_``, and the texts of its previews are capped.
        """
        metadata_column = (
            self.model.metadata_.op("-")("request")
            .op("-")("response")
            .op("-")("messages")
            .label("metadata_")
        )
        if metadata_only:
            metadata_column = func.jsonb_build_object(
                "metadata_only",
                True,
                "api_usage_id",
                self.model.metadata_["api_usage_id"].astext,
                "model_alias",
                self.model.metadata_["model_alias"].astext,
                "provider_name",
                self.model.metadata_["provider_name"].astext,
                "endpoint",
                self.model.metadata_["endpoint"].astext,
                "endpoint_kind",
                self.model.metadata_["endpoint_kind"].astext,
                "status_code",
                self.model.metadata_["status_code"].astext,
                "outcome",
                self.model.metadata_["outcome"].astext,
                "error_detail",
                self.model.metadata_["error_detail"].astext,
                "upstream_request_id",
                self.model.metadata_["upstream_request_id"].astext,
                "request_fingerprint",
                self.model.metadata_["request_fingerprint"].astext,
                "gateway_attempt",
                self.model.metadata_["gateway_attempt"].astext,
                "is_retry",
                self.model.metadata_["is_retry"].astext,
                "retry_of_api_usage_id",
                self.model.metadata_["retry_of_api_usage_id"].astext,
                "prompt_tokens",
                self.model.metadata_["prompt_tokens"].astext,
                "completion_tokens",
                self.model.metadata_["completion_tokens"].astext,
                "total_tokens",
                self.model.metadata_["total_tokens"].astext,
                "estimated_cost",
                self.model.metadata_["estimated_cost"].astext,
                "tool_name",
                self.model.metadata_["tool_name"].astext,
            ).label("metadata_")
        query = (
            db.query(
                self.model.id,
                self.model.timestamp,
                self.model.activity_type,
                metadata_column,
            )
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.timestamp >= start_date if start_date is not None else True,
                self.model.activity_type == "model_gateway_call",
            )
            .order_by(self.model.timestamp.desc(), self.model.id.desc())
        )
        # The endpoint states the same page size: 200 for a tail, 5000 for a
        # metadata-only page, 100 otherwise.
        limit = (
            min(tail, 200)
            if tail
            else min(max(limit, 1), 5000 if metadata_only else 100)
        )
        if before is not None:
            query = query.filter(
                tuple_(self.model.timestamp, self.model.id) < tuple_(*before)
            )
            query = query.limit(limit + max(extra, 0))
        else:
            query = query.limit(limit + max(extra, 0)).offset(max(offset, 0))
        if metadata_only:
            return query.all()
        return crud_gateway_call_body.hydrate_rows(db, query.all(), ("preview",))

    def list_full_model_gateway_call_payloads_for_session(
        self,
        db: Session,
        *,
        start_date: Optional[datetime] = None,
        account_id: Any,
        runtime_session_id: Any,
        limit: int = 50,
    ) -> list[Any]:
        """Return latest-first gateway call rows with their complete payloads.

        Unlike :meth:`list_model_gateway_calls_for_session`, the returned
        ``metadata_`` retains the captured ``request``/``response`` payloads so
        callers can analyze full message and tool-schema content.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session id.
            limit: Maximum number of rows (capped at 100).

        Returns:
            Rows of ``(id, timestamp, metadata_)`` ordered latest-first.
        """
        rows = (
            db.query(self.model.id, self.model.timestamp, self.model.metadata_)
            .filter(
                self.model.account_id == account_id,
                self.model.timestamp >= start_date if start_date is not None else True,
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "model_gateway_call",
            )
            .order_by(self.model.timestamp.desc())
            .limit(min(max(limit, 1), 100))
            .all()
        )
        return crud_gateway_call_body.hydrate_rows(db, rows)

    def list_bounded_model_gateway_call_payloads_for_session(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        start_date: datetime,
        end_date: datetime,
        after: tuple[datetime, Any] | None = None,
        limit: int = 20,
        max_payload_bytes: int = 2_000_000,
        newest_first: bool = False,
    ) -> tuple[
        list[Any], list[tuple[Any, datetime]], tuple[datetime, Any] | None, bool
    ]:
        """Read an oldest-first payload page under a SQL-enforced byte budget.

        Returns fetched rows, oversized activity IDs, and the last inspected
        cursor, and whether every capture in the requested window was read.
        Callers must record skipped IDs as incomplete evidence.
        Payloads, stored content included, are measured in PostgreSQL before
        they cross the DB connection; the fetch repeats the size predicate to
        protect against concurrent edits.
        The size comes from the stored ``metadata_bytes`` column; only rows
        written before that column existed (and not yet backfilled) fall back
        to serialising the value, which detoasts it.
        """
        stored = models.GatewayCallBody
        content = stored.id == body_ref_id(self.model.metadata_)
        size = self.metadata_size_expression() + self.content_size_expression()
        query = (
            db.query(self.model.id, self.model.timestamp, size)
            .outerjoin(stored, content)
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "model_gateway_call",
                self.model.timestamp >= start_date,
                self.model.timestamp <= end_date,
            )
        )
        if after is not None:
            query = query.filter(
                tuple_(self.model.timestamp, self.model.id) < after
                if newest_first
                else tuple_(self.model.timestamp, self.model.id) > after
            )
        order = (
            (self.model.timestamp.desc(), self.model.id.desc())
            if newest_first
            else (self.model.timestamp.asc(), self.model.id.asc())
        )
        candidates = query.order_by(*order).limit(min(max(limit, 1), 20) + 1).all()
        page_limit = min(max(limit, 1), 20)
        chosen: list[Any] = []
        oversized: list[tuple[Any, datetime]] = []
        remaining = max_payload_bytes
        cursor = after
        for activity_id, timestamp, byte_count in candidates[:page_limit]:
            if byte_count > max_payload_bytes:
                oversized.append((activity_id, timestamp))
                cursor = (timestamp, activity_id)
                continue
            if byte_count > remaining:
                break
            chosen.append(activity_id)
            remaining -= byte_count
            cursor = (timestamp, activity_id)
        complete = len(candidates) <= page_limit and (
            not candidates or cursor == (candidates[-1][1], candidates[-1][0])
        )
        if not chosen:
            return [], oversized, cursor, complete and not oversized
        measured_sizes = {
            activity_id: byte_count
            for activity_id, _, byte_count in candidates[:page_limit]
            if activity_id in chosen
        }
        measured_timestamps = {
            activity_id: timestamp
            for activity_id, timestamp, _ in candidates[:page_limit]
            if activity_id in chosen
        }
        rows = (
            db.query(self.model.id, self.model.timestamp, self.model.metadata_)
            .outerjoin(stored, content)
            .filter(
                self.model.id.in_(chosen),
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "model_gateway_call",
                size <= case(measured_sizes, value=self.model.id, else_=0),
                self.model.timestamp == case(measured_timestamps, value=self.model.id),
            )
            .order_by(*order)
            .all()
        )
        found = {row.id for row in rows}
        oversized.extend(
            (activity_id, timestamp)
            for activity_id, timestamp, _ in candidates[:page_limit]
            if activity_id in chosen and activity_id not in found
        )
        return (
            crud_gateway_call_body.hydrate_rows(db, rows),
            oversized,
            cursor,
            complete and not oversized,
        )

    def list_recent_model_gateway_call_payloads_for_session(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Return recent stored gateway metadata payloads for summary refreshes."""
        rows = (
            db.query(self.model.metadata_)
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "model_gateway_call",
            )
            .order_by(self.model.timestamp.desc())
            .limit(min(max(limit, 1), 20))
            .all()
        )
        payloads = [
            row.metadata_ for row in reversed(rows) if isinstance(row.metadata_, dict)
        ]
        return crud_gateway_call_body.hydrate(db, payloads)

    def count_model_gateway_calls_for_session(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        start_date: Optional[datetime] = None,
    ) -> int:
        """Return the number of model gateway call activities for a session."""
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.timestamp >= start_date if start_date is not None else True,
                self.model.activity_type == "model_gateway_call",
            )
            .count()
        )

    def get_model_gateway_call_cursor(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        activity_id: Any,
    ) -> Optional[tuple[datetime, Any]]:
        """Return ``(timestamp, id)`` of one session's gateway call, or None.

        Reads two columns only: the cursor of a Talk "load older" request
        must not pull the event's stored payload just to learn its position.
        """
        row = (
            db.query(self.model.timestamp, self.model.id)
            .filter(
                self.model.id == activity_id,
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.activity_type == "model_gateway_call",
            )
            .first()
        )
        return (row.timestamp, row.id) if row is not None else None

    def get_model_gateway_call_for_session(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        start_date: Optional[datetime] = None,
        activity_id: Any,
    ) -> Optional[GatewayCallRow]:
        """Return a single model gateway call by id, with its whole payload."""
        row = (
            db.query(self.model)
            .filter(
                self.model.id == activity_id,
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.timestamp >= start_date if start_date is not None else True,
            )
            .first()
        )
        return (
            None if row is None else crud_gateway_call_body.hydrate_rows(db, [row])[0]
        )

    def get_server_summary_for_principal(
        self,
        db: Session,
        *,
        account_id: str,
        runtime_principal_type: str,
        runtime_principal_id: str,
        session_ids: Sequence[str] | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Aggregate tool-call activity by server for one durable runtime principal."""
        rows = (
            db.query(
                self.model.server_name,
                func.count(self.model.id).label("call_count"),
                func.coalesce(
                    func.sum(
                        case(
                            (self.model.status.in_(TOOL_CALL_SUCCESS_STATUSES), 1),
                            else_=0,
                        )
                    ),
                    0,
                ).label("success_count"),
                _tool_call_failure_count_expr(self.model.status).label("failure_count"),
                func.max(self.model.timestamp).label("last_activity_at"),
            )
            .join(RuntimeSession, self.model.runtime_session_id == RuntimeSession.id)
            .filter(
                self.model.account_id == account_id,
                RuntimeSession.account_id == account_id,
                flow_visibility.ordinary_session_id(RuntimeSession.id, account_id),
                RuntimeSession.id.in_(session_ids)
                if session_ids is not None
                else true(),
                RuntimeSession.runtime_principal_type == runtime_principal_type,
                RuntimeSession.runtime_principal_id == runtime_principal_id,
                self.model.activity_type == "tool_call",
            )
            .group_by(self.model.server_name)
            .order_by(
                func.count(self.model.id).desc(), func.max(self.model.timestamp).desc()
            )
            .limit(limit)
            .all()
        )
        return [
            {
                "server_name": row.server_name,
                "call_count": int(row.call_count or 0),
                "successful_calls": int(row.success_count or 0),
                "failed_calls": int(row.failure_count or 0),
                "last_activity_at": row.last_activity_at,
            }
            for row in rows
        ]

    def get_tool_summary_for_principal(
        self,
        db: Session,
        *,
        account_id: str,
        runtime_principal_type: str,
        runtime_principal_id: str,
        session_ids: Sequence[str] | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Aggregate tool-call activity by server/tool for one durable runtime principal."""
        rows = (
            db.query(
                self.model.server_name,
                self.model.tool_name,
                func.count(self.model.id).label("call_count"),
                func.coalesce(
                    func.sum(
                        case(
                            (self.model.status.in_(TOOL_CALL_SUCCESS_STATUSES), 1),
                            else_=0,
                        )
                    ),
                    0,
                ).label("success_count"),
                _tool_call_failure_count_expr(self.model.status).label("failure_count"),
                func.max(self.model.timestamp).label("last_activity_at"),
            )
            .join(RuntimeSession, self.model.runtime_session_id == RuntimeSession.id)
            .filter(
                self.model.account_id == account_id,
                RuntimeSession.account_id == account_id,
                flow_visibility.ordinary_session_id(RuntimeSession.id, account_id),
                RuntimeSession.id.in_(session_ids)
                if session_ids is not None
                else true(),
                RuntimeSession.runtime_principal_type == runtime_principal_type,
                RuntimeSession.runtime_principal_id == runtime_principal_id,
                self.model.activity_type == "tool_call",
            )
            .group_by(self.model.server_name, self.model.tool_name)
            .order_by(
                func.count(self.model.id).desc(), func.max(self.model.timestamp).desc()
            )
            .limit(limit)
            .all()
        )
        return [
            {
                "server_name": row.server_name,
                "tool_name": row.tool_name,
                "call_count": int(row.call_count or 0),
                "successful_calls": int(row.success_count or 0),
                "failed_calls": int(row.failure_count or 0),
                "last_activity_at": row.last_activity_at,
            }
            for row in rows
        ]

    def get_tool_summary_for_account(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 100,
        group_by_server: bool = True,
    ) -> list[dict[str, Any]]:
        """Aggregate tool-call activity for one account.

        Group by server and tool name by default. Name-keyed consumers can
        combine counts across servers.
        """
        server = self.model.server_name if group_by_server else null()
        query = db.query(
            server.label("server_name"),
            self.model.tool_name,
            func.count(self.model.id).label("call_count"),
            func.coalesce(
                func.sum(
                    case(
                        (self.model.status.in_(TOOL_CALL_SUCCESS_STATUSES), 1),
                        else_=0,
                    )
                ),
                0,
            ).label("success_count"),
            _tool_call_failure_count_expr(self.model.status).label("failure_count"),
            func.max(self.model.timestamp).label("last_activity_at"),
        ).filter(
            self.model.account_id == account_id,
            self.model.activity_type == "tool_call",
            self.model.tool_name.isnot(None),
        )
        if start_date is not None:
            query = query.filter(self.model.timestamp >= start_date)
        if end_date is not None:
            query = query.filter(self.model.timestamp < end_date)
        query = query.group_by(self.model.tool_name)
        if group_by_server:
            query = query.group_by(self.model.server_name)
        else:
            query = query.filter(self.model.tool_name != "")
        rows = (
            query.order_by(
                func.count(self.model.id).desc(), func.max(self.model.timestamp).desc()
            )
            .limit(limit)
            .all()
        )
        return [
            {
                "server_name": row.server_name,
                "tool_name": row.tool_name,
                "call_count": int(row.call_count or 0),
                "successful_calls": int(row.success_count or 0),
                "failed_calls": int(row.failure_count or 0),
                "last_activity_at": row.last_activity_at,
            }
            for row in rows
        ]

    def get_tool_invocations_by_agent_for_account(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 500,
        owner_user_id: UUID | None = None,
    ) -> list[dict[str, Any]]:
        """Aggregate tool-call counts by tool and runtime principal for one account."""
        query = (
            db.query(
                self.model.tool_name,
                RuntimeSession.runtime_principal_type,
                RuntimeSession.runtime_principal_id,
                RuntimeSession.runtime_principal_name,
                func.count(self.model.id).label("call_count"),
            )
            .join(RuntimeSession, self.model.runtime_session_id == RuntimeSession.id)
            .filter(
                self.model.account_id == account_id,
                RuntimeSession.account_id == account_id,
                flow_visibility.ordinary_session_id(RuntimeSession.id, account_id),
                self.model.activity_type == "tool_call",
                self.model.tool_name.isnot(None),
            )
        )
        if owner_user_id is not None:
            query = query.filter(
                RuntimeSession.id.in_(_owned_sessions(account_id, owner_user_id))
            )
        if start_date is not None:
            query = query.filter(self.model.timestamp >= start_date)
        if end_date is not None:
            query = query.filter(self.model.timestamp < end_date)
        rows = (
            query.group_by(
                self.model.tool_name,
                RuntimeSession.runtime_principal_type,
                RuntimeSession.runtime_principal_id,
                RuntimeSession.runtime_principal_name,
            )
            .order_by(func.count(self.model.id).desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "tool_name": row.tool_name,
                "runtime_principal_type": row.runtime_principal_type,
                "runtime_principal_id": row.runtime_principal_id,
                "runtime_principal_name": row.runtime_principal_name,
                "call_count": int(row.call_count or 0),
            }
            for row in rows
        ]

    def list_tool_calls_for_flow_execution(
        self,
        db: Session,
        *,
        account_id: Any,
        flow_execution_id: Any,
    ) -> list[RuntimeSessionActivity]:
        """Return tool_call activities for one flow execution, oldest first."""
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.flow_execution_id == flow_execution_id,
                self.model.activity_type == "tool_call",
            )
            .order_by(self.model.timestamp.asc())
            .all()
        )

    def list_completed_work(
        self,
        db: Session,
        *,
        account_id: Any,
        execution_ids: Sequence[UUID],
        actions: Sequence[str],
        limit: int = 200,
    ) -> list[RuntimeSessionActivity]:
        """Successful calls of these runs that did one of ``actions``.

        Args:
            db: Database session.
            account_id: Account that owns the runs.
            execution_ids: Flow executions to read.
            actions: ``work_ref`` actions to keep, for example ``commented``.
            limit: Most rows to return.

        Returns:
            Activity rows, newest first.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.flow_execution_id.in_(list(execution_ids)),
                self.model.activity_type == "tool_call",
                self.model.status == "succeeded",
                self.model.metadata_["work_ref"]["action"].astext.in_(list(actions)),
            )
            .order_by(self.model.timestamp.desc(), self.model.id)
            .limit(limit)
            .all()
        )

    def refused_call_digests(
        self, db: Session, *, account_id: Any, execution_id: UUID
    ) -> set[str]:
        """Argument digests of the calls that were refused in one run.

        Args:
            db: Database session.
            account_id: Account that owns the run.
            execution_id: The flow execution.

        Returns:
            Stored digests; a call recorded without one is left out.
        """
        digest = self.model.metadata_["arguments_hash"].astext
        rows = (
            db.query(digest)
            .filter(
                self.model.account_id == account_id,
                self.model.flow_execution_id == execution_id,
                self.model.activity_type == "tool_call",
                self.model.status == "refused",
                digest.is_not(None),
            )
            .distinct()
        )
        return {str(row[0]) for row in rows}

    def session_of_hooked_call(
        self,
        db: Session,
        *,
        account_id: Any,
        managed_agent_id: Any,
        tool_names: Sequence[str],
        tool_use_id: str,
        call_digests: Sequence[str],
        since: datetime,
    ) -> Optional[UUID]:
        """Return the session whose permission hook just reported this call.

        An agent's hook reports a call, with its session, moments before the
        call reaches Preloop's firewall. A durable credential carries no
        session, so the matching row is what names it.

        Args:
            db: Database session.
            account_id: Account that owns the agent.
            managed_agent_id: Authenticated agent that made the call.
            tool_names: Names under which the hook may have reported the tool.
            tool_use_id: The harness call id also carried in the MCP metadata.
            call_digests: Accepted keyed digests of the call's exact arguments.
            since: Oldest report to consider.

        Returns:
            The session id, or None when no session or several sessions match.
        """
        rows = (
            db.query(self.model.runtime_session_id)
            # Recently active sessions first: activity is indexed per session.
            .join(RuntimeSession, RuntimeSession.id == self.model.runtime_session_id)
            .filter(
                RuntimeSession.account_id == account_id,
                # This column stores UTC without an offset.
                RuntimeSession.last_activity_at
                >= since.astimezone(timezone.utc).replace(tzinfo=None),
                RuntimeSession.ended_at.is_(None),
                self.model.account_id == account_id,
                self.model.timestamp >= since,
                self.model.activity_type == "tool_call",
                self.model.tool_name.in_(tool_names),
                self.model.metadata_["origin"].astext == "native_hook",
                self.model.metadata_["mcp_tool_use_id"].astext == tool_use_id,
                self.model.metadata_["call_digest"].astext.in_(call_digests),
                self.model.metadata_["managed_agent_id"].astext
                == str(managed_agent_id),
            )
            .distinct()
            .limit(2)
            .all()
        )
        return rows[0][0] if len(rows) == 1 else None

    def get_tool_call_stats_for_api_keys(
        self,
        db: Session,
        *,
        account_id: UUID | str,
        api_key_ids: Sequence[UUID | str],
        recent_start: datetime,
    ) -> dict[UUID, tuple[Optional[datetime], int]]:
        """Aggregate last and recent tool calls for owned keys in one read.

        Args:
            db: Database session.
            account_id: Authorized account owning the keys and activity.
            api_key_ids: Selected key IDs; foreign-account IDs are ignored.
            recent_start: Inclusive lower bound for the recent call count.

        Returns:
            Last call timestamp and recent count for each key with tool calls.
            The count preserves every tool-call outcome, including NULL status.
        """
        if not api_key_ids:
            return {}
        rows = (
            db.query(
                self.model.api_key_id,
                func.max(self.model.timestamp).label("last_call_at"),
                func.count(self.model.id)
                .filter(self.model.timestamp >= recent_start)
                .label("recent_call_count"),
            )
            .join(ApiKey, self.model.api_key_id == ApiKey.id)
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.id.in_(api_key_ids),
                self.model.account_id == account_id,
                self.model.activity_type == "tool_call",
            )
            .group_by(self.model.api_key_id)
            .all()
        )
        return {
            row.api_key_id: (row.last_call_at, int(row.recent_call_count or 0))
            for row in rows
        }

    def get_last_tool_call_timestamp(
        self, db: Session, api_key_id: Any
    ) -> Optional[datetime]:
        """Get the most recent timestamp of a tool call by this API key."""
        return (
            db.query(func.max(self.model.timestamp))
            .filter(
                self.model.api_key_id == api_key_id,
                self.model.activity_type == "tool_call",
            )
            .scalar()
        )

    def get_recent_tool_calls_count(
        self, db: Session, api_key_id: Any, recent_start: datetime
    ) -> int:
        """Get the count of tool calls made by this API key since recent_start."""
        return (
            db.query(func.count(self.model.id))
            .filter(
                self.model.api_key_id == api_key_id,
                self.model.activity_type == "tool_call",
                self.model.timestamp >= recent_start,
            )
            .scalar()
            or 0
        )

    def get_tool_call_count_by_flow_execution(
        self, db: Session, flow_execution_id: Any
    ) -> int:
        """Count tool calls for a specific flow execution."""
        return (
            db.query(func.count(self.model.id))
            .filter(
                self.model.flow_execution_id == flow_execution_id,
                self.model.activity_type == "tool_call",
            )
            .scalar()
            or 0
        )

    def get_recent_tool_calls_by_flow_execution(
        self, db: Session, flow_execution_id: Any, limit: int = 12
    ) -> list[RuntimeSessionActivity]:
        """Return recent tool calls of every outcome for loop detection.

        A failed call is a different step. Dropping it makes a
        read / write-fail cycle look like a streak of identical reads.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.flow_execution_id == flow_execution_id,
                self.model.activity_type == "tool_call",
            )
            .order_by(self.model.timestamp.desc())
            .limit(limit)
            .all()
        )

    def metadata_size_expression(self) -> Any:
        """Return a SQL expression for a row's metadata size in bytes.

        Reads ``metadata_bytes`` and only falls back to
        ``octet_length(metadata::text)`` (which detoasts and serialises the
        whole value) for rows the size backfill has not reached yet.
        """
        return func.coalesce(
            self.model.metadata_bytes,
            func.octet_length(cast(self.model.metadata_, Text)),
            0,
        )

    @staticmethod
    def content_size_expression() -> Any:
        """Return a SQL expression for the content a full read adds, in bytes.

        For a query that outer joins ``gateway_call_body``. Shared context
        counts for every call, because every payload carries its own copy.
        """
        stored = models.GatewayCallBody
        return func.coalesce(stored.content_bytes + stored.context_bytes, 0)

    def backfill_metadata_bytes_batch(
        self,
        db: Session,
        *,
        limit: int,
        after: Optional[Any] = None,
    ) -> tuple[int, Optional[Any]]:
        """Fill ``metadata_bytes`` on one primary-key window of rows.

        Takes the next ``limit`` ids after ``after`` from the primary-key
        index, whatever their type, and sets the size on the
        ``model_gateway_call`` rows among them that still have none. The work
        per call is bounded by ``limit`` even when no row in the window needs
        filling, so a walk over an already-filled table never turns into an
        open-ended scan. Does not commit.

        Args:
            db: Database session.
            limit: Rows per window.
            after: Last id of the previous window, or None to start.

        Returns:
            ``(rows_updated, last_id_in_window)``; ``last_id_in_window`` is
            None when the walk has reached the end of the table.
        """
        model = self.model
        window = (
            select(model.id)
            .where(model.id > after if after is not None else true())
            .order_by(model.id.asc())
            .limit(max(1, int(limit)))
        )
        ids = list(db.execute(window).scalars())
        if not ids:
            return 0, None
        updated = db.execute(
            update(model)
            .where(
                model.id.in_(ids),
                model.activity_type == "model_gateway_call",
                model.metadata_bytes.is_(None),
                model.metadata_.is_not(None),
            )
            .values(metadata_bytes=func.octet_length(cast(model.metadata_, Text)))
            .execution_options(synchronize_session=False)
        ).rowcount
        return int(updated or 0), ids[-1]

    def gateway_compaction_page(
        self,
        db: Session,
        *,
        min_stored_bytes: int,
        limit: int,
        after: Optional[tuple[datetime, Any]] = None,
    ) -> tuple[list[RuntimeSessionActivity], Optional[tuple[datetime, Any]]]:
        """Bound marker checks even when the entire backlog is already slim.

        Find the end of a raw window using the timestamp index before
        looking at any JSON. A short tail has no upper bound. Never step
        past a matching row omitted by the smaller rewrite limit.
        """
        model = self.model
        key = tuple_(model.timestamp, model.id)
        boundary = (
            select(model.timestamp, model.id)
            .where(key > tuple_(*after) if after is not None else true())
            .order_by(model.timestamp, model.id)
            .offset(COMPACTION_SCAN_ROWS - 1)
            .limit(1)
        )
        last = db.execute(boundary).first()
        through = (last.timestamp, last.id) if last is not None else None
        rows = self.gateway_call_batch(
            db,
            min_stored_bytes=min_stored_bytes,
            limit=limit,
            after=after,
            through=through,
        )
        if len(rows) >= max(1, limit):
            through = (rows[-1].timestamp, rows[-1].id)
        return rows, through

    def gateway_call_batch(
        self,
        db: Session,
        *,
        min_stored_bytes: int,
        limit: int,
        after: Optional[tuple[datetime, Any]] = None,
        account_id: Optional[Any] = None,
        before_timestamp: Optional[datetime] = None,
        skip_marker: Optional[str] = None,
        through: Optional[tuple[datetime, Any]] = None,
    ) -> list[RuntimeSessionActivity]:
        """Return one keyset page of model gateway call rows for maintenance.

        Rows are walked oldest first on ``(timestamp, id)``, so a caller can
        resume from the last row it saw. ``pg_column_size`` reads the stored
        (compressed) size from the tuple header without detoasting the value,
        which is what lets a pass skip rows that are already small cheaply.
        Rows whose session is under legal hold are never returned.

        Args:
            db: Database session.
            min_stored_bytes: Only rows whose stored metadata is larger.
            limit: Page size.
            after: ``(timestamp, id)`` of the last row of the previous page.
            account_id: Restrict to one account.
            before_timestamp: Only rows strictly older than this.
            through: Inclusive end of the raw compaction window.
            skip_marker: Skip rows whose ``body_compaction`` marker already
                has this key set (for example ``"bodies_stripped"``); when
                ``None``, skip rows that carry any marker.

        Returns:
            Up to ``limit`` rows, oldest first.
        """
        model = self.model
        marker = model.metadata_["body_compaction"]
        filters: list[Any] = [
            model.activity_type == "model_gateway_call",
            func.pg_column_size(model.metadata_) > min_stored_bytes,
            ~model.runtime_session_id.in_(
                select(models.RuntimeSession.id).where(
                    models.RuntimeSession.legal_hold.is_(True)
                )
            ),
        ]
        if skip_marker is None:
            filters.append(~model.metadata_.has_key("body_compaction"))
        else:
            filters += [
                func.coalesce(marker[skip_marker].astext, "false") != "true",
                # Content in gateway_call_body leaves with its partition.
                ~model.metadata_.has_key("body_ref"),
            ]
        if account_id is not None:
            filters.append(model.account_id == account_id)
        if through is not None:
            filters.append(tuple_(model.timestamp, model.id) <= tuple_(*through))
        if before_timestamp is not None:
            filters.append(model.timestamp < before_timestamp)
        if after is not None:
            filters.append(tuple_(model.timestamp, model.id) > tuple_(*after))
        return (
            db.query(model)
            .filter(*filters)
            .order_by(model.timestamp.asc(), model.id.asc())
            .limit(max(1, int(limit)))
            .all()
        )

    def maintenance_accounts(self, db: Session) -> list[models.Account]:
        """Return every account, for per-account retention resolution."""
        return db.query(models.Account).order_by(models.Account.id).all()


crud_runtime_session_activity = CRUDRuntimeSessionActivity(RuntimeSessionActivity)
