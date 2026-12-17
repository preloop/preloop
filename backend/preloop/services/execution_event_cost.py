"""Per-recipient cost visibility for execution updates and their stored copies."""

import logging
from dataclasses import dataclass, field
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
from preloop.services.execution_realtime import LIFECYCLE_TYPES
from preloop.services.member_scope import can_view_others_work
from preloop.services.realtime_visibility import shareable_event_links

logger = logging.getLogger(__name__)

_ACCOUNT_COPIES = {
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


def without_result_cost(result: dict[str, Any]) -> dict[str, Any]:
    """Project provider metering embedded in an agent's result artifact.

    The artifact can have its own text label called cost. Inside a provider
    usage envelope the same key is a charge, even when encoded as a string.
    """
    return _project_fields(result, _GATEWAY_FIELDS, source="result")


async def cost_event_scope(
    event: dict[str, Any], account_id: str | None
) -> tuple[bool, str | None]:
    """Validate a priced event once before choosing any recipient's copy.

    Returns:
        Whether delivery is permitted and the execution to authorize. Only
        unrelated gateway and budget account notices can pass without a run.
    """
    if not account_id or event.get("account_id", account_id) != account_id:
        return False, None
    links = await shareable_event_links(event, account_id)
    if links is None:
        return False, None
    fields = [event]
    if isinstance(payload := event.get("payload"), dict):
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
        account_only = (
            kind in _ACCOUNT_COPIES
            and event.get("topic") == _ACCOUNT_COPIES[kind]
            and not links.executions
            and not links.flows
            and "seq" not in event
            and "lifecycle_seq" not in event
        )
        return account_only, None
    if not all(isinstance(value, str) and value == ids[0] for value in ids):
        return False, None
    if len(links.executions) != 1:
        # A lifecycle update can name related runs in its fleet metadata.
        # Those links are lineage, never alternative owners of the amount.
        fleet = payload.get("fleet_context") if isinstance(payload, dict) else None
        if kind not in LIFECYCLE_TYPES or not isinstance(fleet, dict):
            return False, None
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
            return False, None
    return True, ids[0]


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
    fields = (
        _USAGE_FIELDS
        if kind in LIFECYCLE_TYPES or kind == "milestone"
        else _GATEWAY_FIELDS
    )
    public = _without_amounts(event, fields)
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
    return event if public == event else public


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
        from preloop.api.auth.key_scopes import api_key_allowed_on_channel

        key = crud.crud_api_key.get(db, id=self.key_id, account_id=str(self.account_id))
        if (
            key is None
            or key.user_id != self.user_id
            or not self.key_hash
            or key.key_hash != self.key_hash
            or not key.is_valid()
            or key.requires_machine_authorization
            or key.tool_set_id is not None
            or not api_key_allowed_on_channel(key, "console websocket")
        ):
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
        if agent is None and (key.context_data or {}).get("managed_agent_id"):
            return None
        if agent is not None and agent.lifecycle_state != "active":
            return None
        return key

    def _allowed(self, db: Session, execution_id: str, session_id: str | None) -> bool:
        """Check the current membership and both gates for the execution reader."""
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
            return False
        if self.claims is not None:
            if self.claims.sub != str(user.id):
                return False
            context = reject_revoked_token(db, user, self.claims)
            enforce_enrollment_session(context, None)
            user._auth_token_data = self.claims  # type: ignore[attr-defined]
        else:
            require_active_identity(db, user)
        if self.key_id is not None:
            key = self._current_key(db)
            if key is None:
                return False
            user._auth_api_key = key  # type: ignore[attr-defined]
        # A previous send may have delayed this one. Missing resources cannot
        # establish scope, even for an otherwise unrestricted member.
        exists, owner = crud.crud_flow_execution.owner_user_id_for(
            db, account_id=user.account_id, execution_id=execution_id
        )
        if not exists:
            return False
        own = owner == user.id
        actions = ["view_flows", "view_cost"]
        if session_id is not None:
            exists, owner = crud.crud_runtime_session.owner_user_id_for(
                db, account_id=user.account_id, session_id=session_id
            )
            if not exists:
                return False
            own = own and owner == user.id
            actions.append("view_runtime_sessions")
        if not own and not can_view_others_work(db, user):
            return False
        auth = AuthorizationContext(account_id=user.account_id, user=user, db=db)
        return all(
            has_permission(user, action, db) is True
            and authorize(auth, action).allowed is True
            for action in actions
        )

    async def can_view_cost(
        self, execution_id: str, session_id: str | None = None
    ) -> bool:
        """Recheck at delivery, withholding amounts on any failed lookup."""
        try:
            return (
                await db_executor.run_db_async(
                    lambda db: self._allowed(db, execution_id, session_id)
                )
                is True
            )
        except HTTPException:
            return False
        except Exception:
            logger.warning("Execution cost authorization unavailable")
            return False
