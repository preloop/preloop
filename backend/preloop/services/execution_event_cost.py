"""Per-recipient cost visibility for execution updates and account notices."""

import logging
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.models import crud, models
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.schemas.auth import TokenData
from preloop.services import db_executor
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_BUDGET_HEALTH,
    ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
)
from preloop.services.delivery_report import REPORT_SCHEMA
from preloop.services.execution_realtime import LIFECYCLE_TYPES
from preloop.services.member_scope import can_view_others_work
from preloop.services.realtime_visibility import shareable_event_links

logger = logging.getLogger(__name__)

_ACCOUNT_COPIES = {
    "model_gateway_request_started": ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
    "model_gateway_call": ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
    "budget_health_updated": ACCOUNT_TOPIC_BUDGET_HEALTH,
}
_COST_EVENTS = LIFECYCLE_TYPES | {
    *_ACCOUNT_COPIES,
    "token_usage_update",
    "budget_update",
    "milestone",
}
_COST_FIELDS = {
    "estimated_cost",
    "total_estimated_cost",
    "cost",
    "cost_details",
    "api_equivalent_cost",
    "pricing_available",
    "has_pricing",
    "cost_priced_at",
    "cost_is_partial",
    "unpriced_requests",
    "unpriced_tokens",
    "budget_used",
    "budget_limit",
    "budget_remaining",
    "budget",
}
_USAGE_FIELDS = {
    "token_usage",
    "usage",
    "usage_details",
    "usage_metadata",
    "usageMetadata",
    "resume_totals",
    "execution_limits",
}
_GATEWAY_FIELDS = _USAGE_FIELDS | {
    "response",
    "stream_events",
    "result",
    "message",
    "delta",
    "data",
    "choices",
}
_TOKEN_DETAILS = {
    "prompt_tokens_details",
    "completion_tokens_details",
    "input_tokens_details",
    "output_tokens_details",
}
_GATEWAY_EVENT_FIELDS = _GATEWAY_FIELDS | _TOKEN_DETAILS | {"meta_data"}
_TOKEN_FIELDS = _TOKEN_DETAILS | {
    "input_tokens",
    "output_tokens",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "promptTokenCount",
    "candidatesTokenCount",
    "totalTokenCount",
}

# An agent artifact can mix application fields with a provider response.
# Unlike a gateway event, neither a USD suffix nor a budget identifies a meter.
_RESULT_COST_FIELDS = (_COST_FIELDS - {"budget"}) | {
    "cost_usd",
    "total_cost_usd",
    "estimated_cost_usd",
    "total_estimated_cost_usd",
    "api_equivalent_cost_usd",
    "own_cost_usd",
    "tree_cost_usd",
    "preloop.ai/cost",
}
_BUDGET_AMOUNTS = {
    "max_usd",
    "limit_usd",
    "max_cost_usd",
    "spent_usd",
    "estimated_request_cost_usd",
    "account_current_spend_usd",
    "account_estimated_total_usd",
    "account_limit_usd",
    "account_soft_limit_usd",
    "flow_current_spend_usd",
    "flow_estimated_total_usd",
    "flow_limit_usd",
    "flow_soft_limit_usd",
    "trial_hosted_model_limit_usd",
    "trial_hosted_model_current_spend_usd",
    "trial_hosted_model_estimated_total_usd",
}


def _result_value(value: Any, field: str) -> Any:
    """Follow provider envelopes, never request settings, tools or arbitrary keys."""
    if isinstance(value, list):
        return [_result_value(item, field) for item in value]
    if not isinstance(value, dict):
        return value
    # Keep provider-specific amount filtering inside actual token usage.
    metered = field in _USAGE_FIELDS and not _TOKEN_FIELDS.isdisjoint(value)
    public: dict[str, Any] = {}
    for key, item in value.items():
        if key == "cost" and not field and isinstance(item, str):
            public[key] = item
        elif key in _RESULT_COST_FIELDS:
            continue
        elif metered and (key.endswith("_usd") or key == "budget"):
            continue
        elif metered and key in _TOKEN_DETAILS:
            public[key] = _without_amounts(item, _GATEWAY_EVENT_FIELDS)
        elif field in {"budget", "execution_limits"} and key in _BUDGET_AMOUNTS:
            continue
        elif key in _GATEWAY_FIELDS or key == "budget":
            public[key] = _result_value(item, key)
        else:
            public[key] = item
    return public


def _without_report_cost(report: dict[str, Any]) -> None:
    """Remove the Delivery Report's structured and rendered spend."""
    spend = report.get("spend")
    if isinstance(spend, dict):
        report["spend"] = {
            k: v for k, v in spend.items() if k not in {"cost_usd", "limit_usd"}
        }
    # The finalizer renders the price and ceiling into this derived copy.
    report.pop("report_markdown", None)
    delta = report.get("delta")
    if isinstance(delta, dict) and isinstance(delta.get("previous_report"), dict):
        previous = delta["previous_report"].copy()
        previous.pop("spend_usd", None)
        report["delta"] = {**delta, "previous_report": previous}
    shipped = report.get("shipped")
    if isinstance(shipped, list):
        report["shipped"] = [
            {k: v for k, v in change.items() if k != "cost_usd"}
            if isinstance(change, dict)
            else change
            for change in shipped
        ]


def _without_portfolio_cost(report: dict[str, Any]) -> None:
    """Omit delegated spend and ceilings, including the declared input limits."""
    for section, amounts in (
        ("inputs_declared", {"max_cost_usd", "max_cost_usd_per_child"}),
        ("fan_out", {"max_cost_usd_per_child"}),
        ("rollup", {"children_cost_usd"}),
    ):
        fields = report.get(section)
        if isinstance(fields, dict):
            report[section] = {k: v for k, v in fields.items() if k not in amounts}

    projects = report.get("projects")
    if not isinstance(projects, list):
        return
    report["projects"] = projects.copy()
    for index, project in enumerate(projects):
        if not isinstance(project, dict):
            continue
        row = project.copy()
        row.pop("cost_usd", None)
        report["projects"][index] = row
        lenses = project.get("lenses")
        if not isinstance(lenses, list):
            continue
        row["lenses"] = lenses.copy()
        for position, lens in enumerate(lenses):
            if isinstance(lens, dict) and isinstance(lens.get("child"), dict):
                child = lens["child"].copy()
                child.pop("cost_usd", None)
                row["lenses"][position] = {**lens, "child": child}


def _without_amounts(value: Any, envelopes: set[str]) -> Any:
    """Follow structured usage only, leaving requests and tool arguments alone."""
    if isinstance(value, list):
        return [_without_amounts(item, envelopes) for item in value]
    if not isinstance(value, dict):
        return value
    return _project_fields(value, envelopes)


def _project_fields(
    value: dict[str, Any],
    envelopes: set[str],
    *,
    source: Literal["status", "result"] | None = None,
) -> dict[str, Any]:
    """Only the immediate result of an orchestrator update is an agent artifact."""
    public: dict[str, Any] = {}
    for key, item in value.items():
        if source == "status" and key == "result" and isinstance(item, dict):
            public[key] = without_result_cost(item)
        elif source == "result" and key == "cost" and isinstance(item, str):
            public[key] = item
        elif key not in _COST_FIELDS and not key.endswith("_usd"):
            public[key] = (
                _without_amounts(item, envelopes) if key in envelopes else item
            )
    return public


def without_result_cost(
    result: dict[str, Any], *, delivery_report: bool = False
) -> dict[str, Any]:
    """Project provider metering embedded in an agent's result artifact.

    The artifact can have its own text label called cost. Inside a provider
    usage envelope the same key is a charge, even when encoded as a string.

    Args:
        result: Stored result to project for the reader.
        delivery_report: The dedicated reader verified the flow's report kind.
            Ordinary artifacts still require both finalizer markers.

    Returns:
        A copy without the reader's restricted amounts.
    """
    public: dict[str, Any] = _result_value(result, "")
    # Flow feedback writes this snapshot on the publisher as well as repairs.
    # Only the complete top-level shape distinguishes it from application data.
    continuation = result.get("continuation")
    if (
        isinstance(continuation, dict)
        and type(continuation.get("estimated_cost")) in (int, float)
        and isinstance(continuation.get("thread_id"), str)
        and isinstance(continuation.get("state"), str)
        and "stop_reason" in continuation
        and type(continuation.get("repair_turns")) is int
        and type(continuation.get("max_turns")) is int
        and type(continuation.get("pending_feedback")) is int
        and "head_sha" in continuation
        and isinstance(continuation.get("expires_at"), str)
    ):
        public["continuation"] = continuation.copy()
        del public["continuation"]["estimated_cost"]
    spend = result.get("spend")
    if delivery_report or (
        result.get("schema") == REPORT_SCHEMA
        and isinstance(spend, dict)
        and spend.get("source") == "gateway"
    ):
        _without_report_cost(public)
    if result.get("schema") == "preloop.review.portfolio/v1":
        _without_portfolio_cost(public)
    return public


@dataclass(frozen=True)
class CostEventScope:
    """Verified routing information shared by the recipients of a priced event."""

    execution_id: str | None
    session_ids: frozenset[str] = frozenset()


class EventAccess(Enum):
    """A missing read grant suppresses even the nonmonetary copy."""

    DROP = auto()
    MASKED = auto()
    FULL = auto()


async def cost_event_scope(
    event: dict[str, Any], account_id: str | None
) -> CostEventScope | None:
    """Validate a priced event once before choosing any recipient's copy.

    Returns:
        The proven scope, or None to suppress delivery. Only gateway and
        budget account notices can pass without an execution.
    """
    if not account_id or event.get("account_id", account_id) != account_id:
        return None
    links = await shareable_event_links(event, account_id)
    if links is None:
        return None
    fields = [event]
    if isinstance(payload := event.get("payload"), dict):
        if payload.get("account_id", account_id) != account_id:
            return None
        fields.append(payload)
    ids = [
        row[key]
        for row in fields
        for key in ("execution_id", "flow_execution_id")
        if key in row
    ]
    kind = event.get("type")
    if not ids:
        # A compact usage or runtime reference can identify an execution
        # even when its id was omitted from the wire envelope.
        if (
            kind not in _ACCOUNT_COPIES
            or event.get("topic") != _ACCOUNT_COPIES[kind]
            or links.executions
            or links.flows
            or any(
                "seq" in row
                or "lifecycle_seq" in row
                or row.get("sequence_domain") in ("execution", "lifecycle")
                or ("api_usage_id" in row and row["api_usage_id"] is None)
                for row in fields
            )
        ):
            return None
        return CostEventScope(None, frozenset(map(str, links.sessions)))
    if not all(isinstance(value, str) and value == ids[0] for value in ids):
        return None
    if len(links.executions) != 1:
        # A lifecycle update can name related runs in its fleet metadata.
        # Those links are lineage, never alternative owners of the amount.
        fleet = payload.get("fleet_context") if isinstance(payload, dict) else None
        if kind not in LIFECYCLE_TYPES or not isinstance(fleet, dict):
            return None
        lineage = {
            fleet.get(key)
            for key in (
                "parent_execution_id",
                "root_execution_id",
                "retry_of_execution_id",
                "resume_execution_id",
                "resume_from_execution_id",
                "resume_root_execution_id",
            )
        }
        if any(
            str(run) != ids[0] and str(run) not in lineage for run in links.executions
        ):
            return None
    return CostEventScope(ids[0])


def without_execution_cost(event: dict[str, Any]) -> dict[str, Any]:
    """Return a cost-free wire copy or the original when no projection is needed.

    Args:
        event: A shared update, also used for persistence and authorized readers.

    Returns:
        An event with its original cursor, status, counts and ordinary content.
    """
    kind = event.get("type")
    if not isinstance(kind, str) or kind not in _COST_EVENTS:
        return event
    fields = _GATEWAY_FIELDS
    if kind in _ACCOUNT_COPIES:
        fields = _GATEWAY_EVENT_FIELDS
    elif kind in LIFECYCLE_TYPES or kind == "milestone":
        fields = _USAGE_FIELDS
    public: dict[str, Any] = _without_amounts(event, fields)
    payload = event.get("payload")
    if isinstance(payload, dict):
        body = (
            _project_fields(payload, _GATEWAY_FIELDS, source="status")
            if kind == "status_update"
            else _without_amounts(payload, fields)
        )
        if kind == "milestone" and body.get("milestone") == "tree_stopped":
            coverage = models.flow_execution.STOP_COVERAGE_KEY
            if coverage in body:
                body[coverage] = _without_amounts(body[coverage], {"children"})
            message = body.get("message")
            if isinstance(message, str):
                body["message"] = message.partition("; tree cost ")[0]
        public["payload"] = body
    if public != event:
        return public
    if kind == "status_update" and isinstance(payload, dict):
        result = payload.get("result")
        # Both relays use object identity to trigger fresh membership, scope
        # and credential checks. Keep that boundary even when a formerly
        # masked application field now survives in both copies.
        if isinstance(result, dict) and result != _project_fields(
            result, _GATEWAY_FIELDS, source="result"
        ):
            return public
    return event


@dataclass(frozen=True)
class ExecutionRecipient:
    """Identity bound at authentication, never a cached permission decision."""

    user_id: UUID
    account_id: UUID
    person_id: UUID | None
    claims: TokenData | None = field(repr=False)
    key_id: UUID | None
    key_hash: str | None = field(repr=False)

    @classmethod
    def from_user(cls, user: models.User) -> "ExecutionRecipient":
        """Capture the authenticated membership separately for each connection."""
        key = getattr(user, "_auth_api_key", None)
        return cls(
            user.id,
            user.account_id,
            getattr(user, "person_id", None),
            getattr(user, "_auth_token_data", None),
            key.id if key is not None else None,
            getattr(key, "key_hash", None),
        )

    def _current_key(self, db: Session) -> models.ApiKey | None:
        """Check the original credential without recording a new login or use."""
        from preloop.api.auth.jwt import (
            _managed_agent_for_api_key,
            _reject_finished_flow_execution_key,
            _runtime_session_id_from_api_key,
        )
        from preloop.api.auth.key_scopes import (
            api_key_allowed_on_channel,
            is_read_only_review_api_key,
        )

        key = crud.crud_api_key.get(db, id=self.key_id, account_id=str(self.account_id))
        if (
            key is None
            or key.id != self.key_id
            or key.account_id != self.account_id
            or key.user_id != self.user_id
            or not self.key_hash
            or key.key_hash != self.key_hash
            or not key.is_valid()
            or key.requires_machine_authorization
            or key.tool_set_id is not None
            or is_read_only_review_api_key(key)
            or not api_key_allowed_on_channel(key, "console websocket")
        ):
            return None
        context = key.context_data or {}
        if context.get("credential_kind") == "managed_agent_durable":
            return None
        _reject_finished_flow_execution_key(db, key)
        runtime = None
        if (session_id := _runtime_session_id_from_api_key(key)) is not None:
            runtime = crud.crud_runtime_session.get_account_session(
                db, account_id=str(self.account_id), runtime_session_id=str(session_id)
            )
            if runtime is None or runtime.ended_at is not None:
                return None
        agent = _managed_agent_for_api_key(db, key, runtime_session=runtime)
        if agent is None and context.get("managed_agent_id"):
            return None
        if agent is not None and agent.lifecycle_state != "active":
            return None
        return key

    def _current_user(self, db: Session) -> models.User | None:
        """Revalidate the membership, person and original socket credential."""
        from preloop.api.auth.identity import require_active_identity
        from preloop.api.auth.jwt import reject_revoked_token
        from preloop.services.authentication_policy import enforce_enrollment_session

        user = crud.crud_user.get(db, id=self.user_id, account_id=str(self.account_id))
        if (
            user is None
            or user.id != self.user_id
            or user.account_id != self.account_id
            or user.person_id != self.person_id
        ):
            return None
        if self.claims is not None:
            if self.claims.sub != str(user.id) or (
                self.claims.exp is not None
                and self.claims.exp.timestamp() <= time.time()
            ):
                return None
            context = reject_revoked_token(db, user, self.claims)
            enforce_enrollment_session(context, None)
            user._auth_token_data = self.claims  # type: ignore[attr-defined]
        else:
            require_active_identity(db, user)
        if self.key_id is not None:
            key = self._current_key(db)
            if key is None:
                return None
            user._auth_api_key = key  # type: ignore[attr-defined]
        return user

    def _access(
        self, db: Session, scope: CostEventScope, session_id: str | None
    ) -> EventAccess:
        """Check ordinary read access before choosing either wire copy."""
        user = self._current_user(db)
        if user is None:
            return EventAccess.DROP
        auth = AuthorizationContext(account_id=user.account_id, user=user, db=db)

        def permitted(action: str) -> bool:
            """Require both the current role and the account authorizer."""
            return (
                has_permission(user, action, db) is True
                and authorize(auth, action).allowed is True
            )

        # A previous send may have delayed this one. Missing resources cannot
        # establish scope, even for an otherwise unrestricted member.
        own = True
        if scope.execution_id is not None:
            exists, owner = crud.crud_flow_execution.owner_user_id_for(
                db, account_id=user.account_id, execution_id=scope.execution_id
            )
            if not exists or not permitted("view_flows"):
                return EventAccess.DROP
            own = owner == user.id
        sessions = scope.session_ids
        if session_id is not None:
            sessions = sessions.union({session_id})
        if sessions:
            owners = crud.crud_runtime_session.owner_user_ids_for(
                db, account_id=user.account_id, session_ids=sessions
            )
            if owners.keys() != sessions or not permitted("view_runtime_sessions"):
                return EventAccess.DROP
            own = own and all(owner == user.id for owner in owners.values())
        if not own and not can_view_others_work(db, user):
            return EventAccess.DROP
        try:
            return EventAccess.FULL if permitted("view_cost") else EventAccess.MASKED
        except Exception:
            # The ordinary read was proven independently of the price lookup.
            logger.warning("Event cost authorization unavailable")
            return EventAccess.MASKED

    async def event_access(
        self, scope: CostEventScope, session_id: str | None = None
    ) -> EventAccess:
        """Check immediately before sending, suppressing unverified reads."""
        try:
            return await db_executor.run_db_async(
                lambda db: self._access(db, scope, session_id)
            )
        except HTTPException:
            return EventAccess.DROP
        except Exception:
            logger.warning("Event read authorization unavailable")
            return EventAccess.DROP
