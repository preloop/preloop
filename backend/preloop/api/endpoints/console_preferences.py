"""Authenticated, revisioned console state for the current person."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_map
from preloop.api.endpoints.console_navigation import operator_id, permitted_children
from preloop.models import models
from preloop.models.crud import console_preference as preferences
from preloop.models.db.session import get_db_session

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


def _response(
    state: preferences.Preferences, impersonating: bool, allowed: dict[str, list[str]]
) -> ConsolePreferences:
    """Mask lost access without erasing any previous reveal."""
    row = state.account
    return ConsolePreferences(
        scope=state.scope,
        revision=state.revision,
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
        if row and (row.revealed or row.home_tab == "map")
        else {}
    )
    return _response(state, operator is not None, allowed)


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
    if patch.home_tab == "map" and not (
        console_map.MAP_HOME_ELIGIBLE and "map" in allowed.get("home", [])
    ):
        raise HTTPException(409, "Map cannot be your Home yet.")
    try:
        state = preferences.update(
            db,
            user,
            revision=patch.revision,
            changes=patch.model_dump(exclude_unset=True, exclude={"revision"}),
        )
    except preferences.StalePreferenceError as exc:
        raise HTTPException(409, "Refresh your view and retry.") from exc
    return _response(state, False, allowed)
