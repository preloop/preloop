"""Match tool calls and finished flow runs to the account's outcome definitions.

Matching happens when the call or run happens, because a definition's
argument filters need the call's argument values, which exist only in memory
while the call is recorded (the activity row keeps key names and sizes,
never values). Each match is stored as one ``OutcomeEvent``.

Every entry point here is best effort: a failure logs a warning and never
changes a tool result, an activity row or a flow run.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_approval_request,
    crud_outcome_definition,
    crud_outcome_event,
)
from preloop.models.crud import outcome as outcome_crud
from preloop.models.crud.overview_pulse import (
    OUTPUT_ACTIONS,
    PUBLISHED_ARTIFACT_KINDS,
    _url_key,
)
from preloop.utils.secret_scrubbing import scrub_secrets

logger = logging.getLogger(__name__)

#: How far back a new or changed definition is backfilled.
BACKFILL_DAYS = 30
#: Most source rows one backfill reads.
BACKFILL_ROW_LIMIT = 5000
#: How long one process keeps an account's enabled definitions.
CACHE_TTL_SECONDS = 30.0
#: Window in which a repeated report of one reference is flagged duplicate.
DUPLICATE_WINDOW_DAYS = 30
REPORT_OUTCOME_TOOL_NAME = "report_outcome"
#: Server name of Preloop's own MCP tools on activity rows.
BUILTIN_SERVER_NAME = "preloop-mcp"
#: Tools whose every succeeded call on a server the classifier knows is a
#: built-in output (opened, merged or updated pull/merge request or issue).
#: A definition naming one there could never fire, so it is refused.
#: ``update_pull_request`` is not here: a review through it is not a
#: built-in output and may be an outcome. The per-call rule is
#: ``counted_builtin``; this set only keeps dead definitions out.
BUILTIN_WORK_TOOLS = frozenset(
    {
        "create_issue",
        "create_merge_request",
        "create_pull_request",
        "issue_write",
        "merge_merge_request",
        "merge_pull_request",
        "update_issue",
        "update_merge_request",
    }
)
DEPOSIT_TOOL_NAME = "deposit_artifact"
#: Longest ``subject`` and ``summary`` stored on an event.
SUBJECT_LIMIT = 300
SUMMARY_LIMIT = 500
REFERENCE_LIMIT = 255
MAX_LISTED_TYPES = 20


@dataclass(frozen=True)
class DefinitionSnapshot:
    """A definition's matcher, detached from any database session."""

    id: uuid.UUID
    account_id: uuid.UUID
    project_id: Optional[uuid.UUID]
    name: str
    matcher_type: str
    tool_server_name: Optional[str]
    tool_name: Optional[str]
    argument_filters: Optional[dict[str, Any]]
    flow_id: Optional[uuid.UUID]
    flow_statuses: Optional[tuple[str, ...]]
    result_filters: Optional[dict[str, Any]]
    reported_type: Optional[str]
    dedupe_key: str

    @classmethod
    def of(cls, row: models.OutcomeDefinition) -> "DefinitionSnapshot":
        """Copy the matcher columns of one definition row."""
        return cls(
            id=row.id,
            account_id=row.account_id,
            project_id=row.project_id,
            name=row.name,
            matcher_type=row.matcher_type,
            tool_server_name=row.tool_server_name,
            tool_name=row.tool_name,
            argument_filters=dict(row.argument_filters or {}) or None,
            flow_id=row.flow_id,
            flow_statuses=tuple(row.flow_statuses) if row.flow_statuses else None,
            result_filters=dict(row.result_filters or {}) or None,
            reported_type=row.reported_type,
            dedupe_key=row.dedupe_key,
        )


_cache: dict[str, tuple[float, tuple[DefinitionSnapshot, ...]]] = {}
_cache_lock = threading.Lock()


def invalidate_definitions(account_id: Any = None) -> None:
    """Drop this process's cached definitions (one account, or all)."""
    with _cache_lock:
        if account_id is None:
            _cache.clear()
        else:
            _cache.pop(str(account_id), None)


def enabled_definitions(db: Session, account_id: Any) -> tuple[DefinitionSnapshot, ...]:
    """The account's enabled definitions, cached for ``CACHE_TTL_SECONDS``.

    Args:
        db: Database session, read only on a cache miss.
        account_id: Account.

    Returns:
        Snapshots of at most 50 enabled definitions.
    """
    key = str(account_id)
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None and cached[0] > now:
        return cached[1]
    snapshots = tuple(
        DefinitionSnapshot.of(row)
        for row in crud_outcome_definition.enabled_for_account(db, account_id)
    )
    with _cache_lock:
        # The TTL is also the eviction rule: drop every expired entry.
        for stale in [k for k, (until, _) in _cache.items() if until <= now]:
            del _cache[stale]
        _cache[key] = (now + CACHE_TTL_SECONDS, snapshots)
    return snapshots


def filters_match(filters: Optional[dict[str, Any]], values: Any) -> bool:
    """Every filter entry equals ``values[name]``, compared by type.

    ``True`` does not equal ``1`` and ``"1"`` does not equal ``1``: a
    filter written as a string matches only a string argument.
    """
    if not filters:
        return True
    if not isinstance(values, dict):
        return False
    for name, expected in filters.items():
        if name not in values:
            return False
        actual = values[name]
        if type(actual) is not type(expected) or actual != expected:
            return False
    return True


def hashed_key(definition_id: Any, value: Any) -> str:
    """``h:`` plus sha256 of the definition and one value (no value stored)."""
    payload = f"{definition_id}\x00{json.dumps(value, sort_keys=True, default=str)}"
    return "h:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def clean_text(
    account_id: Any,
    text: Optional[str],
    *,
    limit: int,
    tool_name: Optional[str] = None,
    server_name: Optional[str] = None,
    managed_agent_id: Optional[str] = None,
    config: Any = None,
) -> Optional[str]:
    """Apply the account's storage redaction, then scrub secrets, then cut.

    Args:
        account_id: Account whose redact rules apply.
        text: Text to store.
        limit: Longest result.
        tool_name: Tool the text came from, for rule scope.
        server_name: Server the text came from, for rule scope.
        managed_agent_id: Agent the text came from, for rule scope.
        config: The account's sensitive data block when already read.

    Returns:
        The cleaned text, or None for empty input.
    """
    if not text:
        return None
    from preloop.services.sensitive_data.storage import (
        StorageScope,
        apply_storage_redaction,
    )

    redacted = apply_storage_redaction(
        account_id,
        str(text),
        scope=StorageScope(
            tool_name=tool_name,
            server_name=server_name,
            managed_agent_id=managed_agent_id,
        ),
        config=config,
    )
    scrubbed = scrub_secrets(str(redacted)) or ""
    return scrubbed[:limit]


def _execution_project(execution: models.FlowExecution) -> Optional[str]:
    """``coalesce(ci_review_binding.project_id, trigger_event_details.project_id)``."""
    for source in (execution.ci_review_binding, execution.trigger_event_details):
        if isinstance(source, dict) and source.get("project_id") not in (None, ""):
            return str(source["project_id"])
    return None


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


# ---------------------------------------------------------------------------
# Tool calls


def match_tool_call(
    db: Session,
    *,
    user_context: Any,
    activity: Any,
    arguments: Optional[dict[str, Any]],
    reference_only: bool = False,
    storage_config: Any = None,
) -> int:
    """Record the outcomes one succeeded tool call met; never raises.

    Runs in a savepoint after the activity row is written. A failure rolls
    back only the savepoint and logs a warning: the activity row and the
    tool result are unchanged (AC 6).

    Args:
        db: The session that wrote the activity row.
        user_context: The caller.
        activity: The call's ``RuntimeSessionActivity`` row.
        arguments: The call's arguments, read here and never stored.
        reference_only: A reference-only storage rule covers the call, so no
            argument value may shape a key or subject.
        storage_config: The account's sensitive data block when read.

    Returns:
        Events written.
    """
    try:
        candidates = _tool_call_candidates(db, activity=activity, arguments=arguments)
        if candidates is None:
            # Nothing to write: no savepoint, no round trip.
            return 0
        with db.begin_nested():
            written = _match_tool_call(
                db,
                user_context=user_context,
                activity=activity,
                arguments=arguments,
                candidates=candidates,
                reference_only=reference_only,
                storage_config=storage_config,
            )
        db.commit()
        return written
    except Exception as exc:  # noqa: BLE001 - matching must never fail a call
        logger.warning(
            "Outcome matching failed for one tool call: %s", type(exc).__name__
        )
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return 0


def _is_pending_report(activity: Any, metadata: dict[str, Any]) -> bool:
    """A ``report_outcome`` call whose event waits for this activity row."""
    return bool(
        activity.tool_name == REPORT_OUTCOME_TOOL_NAME
        and activity.server_name == BUILTIN_SERVER_NAME
        and metadata.get("correlation_id")
    )


def refused_tool(server_name: Optional[str], tool_name: str) -> bool:
    """Whether every call of this tool on this server is a built-in output.

    Derived from the classifier: the built-in set for Preloop's own server
    (or no server named), and the GitHub or GitLab tables for those servers,
    keeping only the tools whose single action ``OUTPUT_ACTIONS`` counts.
    A definition that could never fire is refused as ``already_builtin``.
    """
    from preloop.services import fleet_work_refs

    server = (server_name or "").lower()
    if server in {"", BUILTIN_SERVER_NAME, "preloop"}:
        return tool_name in BUILTIN_WORK_TOOLS
    for forge, table in (
        ("github", fleet_work_refs._GITHUB),
        ("gitlab", fleet_work_refs._GITLAB),
        ("bitbucket", fleet_work_refs._BITBUCKET),
        ("atlassian", fleet_work_refs._BITBUCKET | fleet_work_refs._JIRA),
        ("jira", fleet_work_refs._JIRA),
    ):
        if forge in server:
            # The classifier's own lookup, so a prefixed name such as
            # ``gh_create_issue`` resolves as it does on the activity row.
            entry = fleet_work_refs._table_entry(table, tool_name)
            return entry is not None and entry[1][1] in OUTPUT_ACTIONS.get(
                str(entry[1][0]), ()
            )
    return False


def classified_server(server_name: Optional[str]) -> bool:
    """Servers ``classify_tool_call`` reads: built-ins and forges."""
    server = (server_name or "").lower()
    return server in {"", BUILTIN_SERVER_NAME, "preloop"} or any(
        forge in server
        for forge in ("github", "gitlab", "bitbucket", "atlassian", "jira")
    )


def deposit_kind(arguments: Any) -> Optional[str]:
    """The artifact kind a ``deposit_artifact`` call stores, or None if unknown.

    The deposit's own rule (``artifact_shapes.block_kind``): the explicit
    ``kind``, then the block's ``_meta`` kind, then inference. A
    ``resource_link`` stores the explicit ``kind`` or the source artifact's
    kind, so without an explicit one it is unknown.
    """
    if not isinstance(arguments, dict):
        return None
    content = arguments.get("content")
    explicit = arguments.get("kind") if isinstance(arguments.get("kind"), str) else None
    if isinstance(content, dict) and content.get("type") == "resource_link":
        # The link deposit stores ``kind or source.kind`` and reads _meta only
        # for labels, so only an explicit kind is known without a DB read.
        return explicit or None
    from preloop.services.artifact_shapes import block_kind

    return block_kind(content, kind=explicit or None)


def counted_builtin(
    *,
    server_name: Optional[str],
    tool_name: Optional[str],
    metadata: Any,
    arguments: Any,
) -> bool:
    """Whether a built-in kind already counts this call as an output.

    One rule for every call: a classified work action the built-in reader
    counts (``OUTPUT_ACTIONS``), or a deposit of a published file kind
    (``PUBLISHED_ARTIFACT_KINDS``; an unknown kind is treated as published).
    Comments, reviews, screenshots and recordings are not built-in outputs.
    """
    if tool_name == DEPOSIT_TOOL_NAME and server_name == BUILTIN_SERVER_NAME:
        kind = deposit_kind(arguments)
        return kind is None or kind in PUBLISHED_ARTIFACT_KINDS
    ref = metadata.get("work_ref") if isinstance(metadata, dict) else None
    if not isinstance(ref, dict):
        return False
    return ref.get("action") in OUTPUT_ACTIONS.get(str(ref.get("kind")), ())


def _tool_call_candidates(
    db: Session, *, activity: Any, arguments: Optional[dict[str, Any]]
) -> Optional[list[DefinitionSnapshot]]:
    """Definitions this call may meet, or None when there is nothing to write.

    In-memory only on a cache hit; a miss reads the account's definitions.
    """
    metadata = activity.metadata_ if isinstance(activity.metadata_, dict) else {}
    pending = _is_pending_report(activity, metadata)
    if counted_builtin(
        server_name=activity.server_name,
        tool_name=activity.tool_name,
        metadata=metadata,
        arguments=arguments,
    ):
        # The built-in kinds count this call; once per object.
        return [] if pending else None
    candidates = [
        d
        for d in enabled_definitions(db, activity.account_id)
        if d.matcher_type == "tool_call"
        and d.tool_name == activity.tool_name
        and (d.tool_server_name is None or d.tool_server_name == activity.server_name)
        and filters_match(d.argument_filters, arguments)
    ]
    if not candidates and not pending:
        return None
    return candidates


def _match_tool_call(
    db: Session,
    *,
    user_context: Any,
    activity: Any,
    arguments: Optional[dict[str, Any]],
    candidates: list[DefinitionSnapshot],
    reference_only: bool,
    storage_config: Any,
) -> int:
    metadata = activity.metadata_ if isinstance(activity.metadata_, dict) else {}
    written = 0
    if _is_pending_report(activity, metadata):
        # The tool wrote its event before this row existed.
        crud_outcome_event.link_activity(
            db,
            account_id=activity.account_id,
            pending_ref=f"correlation:{metadata['correlation_id']}",
            activity_id=activity.id,
        )
    if not candidates:
        return written
    project: Optional[str] = None
    if activity.flow_execution_id and any(d.project_id for d in candidates):
        project = outcome_crud.execution_project_id(
            db, execution_id=activity.flow_execution_id
        )
    summary = scrub_secrets(activity.summary) if activity.summary else None
    for definition in candidates:
        if definition.project_id is not None and (
            not activity.flow_execution_id or project != str(definition.project_id)
        ):
            continue
        object_key, subject = _tool_call_key(
            definition,
            activity=activity,
            arguments=arguments,
            reference_only=reference_only,
            storage_config=storage_config,
            user_context=user_context,
        )
        event = crud_outcome_event.record(
            db,
            definition=definition,
            source_ref=f"activity:{activity.id}",
            object_key=object_key,
            occurred_at=activity.timestamp or datetime.now(UTC),
            subject=subject,
            summary=summary[:SUMMARY_LIMIT] if summary else None,
            agent_name=getattr(user_context, "runtime_principal_name", None),
            runtime_session_id=activity.runtime_session_id,
            flow_execution_id=activity.flow_execution_id,
            activity_id=activity.id,
        )
        written += event is not None
    return written


def _tool_call_key(
    definition: DefinitionSnapshot,
    *,
    activity: Any,
    arguments: Optional[dict[str, Any]],
    reference_only: bool,
    storage_config: Any,
    user_context: Any,
) -> tuple[str, str]:
    """Object key and subject of one call under one definition."""
    tool = str(activity.tool_name or "")
    fallback = f"call:{activity.id}"
    if not definition.dedupe_key.startswith("arg:") or reference_only:
        return fallback, tool[:SUBJECT_LIMIT]
    name = definition.dedupe_key[4:]
    if not isinstance(arguments, dict) or name not in arguments:
        return fallback, tool[:SUBJECT_LIMIT]
    value = arguments[name]
    subject = tool
    if isinstance(value, str) and value.strip():
        shown = clean_text(
            activity.account_id,
            value.strip(),
            limit=SUBJECT_LIMIT,
            tool_name=tool,
            server_name=activity.server_name,
            managed_agent_id=getattr(user_context, "managed_agent_id", None),
            config=storage_config,
        )
        if shown:
            subject = f"{tool} · {shown}"
    return hashed_key(definition.id, value), subject[:SUBJECT_LIMIT]


# ---------------------------------------------------------------------------
# Flow runs


def match_execution_finished_safely(db: Session, execution_id: Any) -> int:
    """Record the outcomes one finished flow run met; never raises.

    Called next to each ``record_execution_finished_safely`` call site.
    Calling it twice for one run leaves one event per definition.

    Args:
        db: The finishing caller's session (the terminal status is committed).
        execution_id: The finished run.

    Returns:
        Events written.
    """
    try:
        with db.begin_nested():
            written = match_execution(db, execution_id)
        if written:
            db.commit()
        return written
    except Exception as exc:  # noqa: BLE001 - matching must never fail a run
        logger.warning(
            "Outcome matching failed for one flow run: %s", type(exc).__name__
        )
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return 0


def match_execution(
    db: Session,
    execution_id: Any,
    *,
    definitions: Optional[list[DefinitionSnapshot]] = None,
    via_backfill: bool = False,
) -> int:
    """Write an event per ``flow_result`` definition this run meets.

    Args:
        db: Database session. The caller commits.
        execution_id: The run.
        definitions: Definitions to try; default the account's enabled
            ``flow_result`` definitions for the run's flow.
        via_backfill: Mark written events as backfilled.

    Returns:
        Events written.
    """
    execution = db.get(models.FlowExecution, _as_uuid(execution_id))
    if execution is None:
        return 0
    flow = db.get(models.Flow, execution.flow_id)
    if flow is None:
        return 0
    if definitions is None:
        definitions = [
            d
            for d in enabled_definitions(db, flow.account_id)
            if d.matcher_type == "flow_result" and d.flow_id == flow.id
        ]
    if not definitions:
        return 0
    result: dict[str, Any] = (
        execution.result if isinstance(execution.result, dict) else {}
    )
    pr_url = result.get("pr_url")
    if isinstance(pr_url, str) and _url_key(pr_url):
        # The built-in kinds count the run's pull or merge request.
        return 0
    status = str(execution.status or "").upper()
    project = _execution_project(execution)
    written = 0
    for definition in definitions:
        statuses = definition.flow_statuses or ("SUCCEEDED",)
        if status not in statuses:
            continue
        if not filters_match(definition.result_filters, result):
            continue
        if definition.project_id is not None and project != str(definition.project_id):
            continue
        object_key = f"execution:{execution.id}"
        if definition.dedupe_key.startswith("result:"):
            key = definition.dedupe_key[7:]
            if key in result:
                object_key = hashed_key(definition.id, result[key])
        event = crud_outcome_event.record(
            db,
            definition=definition,
            source_ref=f"execution:{execution.id}",
            object_key=object_key,
            occurred_at=_aware(execution.end_time) or datetime.now(UTC),  # type: ignore[arg-type]
            subject=f"{flow.name} · {status}"[:SUBJECT_LIMIT],
            agent_name=str(flow.name) if flow.name else None,
            flow_execution_id=execution.id,
            via_backfill=via_backfill,
        )
        written += event is not None
    return written


def _as_uuid(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return value


# ---------------------------------------------------------------------------
# Backfill


def backfill_available(
    matcher_type: str,
    argument_filters: Optional[dict[str, Any]],
    dedupe_key: str,
    tool_name: Optional[str] = None,
) -> bool:
    """Whether stored history can say which past calls met a matcher.

    Argument values are not stored, so neither argument filters, an
    argument dedupe key, nor a deposit's artifact kind (which decides
    whether the built-in kind already counts it) can be applied to past
    calls.
    """
    if matcher_type != "tool_call":
        return True
    return (
        not argument_filters
        and not dedupe_key.startswith("arg:")
        and tool_name != DEPOSIT_TOOL_NAME
    )


def backfill_definition(
    db: Session, definition_id: Any, *, now: Optional[datetime] = None
) -> Optional[str]:
    """Count the last ``BACKFILL_DAYS`` of history for one definition.

    Args:
        db: Database session; commits the events and the final state.
        definition_id: The definition.
        now: Clock, for tests.

    Returns:
        The final ``backfill_status``, or None when the definition is gone.
    """
    definition = db.get(models.OutcomeDefinition, _as_uuid(definition_id))
    if definition is None:
        return None
    at = now or datetime.now(UTC)
    snapshot = DefinitionSnapshot.of(definition)
    try:
        with db.begin_nested():
            status, count = _backfill(db, snapshot, at)
    except Exception as exc:  # noqa: BLE001 - recorded as failed
        logger.warning(
            "Outcome backfill failed for one definition: %s", type(exc).__name__
        )
        status, count = "failed", None
    crud_outcome_definition.set_backfill(
        db, definition_id=snapshot.id, status=status, count=count, completed_at=at
    )
    db.commit()
    return status


def run_backfill(definition_id: Any) -> None:
    """Background job: backfill one definition in its own session."""
    from preloop.models.db.session import get_session_factory

    try:
        with get_session_factory()() as db:
            backfill_definition(db, definition_id)
    except Exception as exc:  # noqa: BLE001 - a background job must not raise
        logger.warning("Outcome backfill job failed: %s", type(exc).__name__)


def _backfill(
    db: Session, definition: DefinitionSnapshot, now: datetime
) -> tuple[str, Optional[int]]:
    if definition.matcher_type == "reported":
        return "complete", 0
    if not backfill_available(
        definition.matcher_type,
        definition.argument_filters,
        definition.dedupe_key,
        definition.tool_name,
    ):
        return "not_available", None
    since = now - timedelta(days=BACKFILL_DAYS)
    if definition.matcher_type == "flow_result":
        return _backfill_flow(db, definition, since)
    return _backfill_tool_calls(db, definition, since, now)


def _backfill_tool_calls(
    db: Session, definition: DefinitionSnapshot, since: datetime, now: datetime
) -> tuple[str, Optional[int]]:
    """One statement per day of the window, oldest first."""
    counted = 0
    for day in range(BACKFILL_DAYS):
        start = since + timedelta(days=day)
        end = now if day == BACKFILL_DAYS - 1 else start + timedelta(days=1)
        remaining = BACKFILL_ROW_LIMIT - counted
        rows = outcome_crud.backfill_tool_call_rows(
            db,
            account_id=definition.account_id,
            tool_name=str(definition.tool_name),
            server_name=definition.tool_server_name,
            project_id=definition.project_id,
            since=start,
            until=end,
            limit=remaining + 1,
        )
        for row in rows[:remaining]:
            summary = scrub_secrets(row.summary) if row.summary else None
            crud_outcome_event.record(
                db,
                definition=definition,
                source_ref=f"activity:{row.id}",
                object_key=f"call:{row.id}",
                occurred_at=row.timestamp,
                subject=str(definition.tool_name)[:SUBJECT_LIMIT],
                summary=summary[:SUMMARY_LIMIT] if summary else None,
                agent_name=row.agent,
                runtime_session_id=row.runtime_session_id,
                flow_execution_id=row.flow_execution_id,
                activity_id=row.id,
                via_backfill=True,
            )
            counted += 1
        if len(rows) > remaining:
            return "truncated", counted
    return "complete", counted


def _backfill_flow(
    db: Session, definition: DefinitionSnapshot, since: datetime
) -> tuple[str, Optional[int]]:
    executions = outcome_crud.backfill_flow_executions(
        db,
        flow_id=definition.flow_id,
        since=since.astimezone(UTC).replace(tzinfo=None),
        limit=BACKFILL_ROW_LIMIT + 1,
    )
    counted = 0
    for execution in executions[:BACKFILL_ROW_LIMIT]:
        counted += match_execution(
            db, execution.id, definitions=[definition], via_backfill=True
        )
    if len(executions) > BACKFILL_ROW_LIMIT:
        return "truncated", counted
    return "complete", counted


# ---------------------------------------------------------------------------
# report_outcome


@dataclass(frozen=True)
class ReportResult:
    """What ``report_outcome`` returns to the agent."""

    is_error: bool
    text: str
    structured: Optional[dict[str, Any]] = None


def report_outcome(
    db: Session,
    *,
    user_context: Any,
    outcome_type: str,
    reference: str,
    summary: str = "",
    correlation_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> ReportResult:
    """Record one outcome an agent reported.

    The event is written under ``correlation:<id>`` and moved to
    ``activity:<id>`` by ``match_tool_call`` once the call's activity row
    exists. It is self-reported unless an approved approval request carries
    the call's correlation id.

    Args:
        db: Database session; commits the event.
        user_context: The session-bound caller.
        outcome_type: The ``reported_type`` of an enabled definition.
        reference: What was delivered (ticket id, URL, ...).
        summary: Optional description, redacted before storage.
        correlation_id: The call's correlation id.
        now: Clock, for tests.

    Returns:
        The tool result: an ``unknown_outcome_type:`` error, or the event.
    """
    account_id = user_context.account_id
    reference = (reference or "").strip()
    if not reference:
        return ReportResult(True, "invalid_arguments: reference is required")
    in_scope = _reported_in_scope(db, user_context)
    definition = next((d for d in in_scope if d.reported_type == outcome_type), None)
    if definition is None:
        listed = ", ".join(
            sorted(str(d.reported_type) for d in in_scope)[:MAX_LISTED_TYPES]
        )
        return ReportResult(
            True,
            f"unknown_outcome_type: {listed}" if listed else "unknown_outcome_type:",
        )
    at = now or datetime.now(UTC)
    scope = dict(
        tool_name=REPORT_OUTCOME_TOOL_NAME,
        server_name=BUILTIN_SERVER_NAME,
        managed_agent_id=getattr(user_context, "managed_agent_id", None),
    )
    object_key = (
        clean_text(account_id, reference, limit=REFERENCE_LIMIT, **scope) or reference
    )[:REFERENCE_LIMIT]
    duplicate = crud_outcome_event.exists_since(
        db,
        definition_id=definition.id,
        object_key=object_key,
        since=at - timedelta(days=DUPLICATE_WINDOW_DAYS),
    )
    approval_id = crud_approval_request.approved_for_correlation(
        db, account_id=account_id, correlation_id=correlation_id
    )
    source_ref = f"correlation:{correlation_id or uuid.uuid4()}"
    event = crud_outcome_event.record(
        db,
        definition=definition,
        source_ref=source_ref,
        object_key=object_key,
        occurred_at=at,
        subject=object_key,
        summary=clean_text(account_id, summary, limit=SUMMARY_LIMIT, **scope),
        agent_name=getattr(user_context, "runtime_principal_name", None),
        runtime_session_id=getattr(user_context, "runtime_session_id", None),
        flow_execution_id=getattr(user_context, "flow_execution_id", None),
        self_reported=approval_id is None,
        approval_request_id=approval_id,
    )
    if event is None:
        # The same call retried: report the event it already wrote.
        event = crud_outcome_event.get_by_source(
            db, definition_id=definition.id, source_ref=source_ref
        )
    db.commit()
    structured = {
        "outcome_event_id": str(event.id) if event else None,
        "definition": definition.name,
        "self_reported": approval_id is None,
        "duplicate": duplicate,
    }
    return ReportResult(False, json.dumps(structured), structured)


def _reported_in_scope(
    db: Session, user_context: Any
) -> list[models.OutcomeDefinition]:
    """Enabled ``reported`` definitions whose project scope holds for the caller."""
    rows = [
        d
        for d in crud_outcome_definition.enabled_for_account(
            db, user_context.account_id
        )
        if d.matcher_type == "reported"
    ]
    if not any(d.project_id for d in rows):
        return rows
    execution_id = getattr(user_context, "flow_execution_id", None)
    project = (
        outcome_crud.execution_project_id(db, execution_id=execution_id)
        if execution_id
        else None
    )
    return [d for d in rows if d.project_id is None or str(d.project_id) == project]


__all__ = [
    "BACKFILL_DAYS",
    "BACKFILL_ROW_LIMIT",
    "BUILTIN_WORK_TOOLS",
    "counted_builtin",
    "refused_tool",
    "deposit_kind",
    "DefinitionSnapshot",
    "ReportResult",
    "backfill_available",
    "backfill_definition",
    "enabled_definitions",
    "filters_match",
    "hashed_key",
    "invalidate_definitions",
    "match_execution",
    "match_execution_finished_safely",
    "match_tool_call",
    "report_outcome",
    "run_backfill",
]
