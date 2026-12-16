"""Independently refreshable Home sections for the selected membership."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.permissions import get_user_permissions
from preloop.api.endpoints.console_inbox import Range, inbox_access
from preloop.api.endpoints.console_navigation import operator_id, permitted_children
from preloop.api.endpoints.console_preferences import UsageUnit, view_scope
from preloop.api.endpoints.tools import BUILTIN_TOOLS
from preloop.models import models
from preloop.models.crud import (
    briefing_activity,
    briefing_checks,
    briefing_delivery,
    briefing_inventory,
    briefing_traffic,
    console_preference,
)
from preloop.models.crud.console_briefing import Read, Result, StalePageError
from preloop.models.crud.overview_pulse import aware
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.plugins.base import get_plugin_manager
from preloop.services.member_scope import own_work_user_id
from preloop.services.session_search_index import redact_artifact_text
from preloop.tools.native_defs import NATIVE_TOOLS
from preloop.utils.permissions import members_have_full_access

router = APIRouter(prefix="/briefing")
DEFAULT_TOOLS = tuple(
    (source, tool["name"])
    for source, catalogue in (("builtin", BUILTIN_TOOLS), ("agent", NATIVE_TOOLS))
    for tool in catalogue
    if tool.get("default_enabled", True)
)


class BriefingQuery(BaseModel):
    """The range is rolling UTC. An old account's request can never follow a switch."""

    model_config = ConfigDict(extra="forbid")
    range: Range = "30d"
    scope: str | None = Field(default=None, min_length=64, max_length=64)


class UsageQuery(BriefingQuery):
    """An explicit preview never changes a saved choice."""

    unit: UsageUnit | None = None


class PageQuery(BriefingQuery):
    """A continuation freezes the window while reading."""

    cursor: str | None = Field(default=None, min_length=1, max_length=512)
    limit: int = Field(default=6, ge=1, le=50)


class ActivityQuery(PageQuery):
    """Filters apply to both the chart and the case stream."""

    kind: Literal["tool", "approval", "session", "run", "audit"] | None = None
    filter: Literal["all", "errors", "work"] = "all"
    agent_id: UUID | None = None


class DeliveryQuery(PageQuery):
    """Filter by built-in output kind or an enabled outcome definition."""

    kind: (
        Literal[
            "pull_request", "merge_request", "review", "artifact", "issue", "outcome"
        ]
        | None
    ) = None
    outcome_id: UUID | None = None


class InventoryQuery(PageQuery):
    """Use the sort choices advertised by the authorized counts read."""

    tab: Literal["agents", "flows", "models", "tools", "people", "devices"]
    sort: (
        Literal[
            "name",
            "last-active",
            "requests",
            "spend",
            "last-run",
            "runs",
            "failures",
            "calls",
            "last-login",
            "last-seen",
            "agents",
        ]
        | None
    ) = None
    direction: Literal["asc", "desc"] | None = None


class BriefingSection(BaseModel):
    """A headline and its bounded evidence. Gaps in a series are null."""

    section: str
    scope: str
    range: Range
    since: datetime
    until: datetime
    prior_since: datetime
    prior_until: datetime
    as_of: datetime
    buckets: list[datetime]
    visible: bool
    unit: str
    headline: int | float | None
    prior: int | float | None
    series: list[int | float | None] | None = None
    coverage: dict[str, Any]
    details: dict[str, Any]
    items: list[dict[str, Any]]
    next_cursor: str | None


@dataclass
class Context:
    """Authenticated membership and its saved presentation, read once per call."""

    db: Session
    user: models.User
    scope: str
    unit: UsageUnit
    owner: UUID | None

    def request(self, section: str, query: BriefingQuery) -> Read:
        """Resolve source permissions independently from navigation visibility."""
        if query.scope and query.scope != self.scope:
            raise HTTPException(409, "The active account changed.")
        allowed = permitted_children(self.db, self.user)
        access = inbox_access(self.db, self.user)
        permissions = (
            None
            if members_have_full_access()
            else set(get_user_permissions(self.user, self.db))
        )
        ctx = AuthorizationContext(
            db=self.db, user=self.user, account_id=self.user.account_id
        )

        def can(action: str) -> bool:
            return (permissions is None or action in permissions) and authorize(
                ctx, action
            ).allowed

        rights = {
            name
            for name, group, child in (
                ("audit", "audit", "events"),
                ("flows", "flows", "flows"),
                ("cost", "spend", "spend"),
                ("agents", "agents", "agents"),
                ("models", "models", "models"),
                ("sessions", "sessions", "sessions"),
                ("people", "people", "members"),
                ("devices", "devices", "devices"),
            )
            if child in allowed.get(group, [])
        }
        if access.view_policies:
            rights.add("policies")
        if "tools" in allowed and can("view_tools"):
            rights.add("tools")
        if (
            section == "compliance"
            and "flows" in rights
            and get_plugin_manager()
            .get_enabled_features()["features"]
            .get("runner_requirement_policy")
            and can("view_users")
        ):
            rights.add("runner_policy")
        try:
            return Read(
                self.db,
                self.user,
                self.scope,
                self.user.id
                if section == "activity" and "audit" not in rights
                else self.owner,
                rights,
                access,
                query.range,
                datetime.now(UTC),
                limit=query.limit if isinstance(query, PageQuery) else 6,
                filters={
                    "section": section,
                    **query.model_dump(exclude={"cursor", "scope", "limit"}),
                },
                tools=DEFAULT_TOOLS
                if section == "inventory" and "tools" in rights
                else (),
                cursor=query.cursor if isinstance(query, PageQuery) else None,
            )
        except StalePageError as exc:
            raise HTTPException(409, "Refresh this section.") from exc


def _context(
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> Context:
    state = console_preference.get(db, user, operator)
    if not state.frame or not state.frame.new_console:
        raise HTTPException(403, "Turn on the new console first.")
    owner = own_work_user_id(db, user)
    scoped = state.views(view_scope(state.scope, owner))
    unit: UsageUnit = "tokens" if scoped.get("usage_unit") == "tokens" else "dollars"
    return Context(db, user, state.scope, unit, owner)


def _labels(row: dict[str, Any]) -> None:
    """Keep arbitrary URLs, addresses and credential-looking labels off Home."""
    for key in (
        "name",
        "agent_name",
        "actor_name",
        "object_name",
        "subject",
        "model",
        "provider",
        "server",
        "role",
        "runner",
        "state",
        "status",
    ):
        value = row.get(key)
        if isinstance(value, str):
            if (
                "://" in value
                or value.lstrip()
                .lower()
                .startswith(("//", "/", "data:", "javascript:", "mailto:"))
                or (key == "object_name" and re.fullmatch(r"[a-fA-F0-9-]{32,}", value))
                or (
                    (
                        key == "object_name"
                        or (
                            key == "subject" and row.get("kind") in ("tool", "approval")
                        )
                    )
                    and not re.fullmatch(r"[a-zA-Z0-9._:-]{1,256}", value)
                )
                or (
                    key == "subject"
                    and "last_run" in row
                    and not re.fullmatch(r"[\w./-]*[#!]\d+", value)
                )
                or (
                    key in ("status", "state")
                    and not re.fullmatch(r"[a-zA-Z_ -]{1,48}", value)
                )
            ):
                row[key] = None
            else:
                row[key] = redact_artifact_text(value)[0]


def _response(read: Read, result: Result) -> BriefingSection:
    """Omit misleading trends and preserve exact bucket boundaries."""
    for row in result.items:
        _labels(row)
    for plane in result.details.get("planes", {}).values():
        for limit in plane.get("limits", []):
            _labels(limit)
    data = vars(result).copy()
    if sum(value is not None for value in (result.series or [])) < 2:
        del data["series"]
    return BriefingSection(
        section=read.filters["section"],
        scope=read.scope,
        range=cast(Range, read.period),
        since=read.window.since_utc,
        until=read.window.until_utc,
        prior_since=read.previous.since_utc,
        prior_until=read.previous.until_utc,
        as_of=read.now,
        buckets=[aware(max(t, read.window.since)) for t in read.window.starts],
        **data,
    )


@router.get("/usage", response_model_exclude_unset=True)
def briefing_usage(
    query: Annotated[UsageQuery, Query()], ctx: Context = Depends(_context)
) -> BriefingSection:
    """Read metered units and separately labelled calendar budgets."""
    read = ctx.request("usage", query)
    return _response(read, briefing_traffic.usage(read, query.unit or ctx.unit))


@router.get("/gateway", response_model_exclude_unset=True)
def briefing_gateway(
    query: Annotated[BriefingQuery, Query()], ctx: Context = Depends(_context)
) -> BriefingSection:
    """Read the authorized gateway planes and count usable personal keys."""
    read = ctx.request("gateway", query)
    return _response(read, briefing_traffic.gateway(read))


@router.get("/compliance", response_model_exclude_unset=True)
def briefing_compliance(
    query: Annotated[BriefingQuery, Query()], ctx: Context = Depends(_context)
) -> BriefingSection:
    """Read live checks alongside selected-period findings."""
    read = ctx.request("compliance", query)
    return _response(read, briefing_checks.compliance(read))


@router.get("/activity", response_model_exclude_unset=True)
def briefing_activity_page(
    query: Annotated[ActivityQuery, Query()], ctx: Context = Depends(_context)
) -> BriefingSection:
    """Read a filtered histogram, record totals and folded evidence."""
    read = ctx.request("activity", query)
    try:
        return _response(
            read,
            briefing_activity.activity(read, query.kind, query.agent_id, query.filter),
        )
    except StalePageError as exc:
        raise HTTPException(409, "Refresh this section.") from exc
    except PermissionError as exc:
        raise HTTPException(403, "This agent is unavailable.") from exc


@router.get("/delivery", response_model_exclude_unset=True)
def briefing_delivery_page(
    query: Annotated[DeliveryQuery, Query()], ctx: Context = Depends(_context)
) -> BriefingSection:
    """Read distinct authorized outputs and their estimated cost shares."""
    if query.outcome_id and query.kind not in (None, "outcome"):
        raise HTTPException(422, "Choose an outcome or output kind.")
    read = ctx.request("delivery", query)
    try:
        return _response(
            read, briefing_delivery.delivery(read, query.kind, query.outcome_id)
        )
    except StalePageError as exc:
        raise HTTPException(409, "Refresh this section.") from exc


@router.get("/inventory", response_model_exclude_unset=True)
def briefing_inventory_counts(
    query: Annotated[BriefingQuery, Query()], ctx: Context = Depends(_context)
) -> BriefingSection:
    """Return full authorized tab counts and the first populated tab's history."""
    read = ctx.request("inventory", query)
    return _response(read, briefing_inventory.counts(read))


@router.get("/inventory/page", response_model_exclude_unset=True)
def briefing_inventory_page(
    query: Annotated[InventoryQuery, Query()], ctx: Context = Depends(_context)
) -> BriefingSection:
    """Fetch one sorted inventory page without recounting any tab."""
    read = ctx.request("inventory", query)
    try:
        return _response(
            read, briefing_inventory.page(read, query.tab, query.sort, query.direction)
        )
    except StalePageError as exc:
        raise HTTPException(409, "Refresh this section.") from exc
    except PermissionError as exc:
        raise HTTPException(403, "This tab is unavailable.") from exc
    except ValueError as exc:
        raise HTTPException(422, "Unavailable sort.") from exc
