"""Independently refreshable Home sections for the selected membership."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.approval_credentials import is_pairing_key
from preloop.api.auth.permissions import get_user_permissions
from preloop.api.endpoints.ai_models import listed_model_ids
from preloop.api.endpoints.console_inbox import inbox_access
from preloop.api.endpoints.console_navigation import (
    operator_id,
    permitted_children,
    reader_id,
)
from preloop.api.endpoints.console_preferences import UsageUnit, view_scope
from preloop.api.endpoints.tools import BUILTIN_TOOLS
from preloop.api.managed_credentials import is_managed_execution_credential
from preloop.api.read_checkpoint import read_checkpoint
from preloop.models import models
from preloop.models.crud import (
    briefing_activity,
    briefing_checks,
    briefing_delivery,
    briefing_inventory,
    briefing_traffic,
    console_preference,
    delivery_results,
)
from preloop.models.crud import delivery_definition as definitions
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

# PostgreSQL text cannot hold NUL, so input with it is invalid.
NO_NUL = r"^[^\x00]*$"

# Rolling windows, and the UTC calendar periods budgets are measured against.
Range = Literal["24h", "7d", "30d", "1y", "today", "this-month"]


class BriefingQuery(BaseModel):
    """The range is read in UTC. An old account's request never follows a switch."""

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

    measure: Literal["recorded", "definition"] = "recorded"
    kind: (
        Literal[
            "pull_request",
            "merge_request",
            "review",
            "artifact",
            "issue",
            "outcome",
            "session",
            "tool",
            "approval",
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
    delegated: bool = False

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
        if section in ("delivery", "definition"):
            if can("view_projects"):
                rights.add("projects")
            if can("view_issues"):
                rights.add("issues")
            if (
                not self.owner
                and not self.delegated
                and not is_managed_execution_credential(self.user)
                and can("manage_account")
            ):
                rights.add("manage_delivery")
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
                if section in ("delivery", "definition") and "tools" in rights
                else (),
                listed_models=lambda: listed_model_ids(self.db, self.user),
                cursor=query.cursor if isinstance(query, PageQuery) else None,
            )
        except StalePageError as exc:
            raise HTTPException(409, "Refresh this section.") from exc


def _context(
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> Context:
    """Admit a console sign-in whose person turned the new console on."""
    state = console_preference.get(db, user, operator)
    if not state.frame or not state.frame.new_console:
        raise HTTPException(403, "Turn on the new console first.")
    return _presented(db, user, operator, state)


def _reader(
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(reader_id),
    db: Session = Depends(get_db_session),
) -> Context:
    """Admit a paired phone too, whichever console its owner uses in a browser."""
    if is_pairing_key(getattr(user, "_auth_api_key", None)):
        return _presented(db, user, None, console_preference.get(db, user))
    return _context(user, operator, db)


def _presented(
    db: Session,
    user: models.User,
    operator: UUID | None,
    state: console_preference.Preferences,
) -> Context:
    """Apply the saved usage unit and the person's own-work scope."""
    owner = own_work_user_id(db, user)
    scoped = state.views(view_scope(state.scope, owner))
    unit: UsageUnit = "tokens" if scoped.get("usage_unit") == "tokens" else "dollars"
    return Context(db, user, state.scope, unit, owner, operator is not None)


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
        for group in plane.get("failures", []):
            _labels(group)
            for caller in group["callers"]:
                _labels(caller)
            group["callers"] = [c for c in group["callers"] if c["name"]]
    digest = result.details.get("digest", {})
    for row in (*digest.get("exceptions", ()), *digest.get("routine", ())):
        _labels(row)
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
    query: Annotated[UsageQuery, Query()], ctx: Context = Depends(_reader)
) -> BriefingSection:
    """Read metered units and separately labelled calendar budgets."""
    read = ctx.request("usage", query)
    return _response(read, briefing_traffic.usage(read, query.unit or ctx.unit))


@router.get("/gateway", response_model_exclude_unset=True)
def briefing_gateway(
    query: Annotated[BriefingQuery, Query()], ctx: Context = Depends(_reader)
) -> BriefingSection:
    """Read the authorized gateway planes and count usable personal keys."""
    read = ctx.request("gateway", query)
    return _response(read, briefing_traffic.gateway(read))


@router.get("/compliance", response_model_exclude_unset=True)
def briefing_compliance(
    query: Annotated[BriefingQuery, Query()], ctx: Context = Depends(_reader)
) -> BriefingSection:
    """Read live checks alongside selected-period findings."""
    read = ctx.request("compliance", query)
    return _response(read, briefing_checks.compliance(read))


@router.get("/activity", response_model_exclude_unset=True)
def briefing_activity_page(
    query: Annotated[ActivityQuery, Query()],
    lean: Annotated[bool, Header(alias="X-Preloop-Lean-Activity")] = False,
    ctx: Context = Depends(_reader),
    checkpoint: Callable[[], None] = Depends(read_checkpoint),
) -> BriefingSection:
    """Read a filtered histogram, record totals and folded evidence."""
    read = ctx.request("activity", query)
    try:
        return _response(
            read,
            briefing_activity.activity(
                read,
                query.kind,
                query.agent_id,
                query.filter,
                lean=lean,
                checkpoint=checkpoint,
            ),
        )
    except StalePageError as exc:
        raise HTTPException(409, "Refresh this section.") from exc
    except PermissionError as exc:
        raise HTTPException(403, "This agent is unavailable.") from exc


@router.get("/delivery", response_model_exclude_unset=True)
def briefing_delivery_page(
    query: Annotated[DeliveryQuery, Query()], ctx: Context = Depends(_reader)
) -> BriefingSection:
    """Read distinct authorized outputs and their estimated cost shares."""
    if query.outcome_id and query.kind not in (None, "outcome"):
        raise HTTPException(422, "Choose an outcome or output kind.")
    read = ctx.request("delivery", query)
    try:
        if query.measure == "definition":
            if query.outcome_id or query.kind in ("outcome", "review"):
                raise HTTPException(422, "Choose Recorded outputs for this filter.")
            result = delivery_results.results(
                read, definitions.current(read), query.kind
            )
            # Keep the recorded-output view reachable even when none of those
            # records qualifies under the account definition.
            if not result.visible:
                result.visible = briefing_delivery.has_recorded_outputs(read)
        else:
            result = briefing_delivery.delivery(read, query.kind, query.outcome_id)
        if "cost" in read.rights and not read.anchor:
            from preloop.services import pull_request_cost
            from preloop.schemas.pull_request_cost import Window

            summary = pull_request_cost.summary(
                read.db,
                read.account,
                Window(read.window.since_utc, read.window.until_utc),
                basis="merged",
            )
            metric = summary["per_pull_request"]
            show = metric["mean"] is not None and summary["sessions"] == "counted"
            result.details.update(
                per_pull_request_usd=metric["mean"] if show else None,
                per_review_usd=summary["per_review"]["mean"],
                counted=metric["counted"] if show else None,
                merged=metric["of"] if show else None,
            )
        return _response(read, result)
    except StalePageError as exc:
        raise HTTPException(409, "Refresh this section.") from exc


@router.get("/inventory", response_model_exclude_unset=True)
def briefing_inventory_counts(
    query: Annotated[BriefingQuery, Query()], ctx: Context = Depends(_reader)
) -> BriefingSection:
    """Return full authorized tab counts and the first populated tab's history."""
    read = ctx.request("inventory", query)
    return _response(read, briefing_inventory.counts(read))


@router.get("/inventory/page", response_model_exclude_unset=True)
def briefing_inventory_page(
    query: Annotated[InventoryQuery, Query()], ctx: Context = Depends(_reader)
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


class DeliveryRule(BaseModel):
    """A typed source and its opaque, server-validated selector."""

    model_config = ConfigDict(extra="forbid")
    kind: definitions.Kind
    target: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=NO_NUL
    )


class DeliveryDraft(BriefingQuery):
    """Bind edits to the exact membership and last seen revision."""

    scope: str = Field(min_length=64, max_length=64)
    revision: int = Field(ge=0)
    rules: list[DeliveryRule] = Field(min_length=1, max_length=24)


class DeliverySave(DeliveryDraft):
    """Only an explicit confirmation replaces the account definition."""

    confirm: Literal[True]


class DeliveryOptions(BriefingQuery):
    """Search one authorized source without fetching all its rows."""

    kind: definitions.Kind
    search: str = Field(default="", max_length=100, pattern=NO_NUL)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)


def _definition_response(
    read: Read,
    state: definitions.Definition,
    saved: definitions.Definition | None = None,
) -> dict[str, Any]:
    """Never include private selector values in a projected definition."""
    if "flows" not in read.rights and "manage_delivery" not in read.rights:
        raise HTTPException(403, "Ask an account manager for access.")
    result = delivery_results.results(read, state)
    for rule in state.rules:
        if rule.get("label"):
            label = {"name": rule["label"]}
            _labels(label)
            rule["label"] = label["name"] or "Restricted name"
    return {
        **vars(state),
        "scope": read.scope,
        "result": _response(read, result),
        "saved_total": delivery_results.results(read, saved).headline
        if saved
        else result.headline,
    }


@router.get("/delivery/definition")
def delivery_definition(
    query: Annotated[BriefingQuery, Query()], ctx: Context = Depends(_context)
) -> dict[str, Any]:
    """Read account rules and a scoped sample without running a report."""
    read = ctx.request("definition", query)
    return _definition_response(read, definitions.current(read))


def _delivery_review(ctx: Context, draft: DeliveryDraft, save: bool) -> dict[str, Any]:
    read = ctx.request(
        "definition", BriefingQuery(scope=draft.scope, range=draft.range)
    )
    try:
        original, state = definitions.review(
            read, draft.revision, [rule.model_dump() for rule in draft.rules], save=save
        )
    except PermissionError as exc:
        raise HTTPException(403, "An account manager can edit delivery.") from exc
    except StalePageError as exc:
        raise HTTPException(
            409, "Delivery changed. Reload the current definition."
        ) from exc
    except ValueError as exc:
        raise HTTPException(422, "Choose distinct, available sources.") from exc
    return _definition_response(read, state, None if save else original)


@router.post("/delivery/preview")
def preview_delivery(
    draft: DeliveryDraft, ctx: Context = Depends(_context)
) -> dict[str, Any]:
    """Compare saved and proposed rules in the same time window."""
    return _delivery_review(ctx, draft, False)


@router.put("/delivery/definition")
def save_delivery(
    draft: DeliverySave, ctx: Context = Depends(_context)
) -> dict[str, Any]:
    """Change Home for this account without scheduling or sending a report."""
    return _delivery_review(ctx, draft, True)


def _options(ctx: Context, query: DeliveryOptions, count: bool) -> Any:
    read = ctx.request("definition", query)
    try:
        return definitions.options(
            read, query.kind, query.search.strip(), query.offset, count=count
        )
    except PermissionError as exc:
        raise HTTPException(403, "This source is unavailable.") from exc


@router.get("/delivery/options")
def delivery_options(
    query: Annotated[DeliveryOptions, Query()], ctx: Context = Depends(_context)
) -> dict[str, Any]:
    """Read one bounded page of authorized labels."""
    rows = _options(ctx, query, False)
    items = []
    for row in rows:
        label = {"name": row["label"]}
        _labels(label)
        items.append(
            {"target": row["target"], "label": label["name"] or "Restricted name"}
        )
    return {"scope": ctx.scope, "items": items}


@router.get("/delivery/options/count")
def count_delivery_options(
    query: Annotated[DeliveryOptions, Query()], ctx: Context = Depends(_context)
) -> dict[str, Any]:
    """Count the same authorized choices independently."""
    return {"scope": ctx.scope, "total": _options(ctx, query, True)}
