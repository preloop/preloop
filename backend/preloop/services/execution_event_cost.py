"""Resolve execution routing once and authorize each live reader at delivery."""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, auto
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.plugins import account_hooks
from preloop.schemas.auth import TokenData
from preloop.services import db_executor, work_selection
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_AGENT_CONTROL,
    ACCOUNT_TOPIC_APPROVALS,
    ACCOUNT_TOPIC_BUDGET_HEALTH,
    ACCOUNT_TOPIC_CODE_ACTIVITY,
    ACCOUNT_TOPIC_FLOW_EXECUTIONS,
    ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
    ACCOUNT_TOPIC_MANAGED_AGENTS,
)
from preloop.services.execution_realtime import LIFECYCLE_TYPES
from preloop.services.member_scope import can_view_others_work
from preloop.services.realtime_visibility import (
    References,
    event_links,
    ordinary_session,
    routing_fields,
)

logger = logging.getLogger(__name__)

_ACCOUNT_COPIES = {
    "model_gateway_call": ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
    "model_gateway_request_started": ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
    "budget_health_updated": ACCOUNT_TOPIC_BUDGET_HEALTH,
}
_RUN_EVENTS = LIFECYCLE_TYPES | {
    *_ACCOUNT_COPIES,
    "token_usage_update",
    "budget_update",
    "milestone",
    "agent_log_line",
    "tool_call",
    "tool_calls_update",
    "model_output",
}

#: Agent status, which every reader of the agent list may see. Approval events
#: have their own audience: an approver decides on other people's calls.
_SHARED_TOPICS = frozenset({ACCOUNT_TOPIC_APPROVALS, ACCOUNT_TOPIC_MANAGED_AGENTS})
_SHARED_KINDS = frozenset({"managed_agent_online", "managed_agent_offline"})


class Delivery(Enum):
    """A projected copy requires permission to read the underlying content."""

    DROP = auto()
    PROJECT = auto()
    FULL = auto()


@dataclass(frozen=True)
class EventScope:
    """Verified routing context, independent of any recipient's permissions."""

    execution_id: UUID | None = None
    flow_id: UUID | None = None
    session_id: UUID | None = None
    account_notice: bool = False
    related_sessions: frozenset[UUID] = frozenset()
    agent_id: UUID | None = None
    flow_ids: frozenset[UUID] = frozenset()

    @property
    def shared(self) -> bool:
        """Whether the event names nothing that a reader may be refused."""
        return self == EventScope()


def _activity_scope(
    event: dict[str, Any], kind: str | None, topic: str | None, refs: References
) -> EventScope | None:
    """Name the session, run, flow or agent whose activity an account event shows.

    Args:
        event: The event as published.
        kind: Its type.
        topic: Its topic.
        refs: Its checked associations.

    Returns:
        The scope each recipient is checked against, or None when the agent
        cannot be identified.
    """
    if (
        topic in _SHARED_TOPICS
        or kind in _SHARED_KINDS
        or (kind or "").startswith("approval_")
    ):
        return EventScope()
    session = refs.ids.get("runtime_session_id")
    sessions = frozenset(refs.sessions)
    if session or sessions:
        # The session decides, also when a flow run started it.
        return EventScope(session_id=session, related_sessions=sessions)
    run, flow = refs.ids.get("execution_id"), refs.ids.get("flow_id")
    if run and flow:
        return EventScope(run, flow)
    # A command can carry its text before it has a session.
    agent = (
        event.get("managed_agent_id")
        if topic in (ACCOUNT_TOPIC_AGENT_CONTROL, ACCOUNT_TOPIC_CODE_ACTIVITY)
        else None
    )
    flows: frozenset[UUID] = frozenset()
    if topic == ACCOUNT_TOPIC_CODE_ACTIVITY:
        # A merge names the flows that worked on it, and no run or session.
        flows = frozenset(refs.flows)
        payload = event.get("payload")
        if not agent and isinstance(payload, dict):
            agent = payload.get("managed_agent_id")
    try:
        return EventScope(agent_id=UUID(str(agent)) if agent else None, flow_ids=flows)
    except ValueError:
        return None


async def delivery_scope(
    event: dict[str, Any], account_id: str | None
) -> EventScope | None:
    """Check all ordinary associations before classifying a shared or direct frame.

    Returns:
        None for unsafe routing. An account-only gateway or budget copy must
        have neither an execution cursor nor a direct or stored run link.
    """
    refs = await event_links(event, account_id)
    if refs is None:
        return None
    kind = event.get("type")
    topic = event.get("topic")
    if not isinstance(kind, str) and kind is not None:
        return None
    if topic is not None and not isinstance(topic, str):
        return None
    if (
        kind not in _RUN_EVENTS
        and topic != ACCOUNT_TOPIC_FLOW_EXECUTIONS
        and event.get("sequence_domain") != "execution"
        and (
            topic not in (None, ACCOUNT_TOPIC_GATEWAY_ACTIVITY)
            or "execution_id" not in refs.ids
        )
    ):
        return _activity_scope(event, kind, topic, refs)
    if not account_id or event.get("account_id", account_id) != account_id:
        return None
    payload = event.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    if payload.get("account_id", account_id) != account_id:
        return None
    ids = [
        row[key]
        for row in (event, payload)
        for key in ("execution_id", "flow_execution_id")
        if key in row
    ]
    run = refs.ids.get("execution_id")
    flow = refs.ids.get("flow_id")
    session = refs.ids.get("runtime_session_id")
    if any(
        key in fields and fields[key] is None
        for fields in routing_fields(event, payload)
        for key in (
            "execution_id",
            "flow_execution_id",
            "current_execution_id",
            "api_usage_id",
        )
    ):
        return None
    if not ids:
        if (
            kind in _ACCOUNT_COPIES
            and topic == _ACCOUNT_COPIES[kind]
            and run is None
            and flow is None
            and not refs.runs
            and not refs.flows
            and not any(
                "seq" in row
                or "lifecycle_seq" in row
                or row.get("sequence_domain") in ("execution", "lifecycle")
                for row in (event, payload)
            )
        ):
            return EventScope(
                session_id=session,
                account_notice=True,
                related_sessions=frozenset(refs.sessions),
            )
        return None
    if not run or not flow or any(value != str(run) for value in ids):
        return None
    # Related attempts are permitted only as checked lifecycle lineage.
    if refs.runs:
        fleet = payload.get("fleet_context")
        if kind not in LIFECYCLE_TYPES or not isinstance(fleet, dict):
            return None
        lineage = [
            fleet.get(key)
            for key in (
                "parent_execution_id",
                "root_execution_id",
                "retry_of_execution_id",
                "resume_execution_id",
                "resume_from_execution_id",
                "resume_root_execution_id",
            )
        ]
        if any(str(other) not in lineage for other in refs.runs):
            return None
    return EventScope(run, flow, session)


@dataclass(frozen=True)
class ExecutionRecipient:
    """Identity bound at authentication, never a cached permission decision."""

    user_id: UUID
    account_id: UUID
    person_id: UUID | None
    claims: TokenData | None = field(repr=False)
    key_id: UUID | None
    key_hash: str | None = field(repr=False)
    binding: tuple[str, ...] = field(repr=False)

    @staticmethod
    def _binding(key: models.ApiKey | None) -> tuple[str, ...]:
        """A reissued or rebound key cannot resume an existing connection."""
        if key is None:
            return ()
        data = key.context_data or {}
        return tuple(
            str(data.get(name))
            for name in (
                "flow_execution_id",
                "runtime_session_id",
                "managed_agent_id",
                "credential_kind",
                "runtime_principal",
                "shared_agent_owner_account_id",
            )
        )

    @classmethod
    def from_user(cls, user: models.User) -> "ExecutionRecipient":
        """Capture the authenticated membership separately for each connection."""
        key = getattr(user, "_auth_api_key", None)
        claims = getattr(user, "_auth_token_data", None)
        return cls(
            user.id,
            user.account_id,
            getattr(user, "person_id", None),
            claims.model_copy(deep=True) if isinstance(claims, TokenData) else None,
            key.id if key is not None else None,
            getattr(key, "key_hash", None),
            cls._binding(key),
        )

    def _current_key(self, db: Session) -> models.ApiKey | None:
        """Check the original credential without recording a new login or use."""
        from preloop.api.auth.jwt import (
            _managed_agent_for_api_key,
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
            or self._binding(key) != self.binding
            or key.is_valid() is not True
            or key.requires_machine_authorization
            or key.tool_set_id is not None
            or is_read_only_review_api_key(key)
            or not api_key_allowed_on_channel(key, "console websocket")
        ):
            return None
        context = key.context_data or {}
        if context.get("credential_kind") == "managed_agent_durable":
            return None
        if run := context.get("flow_execution_id"):
            state = crud.crud_flow_execution.get_status(
                db, execution_id=run, account_id=self.account_id
            )
            if (
                not state
                or state.upper() in crud.crud_flow_execution.TERMINAL_EXECUTION_STATUSES
            ):
                return None
        runtime = None
        if (session_id := _runtime_session_id_from_api_key(key)) is not None:
            runtime = crud.crud_runtime_session.get_account_session(
                db, account_id=str(self.account_id), runtime_session_id=str(session_id)
            )
            if (
                runtime is None
                or runtime.id != session_id
                or runtime.account_id != self.account_id
                or runtime.ended_at is not None
                or not ordinary_session(db, self.account_id, session_id)
            ):
                return None
        agent = _managed_agent_for_api_key(db, key, runtime_session=runtime)
        if agent is None and context.get("managed_agent_id"):
            return None
        if agent is not None and agent.lifecycle_state != "active":
            return None
        return key

    def _current_user(self, db: Session) -> models.User | None:
        """Revalidate the original credential, person, account and membership."""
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
        # If both credentials were bound at authentication, neither can
        # substitute for the other after revocation.
        claims = self.claims
        if claims is not None:
            if (
                claims.sub != str(user.id)
                or claims.refresh
                or claims.claims.get("purpose")
                or (
                    claims.exp is not None
                    and claims.exp <= datetime.now(claims.exp.tzinfo)
                )
            ):
                return None
            context = reject_revoked_token(db, user, claims)
            enforce_enrollment_session(context, None)
            user._auth_token_data = claims  # type: ignore[attr-defined]
        elif self.key_id is not None:
            require_active_identity(db, user)
        else:
            return None
        if self.key_id is not None:
            key = self._current_key(db)
            if key is None:
                return None
            user._auth_api_key = key  # type: ignore[attr-defined]
        return user

    def _can_read_run(self, db: Session, user: models.User, scope: EventScope) -> bool:
        """Check current ownership and the flow resource hook on the stored parent."""
        if work_selection.holds_permission(db, user, "view_flows") is not True:
            return False
        if account_hooks.get_authorizer() is None:
            exists, owner = crud.crud_flow_execution.owner_user_id_for(
                db, account_id=user.account_id, execution_id=scope.execution_id
            )
            if not exists:
                return False
        else:
            flow = crud.crud_flow_execution.get_flow_for_execution(
                db, execution_id=str(scope.execution_id), flow_id=str(scope.flow_id)
            )
            if (
                flow is None
                or flow.account_id != user.account_id
                or flow.builtin_agent is not False
                or not account_hooks.filter_viewable(
                    db, user, account_hooks.VISIBLE_FLOW, [flow]
                )
            ):
                return False
            owner = flow.created_by_user_id
        return owner == user.id or can_view_others_work(db, user)

    def _can_read_flow(self, db: Session, user: models.User, flow_id: UUID) -> bool:
        """Apply the flow checks to work that names a flow and not its run."""
        if work_selection.holds_permission(db, user, "view_flows") is not True:
            return False
        flow = crud.crud_flow.get(db, id=flow_id, account_id=user.account_id)
        if flow is None or not account_hooks.filter_viewable(
            db, user, account_hooks.VISIBLE_FLOW, [flow]
        ):
            return False
        return flow.created_by_user_id == user.id or can_view_others_work(db, user)

    def _can_read_agent_work(
        self, db: Session, user: models.User, agent_id: UUID
    ) -> bool:
        """Apply the own-work rule to an agent's activity outside a session."""
        agent = crud.crud_managed_agent.get_for_account(
            db, account_id=str(user.account_id), agent_id=str(agent_id)
        )
        if agent is not None and agent.owner_user_id == user.id:
            return True
        return can_view_others_work(db, user)

    def _can_read_session(
        self, db: Session, user: models.User, session_id: UUID
    ) -> bool:
        """Recheck the actual runtime and its owner, including attached sessions."""
        if not ordinary_session(db, user.account_id, session_id):
            return False
        exists, owner = crud.crud_runtime_session.owner_user_id_for(
            db, account_id=user.account_id, session_id=session_id
        )
        if not exists or (owner != user.id and not can_view_others_work(db, user)):
            return False
        if account_hooks.get_authorizer() is not None:
            from preloop.services.agent_control_dispatch import session_managed_agent

            session = crud.crud_runtime_session.get_account_session(
                db, account_id=str(user.account_id), runtime_session_id=str(session_id)
            )
            if session is None:
                return False
            agent = session_managed_agent(
                db, account_id=str(user.account_id), session=session
            )
            agents = [agent] if agent is not None else []
            # Either identity can name an agent directly, independently of
            # the source lookup. Neither may override a denied identity.
            for kind, identifier in (
                (session.session_source_type, session.session_source_id),
                (session.runtime_principal_type, session.runtime_principal_id),
            ):
                if kind != "managed_agent":
                    continue
                if not identifier:
                    return False
                bound = crud.crud_managed_agent.get_for_account(
                    db, account_id=str(user.account_id), agent_id=identifier
                )
                if bound is None:
                    return False
                if bound not in agents:
                    agents.append(bound)
            if agents and not all(
                account_hooks.filter_viewable(
                    db, user, account_hooks.VISIBLE_MANAGED_AGENT, [item]
                )
                for item in agents
            ):
                return False
        return True

    def _decision(
        self, db: Session, scope: EventScope, attached: str | None, metered: bool
    ) -> Delivery:
        """Keep cost refusal distinct from any failure to authorize the content."""
        user = self._current_user(db)
        if user is None:
            return Delivery.DROP
        if scope.execution_id and not self._can_read_run(db, user, scope):
            return Delivery.DROP
        if scope.agent_id and not self._can_read_agent_work(db, user, scope.agent_id):
            return Delivery.DROP
        if not all(self._can_read_flow(db, user, flow) for flow in scope.flow_ids):
            return Delivery.DROP
        sessions = set(scope.related_sessions)
        if scope.session_id:
            sessions.add(scope.session_id)
        if attached is not None:
            sessions.add(UUID(attached))
        if sessions and (
            work_selection.holds_permission(db, user, "view_runtime_sessions")
            is not True
            or not all(self._can_read_session(db, user, sid) for sid in sessions)
        ):
            return Delivery.DROP
        if metered:
            try:
                if work_selection.holds_permission(db, user, "view_cost") is not True:
                    return Delivery.PROJECT
            except Exception:
                logger.warning("Execution cost authorization unavailable")
                return Delivery.PROJECT
        return Delivery.FULL

    async def delivery(
        self, scope: EventScope, *, attached: str | None = None, metered: bool = False
    ) -> Delivery:
        """Check the recipient off-loop immediately before this copy is sent."""
        try:
            return await db_executor.run_db_async(
                lambda db: self._decision(db, scope, attached, metered)
            )
        except HTTPException:
            return Delivery.DROP
        except Exception:
            logger.warning("Execution reader authorization unavailable")
            return Delivery.DROP
