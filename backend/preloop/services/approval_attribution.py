"""Who asked for an approval: agent, API key, runtime session, flow run.

Every approval surface has to answer "which agent, on whose key, in which
session, for which run". The ids for that live on
:class:`~preloop.models.models.approval_request.ApprovalRequest`, but an id on
its own renders as a truncated UUID, and a missing display name used to render
as the generic label "AI agent". This module turns the ids into named
summaries so no surface has to guess.

Three entry points, for the three moments attribution is needed:

* :func:`attribution_from_user_context` at creation time, so a gate that has
  an authenticated caller records every id that caller carries.
* :func:`resolve_managed_agent_name` at creation time, so the denormalized
  ``managed_agent_name`` is filled in whenever the caller only had the id.
* :func:`attach_attribution` at read time, which batch-loads the referenced
  rows for a page of requests and fills the response summaries. Batched
  deliberately: the approvals list renders 50 rows, and four lookups per row
  would be 200 queries.

Lookups are best-effort. A revoked key, a deleted agent or a purged session
must degrade to "that part is omitted", never to a failed page load.

Other read-time batched lookups use ``select()``:
``CRUDBase.get_multi`` only supports scalar ``==`` filters, and a page of 50
rows must not issue four queries per row. Creation-time name backfill in
:func:`resolve_managed_agent_name` is the same kind of single-id lookup.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import (
    INTERNAL_USERNAME,
    member_name,
    named_users,
)
from preloop.models import models
from preloop.models.models.api_key import ApiKey
from preloop.models.crud import crud_flow_execution
from preloop.models.models.managed_agent import ManagedAgent
from preloop.models.models.runtime_session import RuntimeSession
from preloop.models.models.user import User
from preloop.models.schemas.approval_request import (
    ApprovalAgentSummary,
    ApprovalApiKeySummary,
    ApprovalFlowExecutionSummary,
    ApprovalSessionSummary,
)

logger = logging.getLogger(__name__)


def _permitted_requester(
    db: Session, actor: models.User, request: models.ApprovalRequest
) -> str | None:
    """Apply case visibility after attribution has resolved the request owner."""
    from preloop.services.member_scope import own_work_user_id

    if (
        own_work_user_id(db, actor) is None
        or getattr(request, "requester_user_id", None) == actor.id
    ):
        return getattr(request, "requester_name", None)
    return None


def visible_requester(
    db: Session, request: models.ApprovalRequest, actor: models.User | None
) -> str | None:
    """Use the case naming policy for an authorized private recipient."""
    if actor is None:
        return None
    attach_attribution(db, [request])
    return _permitted_requester(db, actor, request)


def notification_caller(name: str | None, requester: str | None = None) -> str | None:
    """Keep the recorded member only when requester visibility was granted."""
    # The current display name can differ from the bounded OAuth label.
    if not isinstance(name, str):
        return None
    client, separator, recorded = name.partition(", signed in as ")
    if not separator:
        return name
    if requester:
        if re.fullmatch(INTERNAL_USERNAME, recorded, re.I):
            return f"{client}{separator}{requester}"
        return name
    return client or "Unidentified agent"


def shared_caller(name: str | None) -> str | None:
    """Shared destinations can repeat recorded names, never a profile or address."""
    if not isinstance(name, str):
        return None
    client, separator, recorded = name.partition(", signed in as ")
    if not separator:
        return name
    if re.fullmatch(INTERNAL_USERNAME, recorded, re.I):
        return client
    if "@" in recorded:
        return client
    return name


def console_caller(request: Any, owner_id: uuid.UUID | None) -> str | None:
    """Render an attributed request under the reader's existing work scope."""
    name = getattr(request, "managed_agent_name", None)
    if owner_id is not None and getattr(request, "requester_user_id", None) != owner_id:
        return notification_caller(name)
    if requester := getattr(request, "requester_name", None):
        return notification_caller(name, requester)
    return shared_caller(name)


def console_summary(request: Any, caller: str | None) -> str | None:
    """Apply the same visibility to a caller repeated in a saved summary."""
    summary = getattr(request, "summary", None)
    if not isinstance(summary, str):
        return None
    recorded = getattr(request, "managed_agent_name", None)
    if (
        isinstance(recorded, str)
        and ", signed in as " in recorded
        and recorded != caller
    ):
        return summary.replace(recorded, caller or "An agent")
    return summary


def notification_callers(
    db: Session, request: models.ApprovalRequest, user_ids: Iterable[uuid.UUID]
) -> dict[str, str | None]:
    """Resolve composite labels once per recipient, before building private messages."""
    from preloop.models.crud import crud_approval_request, crud_user

    name = request.managed_agent_name
    if not name or ", signed in as " not in name:
        return {}
    current = crud_approval_request.get(
        db, id=request.id, account_id=str(request.account_id)
    )
    if current is None:
        return {}
    attach_attribution(db, [current])
    return {
        str(actor.id): notification_caller(
            name,
            _permitted_requester(db, actor, current),
        )
        for actor in crud_user.get_by_ids(
            db, account_id=str(request.account_id), user_ids=list(user_ids)
        )
    }


@dataclass
class CallerAttribution:
    """What the authenticated caller's context can tell us about the asker.

    Built from an MCP ``UserContext``. Every field is optional because the
    same gate serves onboarded agents (which have all four), plain API keys
    (which have a key and nothing else) and flow runs (which have a run id).
    """

    managed_agent_id: Optional[uuid.UUID] = None
    runtime_session_id: Optional[uuid.UUID] = None
    api_key_id: Optional[uuid.UUID] = None
    execution_id: Optional[str] = None
    managed_agent_name: Optional[str] = None


def _as_uuid(value: Any) -> Optional[uuid.UUID]:
    """Parse a UUID from whatever the caller had; None when it is not one."""
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def attribution_from_user_context(user_context: Any) -> CallerAttribution:
    """Read the attribution ids off an MCP user context.

    Tolerant by design: ``UserContext`` gained these fields over time and the
    tests build stand-ins, so every read is a ``getattr`` with a default.
    """
    if user_context is None:
        return CallerAttribution()
    execution_id = getattr(user_context, "flow_execution_id", None)
    agent_id = _as_uuid(getattr(user_context, "managed_agent_id", None))
    # The runtime principal names whoever holds the token, and that is not
    # always an agent: a flow runtime token sets it to the flow's name with no
    # managed agent behind it. An MCP OAuth label also identifies the caller.
    # A flow principal is already shown through its execution attribution.
    name = (getattr(user_context, "runtime_principal_name", None) or "").strip()
    named_caller = agent_id is not None or (
        getattr(user_context, "runtime_principal_type", None) == "mcp_oauth"
    )
    return CallerAttribution(
        managed_agent_id=agent_id,
        runtime_session_id=_as_uuid(getattr(user_context, "runtime_session_id", None)),
        api_key_id=_as_uuid(getattr(user_context, "api_key_id", None)),
        execution_id=str(execution_id) if execution_id else None,
        managed_agent_name=name if named_caller and name else None,
    )


#: Attribution of a non-MCP caller that authenticated itself (the CLI
#: bridge's /agents/items routes). Consulted before the MCP user context.
_attribution_override: ContextVar[Optional[CallerAttribution]] = ContextVar(
    "approval_caller_attribution_override", default=None
)


@contextmanager
def caller_attribution_override(
    attribution: CallerAttribution,
) -> Iterator[None]:
    """Attribute approvals created inside the block to ``attribution``."""
    token = _attribution_override.set(attribution)
    try:
        yield
    finally:
        _attribution_override.reset(token)


def current_caller_attribution() -> CallerAttribution:
    """Attribution for the MCP request being served, if there is one.

    Returns an empty attribution for non-MCP callers (flows, tests) rather
    than raising: an approval must still be creatable when we cannot say who
    asked, it just shows fewer links.
    """
    override = _attribution_override.get()
    if override is not None:
        return override
    try:
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        return attribution_from_user_context(get_current_user_context())
    except Exception:
        logger.debug("No MCP user context available for attribution", exc_info=True)
        return CallerAttribution()


def _agent_display_name(agent: ManagedAgent) -> str:
    """Best available human label for an agent row."""
    return (
        (getattr(agent, "display_name", None) or "").strip()
        or (getattr(agent, "session_reference", None) or "").strip()
        or str(agent.id)
    )


def _session_subject(session: RuntimeSession) -> Optional[str]:
    """What the session was about, in the words the session pages use.

    ``title`` is the generated summary line, ``session_reference`` the
    caller-supplied name, ``runtime_principal_name`` the identity behind it.
    None when the session has none of them: a short id is added by the
    surface, not invented here.
    """
    for candidate in (
        getattr(session, "title", None),
        getattr(session, "session_reference", None),
        getattr(session, "runtime_principal_name", None),
    ):
        cleaned = (candidate or "").strip()
        if cleaned:
            return cleaned
    return None


async def resolve_managed_agent_name(
    db: AsyncSession,
    *,
    managed_agent_id: Optional[uuid.UUID],
    provided_name: Optional[str] = None,
) -> Optional[str]:
    """Return the agent's display name, looking it up when only the id is known.

    Creation paths that carry the id but not the name (the MCP tool gate, the
    approval wrapper) would otherwise store NULL and every surface would print
    a generic label for a request whose agent is perfectly well identified.
    """
    cleaned = (provided_name or "").strip()
    if cleaned:
        return cleaned
    agent_id = _as_uuid(managed_agent_id)
    if agent_id is None:
        return None
    try:
        result = await db.execute(
            select(ManagedAgent).where(ManagedAgent.id == agent_id).limit(1)
        )
        agent = result.scalars().first()
    except Exception:
        logger.debug(
            "Could not resolve display name for managed agent %s",
            agent_id,
            exc_info=True,
        )
        return None
    return _agent_display_name(agent) if agent is not None else None


def _wanted_ids(ids: Iterable[Any]) -> List[Any]:
    """De-duplicate the ids worth looking up, dropping the empty ones."""
    return list({str(i): i for i in ids if i is not None}.values())


def _account_ids(rows: Sequence[Any]) -> List[Any]:
    """The accounts the page belongs to, for scoping every lookup.

    Cheap defence in depth: the ids come off rows the caller is already
    allowed to read, but a mis-stamped id must not resolve to another
    account's agent name. An empty list means "skip the lookup", never
    "run it unscoped".
    """
    accounts = []
    for row in rows:
        account_id = getattr(row, "account_id", None)
        if isinstance(account_id, (uuid.UUID, str)) and account_id:
            accounts.append(account_id)
    return _wanted_ids(accounts)


def _by_id_select(model: Any, ids: Sequence[Any], account_ids: Sequence[Any]):
    """``SELECT ... WHERE id IN (...)``, account-scoped when the model can be."""
    if model is User:
        return named_users(account_ids).where(User.id.in_(ids))
    statement = select(model).where(model.id.in_(ids))
    account_column = getattr(model, "account_id", None)
    if account_column is not None and account_ids:
        statement = statement.where(account_column.in_(account_ids))
    return statement


def _load_by_id(
    db: Session, model: Any, ids: Iterable[Any], account_ids: Sequence[Any]
) -> Dict[Any, Any]:
    """Fetch rows of one model keyed by primary key; {} on any failure.

    Every step is inside the guard on purpose. Attribution is decoration: a
    revoked key, a purged session or a stubbed session in a unit test must
    cost the caller a missing link, never an exception.
    """
    try:
        wanted = _wanted_ids(ids)
        if not wanted:
            return {}
        if getattr(model, "account_id", None) is not None and not account_ids:
            return {}
        rows = db.execute(_by_id_select(model, wanted, account_ids)).scalars().all()
        return {row.id: row for row in rows}
    except Exception:
        logger.debug("Attribution lookup failed for %s", model.__name__, exc_info=True)
        return {}


async def _load_by_id_async(
    db: AsyncSession, model: Any, ids: Iterable[Any], account_ids: Sequence[Any]
) -> Dict[Any, Any]:
    """Async twin of :func:`_load_by_id`, same guarantees."""
    try:
        wanted = _wanted_ids(ids)
        if not wanted:
            return {}
        if getattr(model, "account_id", None) is not None and not account_ids:
            return {}
        result = await db.execute(_by_id_select(model, wanted, account_ids))
        return {row.id: row for row in result.scalars().all()}
    except Exception:
        logger.debug("Attribution lookup failed for %s", model.__name__, exc_info=True)
        return {}


def _load_runs(
    db: Session, ids: Iterable[Any], account_ids: Sequence[Any]
) -> Dict[Any, Any]:
    """Map execution id to ``(execution, flow)``; {} on any failure."""
    try:
        wanted = _wanted_ids(ids)
        if not wanted:
            return {}
        if not account_ids:
            return {}
        return crud_flow_execution.get_for_attribution(
            db, ids=wanted, account_ids=account_ids
        )
    except Exception:
        logger.debug("Attribution lookup failed for FlowExecution", exc_info=True)
        return {}


async def _load_runs_async(
    db: AsyncSession, ids: Iterable[Any], account_ids: Sequence[Any]
) -> Dict[Any, Any]:
    """Async twin of :func:`_load_runs`."""
    try:
        wanted = _wanted_ids(ids)
        if not wanted:
            return {}
        if not account_ids:
            return {}
        return await crud_flow_execution.get_for_attribution_async(
            db, ids=wanted, account_ids=account_ids
        )
    except Exception:
        logger.debug("Attribution lookup failed for FlowExecution", exc_info=True)
        return {}


def _decider_id(request: Any) -> Optional[uuid.UUID]:
    """The user who decided a human item, or None when nobody is named.

    Only rows with ``item_kind`` carry an answerer. A terminal answer is
    unverified and an applied default has no person behind it, so both read
    as None, like any item that is still open.
    """
    if getattr(request, "item_kind", None) is None:
        return None
    if getattr(request, "status", None) not in ("approved", "declined"):
        return None
    if getattr(request, "answered_via", None) in ("terminal", "default"):
        return None
    votes = getattr(request, "responses", None)
    for vote in reversed(votes if isinstance(votes, list) else []):
        user_id = vote.get("user_id") if isinstance(vote, dict) else None
        if user_id and user_id != "anonymous":
            return _as_uuid(user_id)
    return None


def _user_display_name(user: Any) -> Optional[str]:
    """Omit unavailable attribution instead of guessing an identity."""
    return member_name(user, fallback="") or None


def _apply_answered_by(rows: Sequence[Any], deciders: Dict[Any, Any]) -> None:
    """Set ``answered_by`` on each row from the loaded deciding users."""
    for request in rows:
        user = deciders.get(_decider_id(request))
        request.answered_by = _user_display_name(user) if user is not None else None


def _requester_id(
    request: Any, agents: Dict[Any, Any], api_keys: Dict[Any, Any]
) -> Optional[uuid.UUID]:
    """Resolve the owner from the request principal or its authenticated key."""
    context = getattr(request, "rule_context", None) or {}
    return (
        _as_uuid(context.get("requester_user_id"))
        or _as_uuid(getattr(api_keys.get(request.api_key_id), "user_id", None))
        or _as_uuid(
            getattr(agents.get(request.managed_agent_id), "owner_user_id", None)
        )
    )


def _apply_attribution(
    rows: Sequence[Any],
    agents: Dict[Any, Any],
    api_keys: Dict[Any, Any],
    sessions: Dict[Any, Any],
    runs: Dict[Any, Any],
    users: Dict[Any, Any],
) -> None:
    """Turn the loaded rows into summaries on each request.

    Parts whose id is unset (or whose row is gone) are set to ``None`` so the
    surface omits them rather than printing a generic label.
    """
    for request in rows:
        user = users.get(_requester_id(request, agents, api_keys))
        request.requester_name = _user_display_name(user) if user is not None else None
        request.requester_user_id = user.id if user is not None else None
        agent = agents.get(request.managed_agent_id)
        request.agent = (
            ApprovalAgentSummary(
                id=agent.id,
                name=_agent_display_name(agent),
                kind=getattr(agent, "agent_kind", None),
            )
            if agent is not None
            else None
        )

        api_key = api_keys.get(request.api_key_id)
        request.api_key = (
            ApprovalApiKeySummary(id=api_key.id, name=api_key.name)
            if api_key is not None
            else None
        )

        session = sessions.get(request.runtime_session_id)
        request.session = (
            ApprovalSessionSummary(id=session.id, subject=_session_subject(session))
            if session is not None
            else None
        )

        execution, flow = runs.get(_as_uuid(request.execution_id), (None, None))
        request.flow_execution = (
            ApprovalFlowExecutionSummary(
                id=str(execution.id),
                flow_id=execution.flow_id,
                flow_name=getattr(flow, "name", None),
            )
            if execution is not None
            else None
        )


def attach_attribution(db: Session, requests: Sequence[Any]) -> List[Any]:
    """Set ``agent``, ``api_key``, ``session`` and ``flow_execution`` on each row.

    Accepts approval-request ORM rows or already-validated
    :class:`ApprovalRequestResponse` models: both expose the four ids and both
    accept the four summary attributes, which is all this needs.
    ``ApprovalRequestResponse`` reads the attributes back by name, so an ORM
    row enriched here serialises with its attribution attached.

    Batched on purpose: the approvals list renders up to 50 rows, and four
    lookups per row would be 200 queries for one page. A page costs at most
    five statements in total (agents, keys, sessions, runs joined to flows, users),
    and fewer when a kind of id is absent from the whole page.
    """
    rows = [r for r in requests if r is not None]
    if not rows:
        return list(requests)

    accounts = _account_ids(rows)
    agents = _load_by_id(db, ManagedAgent, (r.managed_agent_id for r in rows), accounts)
    api_keys = _load_by_id(db, ApiKey, (r.api_key_id for r in rows), accounts)
    sessions = _load_by_id(
        db, RuntimeSession, (r.runtime_session_id for r in rows), accounts
    )
    runs = _load_runs(db, (_as_uuid(r.execution_id) for r in rows), accounts)
    user_ids = {
        user_id
        for row in rows
        for user_id in (_decider_id(row), _requester_id(row, agents, api_keys))
        if user_id is not None
    }
    users = _load_by_id(db, User, user_ids, accounts)

    _apply_attribution(rows, agents, api_keys, sessions, runs, users)
    _apply_answered_by(rows, users)
    return list(requests)


async def attach_attribution_async(
    db: AsyncSession, requests: Sequence[Any]
) -> List[Any]:
    """Async twin of :func:`attach_attribution`.

    The decide endpoints are ``async def`` and already hold an async session,
    so resolving attribution on the sync request session would run up to five
    blocking queries on the event loop.
    """
    rows = [r for r in requests if r is not None]
    if not rows:
        return list(requests)

    accounts = _account_ids(rows)
    agents = await _load_by_id_async(
        db, ManagedAgent, (r.managed_agent_id for r in rows), accounts
    )
    api_keys = await _load_by_id_async(
        db, ApiKey, (r.api_key_id for r in rows), accounts
    )
    sessions = await _load_by_id_async(
        db, RuntimeSession, (r.runtime_session_id for r in rows), accounts
    )
    runs = await _load_runs_async(
        db, (_as_uuid(r.execution_id) for r in rows), accounts
    )
    user_ids = {
        user_id
        for row in rows
        for user_id in (_decider_id(row), _requester_id(row, agents, api_keys))
        if user_id is not None
    }
    users = await _load_by_id_async(db, User, user_ids, accounts)

    _apply_attribution(rows, agents, api_keys, sessions, runs, users)
    _apply_answered_by(rows, users)
    return list(requests)


def attributed(db: Session, request: Any) -> Any:
    """Single-row convenience wrapper around :func:`attach_attribution`."""
    attach_attribution(db, [request])
    return request


async def attributed_async(db: AsyncSession, request: Any) -> Any:
    """Single-row convenience wrapper around :func:`attach_attribution_async`."""
    await attach_attribution_async(db, [request])
    return request


__all__: List[str] = [
    "CallerAttribution",
    "attach_attribution",
    "attach_attribution_async",
    "attributed",
    "attributed_async",
    "attribution_from_user_context",
    "current_caller_attribution",
    "resolve_managed_agent_name",
]


def call_digest(account_id: Any, arguments: Any) -> str:
    """Return a keyed digest that identifies the exact arguments of a call.

    The loop-detection hash redacts sensitive values first, so calls that
    differ only in such a value share it. Attribution must tell them apart:
    the session it finds also selects that session's remembered approvals.
    The server key keeps a stored digest from confirming a guessed value.

    Args:
        account_id: Account that owns the call.
        arguments: Call arguments as they were sent.

    Returns:
        A hex digest that never reveals the arguments.
    """
    from preloop.config import settings

    message = json.dumps(
        ["call.attribution.v1", str(account_id), arguments],
        sort_keys=True,
        default=str,
    )
    return hmac.new(
        settings.security.secret_key.encode(), message.encode(), hashlib.sha256
    ).hexdigest()
