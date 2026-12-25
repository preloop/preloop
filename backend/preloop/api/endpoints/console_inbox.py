"""Routed Inbox reads shared by the console Inbox, Home and the badge."""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.approval_credentials import key_has_decision_scope
from preloop.api.auth.permissions import get_user_permissions
from preloop.api.endpoints.console_navigation import operator_id
from preloop.api.managed_credentials import is_managed_execution_credential
from preloop.models import models
from preloop.models.crud import console_inbox, console_preference
from preloop.models.db.session import get_db_session
from preloop.models.gateway_usage import PRICE_GAP_ITEM_ID_MAX_LENGTH
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.plugins.base import get_plugin_manager
from preloop.services.member_scope import own_work_user_id
from preloop.utils.permissions import members_have_full_access

router = APIRouter()

RANGES = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "1y": timedelta(days=365),
}
#: Rolling periods, shared with Home and saved views.
Range = Literal["24h", "7d", "30d", "1y"]
#: Inbox only: ``all`` has no lower bound. Reads stay paged.
InboxRange = Literal["24h", "7d", "30d", "1y", "all"]
HistoryStatus = Literal["pending", "approved", "declined", "expired", "cancelled"]
Kind = Literal[
    "approvals",
    "questions",
    "access",
    "steps",
    "discoveries",
    "failures",
    "limits",
    "assignments",
]


class InboxPage(BaseModel):
    """One page of routed items in tab order."""

    scope: str
    items: list[dict[str, Any]]
    next_cursor: str | None


class InboxCount(BaseModel):
    """Independent counts; ``waiting`` is what the badge and Home show."""

    scope: str
    count: int
    next_expiry: datetime | None
    waiting: int
    decisions: int = 0
    routed_to_me: int = 0
    #: What other people decide, in the state asked for. Never in ``waiting``.
    for_others: int = 0
    partial: bool = False
    decided: int
    mine: int
    by_kind: dict[str, int]
    tools: list[str]
    mine_by_kind: dict[str, int]
    #: How the decided approvals and questions ended, on ``state=decided``.
    outcomes: dict[str, int | None] = {}


class HomeInbox(BaseModel):
    """The waiting queue as Home shows it, from one evaluation.

    A part that could not be read is null and named in ``failed``. The caller
    can then ask for that part alone.
    """

    scope: str
    page: InboxPage | None
    #: The first budget notices and failures, whatever ``page`` reaches.
    behind: dict[str, list[dict[str, Any]]] | None
    counts: InboxCount | None
    failed: list[Literal["notices", "items", "counts"]] = []


class InboxDismissed(BaseModel):
    """Advisory rows hidden by a dismissal that still matches."""

    scope: str
    items: list[dict[str, Any]]


def inbox_access(db: Session, user: models.User) -> console_inbox.InboxAccess:
    """Resolve the caller's rights per source once, before any read.

    Args:
        db: Active session.
        user: The signed-in caller.

    Returns:
        The caller's rights for every Inbox source.
    """
    permissions = (
        None if members_have_full_access() else set(get_user_permissions(user, db))
    )
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)

    def can(action: str) -> bool:
        return (permissions is None or action in permissions) and authorize(
            context, action
        ).allowed

    key = vars(user).get("_auth_api_key")
    human = not is_managed_execution_credential(user)
    decision_scope = human and (key is None or key_has_decision_scope(key))
    return console_inbox.InboxAccess(
        private_approvals=human,
        view_approvals=can("view_approvals"),
        decide_approvals=decision_scope and can("decide_approvals"),
        view_owner_consent=human and authorize(context, "view_owner_consent").allowed,
        decide_owner_consent=decision_scope
        and authorize(context, "decide_owner_consent").allowed,
        manage_agents=can("manage_agents"),
        view_agents=can("view_agents"),
        manage_own_agents=can("manage_own_agents"),
        view_sessions=can("view_runtime_sessions"),
        view_flows=can("view_flows"),
        view_projects=can("view_projects"),
        view_cost=can("view_cost"),
        manage_budgets=can("manage_budgets"),
        view_policies=can("view_policies"),
        name_people=own_work_user_id(db, user) is None,
        # Only a signed-in person can connect a server a member asked for.
        connect_servers=human and key is None and can("create_mcp_servers"),
        view_mcp_findings=(
            get_plugin_manager().get_enabled_features()["features"].get("mcp_findings")
            is True
            and can("view_mcp_findings")
        ),
    )


def _since(range_: InboxRange) -> datetime | None:
    if range_ == "all":
        return None
    return datetime.now(UTC) - RANGES[range_]


#: Longest free-text Inbox search.
SEARCH_LIMIT = 200

# A cursor carries the full item id. Each non-BMP character can take two
# JSON Unicode escapes (12 bytes, 16 after base64). Allow another 128 for
# the scope binding, priority, timestamps and separators.
CURSOR_LIMIT = 128 + 16 * PRICE_GAP_ITEM_ID_MAX_LENGTH


def _check_search(q: str | None) -> None:
    """Refuse a search longer than free text allows unless it is a price id.

    Args:
        q: The search as sent.

    Raises:
        HTTPException: 422 when the search is too long for its form.
    """
    if q is None or len(q) <= SEARCH_LIMIT:
        return
    if not q.startswith("price:"):
        raise HTTPException(422, f"Search is limited to {SEARCH_LIMIT} characters")


@router.get("/inbox")
def read_inbox(
    state: Literal["waiting", "decided"] = "waiting",
    kind: Kind | None = None,
    status: HistoryStatus | None = None,
    tool: str | None = Query(None, min_length=1, max_length=255),
    q: str | None = Query(None, max_length=PRICE_GAP_ITEM_ID_MAX_LENGTH),
    range_: InboxRange = Query("30d", alias="range"),
    cursor: str | None = Query(None, max_length=CURSOR_LIMIT),
    limit: int = Query(50, ge=1, le=50),
    routed: Literal["me", "others"] | None = None,
    group: Literal["requests", "problems"] | None = None,
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> InboxPage:
    """Return one page of the caller's routed queue.

    Authorization and routing apply before sorting, counting and paging.
    ``routed=me`` keeps only requests whose rule names the caller or one of
    their teams. ``routed=others`` lists the requests that other people decide,
    for a caller who may see them. ``group`` keeps what a person must decide, or the problems.
    """
    _check_search(q)
    try:
        items, next_cursor = console_inbox.read_page(
            db,
            user,
            inbox_access(db, user),
            state=state,
            kind=kind,
            search=q,
            since=_since(range_),
            status=status,
            tool=tool,
            cursor_scope=console_preference.scope_key(user, _operator),
            period=range_,
            cursor=cursor,
            limit=limit,
            routed_to_me=routed == "me",
            for_others=routed == "others",
            group=group,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return InboxPage(
        scope=console_preference.scope_key(user, _operator),
        items=items,
        next_cursor=next_cursor,
    )


@router.get("/inbox/count")
def read_inbox_count(
    response: Response,
    state: Literal["waiting", "decided"] = "waiting",
    kind: Kind | None = None,
    status: HistoryStatus | None = None,
    tool: str | None = Query(None, min_length=1, max_length=255),
    q: str | None = Query(None, max_length=PRICE_GAP_ITEM_ID_MAX_LENGTH),
    range_: InboxRange = Query("30d", alias="range"),
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> InboxCount:
    """Count waiting and decided items with the same routing as the list."""
    _check_search(q)
    counts = console_inbox.read_counts(
        db,
        user,
        inbox_access(db, user),
        search=q,
        since=_since(range_),
        kind=kind,
        status=status,
        tool=tool,
        history=state == "decided",
    )
    response.headers["Cache-Control"] = "private, no-store"
    return InboxCount(scope=console_preference.scope_key(user, _operator), **counts)


#: Home shows a few rows and names the failing flows behind them.
HOME_ROWS = 10
HOME_BEHIND_ROWS = 50


@router.get("/inbox/home")
def read_home_inbox(
    response: Response,
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> HomeInbox:
    """Return the first waiting rows, the notices behind them and the counts.

    The same rights, routing and order as ``/inbox`` and ``/inbox/count``. The
    cursor continues on ``/inbox``. Nothing is kept between requests.
    """
    period: InboxRange = "30d"
    scope = console_preference.scope_key(user, _operator)
    home = console_inbox.read_home(
        db,
        user,
        inbox_access(db, user),
        since=_since(period),
        cursor_scope=scope,
        period=period,
        limit=HOME_ROWS,
        behind_limit=HOME_BEHIND_ROWS,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return HomeInbox(
        scope=scope,
        page=None
        if home.items is None
        else InboxPage(scope=scope, items=home.items, next_cursor=home.next_cursor),
        behind=home.behind,
        counts=None if home.counts is None else InboxCount(scope=scope, **home.counts),
        failed=home.failed,
    )


@router.get("/inbox/dismissed")
def read_inbox_dismissed(
    user: models.User = Depends(get_current_active_user),
    _operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> InboxDismissed:
    """List dismissed advisory rows with reason, actor and time for Restore."""
    return InboxDismissed(
        scope=console_preference.scope_key(user, _operator),
        items=console_inbox.read_dismissed(db, user, inbox_access(db, user)),
    )
