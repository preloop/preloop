"""Per-member scope: own agents and visibility of other people's work.

Two account-level rules sit on top of the role permissions:

* ``manage_own_agents`` lets a member onboard agents and act on the agents
  they own (``ManagedAgent.owner_user_id``). ``manage_agents`` keeps its old
  meaning: every agent in the account. The per-agent endpoints are gated on
  ``manage_own_agents`` (which every ``manage_agents`` role also carries) and
  call :func:`ensure_can_manage_agent` to apply the ownership rule.
* ``view_others_work`` lets a member see sessions and flow executions that
  belong to other people. The account setting
  ``members_view_others_work`` (on by default) grants that to every member;
  when an owner turns it off only roles carrying the permission keep it.

Core without the RBAC plugin applies no access control between members, so
both rules pass for everyone there (see ``members_have_full_access``).

The account authorizer can refuse either right, and its refusal wins over
every other control: it is asked before the short cut for superusers, the
primary user and members with full access.
"""

from __future__ import annotations

import uuid
from typing import Any, Iterable, Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_account,
    crud_discovered_agent_candidate,
    crud_discovery_device,
    crud_flow_execution,
    crud_managed_agent,
    crud_runtime_session,
    crud_tool_configuration,
)
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.utils.permissions import (
    members_have_full_access,
    user_holds_permission,
)

MANAGE_ANY_AGENT = "manage_agents"
MANAGE_OWN_AGENTS = "manage_own_agents"
VIEW_OTHERS_WORK = "view_others_work"


def _unrestricted(db: Session, current_user: Any) -> bool:
    """Whether no member scoping applies to ``current_user``.

    True without the RBAC plugin, for superusers and for the account's
    primary user (the owner who created it). With the plugin installed but its
    decorator checks disabled the rule still applies, like the role checks in
    ``ensure_permission_in_oss``.

    Args:
        db: Database session.
        current_user: Authenticated user.

    Returns:
        True when the caller is never restricted to their own resources.
    """
    if members_have_full_access():
        return True
    if getattr(current_user, "is_superuser", False):
        return True
    account = crud_account.get(db, id=current_user.account_id)
    return account is not None and str(account.primary_user_id) == str(current_user.id)


def _refused(db: Session, current_user: Any, permission: str) -> bool:
    """Whether the account authorizer refuses a right, whoever asks for it."""
    context = AuthorizationContext(
        account_id=current_user.account_id, db=db, user=current_user
    )
    return not authorize(context, permission).allowed


def can_manage_any_agent(db: Session, current_user: Any) -> bool:
    """Whether the caller may act on agents owned by other people.

    Args:
        db: Database session.
        current_user: Authenticated user.

    Returns:
        False when the account authorizer refuses it. Otherwise True for
        unrestricted callers and holders of ``manage_agents``.
    """
    if _refused(db, current_user, MANAGE_ANY_AGENT):
        return False
    if _unrestricted(db, current_user):
        return True
    return user_holds_permission(db, current_user, MANAGE_ANY_AGENT)


def ensure_can_manage_agent(
    db: Session,
    current_user: Any,
    agent_id: str | uuid.UUID,
    *,
    account_id: Optional[str | uuid.UUID] = None,
) -> None:
    """Refuse when a member without ``manage_agents`` targets someone else's agent.

    An agent that does not exist in the account is left for the endpoint to
    report as 404, so ownership never leaks whether an id exists elsewhere.

    Args:
        db: Database session.
        current_user: Authenticated user.
        agent_id: Agent the request acts on.
        account_id: Account to resolve the agent in; defaults to the user's.

    Raises:
        HTTPException: 403 when the agent belongs to another member.
    """
    if can_manage_any_agent(db, current_user):
        return
    try:
        agent_uuid = uuid.UUID(str(agent_id))
    except ValueError:
        # Not an id at all: the endpoint answers it as it always has.
        return
    agent = crud_managed_agent.get_for_account(
        db,
        account_id=str(account_id or current_user.account_id),
        agent_id=str(agent_uuid),
    )
    if agent is None:
        return
    if agent.owner_user_id is None or str(agent.owner_user_id) != str(current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only manage agents you own",
        )


def ensure_rules_preserved(
    db: Session,
    current_user: Any,
    *,
    server_id: uuid.UUID | None = None,
    agent_id: uuid.UUID | None = None,
) -> None:
    """Prevent deletion from silently removing policy through a cascading FK."""
    if user_holds_permission(db, current_user, "manage_policies"):
        return
    if crud_tool_configuration.has_dependent_rules(
        db,
        account_id=current_user.account_id,
        server_id=server_id,
        agent_id=agent_id,
    ):
        raise HTTPException(
            409, "Request removal of the attached rules before deleting this resource"
        )


def ensure_can_manage_agents(
    db: Session, current_user: Any, agent_ids: Iterable[str | uuid.UUID]
) -> None:
    """Apply :func:`ensure_can_manage_agent` to several agents.

    Args:
        db: Database session.
        current_user: Authenticated user.
        agent_ids: Agents the request acts on.

    Raises:
        HTTPException: 403 when any of them belongs to another member.
    """
    if can_manage_any_agent(db, current_user):
        return
    for agent_id in agent_ids:
        ensure_can_manage_agent(db, current_user, agent_id)


def ensure_can_manage_device(
    db: Session, current_user: Any, *, account_id: uuid.UUID, fingerprint: str
) -> None:
    """Refuse when a member without ``manage_agents`` targets another's device.

    A device belongs to the member whose credential sent its latest
    discovery report. A device nobody reported as a person (an MDM job or an
    organisation device key) is left to members who manage all agents.

    Args:
        db: Database session.
        current_user: Authenticated user.
        account_id: Account the device is in.
        fingerprint: Device fingerprint.

    Raises:
        HTTPException: 403 when the device is not the caller's.
    """
    if can_manage_any_agent(db, current_user):
        return
    reporter = crud_discovery_device.reported_by(
        db, account_id=account_id, fingerprint=fingerprint
    )
    if reporter is None or str(reporter) != str(current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only manage devices you report from",
        )


def ensure_can_manage_candidate(
    db: Session, current_user: Any, *, account_id: uuid.UUID, candidate_id: Any
) -> None:
    """Refuse when a member without ``manage_agents`` targets another's candidate.

    A discovered agent belongs to whoever owns the device it was found on,
    or the managed agent it was linked to.

    Args:
        db: Database session.
        current_user: Authenticated user.
        account_id: Account the candidate is in.
        candidate_id: Discovery candidate id.

    Raises:
        HTTPException: 403 when the candidate is not the caller's.
    """
    if can_manage_any_agent(db, current_user):
        return
    candidate = crud_discovered_agent_candidate.get_for_account(
        db, account_id=account_id, candidate_id=candidate_id
    )
    if candidate is None:
        return
    if candidate.managed_agent_id is not None:
        ensure_can_manage_agent(
            db, current_user, candidate.managed_agent_id, account_id=account_id
        )
        return
    ensure_can_manage_device(
        db,
        current_user,
        account_id=account_id,
        fingerprint=candidate.workstation_fingerprint,
    )


def can_view_others_work(db: Session, current_user: Any) -> bool:
    """Whether the caller may see other members' sessions and executions.

    Args:
        db: Database session.
        current_user: Authenticated user.

    Returns:
        False when the account authorizer refuses it. Otherwise True when the
        caller is unrestricted, the account setting is on or the caller holds
        ``view_others_work``.
    """
    if _refused(db, current_user, VIEW_OTHERS_WORK):
        return False
    if _unrestricted(db, current_user):
        return True
    account = crud_account.get(db, id=current_user.account_id)
    if account is not None and getattr(account, "members_view_others_work", True):
        return True
    return user_holds_permission(db, current_user, VIEW_OTHERS_WORK)


def own_work_user_id(db: Session, current_user: Any) -> Optional[uuid.UUID]:
    """User id to restrict session and execution reads to, or None for all.

    Args:
        db: Database session.
        current_user: Authenticated user.

    Returns:
        ``current_user.id`` when the caller may only see their own work.
    """
    if can_view_others_work(db, current_user):
        return None
    return current_user.id


_NOT_FOUND = {
    "session": "Runtime session not found",
    "execution": "Flow execution not found",
}


def _ensure_visible(
    db: Session, current_user: Any, kind: str, exists: bool, owner: Any
) -> None:
    """Answer 404 for another member's work the caller may not see."""
    if not exists or owner is not None and str(owner) == str(current_user.id):
        return
    if can_view_others_work(db, current_user):
        return
    # 404, not 403: a private session's existence is not disclosed either.
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND[kind])


def ensure_session_visible(db: Session, current_user: Any, session_id: Any) -> None:
    """Refuse a runtime session that belongs to someone the caller may not see.

    Args:
        db: Database session.
        current_user: Authenticated user.
        session_id: Runtime session id.

    Raises:
        HTTPException: 404 when the session is another member's and the
            caller may only see their own work.
    """
    if _unrestricted(db, current_user) and not _refused(
        db, current_user, VIEW_OTHERS_WORK
    ):
        return
    exists, owner = crud_runtime_session.owner_user_id_for(
        db, account_id=current_user.account_id, session_id=session_id
    )
    _ensure_visible(db, current_user, "session", exists, owner)


def ensure_execution_visible(db: Session, current_user: Any, execution_id: Any) -> None:
    """Refuse a flow execution that belongs to someone the caller may not see.

    Args:
        db: Database session.
        current_user: Authenticated user.
        execution_id: Flow execution id.

    Raises:
        HTTPException: 404 when the run is of another member's flow and the
            caller may only see their own work.
    """
    if _unrestricted(db, current_user) and not _refused(
        db, current_user, VIEW_OTHERS_WORK
    ):
        return
    exists, owner = crud_flow_execution.owner_user_id_for(
        db, account_id=current_user.account_id, execution_id=execution_id
    )
    _ensure_visible(db, current_user, "execution", exists, owner)


#: Path parameters whose presence makes a decorated endpoint act on one
#: session or one execution. ``require_permission`` consults this table.
SCOPED_PATH_PARAMETERS = {
    "runtime_session_id": ensure_session_visible,
    "execution_id": ensure_execution_visible,
}


def ensure_path_resources_visible(kwargs: dict[str, Any]) -> None:
    """Apply the own-work rule to the session or execution a request names.

    Called by ``require_permission`` for every human request, so each
    ``/runtime-sessions/{runtime_session_id}/...`` and
    ``/flows/executions/{execution_id}/...`` route is covered without a
    check in every handler.

    Args:
        kwargs: The endpoint's keyword arguments.

    Raises:
        HTTPException: 404 for another member's private work.
    """
    from preloop.models.models.user import User

    current_user = kwargs.get("current_user")
    db = kwargs.get("db")
    if not isinstance(current_user, User) or not isinstance(db, Session):
        return
    for name, check in SCOPED_PATH_PARAMETERS.items():
        value = kwargs.get(name)
        if value is not None:
            check(db, current_user, value)


def visible_session_ids(
    db: Session, current_user: Any, session_ids: Iterable[Any]
) -> Optional[set[str]]:
    """Which of ``session_ids`` the caller may see, or None for all of them.

    Search and similarity rank across the whole account corpus; a member
    kept to their own work gets the same ranking with other people's
    sessions dropped, so no snippet of theirs leaves the server.

    Args:
        db: Database session.
        current_user: Authenticated user.
        session_ids: Session ids in the response.

    Returns:
        None when every session is visible, else the visible ids as strings.
    """
    if can_view_others_work(db, current_user):
        return None
    owners = crud_runtime_session.owner_user_ids_for(
        db, account_id=current_user.account_id, session_ids=session_ids
    )
    visible = {
        session_id
        for session_id, owner in owners.items()
        if owner is not None and str(owner) == str(current_user.id)
    }
    return visible


def own_session_principals(
    db: Session, current_user: Any
) -> Optional[list[tuple[str, str]]]:
    """Session principals a member kept to their own work may search over.

    The same principals the sessions list's owner filter uses: each owned
    agent's source identity and its ``managed_agent`` id.

    Args:
        db: Database session.
        current_user: Authenticated user.

    Returns:
        None when the caller sees everyone's work, else the principals of
        the agents they own (empty when they own none).
    """
    if can_view_others_work(db, current_user):
        return None
    from preloop.models.crud import crud_managed_agent

    agents = crud_managed_agent.get_multi(
        db, account_id=str(current_user.account_id), limit=None
    )
    return list(
        dict.fromkeys(
            principal
            for agent in agents
            if agent.owner_user_id is not None
            and str(agent.owner_user_id) == str(current_user.id)
            for principal in (
                (agent.session_source_type, agent.session_source_id),
                ("managed_agent", str(agent.id)),
            )
        )
    )


def narrow_search_filters(filters: Any, principals: list[tuple[str, str]]) -> None:
    """Limit a session search filter block to ``principals``, in place.

    The search query itself is narrowed, so ranking, ``total`` and paging
    all describe the caller's own sessions. A principal filter the caller
    already set is intersected, never widened.

    Args:
        filters: ``SessionSearchFilters`` of the request.
        principals: Principals from :func:`own_session_principals`.
    """
    asked = filters.session_principals
    if asked is None:
        filters.session_principals = list(principals)
    else:
        allowed = set(principals)
        filters.session_principals = [
            tuple(principal) for principal in asked if tuple(principal) in allowed
        ]


def scope_search_request(db: Session, current_user: Any, request: Any) -> None:
    """Narrow a ``SessionSearchRequest`` to the caller's own sessions.

    Args:
        db: Database session.
        current_user: Authenticated user.
        request: The search request, changed in place.
    """
    principals = own_session_principals(db, current_user)
    if principals is not None:
        narrow_search_filters(request.filters, principals)


def restrict_search_results(db: Session, current_user: Any, response: Any) -> Any:
    """Drop any other member's session that still reached a search page.

    The query was already narrowed by :func:`scope_search_request`; this is
    the backstop for a session whose source and principal name different
    agents. ``total`` and paging are left as the narrowed query reported
    them, so a client paging by offset neither stops early nor repeats.

    Args:
        db: Database session.
        current_user: Authenticated user.
        response: The search response, changed in place.

    Returns:
        The same response.
    """
    visible = visible_session_ids(
        db, current_user, (row.runtime_session_id for row in response.results)
    )
    if visible is not None:
        response.results = [
            r for r in response.results if str(r.runtime_session_id) in visible
        ]
    return response


def restrict_artifact_search(db: Session, current_user: Any, response: Any) -> Any:
    """Drop other members' artifacts from an ``ArtifactSearchOut``.

    The facets were counted over the whole account, so for a member kept to
    their own work they are recounted over the artifacts left on the page
    and marked truncated.

    Args:
        db: Database session.
        current_user: Authenticated user.
        response: The artifact search response, changed in place.

    Returns:
        The same response.
    """
    visible = visible_session_ids(
        db, current_user, (item.runtime_session_id for item in response.items)
    )
    if visible is None:
        return response
    response.items = [
        item for item in response.items if str(item.runtime_session_id) in visible
    ]
    kinds: dict[str, int] = {}
    sites: dict[str, int] = {}
    for item in response.items:
        kinds[item.kind] = kinds.get(item.kind, 0) + 1
        site = (item.labels or {}).get("site")
        if site:
            sites[str(site)] = sites.get(str(site), 0) + 1
    response.facets.kind = kinds
    response.facets.site = sites
    response.facets_truncated = True
    return response


def restrict_session_list(db: Session, current_user: Any, response: Any) -> Any:
    """Drop other members' sessions from an ``AccountRuntimeSessionListResponse``.

    Args:
        db: Database session.
        current_user: Authenticated user.
        response: The list response, changed in place.

    Returns:
        The same response.
    """
    rows = [*response.items, *response.related_sessions]
    visible = visible_session_ids(db, current_user, (row.id for row in rows))
    if visible is None:
        return response
    kept = [row for row in response.items if str(row.id) in visible]
    if len(kept) != len(response.items):
        response.total = len(kept)
        response.has_more = False
    response.items = kept
    response.related_sessions = [
        row for row in response.related_sessions if str(row.id) in visible
    ]
    response.matching_snippets = {
        key: value
        for key, value in response.matching_snippets.items()
        if key in visible
    }
    response.matching_turns = {
        key: value for key, value in response.matching_turns.items() if key in visible
    }
    return response
