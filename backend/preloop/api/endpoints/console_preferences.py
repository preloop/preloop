"""Authenticated, revisioned console state for the current person."""

from functools import cache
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
from preloop.models.crud import (
    agent_settings,
    console_inbox,
    console_pin,
    crud_ci_administration,
    tool_sets,
)
from preloop.models.crud import console_preference as preferences
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.services.member_scope import own_work_user_id
from preloop.services.session_reader import reader_scope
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
    hidden: dict[Entry, StrictBool] = Field(default_factory=dict, max_length=11)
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
    hidden: list[str]
    show_everything: bool
    sections: dict[str, bool]
    home_tab: HomeTab | None
    usage_unit: UsageUnit | None
    pins: list[PinnedView]
    pin_scope: str | None


class ConsoleAgentWork(BaseModel):
    """The person's own built-in agent work that a switch to Classic ends."""

    conversations: int
    changes: int


def view_scope(scope: str, owner: UUID | None) -> str:
    """A personal filter must never reopen against everyone else's work."""
    return sha256(f"{scope}:{owner}".encode()).hexdigest()


def _revision(
    state: preferences.Preferences, key: str | None, visible: list[PinnedView]
) -> str:
    """A visibility change must not let a stale replacement erase restored pins."""
    if not key:
        return state.revision
    selection = [pin.model_dump_json() for pin in visible]
    return sha256(f"{state.revision}:{key}:{selection}".encode()).hexdigest()


def _partition(
    db: Session,
    user: models.User,
    allowed: dict[str, list[str]],
    saved: list[PinnedView],
    submitted: list[PinnedView] | None = None,
) -> tuple[list[PinnedView], list[PinnedView]]:
    """Check all submitted and stored pins against the same live list permissions."""
    if not saved and not submitted:
        return [], []
    access = inbox_access(db, user)
    children = _pin_children(db, user, allowed, access)
    owner = own_work_user_id(db, user)
    session_scope = cache(reader_scope)
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)

    @cache
    def check(kind: str, value: str) -> bool:
        if kind == "feature":
            from preloop.plugins.base import get_plugin_manager

            flags = get_plugin_manager().get_enabled_features()["features"]
            if value == "abac_rules":
                return flags.get(value) is True
            if value == "roles":
                return flags.get("rbac") is True
            from preloop.models.crud import crud_account

            account = crud_account.get(db, id=user.account_id)
            return bool(
                account and account.is_active and flags.get("chat_connections", True)
            )
        if kind == "requirement":
            from preloop.api.common import get_compliance_prompts_from_config
            from preloop.config import get_settings

            return any(
                p.id == value
                for p in get_compliance_prompts_from_config(get_settings().PROMPTS_FILE)
            )
        if kind == "permission":
            return (
                user_holds_permission(db, user, value)
                and authorize(context, value).allowed
            )
        if kind == "manage":
            return tool_sets.can_manage(db, user)
        if kind == "ci":
            caps = crud_ci_administration.capabilities(db, actor=user)
            return bool(caps.available and caps.can_view)
        if kind.startswith("tool:"):
            _, state, category = kind.split(":")
            return console_pin.visible_tool(
                db, user, access, category or None, state, value
            )
        if kind in {"session_agent", "workspace", "session"}:
            return console_pin.session_filter(db, session_scope(db, user), kind, value)
        if kind == "team" and "teams" not in children.get("people", []):
            return False
        if kind == "set" and not check("permission", "view_users"):
            return False
        if kind == "tracker" and "trackers" not in children.get("flows", []):
            return False
        if kind == "model" and "models" not in children:
            return False
        if kind == "activity_agent":
            personal = "events" not in children.get("audit", [])
            return access.view_agents and console_pin.visible_reference(
                db, user, user.id if personal else owner, "agent", value
            )
        if kind == "agent" and not access.view_agents:
            return False
        if kind == "person" and "members" not in children.get("people", []):
            return False
        return console_pin.visible_reference(db, user, owner, kind, value)

    def permitted(pin: PinnedView) -> bool:
        return vars(user).get("_auth_api_key") is None and pin.allowed(
            children, access, check
        )

    if submitted and not all(map(permitted, submitted)):
        raise HTTPException(403, "This view is unavailable.")
    visible: list[PinnedView] = []
    hidden: list[PinnedView] = []
    for pin in saved:
        (visible if permitted(pin) else hidden).append(pin)
    return visible, hidden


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
    pins, _ = _partition(db, user, allowed, read_pins(scoped.get("pins")))
    return ConsolePreferences(
        pins=pins,
        pin_scope=key,
        usage_unit=unit if unit in ("tokens", "dollars") else None,
        scope=state.scope,
        revision=_revision(state, key, pins),
        impersonating=impersonating,
        new_console=state.frame.new_console if state.frame else None,
        revealed=[entry for entry in row.revealed if entry in allowed] if row else [],
        hidden=list(row.hidden or []) if row else [],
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


@router.get("/me/agent-work")
def read_agent_work(
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> ConsoleAgentWork:
    """Say what switching to Classic would end, in all of the person's accounts."""
    # A delegated switch saves nothing, and the operator must not learn of it.
    if operator is not None or user.person_id is None:
        return ConsoleAgentWork(conversations=0, changes=0)
    conversations, changes = agent_settings.count_open_work(db, user.person_id)
    return ConsoleAgentWork(conversations=conversations, changes=changes)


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
    moved = {entry for entry, hide in patch.hidden.items() if hide}
    if (set(patch.revealed) | moved) - allowed.keys():
        raise HTTPException(403, "This destination is unavailable.")
    current = preferences.get(db, user)
    enabled = current.frame and current.frame.new_console
    key = (
        view_scope(current.scope, own_work_user_id(db, user))
        if enabled or patch.new_console
        else None
    )
    visible, hidden = _partition(
        db,
        user,
        allowed,
        read_pins(current.views(key).get("pins")) if enabled else [],
        patch.pins if enabled or patch.new_console else None,
    )
    if patch.revision != _revision(current, key if enabled else None, visible):
        raise HTTPException(409, "Refresh your view and retry.")
    changes = patch.model_dump(exclude_unset=True, exclude={"revision"})
    if changes.keys() & {"pins", "usage_unit"}:
        if (
            vars(user).get("_auth_api_key") is not None
            or (current.frame and not enabled)
            or not changes.get("new_console", enabled)
        ):
            raise HTTPException(403, "Turn on the new console first.")
        changes["view_scope"] = key
        if "pins" in changes:
            # Preserve temporarily hidden entries in place. A full account
            # needs an explicit removal, never eviction of an unseen entry.
            ordered = canonical(patch.pins)
            if len(ordered) + len(hidden) > 20:
                raise HTTPException(409, "Remove a saved view before adding another.")
            if hidden:
                stored = read_pins(current.views(key).get("pins"))
                for i, pin in enumerate(stored):
                    if pin in hidden:
                        ordered.insert(i, pin)
            changes["pins"] = [pin.model_dump(exclude_none=True) for pin in ordered]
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
