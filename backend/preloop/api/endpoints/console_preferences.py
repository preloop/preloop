"""Authenticated, revisioned console state for the current person."""

from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_map
from preloop.api.endpoints.console_inbox import inbox_access
from preloop.api.endpoints.console_navigation import operator_id, permitted_children
from preloop.api.endpoints.console_views import PinnedView, canonical, read_pins
from preloop.models import models
from preloop.models.crud import console_inbox
from preloop.models.crud import console_preference as preferences
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.services.member_scope import own_work_user_id
from preloop.utils.permissions import user_holds_permission

router = APIRouter()
Entry = Literal[
    "agents",
    "people",
    "devices",
    "tools",
    "models",
    "rules",
    "flows",
    "runs",
    "sessions",
    "spend",
    "reports",
]
Section = Literal["usage", "activity", "delivery", "compliance", "gateway", "inventory"]
UsageUnit = Literal["tokens", "dollars"]
HomeTab = Literal["briefing", "map"]


class ConsolePreferenceUpdate(BaseModel):
    """Omitted keys stay untouched, even when another tab has updated them."""

    model_config = ConfigDict(extra="forbid")
    revision: str = Field(min_length=64, max_length=64)
    new_console: StrictBool | None = None
    revealed: list[Entry] = Field(default_factory=list, max_length=11)
    show_everything: StrictBool = False
    sections: dict[Section, StrictBool] = Field(default_factory=dict)
    home_tab: HomeTab | None = None
    usage_unit: UsageUnit | None = None
    pins: list[PinnedView] = Field(default_factory=list, max_length=20)


class ConsolePreferences(BaseModel):
    """Nullable choice preserves the difference between unset and explicit old."""

    scope: str
    revision: str
    impersonating: bool
    new_console: bool | None
    revealed: list[str]
    show_everything: bool
    sections: dict[str, bool]
    home_tab: HomeTab | None
    usage_unit: UsageUnit | None
    pins: list[PinnedView]


def view_scope(scope: str, owner: UUID | None) -> str:
    """A personal filter must never reopen against everyone else's work."""
    return sha256(f"{scope}:{owner}".encode()).hexdigest()


def _revision(state: preferences.Preferences, key: str | None) -> str:
    """Reject writes from a previous visibility scope, including a narrower one."""
    return (
        sha256(f"{state.revision}:{key}".encode()).hexdigest()
        if key
        else state.revision
    )


def _pin_children(
    db: Session,
    user: models.User,
    children: dict[str, list[str]],
    access: console_inbox.InboxAccess,
) -> dict[str, list[str]]:
    """Apply the actual list permissions independently of navigation groups."""
    children = dict(children)
    if "inbox" in children:
        children["access"] = [
            state
            for state in (console_inbox.WAITING, console_inbox.DECIDED)
            if console_inbox.can_read_access_requests(db, user, access, state)
        ]
    if "tools" in children and not (
        user_holds_permission(db, user, "view_tools")
        and authorize(
            AuthorizationContext(db=db, user=user, account_id=user.account_id),
            "view_tools",
        ).allowed
    ):
        children.pop("tools")
    return children


def _response(
    db: Session,
    user: models.User,
    state: preferences.Preferences,
    impersonating: bool,
    allowed: dict[str, list[str]],
) -> ConsolePreferences:
    """Mask lost access without erasing any previous reveal."""
    row = state.account
    enabled = bool(state.frame and state.frame.new_console and not impersonating)
    key = view_scope(state.scope, own_work_user_id(db, user)) if enabled else None
    scoped = state.views(key)
    unit = scoped.get("usage_unit")
    pins = []
    if scoped.get("pins"):
        access = inbox_access(db, user)
        pins = read_pins(
            scoped.get("pins"), _pin_children(db, user, allowed, access), access
        )
    return ConsolePreferences(
        pins=pins,
        usage_unit=unit if unit in ("tokens", "dollars") else None,
        scope=state.scope,
        revision=_revision(state, key),
        impersonating=impersonating,
        new_console=state.frame.new_console if state.frame else None,
        revealed=[entry for entry in row.revealed if entry in allowed] if row else [],
        show_everything=row.show_everything if row else False,
        sections=row.sections if row else {},
        home_tab=_home_tab(row.home_tab if row else None, allowed),
    )


def _home_tab(saved: str | None, allowed: dict[str, list[str]]) -> HomeTab | None:
    """Map is honoured only once eligible and while a source stays readable."""
    if saved == "map" and not (
        console_map.MAP_HOME_ELIGIBLE and "map" in allowed.get("home", [])
    ):
        return None
    return saved  # type: ignore[return-value]


@router.get("/me")
def read_preferences(
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> ConsolePreferences:
    """Read the operator's frame without creating preference rows."""
    state = preferences.get(db, user, operator)
    row = state.account
    allowed = (
        permitted_children(db, user)
        if row and (row.revealed or row.views or row.home_tab == "map")
        else {}
    )
    return _response(db, user, state, operator is not None, allowed)


@router.patch("/me")
def update_preferences(
    patch: ConsolePreferenceUpdate,
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> ConsolePreferences:
    """Save sparse presentation changes, rejecting delegated and stale writes."""
    if operator is not None:
        raise HTTPException(403, "Changes during impersonation are session-only.")
    allowed = permitted_children(db, user)
    if set(patch.revealed) - allowed.keys():
        raise HTTPException(403, "This destination is unavailable.")
    current = preferences.get(db, user)
    enabled = current.frame and current.frame.new_console
    key = (
        view_scope(current.scope, own_work_user_id(db, user))
        if enabled or patch.new_console
        else None
    )
    if patch.revision != _revision(current, key if enabled else None):
        raise HTTPException(409, "Refresh your view and retry.")
    changes = patch.model_dump(exclude_unset=True, exclude={"revision"})
    if changes.keys() & {"pins", "usage_unit"}:
        if not changes.get("new_console", current.frame and current.frame.new_console):
            raise HTTPException(403, "Turn on the new console first.")
        changes["view_scope"] = key
        if "pins" in changes:
            access = inbox_access(db, user)
            children = _pin_children(db, user, allowed, access)
            if any(not pin.allowed(children, access) for pin in patch.pins):
                raise HTTPException(403, "This view is unavailable.")
            # Only replace the visible collection. Removing one shortcut
            # must not erase unrelated views masked by a temporary role change.
            hidden = read_pins(
                current.views(key).get("pins"), children, access, visible=False
            )
            ordered = hidden + canonical(patch.pins)
            changes["pins"] = [pin.model_dump() for pin in ordered[-20:]]
    if patch.home_tab == "map" and not (
        console_map.MAP_HOME_ELIGIBLE and "map" in allowed.get("home", [])
    ):
        raise HTTPException(409, "Map cannot be your Home yet.")
    try:
        state = preferences.update(
            db,
            user,
            revision=current.revision,
            changes=changes,
        )
    except preferences.StalePreferenceError as exc:
        raise HTTPException(409, "Refresh your view and retry.") from exc
    return _response(db, user, state, False, allowed)
