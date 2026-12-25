"""Product-facing runtime session explorer service."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import BackgroundTasks, HTTPException
import litellm
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.runtime_session_turn_state import holds_agent_up
from preloop.models.crud import session_discovery

from preloop.models.crud import (
    crud_agent_control_command,
    crud_ai_model,
    crud_api_usage,
    crud_gateway_usage_search_document,
    crud_runtime_session,
    crud_runtime_session_activity,
    crud_runtime_session_artifact,
    crud_runtime_session_optimization_result,
)
from preloop.models.models.account import Account
from preloop.models.models.api_usage import ApiUsage
from preloop.models.models.approval_request import ApprovalRequest
from preloop.models.models.runtime_session_activity import RuntimeSessionActivity
from preloop.services.analytics_history import (
    AnalyticsHistoryWindow,
    resolve_history_window,
    require_session_history,
    restrict_history_window,
)
from preloop.services.gateway_call_body import last_user_excerpt
from preloop.services.litellm_routing import to_litellm_model
from preloop.services.model_credentials import (
    build_aux_kwargs,
    call_with_default_model_fallback,
    check_reasoning_model_empty_content,
)
from preloop.schemas.gateway_usage import (
    RuntimeSessionInteraction,
    RuntimeSessionInteractions,
    RuntimeSessionUsageByModel,
    AccountRuntimeSessionDetailResponse,
    AccountRuntimeSessionListResponse,
    GatewayTokenUsage,
    RuntimeSessionActivityItem,
    RuntimeSessionActivityListResponse,
    RuntimeSessionInteractionSummary,
    RuntimeSessionSummaryInsight,
    RuntimeSessionSummary,
)
from preloop.services.model_gateway_usage import ModelGatewayUsageService
from preloop.services.runtime_session_visibility import gateway_metadata
from preloop.utils.agent_kind import (
    AGENT_KIND_SHAPE_ERROR,
    is_valid_agent_kind,
    normalize_agent_kind,
)
from preloop.utils.request_fingerprint import public_request_fingerprint

AIModel = models.AIModel

logger = logging.getLogger(__name__)

# Bound the per-request cost of list-path title generation: at most this many
# sessions are titled per list call (most-recent first); the rest get titled on
# subsequent loads.
MAX_TITLES_PER_LIST_REQUEST = 8
#: Usage ``meta_data`` keys the activity timeline reads for a model call. Only
#: these leave the database: the rest of a usage row's metadata is the captured
#: request and response, megabytes on a long session (#1689).
TIMELINE_USAGE_META_KEYS: tuple[str, ...] = (
    "gateway_attempt",
    "request_fingerprint",
    "is_retry",
    "retry_of_api_usage_id",
    "transport",
    "ws_mode",
    "ws_override_source",
)

# Kept for plugin imports. Request volume is not evidence of a changed purpose.
TITLE_REFRESH_REQUEST_DELTA = 5

# Per-attempt provider I/O bound for interaction summaries. Matches the
# approval-summary attempt budget so a cancelled call does not sit on
# litellm's 600s default while run_db_off_loop drains the worker.
INTERACTION_SUMMARY_ATTEMPT_TIMEOUT_SECONDS = 5.0


_TRANSCRIPT_ROLE_TITLES = {
    "user": "User message",
    "assistant": "Assistant message",
    "tool": "Tool result",
    "tool_use": "Tool call",
}


def _default_activity_title(activity: Any) -> str:
    """Human title for an activity row that names no tool.

    Transcript messages (ingested from harness hooks that opted into
    transcript storage) are titled by role so a session timeline reads as
    a conversation; operator messages and tool calls keep their labels.
    """
    activity_type = getattr(activity, "activity_type", None)
    if activity_type == "agent_control_message":
        metadata = getattr(activity, "metadata_", None) or {}
        if str(metadata.get("role") or "").lower() == "assistant":
            return "Assistant message"
        if metadata.get("kind") == "interrupt":
            return "Interrupted"
        return "Operator message"
    if activity_type == "transcript_message":
        metadata = getattr(activity, "metadata_", None) or {}
        role = str(metadata.get("role") or "").lower()
        return _TRANSCRIPT_ROLE_TITLES.get(role, "Transcript message")
    if activity_type == "browser_step":
        metadata = getattr(activity, "metadata_", None) or {}
        action = metadata.get("action") or ""
        locator = metadata.get("url") or metadata.get("target") or ""
        return f"{action} {locator}"[:120]
    if activity_type == "artifact":
        artifact = (getattr(activity, "metadata_", None) or {}).get("artifact") or {}
        title = f"{artifact.get('kind') or ''} {artifact.get('name') or ''}".strip()
        return (title or "Artifact")[:120]
    return "Tool call"


class RuntimeSessionExplorerService:
    """Build runtime session explorer responses."""

    def __init__(self, db: Session, *, owns_db_session: bool = False) -> None:
        self.db = db
        self._owns_db_session = owns_db_session

    def list_account_sessions(
        self,
        *,
        account: Account,
        query: Optional[str] = None,
        ai_model_id: Optional[str] = None,
        session_source_type: Optional[str] = None,
        status: str = "all",
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 20,
        offset: int = 0,
        sort: str = "last_activity",
        background_tasks: Optional[BackgroundTasks] = None,
        agent: Optional[str] = None,
        agent_kind: Optional[str] = None,
        alias: Optional[str] = None,
        parent_session_id: Optional[str] = None,
        flow_execution_id: Optional[str] = None,
        active_within_minutes: Optional[int] = None,
        has_artifacts: Optional[str] = None,
        owner_user_id: Optional[str] = None,
        include_source_only: bool = False,
        include_related: bool = False,
        include_opening_prompts: bool = True,
        session_ids: Optional[list[str]] = None,
        workspace_id: Optional[str] = None,
    ) -> AccountRuntimeSessionListResponse:
        principals, source_types = self._resolve_agent_filters(
            account=account,
            agent=agent,
            agent_kind=agent_kind,
            owner_user_id=owner_user_id,
        )
        history_window = resolve_history_window(self.db, account=account)
        start_date, end_date = self._normalize_period(start_date, end_date)
        start_date, end_date = restrict_history_window(
            self.db,
            account=account,
            start_date=start_date,
            end_date=end_date,
            history_window=history_window,
        )
        owner = UUID(owner_user_id) if owner_user_id else None
        results = crud_runtime_session.list_account_sessions(
            self.db,
            account_id=str(account.id),
            start_date=start_date,
            end_date=end_date,
            query=query,
            ai_model_id=ai_model_id,
            session_source_type=session_source_type,
            status=status,
            limit=limit,
            offset=offset,
            sort=sort,
            principals=principals,
            owner_user_id=owner,
            include_source_only=include_source_only,
            source_types=source_types,
            alias=alias,
            parent_session_id=parent_session_id,
            flow_execution_id=flow_execution_id,
            active_within=(
                timedelta(minutes=active_within_minutes)
                if active_within_minutes is not None
                else None
            ),
            has_artifacts=has_artifacts,
            session_ids=session_ids,
            prompt_since=history_window.cutoff,
            include_opening_prompts=include_opening_prompts,
            workspace_id=workspace_id,
        )
        raw_items = results["items"]
        self.schedule_missing_session_titles(
            account_id=str(account.id),
            rows=raw_items,
            background_tasks=background_tasks,
        )
        items = [self._summary_row_to_schema(item) for item in raw_items]
        self._attach_optimization_badges(
            account=account, items=items, history_window=history_window
        )
        self._attach_note_badges(account=account, items=items)
        self._attach_session_labels(account=account, items=items)
        self._attach_supervision(account, items)
        related, truncated = (
            self.session_family(
                account=account,
                items=items,
                history=history_window,
                owner_user_id=owner,
                include_opening_prompts=include_opening_prompts,
                start_date=start_date,
                end_date=end_date,
            )
            if include_related
            else ([], False)
        )
        return AccountRuntimeSessionListResponse(
            related_sessions=related,
            related_truncated=truncated,
            period_start=start_date,
            period_end=end_date,
            query=query,
            session_source_type=session_source_type,
            status=status,
            total=results["total"],
            has_more=bool(results.get("has_more", False)),
            limit=limit,
            offset=offset,
            items=items,
        )

    def _attach_supervision(
        self, account: Account, items: list[RuntimeSessionSummary]
    ) -> None:
        """Attach process state only to sessions that claimed a spawn."""
        from preloop.models.crud import session_supervision

        spawns = session_supervision.latest_spawns(
            self.db, str(account.id), [UUID(item.id) for item in items]
        )
        outcomes = session_supervision.latest_outcomes(
            self.db, [spawn.id for spawn in spawns.values()]
        )
        for item in items:
            spawn = spawns.get(UUID(item.id))
            if spawn is not None:
                item.supervision_state = session_supervision.state(
                    spawn, outcomes.get(spawn.id)
                )

    def session_family(
        self,
        *,
        account: Account,
        items: list[RuntimeSessionSummary],
        history: AnalyticsHistoryWindow | None = None,
        owner_user_id: UUID | None = None,
        include_opening_prompts: bool = True,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
    ) -> tuple[list[RuntimeSessionSummary], bool]:
        """Read family context without a request or SQL query per displayed row."""
        history = history or resolve_history_window(self.db, account=account)
        start_date, end_date = self._normalize_period(start_date, end_date)
        start_date, end_date = restrict_history_window(
            self.db,
            account=account,
            start_date=start_date,
            end_date=end_date,
            history_window=history,
        )
        ids, truncated = session_discovery.family_ids(
            self.db,
            account_id=str(account.id),
            session_ids=[item.id for item in items],
            since=history.cutoff,
            owner_user_id=owner_user_id,
        )
        own = {item.id for item in items}
        ids = [session_id for session_id in ids if session_id not in own]
        if not ids:
            return [], truncated
        rows = crud_runtime_session.list_account_sessions(
            self.db,
            account_id=str(account.id),
            session_ids=ids,
            owner_user_id=owner_user_id,
            limit=500,
            prompt_since=history.cutoff,
            include_opening_prompts=include_opening_prompts,
            usage_start_date=start_date,
            usage_end_date=end_date,
        )["items"]
        related = [self._summary_row_to_schema(row) for row in rows]
        self._attach_supervision(account, related)
        self._attach_managed_agents(account=account, items=related, session_ids=ids)
        return related, truncated

    def _resolve_agent_filters(
        self,
        *,
        account: Account,
        agent: Optional[str],
        agent_kind: Optional[str],
        owner_user_id: Optional[str] = None,
    ) -> tuple[Optional[list[tuple[str, str]]], Optional[list[str]]]:
        """Turn the agent and kind filters into principal and source filters.

        ``agent`` is a managed agent id or its display name. A name that
        matches nothing is a 404 and a name shared by several agents is a 409:
        both are mistakes an operator can fix, and silently answering with an
        empty or merged list would hide them.

        ``agent_kind`` matches sessions owned by a managed agent of that kind
        and sessions whose source is that kind (hook-pushed usage keys the
        session by its source label). ``claude-code`` and ``claude_code`` are
        the same kind.

        ``owner_user_id`` keeps the managed agents that user owns. An owner
        with no agents yields no principals, so the list is empty rather than
        unfiltered.

        Args:
            account: The account whose managed agents are matched.
            agent: Managed agent id or display name, or ``None``.
            agent_kind: Agent kind, or ``None``.
            owner_user_id: Owning user id, or ``None``.

        Returns:
            ``(principals, source_types)`` for the CRUD query, ``None`` for a
            filter that was not asked for.
        """
        agent = (agent or "").strip() or None
        # The same fold the stored kind went through, so the filter cannot
        # drift from it: case, spaces, hyphens and underscores are one kind.
        kind = normalize_agent_kind(agent_kind) or None
        if kind is not None and not is_valid_agent_kind(kind):
            raise HTTPException(status_code=422, detail=AGENT_KIND_SHAPE_ERROR)
        owner = (owner_user_id or "").strip().lower() or None
        if agent is None and kind is None and owner is None:
            return None, None

        agents = self._account_managed_agents(account)
        if agent is not None:
            by_id = [row for row in agents if str(row.id).lower() == agent.lower()]
            matches = by_id or [
                row
                for row in agents
                if (row.display_name or "").strip().lower() == agent.lower()
            ]
            if not matches:
                raise HTTPException(status_code=404, detail="Managed agent not found")
            if len(matches) > 1:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"{len(matches)} managed agents are named {agent!r}; "
                        "filter by the agent id instead"
                    ),
                )
            agents = matches
        if kind is not None:
            agents = [row for row in agents if row.agent_kind == kind]
        if owner is not None:
            agents = [
                row
                for row in agents
                if row.owner_user_id is not None
                and str(row.owner_user_id).lower() == owner
            ]

        principals = list(
            dict.fromkeys(
                principal
                for row in agents
                for principal in (
                    (row.session_source_type, row.session_source_id),
                    ("managed_agent", str(row.id)),
                )
            )
        )
        source_types = None
        # Source-type matching reaches sessions no managed agent owns, so it
        # never applies under an owner filter: that would widen the list back
        # to every session of the kind, other people's included.
        if kind is not None and agent is None and owner is None:
            source_types = sorted({kind, kind.replace("_", "-")})
        return principals, source_types

    def _account_managed_agents(self, account: Account) -> list[Any]:
        """Identity columns of the account's managed agents, nothing heavier.

        An account has tens of agents, not thousands, so one narrow read is
        cheaper than a per-row lookup and simpler than a join into the
        aggregate session query.
        """
        from preloop.models.crud import crud_managed_agent

        return crud_managed_agent.get_multi(
            self.db, account_id=str(account.id), limit=None
        )

    def _attach_session_labels(
        self,
        *,
        account: Account,
        items: list[RuntimeSessionSummary],
    ) -> None:
        """Attach agent, tool call and pending approval fields in place.

        These are what lets a terminal list tell two sessions apart and say
        which one needs a human (#1148). Each is one batched query for the
        page, and each is best effort: a list that cannot read one of them is
        still a list.
        """
        if not items:
            return
        session_ids = [item.id for item in items]
        for attach in (
            self._attach_managed_agents,
            self._attach_tool_call_counts,
            self._attach_pending_approval_counts,
            self._attach_artifact_counts,
        ):
            try:
                attach(account=account, items=items, session_ids=session_ids)
            except SQLAlchemyError:
                self.db.rollback()
                logger.debug(
                    "Session label lookup %s failed; continuing without it",
                    attach.__name__,
                    exc_info=True,
                )

    def _attach_managed_agents(
        self,
        *,
        account: Account,
        items: list[RuntimeSessionSummary],
        session_ids: list[str],
    ) -> None:
        """Name the managed agent behind each session's runtime principal."""
        agents = self._account_managed_agents(account)
        by_id = {str(row.id): row for row in agents}
        by_session = {
            str(row.runtime_session_id): row for row in agents if row.runtime_session_id
        }
        by_principal = {
            (row.session_source_type, row.session_source_id): row for row in agents
        }
        for item in items:
            principal_type = item.runtime_principal_type
            principal_id = item.runtime_principal_id
            row = by_id.get(principal_id) if principal_type == "managed_agent" else None
            if row is None:
                row = by_session.get(str(item.id))
            if row is None:
                row = by_principal.get((principal_type, principal_id))
            if row is None and principal_id and ":" in principal_id:
                # Per-run sessions key off ``<base>:<run-id>``.
                row = by_principal.get((principal_type, principal_id.split(":", 1)[0]))
            if row is None:
                continue
            item.managed_agent_id = str(row.id)
            item.agent_id = str(row.id)
            item.agent_name = row.display_name
            item.agent_href = f"/console/agents/{row.id}"
            item.managed_agent_name = row.display_name
            item.agent_kind = row.agent_kind

    def _attach_tool_call_counts(
        self,
        *,
        account: Account,
        items: list[RuntimeSessionSummary],
        session_ids: list[str],
    ) -> None:
        """Count observed tool calls from each available session source.

        Tool calls Preloop saw itself (MCP, governed native calls) are
        ``tool_call`` activities. A harness that only pushes usage reports a
        running conversation count instead, so its largest value is used when
        nothing was recorded server side. Flow agent logs also contain native
        Codex commands absent from those sources. Counts are compared rather
        than added because these sources can describe the same calls.
        """
        recorded = dict(
            self.db.query(
                RuntimeSessionActivity.runtime_session_id,
                func.count(RuntimeSessionActivity.id),
            )
            .filter(
                RuntimeSessionActivity.account_id == account.id,
                RuntimeSessionActivity.runtime_session_id.in_(session_ids),
                RuntimeSessionActivity.activity_type == "tool_call",
            )
            .group_by(RuntimeSessionActivity.runtime_session_id)
            .all()
        )
        reported = dict(
            self.db.query(
                ApiUsage.runtime_session_id, func.max(ApiUsage.tool_call_count)
            )
            .filter(
                ApiUsage.account_id == account.id,
                ApiUsage.runtime_session_id.in_(session_ids),
                ApiUsage.tool_call_count.isnot(None),
            )
            .group_by(ApiUsage.runtime_session_id)
            .all()
        )
        recorded = {str(key): int(value or 0) for key, value in recorded.items()}
        reported = {str(key): int(value or 0) for key, value in reported.items()}
        flow_events = crud_runtime_session.get_flow_tool_call_counts(
            self.db, account_id=account.id, runtime_session_ids=session_ids
        )
        for item in items:
            item.tool_call_count = max(
                recorded.get(item.id, 0),
                reported.get(item.id, 0),
                flow_events.get(item.id, 0),
            )

    def _attach_pending_approval_counts(
        self,
        *,
        account: Account,
        items: list[RuntimeSessionSummary],
        session_ids: list[str],
    ) -> None:
        """Count the requests on each session that hold its agent up.

        A call whose agent has gone cannot run any more, so it does not count.
        A human item does: the agent collects its answer later.
        """
        rows = (
            self.db.query(
                ApprovalRequest.runtime_session_id, func.count(ApprovalRequest.id)
            )
            .filter(
                ApprovalRequest.account_id == account.id,
                ApprovalRequest.runtime_session_id.in_(session_ids),
                holds_agent_up(),
            )
            .group_by(ApprovalRequest.runtime_session_id)
            .all()
        )
        pending = {str(key): int(value or 0) for key, value in rows}
        for item in items:
            item.pending_approval_count = pending.get(item.id, 0)

    def _attach_artifact_counts(
        self,
        *,
        account: Account,
        items: list[RuntimeSessionSummary],
        session_ids: list[str],
    ) -> None:
        """Count each session's available artifacts by kind (#1084)."""
        counts = crud_runtime_session_artifact.available_counts_by_session(
            self.db, account_id=account.id, runtime_session_ids=session_ids
        )
        for item in items:
            item.artifact_counts = counts.get(item.id, {})

    def _attach_note_badges(
        self,
        *,
        account: Account,
        items: list[RuntimeSessionSummary],
    ) -> None:
        """Attach the note count and newest author to each row, in place.

        Attribution stops being cosmetic once an agent can write a note, so
        the list says which sessions were steered and by whom. One batched
        query covers the whole page: the alternative, a request per row, would
        turn a fifty row page into fifty requests for a field most rows do not
        have.

        Best effort, like the optimization badges beside it: a session list
        that cannot read notes is still a session list.

        Args:
            account: Owning account.
            items: Session summaries for the current page.
        """
        if not items:
            return
        try:
            summaries = crud_agent_control_command.note_summaries_for_sessions(
                self.db,
                account_id=account.id,
                runtime_session_ids=[item.id for item in items],
            )
        except SQLAlchemyError:
            logger.debug(
                "Note badge lookup failed; returning the list without them",
                exc_info=True,
            )
            return
        for item in items:
            summary = summaries.get(item.id)
            if summary is None:
                continue
            item.note_count = summary.note_count
            item.latest_note_author_display = summary.latest_author_display
            item.latest_note_author_auth_method = summary.latest_author_auth_method
            item.latest_note_at = summary.latest_note_at

    def _attach_optimization_badges(
        self,
        *,
        account: Account,
        items: list[RuntimeSessionSummary],
        history_window: AnalyticsHistoryWindow,
    ) -> None:
        """Attach cached waste-score badges to session summaries in place.

        Reads previously generated optimization results (no model calls) so
        the list view can cheaply surface which sessions are worth
        optimizing.

        Args:
            account: Owning account.
            items: Session summaries for the current page.
            history_window: The list request's already-resolved policy.
        """
        if not items:
            return
        try:
            cached_rows = crud_runtime_session_optimization_result.list_for_sessions(
                self.db,
                start_date=history_window.cutoff,
                account_id=account.id,
                runtime_session_ids=[item.id for item in items],
            )
        except SQLAlchemyError:
            logger.debug(
                "Optimization badge lookup failed; returning plain list",
                exc_info=True,
            )
            return
        latest_by_session: dict[str, dict] = {}
        for row in cached_rows:
            session_id = str(row.runtime_session_id)
            if session_id not in latest_by_session and isinstance(row.response, dict):
                latest_by_session[session_id] = row.response
        for item in items:
            response = latest_by_session.get(item.id)
            if not response:
                continue
            waste_score = response.get("waste_score")
            if isinstance(waste_score, (int, float)):
                item.optimization_waste_score = int(waste_score)
            savings_tokens = response.get("potential_savings_tokens")
            if isinstance(savings_tokens, (int, float)):
                item.optimization_potential_savings_tokens = int(savings_tokens)
            savings_usd = response.get("potential_savings_usd")
            if isinstance(savings_usd, (int, float)):
                item.optimization_potential_savings_usd = float(savings_usd)

    def schedule_missing_session_titles(
        self,
        *,
        account_id: str,
        rows: list[dict],
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> None:
        """Schedule best-effort title generation off the request path.

        Only untitled sessions with an opening request are eligible. Request
        volume cannot establish a changed purpose. Existing titles, including
        harness titles, stay stable. Generation uses one durable admission per
        session, and the optional plugin must summarize the opening request.

        When no ``background_tasks`` is provided (e.g. a non-request caller),
        this is a no-op so the hot path never makes inline LLM calls.

        Args:
            account_id: Owning account id.
            rows: Raw summary rows for the current page (most-recent first).
            background_tasks: FastAPI background-task registry from the request.
        """
        if not rows or background_tasks is None:
            return
        session_ids: list[str] = []
        for row in rows:
            if len(session_ids) >= MAX_TITLES_PER_LIST_REQUEST:
                break
            if self._session_needs_title(row):
                session_ids.append(str(row["id"]))
        if not session_ids:
            return
        background_tasks.add_task(
            self._run_title_generation,
            account_id=account_id,
            session_ids=session_ids,
        )

    @staticmethod
    def _run_title_generation(*, account_id: str, session_ids: list[str]) -> None:
        """Submit titles without retaining the request for provider work.

        FastAPI request-scoped dependencies outlive response background tasks.
        This callback therefore only performs nonblocking scheduler admission;
        the optional plugin owns worker capacity and its DB session lifecycle.
        Older plugins without a scheduler skip automatic titles safely.
        """
        if not session_ids:
            return
        try:
            from preloop.plugins.base import get_plugin_manager

            schedule = get_plugin_manager().get_service("session_title_scheduler")
            if schedule is not None:
                from preloop.models.db.session import get_session_factory

                with get_session_factory()() as db:
                    admitted = session_discovery.reserve_initial_titles(
                        db,
                        account_id=account_id,
                        session_ids=session_ids,
                    )
                if admitted:
                    schedule(account_id=account_id, session_ids=admitted)
        except Exception:
            logger.info("Background title scheduling failed; skipping optional work")

    @staticmethod
    def _session_needs_title(row: dict) -> bool:
        """Return whether a session row should (re)generate its title."""
        return bool(
            not row.get("title")
            and row.get("first_prompt")
            and row.get("title_request_count") is None
        )

    def get_account_session_detail(
        self,
        *,
        account: Account,
        can_view_cost: bool,
        runtime_session_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> AccountRuntimeSessionDetailResponse:
        history_window = resolve_history_window(self.db, account=account)
        start_date, end_date = restrict_history_window(
            self.db,
            account=account,
            start_date=start_date,
            end_date=end_date,
            history_window=history_window,
        )
        summary_row = crud_runtime_session.get_account_session_summary(
            self.db,
            account_id=str(account.id),
            runtime_session_id=runtime_session_id,
            start_date=start_date,
            end_date=end_date,
        )
        if summary_row is None:
            raise HTTPException(status_code=404, detail="Runtime session not found")
        require_session_history(
            self.db, account=account, summary=summary_row, history_window=history_window
        )

        flow_execution_id = summary_row.get("flow_execution_id")
        usage_by_model = crud_api_usage.get_gateway_usage_by_model(
            self.db,
            account_id=str(account.id),
            runtime_session_id=runtime_session_id,
            flow_execution_id=flow_execution_id,
            start_date=start_date,
            end_date=end_date,
            include_zero_priced_count=can_view_cost,
            limit=20,
        )

        summary_row["first_prompt"] = session_discovery.opening_prompts(
            self.db,
            account_id=str(account.id),
            session_ids=[runtime_session_id],
            since=history_window.cutoff,
        ).get(runtime_session_id)
        session = self._summary_row_to_schema(summary_row)
        self._attach_supervision(account, [session])
        self._attach_managed_agents(
            account=account, items=[session], session_ids=[runtime_session_id]
        )
        self._attach_tool_call_counts(
            account=account, items=[session], session_ids=[runtime_session_id]
        )
        self._attach_pending_approval_counts(
            account=account, items=[session], session_ids=[runtime_session_id]
        )
        related, truncated = self.session_family(
            account=account,
            items=[session],
            history=history_window,
            start_date=start_date,
            end_date=end_date,
        )
        return AccountRuntimeSessionDetailResponse(
            related_sessions=[
                row.with_cost_visibility(can_view_cost=can_view_cost) for row in related
            ],
            related_truncated=truncated,
            period_start=start_date,
            period_end=end_date,
            session=session.with_cost_visibility(can_view_cost=can_view_cost),
            usage_by_model=[
                RuntimeSessionUsageByModel.model_validate(
                    {
                        **row,
                        "token_usage": GatewayTokenUsage.from_row(row),
                        "estimated_cost": row["estimated_cost"]
                        if can_view_cost and row.get("cost_is_known", True)
                        else None,
                        "zero_priced_request_count": row.get(
                            "zero_priced_request_count"
                        )
                        if can_view_cost
                        else None,
                    }
                )
                for row in usage_by_model
            ],
        )

    def get_account_session_interactions(
        self,
        *,
        account: Account,
        can_view_cost: bool,
        runtime_session_id: str,
        interaction_query: Optional[str] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        interaction_limit: int = 50,
        interaction_offset: int = 0,
    ) -> RuntimeSessionInteractions:
        history_window = resolve_history_window(self.db, account=account)
        start_date, end_date = restrict_history_window(
            self.db,
            account=account,
            start_date=start_date,
            end_date=end_date,
            history_window=history_window,
        )
        summary_row = crud_runtime_session.get_account_session_summary(
            self.db,
            account_id=str(account.id),
            runtime_session_id=runtime_session_id,
            start_date=start_date,
            end_date=end_date,
        )
        if summary_row is None:
            raise HTTPException(status_code=404, detail="Runtime session not found")
        require_session_history(
            self.db, account=account, summary=summary_row, history_window=history_window
        )

        flow_execution_id = summary_row.get("flow_execution_id")
        interactions = crud_gateway_usage_search_document.search_account_documents(
            self.db,
            account_id=str(account.id),
            start_date=start_date,
            end_date=end_date,
            runtime_session_id=runtime_session_id,
            flow_execution_id=flow_execution_id,
            query=interaction_query,
            withhold_cost=not can_view_cost,
            limit=interaction_limit,
            offset=interaction_offset,
        )
        interaction_items = self._interaction_items(
            interactions["items"], can_view_cost
        )
        return RuntimeSessionInteractions(
            cost_withheld=not can_view_cost,
            period_start=start_date,
            period_end=end_date,
            query=interaction_query,
            total=interactions["total"],
            has_more=interactions.get("has_more", False),
            limit=interaction_limit,
            offset=interaction_offset,
            items=interaction_items,
        )

    @staticmethod
    def _interaction_items(
        rows: list[dict[str, Any]], can_view_cost: bool
    ) -> list[RuntimeSessionInteraction]:
        """Retain the gateway's validated transport and token projections."""
        items = []
        for row in rows:
            hit = ModelGatewayUsageService._search_row_to_schema(row)
            items.append(
                RuntimeSessionInteraction.model_validate(
                    {
                        **hit.model_dump(exclude={"meta_data"}),
                        "estimated_cost": hit.estimated_cost
                        if can_view_cost and row.get("cost_is_known", True)
                        else None,
                        "meta_data": gateway_metadata(
                            hit.meta_data, can_view_cost=can_view_cost
                        ),
                    }
                )
            )
        return items

    def get_account_session_activity_timeline(
        self,
        *,
        account: Account,
        can_view_cost: bool,
        runtime_session_id: str,
        interaction_limit: int = 100,
        operator_note_id: Optional[str] = None,
        before: Optional[str] = None,
        after: Optional[str] = None,
        around: Optional[str] = None,
        page_by_turn: bool = False,
        arguments_for: Optional[models.User] = None,
    ) -> RuntimeSessionActivityListResponse:
        history_window = resolve_history_window(self.db, account=account)
        summary_row = crud_runtime_session.get_account_session_summary(
            self.db,
            account_id=str(account.id),
            runtime_session_id=runtime_session_id,
            start_date=history_window.cutoff,
        )
        if summary_row is None:
            raise HTTPException(status_code=404, detail="Runtime session not found")
        require_session_history(
            self.db, account=account, summary=summary_row, history_window=history_window
        )

        # The timeline builder also expects interactions in the current structure
        # In a highly optimized world, we might fetch just the metadata rather than
        # the full SearchDocument. For now, limit the interactions we merge into timeline.
        start_date, end_date = self._normalize_period(None, None)
        start_date, end_date = restrict_history_window(
            self.db,
            account=account,
            start_date=start_date,
            end_date=end_date,
            history_window=history_window,
        )
        page = None
        if page_by_turn:
            try:
                page = crud_runtime_session_activity.list_timeline_turn_page(
                    self.db,
                    account_id=str(account.id),
                    runtime_session_id=runtime_session_id,
                    limit=interaction_limit,
                    before=before,
                    after=after,
                    around=around or operator_note_id,
                    start_date=history_window.cutoff,
                )
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            start_date = page["window_start"] or start_date
            end_date = page["window_end"] or end_date
        flow_execution_id = summary_row.get("flow_execution_id")
        interactions = crud_gateway_usage_search_document.search_account_documents(
            self.db,
            account_id=str(account.id),
            start_date=start_date,
            end_date=end_date,
            runtime_session_id=runtime_session_id,
            flow_execution_id=flow_execution_id,
            limit=interaction_limit,
            offset=0,
            # The timeline shows rows, not a count; the count joins every
            # document in the window (#1582).
            include_total=False,
            usage_meta_keys=TIMELINE_USAGE_META_KEYS,
        )
        interaction_items = self._interaction_items(
            interactions["items"], can_view_cost
        )

        items = self._build_activity_timeline(
            summary_row=summary_row,
            interactions=interaction_items,
            operator_note_id=operator_note_id,
            activity_rows=page["rows"] if page is not None else None,
        )
        cutoff = history_window.cutoff
        if cutoff is not None:
            items = [
                item
                for item in items
                if self._normalize_timestamp(item.timestamp) >= cutoff
            ]
        if arguments_for is not None:
            from preloop.services.evidence_selection import attach_arguments

            attach_arguments(
                self.db, arguments_for, account.id, runtime_session_id, items
            )
        if not can_view_cost:
            for item in items:
                item.estimated_cost = None
                if item.activity_type == "model_gateway_call":
                    item.metadata = gateway_metadata(item.metadata, can_view_cost=False)
        return RuntimeSessionActivityListResponse(
            cost_withheld=not can_view_cost,
            items=items,
            has_more=page["has_more"] if page else False,
            next_before=page["next_before"] if page else None,
            has_newer=page["has_newer"] if page else False,
            next_after=page["next_after"] if page else None,
            partial_turn=page["partial_turn"] if page else False,
        )

    def get_account_session_summary_insight(
        self,
        *,
        account: Account,
        can_view_cost: bool,
        runtime_session_id: str,
    ) -> RuntimeSessionSummaryInsight:
        """Return a lightweight summary with default-fast-model metadata.

        This endpoint is intentionally zero-spend for now: it identifies the
        configured default model so the UI can show readiness, while deriving a
        deterministic summary from captured usage until persisted model-backed
        summaries are enabled.
        """
        history_window = resolve_history_window(self.db, account=account)
        summary_row = crud_runtime_session.get_account_session_summary(
            self.db,
            account_id=str(account.id),
            runtime_session_id=runtime_session_id,
            start_date=history_window.cutoff,
        )
        if summary_row is None:
            raise HTTPException(status_code=404, detail="Runtime session not found")
        require_session_history(
            self.db, account=account, summary=summary_row, history_window=history_window
        )
        summary = self._summary_row_to_schema(summary_row).with_cost_visibility(
            can_view_cost=can_view_cost
        )
        fast_model = crud_ai_model.get_default_active_model(
            self.db, account_id=str(account.id)
        )
        risk_level = "high" if summary.failed_requests else "low"
        if (
            summary.estimated_cost is not None
            and summary.estimated_cost > 1
            and risk_level == "low"
        ):
            risk_level = "medium"
        highlights = [f"{summary.token_usage.total_tokens} total tokens"]
        if summary.total_requests is not None:
            highlights.insert(
                0,
                f"{summary.total_requests} model request"
                f"{'' if summary.total_requests == 1 else 's'}",
            )
        if summary.estimated_cost is not None:
            highlights.append(f"${summary.estimated_cost:.4f} estimated spend")
        if summary.latest_model_alias:
            highlights.append(f"Latest model: {summary.latest_model_alias}")
        return RuntimeSessionSummaryInsight(
            title=f"{summary.session_reference or summary.session_source_type} session",
            description=(
                "Captured failures are present; inspect failed gateway events "
                "and related audit rows before optimizing."
                if summary.failed_requests
                else "No captured gateway failures were found. Expand requests "
                "to inspect prompts, context, tools, and payload details."
            ),
            risk_level=risk_level,
            highlights=highlights,
            next_action=(
                "Review failed request details."
                if summary.failed_requests
                else (
                    "Inspect prompt context for trimming opportunities."
                    if summary.token_usage.prompt_tokens > 100_000
                    else None
                )
            ),
            generated_by="local",
            fast_model_name=fast_model.name if fast_model else None,
            estimated_summary_cost=0.0 if can_view_cost else None,
            cost_withheld=not can_view_cost,
        )

    async def summarize_account_runtime_session_interaction(
        self,
        *,
        account: Account,
        runtime_session_id: str,
        activity_id: str,
    ) -> RuntimeSessionInteractionSummary:
        """Summarize one gateway interaction on demand.

        This is intentionally per-interaction and opt-in so browsing the replay
        does not create hidden model spend.
        """
        session = crud_runtime_session.get_account_session(
            self.db, account_id=str(account.id), runtime_session_id=runtime_session_id
        )
        if session is None:
            raise HTTPException(status_code=404, detail="Runtime session not found")

        history_window = resolve_history_window(self.db, account=account)
        activity = crud_runtime_session_activity.get_model_gateway_call_for_session(
            self.db,
            start_date=history_window.cutoff,
            account_id=account.id,
            runtime_session_id=runtime_session_id,
            activity_id=activity_id,
        )
        if activity is None:
            raise HTTPException(
                status_code=404, detail="Runtime session activity not found"
            )

        payload = activity.metadata_ or {}
        fallback = self._local_interaction_summary(
            event_id=str(activity.id),
            payload=payload,
        )
        model = crud_ai_model.get_default_active_model(
            self.db, account_id=str(account.id)
        )
        if model is None:
            return fallback

        def _call(model_to_use: AIModel, creds: dict[str, Any]) -> dict[str, Any]:
            return self._call_interaction_summary_model(
                model_to_use, creds, payload=payload, account_id=account.id
            )

        try:
            generated = await call_with_default_model_fallback(
                db=self.db,
                account_id=str(account.id),
                primary_model=model,
                caller=_call,
                operation_name="session_interaction_summary",
            )
            if generated is None:
                return fallback.model_copy(update={"model_name": model.name})
        except Exception:
            logger.info("Falling back to local interaction summary")
            return fallback.model_copy(update={"model_name": model.name})

        return RuntimeSessionInteractionSummary(
            event_id=str(activity.id),
            title=str(generated.get("title") or fallback.title)[:160],
            summary=str(generated.get("summary") or fallback.summary)[:1000],
            key_points=[
                str(point)[:240]
                for point in generated.get("key_points", [])
                if isinstance(point, str) and point.strip()
            ][:5]
            or fallback.key_points,
            risk_level=str(generated.get("risk_level") or fallback.risk_level),
            next_action=(
                str(generated.get("next_action"))[:240]
                if generated.get("next_action")
                else fallback.next_action
            ),
            generated_by="model",
            model_name=model.name,
            estimated_summary_cost=0.0,
        )

    @staticmethod
    def _local_interaction_summary(
        *,
        event_id: str,
        payload: dict[str, Any],
    ) -> RuntimeSessionInteractionSummary:
        messages = RuntimeSessionExplorerService._extract_request_messages(payload)
        user_message = next(
            (
                message["text"]
                for message in reversed(messages)
                if message["role"] == "user" and message["text"]
            ),
            # Only an excerpt is left when the call that sent it is gone.
            last_user_excerpt(payload),
        )
        model = payload.get("model_alias") or payload.get("requested_model")
        endpoint = payload.get("endpoint_kind") or payload.get("endpoint") or "request"
        status_code = payload.get("status_code")
        outcome = payload.get("outcome") or "unknown"
        title = f"{model or 'Model'} {outcome}"
        key_points = [
            f"{payload.get('total_tokens') or 0} tokens",
            f"{payload.get('prompt_tokens') or 0} prompt tokens",
            f"{payload.get('completion_tokens') or 0} completion tokens",
            f"{payload.get('method') or 'POST'} {endpoint}",
        ]
        if user_message:
            key_points.insert(0, f"User request: {user_message[:180]}")
        risk_level = (
            "high" if outcome == "error" or int(status_code or 0) >= 400 else "low"
        )
        return RuntimeSessionInteractionSummary(
            event_id=event_id,
            title=title,
            summary=(
                f"{model or 'The configured model'} handled {endpoint}. "
                f"{'Latest user request: ' + user_message[:500] if user_message else 'No user request was captured in the preview.'}"
            ),
            key_points=key_points,
            risk_level=risk_level,
            next_action="Inspect raw payload." if risk_level == "high" else None,
            generated_by="local",
        )

    @staticmethod
    def extract_request_messages(payload: dict[str, Any]) -> list[dict[str, str]]:
        """Return normalized request messages from a gateway payload."""
        return RuntimeSessionExplorerService._extract_request_messages(payload)

    @staticmethod
    def _extract_request_messages(payload: dict[str, Any]) -> list[dict[str, str]]:
        request = payload.get("request")
        raw_messages = (
            request.get("messages")
            if isinstance(request, dict) and isinstance(request.get("messages"), list)
            else []
        )
        messages: list[dict[str, str]] = []
        for message in raw_messages:
            if not isinstance(message, dict):
                continue
            text = RuntimeSessionExplorerService._message_content_to_text(
                message.get("content")
            )
            if text:
                messages.append(
                    {
                        "role": str(message.get("role") or "message"),
                        "text": text,
                    }
                )
        if messages:
            return messages

        preview = payload.get("conversation_preview")
        preview_messages = (
            preview.get("messages")
            if isinstance(preview, dict) and isinstance(preview.get("messages"), list)
            else []
        )
        for message in preview_messages:
            if not isinstance(message, dict):
                continue
            text = str(message.get("text") or "").strip()
            if text:
                messages.append(
                    {
                        "role": str(
                            message.get("role") or message.get("source") or "message"
                        ),
                        "text": text,
                    }
                )
        return messages

    @staticmethod
    def _message_content_to_text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, list):
            parts: list[str] = []
            for item in value:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    text = item.get("text") or item.get("content")
                    if text:
                        parts.append(str(text))
            return "\n".join(parts).strip()
        return str(value).strip()

    @staticmethod
    def _to_litellm_model(model: AIModel) -> str:
        return to_litellm_model(model)

    def _call_interaction_summary_model(
        self,
        model: AIModel,
        creds_kwargs: dict[str, Any],
        *,
        payload: dict[str, Any],
        account_id: Any = None,
    ) -> dict[str, Any]:
        messages = self._extract_request_messages(payload)
        compact_messages = [
            {
                "role": message["role"],
                "text": message["text"][:2500],
            }
            for message in messages[-8:]
        ]
        context = {
            "model": payload.get("model_alias") or payload.get("requested_model"),
            "endpoint": payload.get("endpoint_kind") or payload.get("endpoint"),
            "outcome": payload.get("outcome"),
            "status_code": payload.get("status_code"),
            "finish_reason": payload.get("finish_reason"),
            "tokens": {
                "prompt": payload.get("prompt_tokens"),
                "completion": payload.get("completion_tokens"),
                "total": payload.get("total_tokens"),
            },
            "messages": compact_messages,
        }
        call_site_kwargs: dict[str, Any] = {
            "model": self._to_litellm_model(model),
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Summarize one captured agent model interaction for a "
                        "developer inspecting a replay. Return only compact JSON "
                        "with keys: title, summary, key_points, risk_level, "
                        "next_action. Focus on the user's intent, model/tool "
                        "behavior, notable outputs, failures, and optimization "
                        "signals. Do not quote huge prompts or personality files."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(context, ensure_ascii=False),
                },
            ],
            "temperature": 0.1,
            # Budget for a reasoning model's hidden reasoning pass plus the JSON
            # summary; a tight cap is fully consumed by reasoning and returns
            # empty content (no summary) on reasoning-model defaults.
            "max_tokens": 2048,
        }
        kwargs = build_aux_kwargs(
            model, creds_kwargs, call_site_kwargs=call_site_kwargs
        )

        # Cancellation drains a worker that still owns the caller's Session.
        # Bound provider I/O as well as any coroutine deadline.
        kwargs["timeout"] = INTERACTION_SUMMARY_ATTEMPT_TIMEOUT_SECONDS
        kwargs["num_retries"] = 0

        from preloop.plugins import get_plugin_manager
        from preloop.models.db.gateway_session import release_gateway_session

        meter = get_plugin_manager().get_service("hosted_spend")
        reservation = None
        if meter is not None and meter.applies(model):
            if self._owns_db_session:
                self.db.expire_on_commit = False
                release_gateway_session(self.db)
            # EE hosted-spend prepare/applies read already-loaded AIModel
            # scalars only (account_id, meta_data). expire_on_commit=False
            # keeps those after close; do not touch relationships here.
            reservation = meter.prepare(
                self.db,
                account_id=account_id,
                model=model,
                kwargs=kwargs,
                owns_session=self._owns_db_session,
            )
        response = (
            reservation.invoke(lambda: litellm.completion(**kwargs), stream=False)
            if reservation is not None
            else litellm.completion(**kwargs)
        )
        check_reasoning_model_empty_content(response)
        raw = response.choices[0].message.content or "{}"
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1]
            raw = raw.rsplit("```", 1)[0]
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Interaction summary model returned non-object JSON")
        return parsed

    @staticmethod
    def _normalize_period(
        start_date: Optional[datetime], end_date: Optional[datetime]
    ) -> tuple[datetime, datetime]:
        if end_date is None:
            end_date = datetime.now(timezone.utc)
        elif end_date.tzinfo is None:
            end_date = end_date.replace(tzinfo=timezone.utc)

        if start_date is None:
            start_date = end_date - timedelta(days=30)
        elif start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=timezone.utc)

        return start_date, end_date

    @staticmethod
    def _summary_row_to_schema(row: dict) -> RuntimeSessionSummary:
        from preloop.services.agent_session_lineage import title_from_prompt

        return RuntimeSessionSummary(
            id=row["id"],
            session_source_type=row["session_source_type"],
            session_source_id=row["session_source_id"],
            session_reference=row["session_reference"],
            # Absent for callers that build a row without lineage, and None
            # for the many sessions whose harness never names a parent.
            alias=row.get("alias"),
            parent_session_id=row.get("parent_session_id"),
            subagent_role=row.get("subagent_role"),
            runtime_principal_type=row["runtime_principal_type"],
            runtime_principal_id=row["runtime_principal_id"],
            runtime_principal_name=row["runtime_principal_name"],
            title=row.get("title")
            or (
                title_from_prompt(row.get("first_prompt"))
                if row.get("parent_session_id")
                else None
            ),
            first_prompt=row.get("first_prompt"),
            summary=row.get("summary"),
            summary_updated_at=row.get("summary_updated_at"),
            summary_failure_reason=row.get("summary_failure_reason"),
            started_at=row["started_at"],
            last_activity_at=row["last_activity_at"],
            ended_at=row["ended_at"],
            flow_href=f"/console/flows/{row['flow_id']}" if row["flow_id"] else None,
            flow_id=row["flow_id"],
            flow_name=row["flow_name"],
            flow_execution_id=row["flow_execution_id"],
            latest_model_alias=row["latest_model_alias"],
            latest_provider_name=row["latest_provider_name"],
            is_active_now=row.get("is_active_now", False),
            activity_status=row.get("activity_status", "idle"),
            turn_state=row.get("turn_state"),
            turn_started_at=row.get("turn_started_at"),
            turn_ended_at=row.get("turn_ended_at"),
            turn_interrupted=row.get("turn_interrupted"),
            cwd=row.get("cwd"),
            terminal_location=row.get("terminal_location"),
            start_directory=row.get("start_directory"),
            total_requests=row["total_requests"],
            usage_source=row.get("usage_source", "gateway"),
            cost_is_known=row.get("cost_is_known", True),
            cost_withheld=row.get("cost_withheld", False),
            successful_requests=row["successful_requests"],
            failed_requests=row["failed_requests"],
            token_usage=GatewayTokenUsage.from_row(row),
            estimated_cost=row["estimated_cost"],
            last_request_at=row["last_request_at"],
            legal_hold=bool(row.get("legal_hold", False)),
        )

    def _build_activity_timeline(
        self,
        *,
        summary_row: dict,
        interactions,
        operator_note_id: Optional[str] = None,
        activity_rows: Optional[list[Any]] = None,
    ) -> list[RuntimeSessionActivityItem]:
        items: list[RuntimeSessionActivityItem] = []
        interaction_api_usage_ids = {
            str(interaction.api_usage_id)
            for interaction in interactions
            if getattr(interaction, "api_usage_id", None)
        }

        started_at = summary_row.get("started_at")
        if started_at is not None:
            items.append(
                RuntimeSessionActivityItem(
                    activity_type="session_started",
                    timestamp=self._normalize_timestamp(started_at),
                    title="Session started",
                    summary=summary_row.get("session_reference")
                    or summary_row.get("runtime_principal_name")
                    or summary_row.get("session_source_id"),
                    status="info",
                )
            )

        for interaction in interactions:
            meta_data = interaction.meta_data or {}
            gateway_attempt = self._parse_optional_int(meta_data.get("gateway_attempt"))
            items.append(
                RuntimeSessionActivityItem(
                    activity_type="model_interaction",
                    timestamp=self._normalize_timestamp(interaction.timestamp),
                    title=interaction.model_alias or "Model interaction",
                    summary=f"{interaction.method} {interaction.endpoint}",
                    status=interaction.outcome,
                    api_usage_id=interaction.api_usage_id,
                    auth_subject_type=interaction.auth_subject_type,
                    api_key_id=interaction.api_key_id,
                    api_key_name=interaction.api_key_name,
                    estimated_cost=interaction.estimated_cost,
                    total_tokens=interaction.token_usage.total_tokens,
                    request_fingerprint=public_request_fingerprint(
                        meta_data.get("request_fingerprint")
                    ),
                    gateway_attempt=gateway_attempt,
                    is_retry=self._parse_bool(meta_data.get("is_retry")),
                    retry_of_api_usage_id=meta_data.get("retry_of_api_usage_id"),
                )
            )

        # History-free rows: a model call's replayed conversation is read
        # from the gateway-events endpoint, never from this timeline.
        activity_rows = (
            activity_rows
            if activity_rows is not None
            else (
                crud_runtime_session_activity.list_timeline_rows_for_runtime_session(
                    self.db,
                    account_id=summary_row["account_id"],
                    runtime_session_id=summary_row["id"],
                    limit=100,
                    operator_note_id=operator_note_id,
                )
            )
        )
        if activity_rows:
            items.extend(
                RuntimeSessionActivityItem(
                    activity_id=str(activity.id),
                    activity_type=activity.activity_type,
                    timestamp=self._normalize_timestamp(activity.timestamp),
                    title=(
                        _default_activity_title(activity)
                        if activity.activity_type in ("browser_step", "artifact")
                        else (activity.tool_name or _default_activity_title(activity))
                    ),
                    summary=activity.summary or activity.server_name,
                    status=activity.status,
                    tool_name=activity.tool_name,
                    server_name=activity.server_name,
                    api_key_id=str(activity.api_key_id)
                    if activity.api_key_id
                    else None,
                    metadata=activity.metadata_ or {},
                    api_usage_id=(activity.metadata_ or {}).get("api_usage_id"),
                    estimated_cost=self._parse_optional_float(
                        (activity.metadata_ or {}).get("estimated_cost")
                    ),
                    total_tokens=self._parse_optional_int(
                        (activity.metadata_ or {}).get("total_tokens")
                    ),
                    request_fingerprint=public_request_fingerprint(
                        (activity.metadata_ or {}).get("request_fingerprint")
                    ),
                    gateway_attempt=self._parse_optional_int(
                        (activity.metadata_ or {}).get("gateway_attempt")
                    ),
                    is_retry=self._parse_bool(
                        (activity.metadata_ or {}).get("is_retry")
                    ),
                    retry_of_api_usage_id=(activity.metadata_ or {}).get(
                        "retry_of_api_usage_id"
                    ),
                )
                for activity in activity_rows
                if not (
                    activity.activity_type == "model_gateway_call"
                    and str((activity.metadata_ or {}).get("api_usage_id"))
                    in interaction_api_usage_ids
                )
            )

        flow_execution_id = summary_row.get("flow_execution_id")
        if flow_execution_id and not activity_rows:
            from preloop.models.crud.flow_execution import CRUDFlowExecution

            crud_flow_execution = CRUDFlowExecution()
            execution = crud_flow_execution.get(
                self.db,
                id=UUID(flow_execution_id),
                account_id=str(summary_row["account_id"]),
            )
            if execution and isinstance(execution.mcp_usage_logs, list):
                for log in execution.mcp_usage_logs:
                    timestamp = self._parse_timestamp(log.get("timestamp"))
                    if timestamp is None:
                        continue
                    items.append(
                        RuntimeSessionActivityItem(
                            activity_type="tool_call",
                            timestamp=self._normalize_timestamp(timestamp),
                            title=log.get("tool_name") or "Tool call",
                            summary=log.get("result_summary")
                            or log.get("error")
                            or log.get("server_name"),
                            status=log.get("status"),
                            tool_name=log.get("tool_name"),
                            server_name=log.get("server_name"),
                        )
                    )

        ended_at = summary_row.get("ended_at")
        if ended_at is not None:
            items.append(
                RuntimeSessionActivityItem(
                    activity_type="session_ended",
                    timestamp=self._normalize_timestamp(ended_at),
                    title="Session ended",
                    summary=summary_row.get("session_reference")
                    or summary_row.get("runtime_principal_name")
                    or summary_row.get("session_source_id"),
                    status="completed",
                )
            )

        return sorted(items, key=lambda item: item.timestamp, reverse=True)

    @staticmethod
    def _parse_timestamp(value: Optional[str]) -> Optional[datetime]:
        if not value:
            return None
        normalized = value.replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(normalized)
        except ValueError:
            return None

    @staticmethod
    def _normalize_timestamp(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @staticmethod
    def _parse_optional_int(value: object) -> int | None:
        if value is None or value == "":
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_optional_float(value: object) -> float | None:
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_bool(value: object) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.lower() == "true"
        return bool(value)
