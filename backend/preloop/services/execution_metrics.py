"""Service for calculating flow execution metrics."""

import logging
import re
import uuid
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import case, func
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from preloop.models import models

logger = logging.getLogger(__name__)

#: ``flow_execution.estimated_cost`` is ``Numeric(10, 4)``; quantize writes so
#: comparisons against the stored value are stable.
_ROLLUP_DECIMALS = 4

#: Log entry types that represent one tool/MCP call, as counted by
#: :meth:`ExecutionMetricsService._count_tool_calls`.
TOOL_CALL_LOG_TYPES = ("tool_call", "mcp_call")


def _as_count(value: Any) -> int:
    """Read a count that may be NULL or absent as 0, never as a crash.

    A missing rollup and an unrecorded aggregate both mean "this source knows
    of no calls", which is a floor of zero, not an error.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


def sync_execution_cost_rollup(db: Session, execution_id: str) -> bool:
    """Recompute ``flow_execution.estimated_cost`` from attributed usage rows.

    The rollup is written once when the execution finishes, but most gateway
    usage rows are priced *later*: the live price lookup and the repricing
    backfill fill in ``api_usage.estimated_cost`` after the fact (issue #209).
    This helper re-derives the stored rollup with the same attribution rule
    the metrics endpoint uses (``action_type='model_gateway'`` rows whose
    ``flow_execution_id`` matches, replay-validation traffic excluded) so the
    per-run number a user sees equals the sum of the usage rows behind it.

    When no attributable row could be priced, the rollup is set to ``NULL``
    ("unknown"), never a placeholder ``0.0`` that would read as "free" —
    matching the metrics endpoint's semantics.

    Executions without any attributed gateway rows are left untouched: their
    rollup may come from the legacy log-parsing path, which this helper has
    no basis to overwrite.

    Args:
        db: Database session.
        execution_id: The flow execution whose rollup to refresh.

    Returns:
        True when the execution has attributed gateway usage and its rollup
        was recomputed (even if the value was already in sync); False when
        the execution does not exist or has no attributed gateway rows.
    """
    from preloop.models.crud import crud_api_usage, crud_flow_execution

    execution = crud_flow_execution.get(db, id=execution_id)
    if execution is None:
        return False

    usage = crud_api_usage.get_gateway_usage_for_execution(db, execution_id)
    if not usage["api_requests"]:
        return False

    raw_cost = usage["estimated_cost"]
    new_cost = None if raw_cost is None else round(float(raw_cost), _ROLLUP_DECIMALS)
    old_cost = (
        None if execution.estimated_cost is None else float(execution.estimated_cost)
    )
    if old_cost != new_cost:
        logger.info(
            "Syncing cost rollup for execution %s: %s -> %s",
            execution_id,
            old_cost,
            new_cost,
        )
        execution.estimated_cost = new_cost
        db.add(execution)
        db.flush()
        from preloop.services.issue_cost_rollup import (
            refresh_execution_cost_safely,
        )

        refresh_execution_cost_safely(
            db, execution_id=execution.id, estimated_cost=new_cost
        )
    return True


def sync_finished_execution_cost_rollup(
    db: Session, execution_id: Any, *, account_id: Any
) -> bool:
    """Refresh a finished run's stored rollup after a late usage row lands.

    The orchestrator writes ``flow_execution.estimated_cost`` once, when the
    run finishes. A gateway usage row recorded after that (a trailing call, or
    a row committed after the completion snapshot) left the stored rollup
    behind the live figure, so ``/cost/by-issue`` disagreed with the
    execution page (issue #1275). Runs still in flight are skipped: the
    orchestrator writes their rollup at completion.

    Called for every gateway usage row attributed to a run, so the common
    (still running) case costs one single-column primary-key lookup. Flow
    execution keys are rejected at authentication once the run has ended,
    so a terminal status here means the run finished while this request was
    in flight, which is exactly the row the completion-time rollup missed.

    Args:
        db: Database session.
        execution_id: Execution the new usage row is attributed to.
        account_id: Account that must own the execution.

    Returns:
        True when the execution is finished or parked and its rollup was
        recomputed.
    """
    from preloop.models.crud import crud_flow_execution

    if not execution_id:
        return False
    status = crud_flow_execution.get_status(
        db, execution_id=execution_id, account_id=account_id
    )
    if status is None:
        return False
    if str(status).upper() not in (
        crud_flow_execution.TERMINAL_EXECUTION_STATUSES
        | crud_flow_execution.PARKED_EXECUTION_STATUSES
    ):
        return False
    if not sync_execution_cost_rollup(db, str(execution_id)):
        return False
    db.commit()
    return True


def get_execution_totals(
    db: Session, execution_ids: Sequence[Any]
) -> Dict[str, Dict[str, Any]]:
    """Tool calls and gateway cost per execution, for a whole page at once.

    The executions list used to print the two rollup columns
    (``tool_calls_count``, ``estimated_cost``) while the execution page showed
    the aggregation behind :class:`ExecutionMetricsService`, and the two
    disagreed on staging: 0 tool calls in the table against 16 on the page,
    $0.03 against $0.08 for the same run. The rollup columns are written once
    by the orchestrator and are a floor, not the answer: MCP calls recorded by
    the gateway and usage rows priced after the run are not in them.

    This is that same aggregation, batched: four grouped queries for a page
    instead of one per row, and it deliberately never touches the JSONB log
    blobs (see the tool-call note below).

    Args:
        db: Database session.
        execution_ids: Execution ids to aggregate (str or UUID).

    Returns:
        ``{execution_id: {"tool_calls": int, "estimated_cost": float | None,
        "has_gateway_usage": bool}}`` for every id asked for.
        ``estimated_cost`` is ``None`` when nothing could be priced, which is
        "unknown", not "free".
    """
    from preloop.models.crud.api_usage import (
        cache_split_columns,
        cache_split_from_row,
        exclude_replay_usage_condition,
        unpriced_execution_condition,
    )
    from preloop.models.models.api_usage import ApiUsage
    from preloop.models.models.flow_execution import FlowExecution
    from preloop.models.models.runtime_session_activity import RuntimeSessionActivity

    # Every column filtered below is a native UUID with an index on it (the
    # primary key, or the foreign key to it). Casting the column to text would
    # defeat those indexes and turn a page load into four sequential scans, so
    # the ids are parsed here instead and the columns are compared as they are
    # stored. An id that is not a UUID cannot match any row, so it is dropped.
    ids: List[uuid.UUID] = []
    seen: set = set()
    for execution_id in execution_ids:
        if not execution_id:
            continue
        try:
            parsed = (
                execution_id
                if isinstance(execution_id, uuid.UUID)
                else uuid.UUID(str(execution_id))
            )
        except (ValueError, AttributeError, TypeError):
            continue
        if parsed in seen:
            continue
        seen.add(parsed)
        ids.append(parsed)
    if not ids:
        return {}

    # The parsed tool log's length, and the rollups the row already carries. Only the
    # array length crosses the wire, never the payload.
    mcp_calls = case(
        (
            func.jsonb_typeof(FlowExecution.mcp_usage_logs) == "array",
            func.jsonb_array_length(FlowExecution.mcp_usage_logs),
        ),
        else_=0,
    )
    stored_rows = db.query(
        FlowExecution.id.label("execution_id"),
        mcp_calls.label("mcp_calls"),
        FlowExecution.tool_calls_count.label("stored_tool_calls"),
        FlowExecution.estimated_cost.label("stored_cost"),
    ).filter(FlowExecution.id.in_(ids))

    # The live stream persists ``mcp_call`` rows as well as the JSONB parser
    # rollup. A shared call_id proves they are copies of the same event;
    # anonymous or different-id normalized calls remain independent. Both
    # counts come from one grouped query, preserving the list's query budget.
    from preloop.models.crud import crud_flow_execution_log

    normalized_counts = crud_flow_execution_log.count_tool_events_and_parsed_copies(
        db, execution_ids=ids, log_types=TOOL_CALL_LOG_TYPES
    )

    # Tool calls the MCP server recorded against the run. The execution page
    # falls back to these when the MCP log is empty, so the table must see
    # them too (this is the "0 tool calls in the list" case).
    activity_rows = (
        db.query(
            RuntimeSessionActivity.flow_execution_id.label("execution_id"),
            func.count(RuntimeSessionActivity.id).label("tool_calls"),
        )
        .filter(
            RuntimeSessionActivity.flow_execution_id.in_(ids),
            RuntimeSessionActivity.activity_type == "tool_call",
        )
        .group_by(RuntimeSessionActivity.flow_execution_id)
    )

    # Cost, with the attribution and the NULL semantics of
    # ``crud_api_usage.get_gateway_usage_for_execution``.
    cost_rows = (
        db.query(
            ApiUsage.flow_execution_id.label("execution_id"),
            func.sum(ApiUsage.estimated_cost).label("estimated_cost"),
            func.count(ApiUsage.id).label("requests"),
            func.count(ApiUsage.id)
            .filter(unpriced_execution_condition())
            .label("unpriced"),
            func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                "completion_tokens"
            ),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            func.max(ApiUsage.updated_at).label("priced_at"),
            *cache_split_columns(),
        )
        .filter(
            ApiUsage.action_type == "model_gateway",
            ApiUsage.flow_execution_id.in_(ids),
            exclude_replay_usage_condition(),
        )
        .group_by(ApiUsage.flow_execution_id)
    )

    # The maps are keyed by the string form because that is what the callers
    # (and the response schemas) hold.
    activity_calls = {
        str(row.execution_id): int(row.tool_calls or 0) for row in activity_rows
    }
    costs = {str(row.execution_id): row for row in cost_rows}

    totals: Dict[str, Dict[str, Any]] = {}
    for row in stored_rows:
        execution_id = str(row.execution_id)
        # Count independent normalized calls, removing only copies with a
        # matching parsed call_id. This preserves shell calls and legacy rows
        # that have no identity tying them to the JSONB log.
        visible = (
            int(row.mcp_calls or 0)
            + normalized_counts.get(execution_id, (0, 0))[0]
            - normalized_counts.get(execution_id, (0, 0))[1]
        )
        tool_calls = max(
            int(row.stored_tool_calls or 0),
            visible,
            activity_calls.get(execution_id, 0),
        )

        cost_row = costs.get(execution_id)
        if cost_row is not None and int(cost_row.requests or 0) > 0:
            # Attributed gateway usage is the answer even when it is NULL:
            # "we could not price this" is not "this was free", and it is
            # what the execution page shows.
            raw_cost = cost_row.estimated_cost
            estimated_cost = (
                None if raw_cost is None else round(float(raw_cost), _ROLLUP_DECIMALS)
            )
            has_gateway_usage = True
            # Usage rows are priced (and repriced) after the run, so the
            # newest write behind the sum is when this figure was last priced.
            cost_priced_at = cost_row.priced_at
            # Tokens before cost on every list, so the row carries the same
            # in/out/cache split the execution page shows.
            token_usage = {
                "prompt_tokens": int(cost_row.prompt_tokens or 0),
                "completion_tokens": int(cost_row.completion_tokens or 0),
                "total_tokens": int(cost_row.total_tokens or 0),
                **cache_split_from_row(cost_row),
            }
        else:
            stored_cost = row.stored_cost
            estimated_cost = None if stored_cost is None else float(stored_cost)
            has_gateway_usage = False
            token_usage = None
            cost_priced_at = None

        totals[execution_id] = {
            "tool_calls": tool_calls,
            "estimated_cost": estimated_cost,
            "has_gateway_usage": has_gateway_usage,
            "cost_is_partial": bool(
                cost_row and cost_row.unpriced and estimated_cost is not None
            ),
            "token_usage": token_usage,
            "cost_priced_at": cost_priced_at,
        }
    return totals


def project_execution_totals(db: Session, executions: List[Any]) -> None:
    """Put the execution page's numbers on the rows a list is about to return.

    Written with ``set_committed_value`` on purpose: these are read-model
    values for one response, so the ORM must not treat them as edits and
    flush them over the stored rollups (the rollup has its own writer,
    :func:`sync_execution_cost_rollup`).

    Args:
        db: Database session.
        executions: The execution rows being serialized.
    """
    if not executions:
        return
    totals = get_execution_totals(db, [execution.id for execution in executions])
    for execution in executions:
        total = totals.get(str(execution.id))
        if not total:
            continue
        set_committed_value(execution, "tool_calls_count", total["tool_calls"])
        set_committed_value(execution, "estimated_cost", total["estimated_cost"])
        token_usage = total.get("token_usage")
        if token_usage:
            # Plain attribute, like ``models_used``: a read-model projection
            # the response schema picks up, never an edit to a mapped column.
            execution.token_usage = token_usage
            set_committed_value(execution, "total_tokens", token_usage["total_tokens"])
        execution.cost_priced_at = total.get("cost_priced_at")
        execution.cost_is_partial = total.get("cost_is_partial", False)


def _resume_root_of(execution: Any) -> uuid.UUID | None:
    """Publishing execution id this row resumes, if any."""
    raw = getattr(execution, "resume_of", None)
    if raw:
        try:
            return uuid.UUID(str(raw))
        except (TypeError, ValueError):
            pass
    # Instance dict only. getattr would lazy-load the deferred JSONB on
    # lightweight list rows whose projected resume_of is null.
    details = execution.__dict__.get("trigger_event_details")
    if not isinstance(details, dict):
        return None
    resume = details.get("_resume")
    if not isinstance(resume, dict):
        return None
    root = resume.get("resume_root")
    if not root:
        return None
    try:
        return uuid.UUID(str(root))
    except (TypeError, ValueError):
        return None


def project_resume_lineage(
    db: Session,
    executions: List[Any],
    *,
    account_id: uuid.UUID,
    include_totals: bool = True,
) -> None:
    """Attach ``resume_of`` and chain ``resume_totals`` for list/detail rows.

    One grouped query covers every chain root touched by the page: the
    publishing execution plus every repair whose ``_resume.resume_root``
    points at it. Singleton chains leave ``resume_totals`` unset so the
    console does not invent a second figure for an ordinary run.

    Args:
        db: Database session.
        executions: Runs on this page.
        account_id: Owner of the runs.
        include_totals: Skip the usage query for readers without cost access.
    """
    if not executions:
        return

    roots: set[uuid.UUID] = set()
    for execution in executions:
        resume_of = _resume_root_of(execution)
        if resume_of is not None:
            execution.resume_of = resume_of
            roots.add(resume_of)
        else:
            roots.add(
                execution.id
                if isinstance(execution.id, uuid.UUID)
                else uuid.UUID(str(execution.id))
            )
    if not include_totals:
        return
    root_texts = [str(root) for root in roots]
    from preloop.models.crud import crud_flow_execution

    # The chain total is the sum of the member runs' displayed figures: the
    # same per-run definition the list and the header read, not the stored
    # rollup, which lags usage priced after the run (issue #1275).
    rows = crud_flow_execution.get_resume_chain_cost_totals(
        db, account_id=account_id, roots=list(roots), root_texts=root_texts
    )
    by_root: Dict[str, Dict[str, Any]] = {}
    for chain_root, tokens, cost, members, unpriced in rows:
        if int(members or 0) < 2:
            continue
        by_root[str(chain_root)] = {
            "total_tokens": int(tokens or 0),
            "estimated_cost": (
                None
                if int(unpriced or 0) > 0
                else round(float(cost or 0), _ROLLUP_DECIMALS)
            ),
        }
    for execution in executions:
        resume_of = getattr(execution, "resume_of", None)
        chain_id = str(resume_of) if resume_of else str(execution.id)
        totals = by_root.get(chain_id)
        if totals is None:
            continue
        execution.resume_totals = totals


class ExecutionMetricsService:
    """Calculate metrics for flow executions including token usage and costs."""

    def __init__(self, db: Session):
        self.db = db

    def get_execution_metrics(
        self, execution_id: str, *, execution: models.FlowExecution | None = None
    ) -> Dict:
        """Get comprehensive metrics for a flow execution.

        Args:
            execution_id: UUID of the flow execution
            execution: Already authorized row, avoiding a duplicate payload read.

        Returns:
            Dictionary with:
            - tool_calls: Number of MCP tool calls
            - api_requests: Number of API requests made
            - token_usage: Token usage from codex logs
            - estimated_cost: Estimated cost in USD, or None when no usage
              could be priced (never a placeholder 0.0)
            - has_pricing: Whether any request could be priced
            - cost_is_partial: Whether the cost excludes unpriced requests
            - unpriced_requests: Number of requests that could not be priced
            - unpriced_tokens: Token volume behind the unpriced requests
        """
        from preloop.models.crud import crud_flow_execution

        if execution is None:
            execution = crud_flow_execution.get(self.db, id=execution_id)

        if not execution:
            raise ValueError(f"Execution {execution_id} not found")

        # Parse logs for tool calls
        tool_calls = self._count_tool_calls(execution)

        # Query API usage for this execution
        gateway_usage = self._get_gateway_usage(execution)
        api_requests = gateway_usage["api_requests"]

        cost_is_partial = False
        unpriced_requests = 0
        unpriced_tokens = 0
        if api_requests > 0:
            token_usage = gateway_usage["token_usage"]
            estimated_cost = gateway_usage["estimated_cost"]
            has_pricing = gateway_usage["has_pricing"]
            cost_is_partial = bool(gateway_usage.get("cost_is_partial"))
            unpriced_requests = int(gateway_usage.get("unpriced_requests") or 0)
            unpriced_tokens = int(gateway_usage.get("unpriced_tokens") or 0)
        else:
            # Fall back to legacy log parsing when the execution did not use
            # explicit gateway attribution.
            token_usage = self._parse_token_usage(execution)
            estimated_cost, has_pricing = self._calculate_cost(execution, token_usage)
            if not has_pricing and token_usage.get("total_tokens"):
                # Tokens were spent but no price resolved: report the volume
                # rather than a $0.00 that the user would read as "free".
                estimated_cost = None
                unpriced_tokens = int(token_usage.get("total_tokens") or 0)
                unpriced_requests = 1

        return {
            "tool_calls": tool_calls,
            "api_requests": api_requests,
            "token_usage": token_usage,
            "estimated_cost": estimated_cost,
            "has_pricing": has_pricing,
            "cost_is_partial": cost_is_partial,
            "unpriced_requests": unpriced_requests,
            "unpriced_tokens": unpriced_tokens,
        }

    def _get_gateway_usage(self, execution: models.FlowExecution) -> Dict:
        """Return explicit gateway usage totals for an execution when available."""
        from preloop.models.crud import crud_api_usage

        return crud_api_usage.get_gateway_usage_for_execution(self.db, execution.id)

    def _count_tool_calls(self, execution: models.FlowExecution) -> int:
        """Count tool calls for one execution, the way the list view counts them.

        Three sources, because no single one sees every call:

        - the JSONB parsed tool log and normalized log entries, which can
          contain the same events;
        - the tool-call activity the Preloop MCP server recorded against this
          execution, which exists even when the agent printed nothing the log
          parser recognized;
        - the rollup column the orchestrator wrote, which is a floor.

        The largest wins, matching :func:`get_execution_totals`. Reading only
        the parsed logs is what made this endpoint report 0 tool calls for a
        run whose own MCP server had served four of them.

        Args:
            execution: FlowExecution model

        Returns:
            Number of tool calls
        """
        parsed_count = 0
        normalized_count = 0
        parsed_ids: set[str] = set()
        normalized_ids: set[str] = set()

        # Count from mcp_usage_logs if available
        if execution.mcp_usage_logs and isinstance(execution.mcp_usage_logs, list):
            parsed_count = len(execution.mcp_usage_logs)
            parsed_ids = {
                log["call_id"]
                for log in execution.mcp_usage_logs
                if isinstance(log, dict) and isinstance(log.get("call_id"), str)
            }

        # Count from normalized log_entries (new table) if available
        if execution.log_entries:
            for entry in execution.log_entries:
                if entry.log_type in TOOL_CALL_LOG_TYPES:
                    metadata = entry.metadata_ or {}
                    call_id = (
                        metadata.get("call_id") if isinstance(metadata, dict) else None
                    )
                    if isinstance(call_id, str) and (
                        call_id in parsed_ids or call_id in normalized_ids
                    ):
                        continue
                    normalized_count += 1
                    if isinstance(call_id, str):
                        normalized_ids.add(call_id)
        elif execution.execution_logs and isinstance(execution.execution_logs, list):
            # Legacy fallback: count from JSONB execution_logs
            for log in execution.execution_logs:
                if isinstance(log, dict) and log.get("type") in TOOL_CALL_LOG_TYPES:
                    metadata = log.get("payload") or log.get("metadata") or {}
                    call_id = (
                        metadata.get("call_id") if isinstance(metadata, dict) else None
                    )
                    if isinstance(call_id, str) and (
                        call_id in parsed_ids or call_id in normalized_ids
                    ):
                        continue
                    normalized_count += 1
                    if isinstance(call_id, str):
                        normalized_ids.add(call_id)

        return max(
            parsed_count + normalized_count,
            self._count_activity_tool_calls(execution),
            _as_count(getattr(execution, "tool_calls_count", None)),
        )

    def _count_activity_tool_calls(self, execution: models.FlowExecution) -> int:
        """Tool calls the Preloop MCP server recorded against this execution."""
        from preloop.models.models.runtime_session_activity import (
            RuntimeSessionActivity,
        )

        try:
            recorded = (
                self.db.query(func.count(RuntimeSessionActivity.id))
                .filter(
                    RuntimeSessionActivity.flow_execution_id == execution.id,
                    RuntimeSessionActivity.activity_type == "tool_call",
                )
                .scalar()
            )
        except Exception:  # pragma: no cover - a read-model count, never fatal
            logger.debug(
                "Could not read tool-call activity for execution %s",
                getattr(execution, "id", None),
                exc_info=True,
            )
            return 0
        return _as_count(recorded)

    def _parse_token_usage(self, execution: models.FlowExecution) -> Dict[str, int]:
        """Parse token usage from codex output logs.

        Looks for pattern: "tokens used\n{number}"

        Args:
            execution: FlowExecution model

        Returns:
            Dictionary with total_tokens, input_tokens, output_tokens
        """
        token_usage = {"total_tokens": 0, "input_tokens": 0, "output_tokens": 0}

        # Regex pattern for token usage (supports comma-separated thousands)
        # Pattern: "tokens used" followed by newline and number with optional commas
        pattern = r"tokens used[:\s]*\n\s*(\d{1,3}(?:,\d{3})*)"

        logs_text = ""

        # Prefer normalized log_entries table; fall back to legacy JSONB
        if execution.log_entries:
            for entry in execution.log_entries:
                if entry.message:
                    logs_text += entry.message + "\n"
                if entry.metadata_ and isinstance(entry.metadata_, dict):
                    for key in ["content", "message", "line", "stdout", "stderr"]:
                        if key in entry.metadata_:
                            logs_text += str(entry.metadata_[key]) + "\n"
        elif execution.execution_logs and isinstance(execution.execution_logs, list):
            for log in execution.execution_logs:
                if isinstance(log, dict):
                    if "payload" in log and isinstance(log["payload"], dict):
                        payload = log["payload"]
                        for key in ["content", "message", "line", "stdout", "stderr"]:
                            if key in payload:
                                logs_text += str(payload[key]) + "\n"

        if not logs_text:
            return token_usage

        # Find all token usage mentions
        matches = re.findall(pattern, logs_text, re.IGNORECASE | re.MULTILINE)

        if matches:
            # Sum all token usages found (remove commas first)
            total = sum(int(match.replace(",", "")) for match in matches)
            token_usage["total_tokens"] = total

            logger.info(
                f"Found {len(matches)} token usage entries in execution {execution.id}, "
                f"total: {total} tokens"
            )

        return token_usage

    def _count_api_requests(self, execution: models.FlowExecution) -> int:
        """Count API requests made during execution timeframe.

        Uses the execution's start_time and end_time to filter ApiUsage records
        by the user who owns the flow. Prefer explicit flow_execution_id
        attribution when gateway request records are available.

        Args:
            execution: FlowExecution model

        Returns:
            Number of API requests
        """
        from preloop.models.crud import crud_api_usage

        count = crud_api_usage.count_by_execution_timeframe(self.db, execution)

        logger.info(
            f"Found {count} API requests for execution {execution.id} "
            f"between {execution.start_time} and {execution.end_time or 'now'}"
        )

        return count

    def estimate_token_cost(
        self, execution: models.FlowExecution, token_usage: Dict[str, int]
    ) -> Optional[float]:
        """Return a USD cost for ``token_usage``, or None when unpriced.

        Public wrapper for callers that already know the token totals (for
        example a persistent sidecar reply) and only need the priced amount.
        """
        cost, has_pricing = self._calculate_cost(execution, token_usage)
        return cost if has_pricing else None

    def _calculate_cost(
        self, execution: models.FlowExecution, token_usage: Dict[str, int]
    ) -> tuple[float, bool]:
        """Calculate estimated cost based on token usage and model pricing.

        Args:
            execution: FlowExecution model
            token_usage: Dictionary with token counts

        Returns:
            Tuple of (estimated_cost, has_pricing_configured)
            - estimated_cost: Cost in USD (0.0 if no pricing configured)
            - has_pricing_configured: True if pricing was found in AI model metadata
        """
        total_cost = 0.0
        has_pricing = False
        total_tokens = token_usage.get("total_tokens", 0)

        if total_tokens == 0:
            return (0.0, False)

        # Get the flow and AI model
        from preloop.models.crud import crud_flow

        flow = crud_flow.get(self.db, id=execution.flow_id)

        if not flow or not flow.ai_model_id:
            # No pricing available - return 0 cost
            return (0.0, False)

        from preloop.models.crud import crud_ai_model

        ai_model = crud_ai_model.get(self.db, id=flow.ai_model_id)

        if not ai_model:
            return (0.0, False)

        from preloop.services.model_pricing import estimate_ai_model_usage_cost
        from preloop.services.pricing_overrides import resolve_pricing_override

        pricing_override = None
        if ai_model.account_id:
            pricing_override = resolve_pricing_override(
                self.db,
                account_id=ai_model.account_id,
                ai_model=ai_model,
            )
        resolved_cost = estimate_ai_model_usage_cost(
            ai_model,
            prompt_tokens=token_usage.get("input_tokens", 0),
            completion_tokens=token_usage.get("output_tokens", 0),
            total_tokens=total_tokens,
            pricing_override=pricing_override,
        )
        if resolved_cost is not None:
            has_pricing = True
            total_cost = float(resolved_cost)

        if has_pricing:
            logger.info(
                f"Calculated cost for execution {execution.id}: "
                f"${total_cost:.4f} ({total_tokens} tokens)"
            )
        else:
            logger.info(
                f"No pricing configured for execution {execution.id} "
                f"({total_tokens} tokens)"
            )

        return (round(total_cost, 4), has_pricing)
