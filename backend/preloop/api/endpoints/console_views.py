"""Closed vocabulary for personal saved views. Clients derive names and routes."""

import re
from collections.abc import Callable
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from preloop.api.endpoints.console_inbox import HistoryStatus, Kind, Range
from preloop.api.endpoints.console_pin_options import DEFAULTS, OPTIONS
from preloop.models.crud.console_inbox import InboxAccess

Destination = Literal[
    "briefing",
    "inbox",
    "map",
    "agents",
    "flows",
    "runs",
    "models",
    "tools",
    "people",
    "devices",
    "sessions",
    "spend",
    "reports",
    "audit",
    "rules",
    "runners",
    "trackers",
    "extensions",
    "proposals",
    "roles",
    "chat",
    "subscriptions",
    "keys",
    "webhooks",
    "workers",
]
RULE_PANELS = ("tools-seen", "files", "sensitive-data", "access-rules")
TABS = {
    "briefing": ("activity", "delivery", "inventory"),
    "trackers": (
        "trackers",
        "projects",
        "issues",
        "pulls",
        "similar",
        "requirements",
        "dependencies",
    ),
    "people": ("members", "teams", "invitations", "grants"),
    "reports": ("delivery", "weekly", "compliance", "inventory"),
    "tools": ("tools", "sets", "native"),
    "rules": ("rules", "workflows", *RULE_PANELS),
    "audit": ("events", "records", "artifacts"),
    "agents": ("agents", "connections", "ci"),
    "models": ("models", "providers"),
    "spend": ("spend", "gateway", "budgets"),
}
MAP_SOURCES = {
    "person": "people",
    "agent": "agents",
    "discovered": "agents",
    "device": "devices",
    "expected": "devices",
    "server": "tools",
    "rule": "rules",
    "model": "models",
    "flow": "flows",
}
ReferenceCheck = Callable[[str, str], bool]


def _choice(value: str, vocabulary: str) -> str:
    """Canonicalize unordered sets without disturbing multi-column sorting."""
    choices = vocabulary.split()
    mode = choices[0]
    values = value.split(",") if mode in ("*", "+") else [value]
    if len(values) > 20 or not value or len(value) > 800:
        raise ValueError("Invalid selection.")
    for item in values:
        if mode == "score":
            if not re.fullmatch(r"0(?:\.[0-9]{1,3})?|1(?:\.0{1,3})?", item):
                raise ValueError("Invalid similarity.")
            return str(float(item)).removesuffix(".0")
        elif mode == "requirement":
            if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", item):
                raise ValueError("Invalid requirement.")
        elif mode == "minutes":
            if not re.fullmatch("[1-9][0-9]{0,6}", item) or int(item) > 5256000:
                raise ValueError("Invalid relative range.")
        elif item in choices and not item.startswith(("@", "*", "+")):
            continue
        elif choices[-1].startswith("@"):
            if str(UUID(item)) != item:
                raise ValueError("Invalid reference.")
        else:
            raise ValueError("Unknown selection.")
    if mode == "+" and len({v.removeprefix("-") for v in values}) != len(values):
        raise ValueError("Duplicate sort.")
    return ",".join(sorted(set(values))) if mode == "*" else value


class ViewFilters(BaseModel):
    """Structured selections only. Never persist search text, cursors or rows."""

    model_config = ConfigDict(extra="forbid")
    state: str | None = Field(default=None, max_length=24)
    kind: Kind | None = None
    range: Range | None = None
    status: HistoryStatus | None = None
    tool: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_.:-]{1,255}$")
    options: dict[str, str] = Field(default_factory=dict, max_length=16)


Children = dict[str, list[str]]


class PinnedView(BaseModel):
    """A restorable selection on one canonical list."""

    model_config = ConfigDict(extra="forbid")
    list: Destination
    filters: ViewFilters
    tab: str | None = Field(default=None, max_length=24)
    sort: str | None = Field(default=None, max_length=24)
    direction: Literal["asc", "desc"] | None = None

    @property
    def page(self) -> str:
        """Resolve a subtab without accepting a client-supplied path."""
        if self.list == "briefing":
            return "objects" if self.tab == "inventory" else self.tab or "activity"
        tabs = TABS.get(self.list)
        return self.tab if tabs and self.tab and self.tab != tabs[0] else self.list

    @model_validator(mode="after")
    def check_selection(self) -> Self:
        """Reject unknown combinations in full, including obsolete stored filters."""
        f = self.filters
        if self.list == "inbox":
            f.state = f.state if f.state is not None else "waiting"
            f.range = f.range or "30d"
            if (
                f.state not in ("waiting", "problems", "decided")
                or (f.state == "problems" and f.kind)
                or self.tab is not None
                or self.sort is not None
                or self.direction
                or f.options
                or (
                    (f.status or f.tool)
                    and (
                        f.state != "decided"
                        or f.kind not in (None, "approvals", "questions")
                    )
                )
            ):
                raise ValueError("Unsupported Inbox filters.")
            return self
        if f.kind or f.status or f.tool or (self.direction and self.sort is None):
            raise ValueError("Unsupported selection.")
        # Read earlier scoped descriptors only where the current list can
        # reproduce their exact meaning.
        if self.list == "sessions" and self.tab in (
            "live",
            "idle",
            "can-continue",
            "all",
        ):
            if self.tab != "all":
                if self.tab == "can-continue":
                    f.options["can_continue"] = "true"
                elif f.state is not None and f.state != self.tab:
                    raise ValueError("Conflicting session state.")
                else:
                    f.state = self.tab
            self.tab = None
        tabs = TABS.get(self.list)
        if self.tab is not None and (not tabs or self.tab not in tabs):
            raise ValueError("Unsupported view tab.")
        if tabs and not self.tab:
            self.tab = tabs[0]
        page = self.page
        options = dict(f.options)

        def put(key: str, value: str) -> None:
            if key in options:
                raise ValueError("Conflicting selections.")
            options[key] = value

        if f.state is not None:
            key = {"flows": "status", "runs": "status", "tools": "mcp_status"}.get(
                page, "state"
            )
            value = f.state
            if page == "sessions":
                if value == "active":
                    value = "live"
                if value == "continuable":
                    key, value = "can_continue", "true"
            if page == "rules":
                value = {"enabled": "on", "disabled": "off"}.get(value, value)
            if page == "devices" and value in ("online", "offline"):
                key = "runner"
            if page == "models" and value == "unpriced":
                key, value = "unpriced", "true"
            if page == "extensions" and value == "changed":
                value = "content_changed"
            put(key, value)
        if f.range:
            ranges = {"24h": "day", "7d": "week", "30d": "month", "1y": "year"}
            if page == "flows":
                put("range", ranges[f.range])
            elif page == "sessions":
                put(
                    "relative_minutes",
                    {"24h": "1440", "7d": "10080", "30d": "43200", "1y": "525600"}[
                        f.range
                    ],
                )
            elif page == "map":
                put("window", f.range)
            elif page in ("models", "providers"):
                put(
                    "range",
                    {
                        "24h": "last-24h",
                        "7d": "last-7",
                        "30d": "last-30",
                        "1y": "last-365",
                    }[f.range],
                )
            elif page == "reports" and f.range in ("30d", "1y"):
                put("days", "30" if f.range == "30d" else "365")
            elif "range" in OPTIONS[page] or f.range != "30d":
                put("range", f.range)
        if self.sort is not None:
            desc = self.direction == "desc" or (
                not self.direction and self.sort != "name"
            )
            sort = {
                "last-active": "seen",
                "last-run": "last_run",
                "start_time": "started",
                "failures": "failed",
                "spend": "cost",
            }.get(self.sort, self.sort)
            if page == "sessions" and desc:
                put(
                    "sort",
                    {"last_activity_at": "last_activity", "started_at": "started"}.get(
                        sort, sort
                    ),
                )
            elif page == "tools":
                put("mcp_sort", ("-" if desc else "") + sort)
            elif page == "people" and sort == "name":
                if desc:
                    put("descending", "true")
            else:
                put("sort", ("-" if desc else "") + sort)
        if page == "extensions":
            if "source" in options:
                put("source_kind", options.pop("source"))
            if options.get("state") == "needs_decision":
                options["state"] = "waiting"
        rules = OPTIONS[page]
        options = {**DEFAULTS.get(page, {}), **options}
        if options.keys() - rules.keys():
            raise ValueError("Unsupported view selection.")
        if page == "devices":
            if options.get("view") == "canvas":
                if options.keys() != {"window", "view", "idle"}:
                    raise ValueError("Incomplete map view.")
            elif "window" in options or "idle" in options:
                raise ValueError("Map options require the map view.")
        if page == "objects" and not {"tab", "sort", "direction"} <= options.keys():
            raise ValueError("Incomplete inventory view.")
        if page == "delivery":
            kind = options.get("kind")
            defined = options.get("measure") == "definition"
            if (
                (kind and "outcome_id" in options)
                or (
                    defined
                    and (kind in ("review", "outcome") or "outcome_id" in options)
                )
                or (not defined and kind in ("tool", "approval", "session"))
            ):
                raise ValueError("Conflicting output filters.")
        if page in {"projects", "issues", "pulls"} and "tracker" not in options:
            raise ValueError("Missing tracker.")
        if page in {"issues", "pulls"} and "project" not in options:
            raise ValueError("Missing project.")
        if (
            page in {"similar", "requirements", "dependencies"}
            and "projects" not in options
        ):
            raise ValueError("Missing projects.")
        if page == "requirements" and "prompt" not in options:
            raise ValueError("Missing requirement.")
        if "subject_id" in options and options.get("subject_type") not in {
            "managed_agent",
            "user",
            "team",
            "ai_model",
        }:
            raise ValueError("Unsupported budget subject.")
        if page == "tools":
            tools = options.get("scope") == "all"
            order = options.get("mcp_sort", "name").removeprefix("-")
            if (
                tools
                and (
                    order not in {"name", "coverage", "server"}
                    or "state" in options
                    or "mode" in options
                )
            ) or (not tools and order in {"coverage", "server"}):
                raise ValueError("Invalid server filter.")
        self.filters = ViewFilters(
            options={k: _choice(options[k], rules[k]) for k in sorted(options)}
        )
        self.sort = self.direction = None
        return self

    def _briefing_allowed(self, children: Children, access: InboxAccess) -> bool:
        """Match the Briefing reader's source rights, including personal events."""
        from preloop.models.crud.briefing_inventory import allowed_sorts

        options = self.filters.options
        rights = {key for key, tabs in children.items() if key in tabs}
        if "members" in children.get("people", []):
            rights.add("people")
        if "events" in children.get("audit", []):
            rights.add("audit")
        if "spend" in rights:
            rights.add("cost")
        kind = options.get("kind")
        if self.page == "objects":
            tab = options["tab"]
            return tab in rights and options["sort"] in allowed_sorts(rights, tab)
        if self.page == "delivery":
            if kind == "outcome" or "outcome_id" in options:
                return "audit" in rights
            if kind == "tool":
                return "audit" in rights and "tools" in rights
            if kind == "approval":
                return access.view_approvals
            if kind == "session":
                return "sessions" in rights and "agents" in rights
            if kind == "artifact":
                return "sessions" in rights
            return bool(rights & {"sessions", "flows"})
        if "agent_id" in options and "agents" not in rights:
            return False
        if kind == "approval":
            return access.view_approvals or access.view_owner_consent
        if kind == "session":
            return "sessions" in rights
        if kind == "run":
            return "flows" in rights
        return True

    def allowed(
        self, children: Children, access: InboxAccess, check: ReferenceCheck
    ) -> bool:
        """Match destination, subtab, source and financial permissions."""
        f, page = self.filters, self.page
        if page == "inbox":
            if "inbox" not in children:
                return False
            if f.tool or f.status or f.kind in ("approvals", "questions"):
                return (
                    "approvals" in children["inbox"]
                    and access.view_approvals
                    or (
                        not access.view_approvals
                        and access.private_approvals
                        and access.view_owner_consent
                        and check(f"tool:{f.state}:{f.kind or ''}", "")
                    )
                ) and (not f.tool or check(f"tool:{f.state}:{f.kind or ''}", f.tool))
            return {
                None: True,
                "access": f.state in children.get("access", []),
                "discoveries": access.manage_agents,
                "steps": True,
                "assignments": True,
                "failures": (
                    access.view_agents
                    and (access.manage_agents or access.manage_own_agents)
                )
                or (access.view_flows and "runs" in children)
                or (access.view_cost and "spend" in children)
                or access.view_policies
                or access.view_mcp_findings,
                "limits": access.view_cost and "spend" in children,
            }.get(f.kind, False)
        options = f.options
        if (
            any(
                col.lstrip("-")
                in {
                    "cost",
                    "tokens",
                    "tokens-in",
                    "tokens-out",
                    "tokens-cached",
                    "spend",
                }
                for col in options.get("sort", "").split(",")
            )
            and "spend" not in children
        ):
            return False
        if page in {"roles", "chat"} and not check("feature", page):
            return False
        if page == "extensions" and (
            not access.view_agents
            or ("person_id" in options and not check("permission", "view_users"))
        ):
            return False
        if page == "access-rules" and not check("feature", "abac_rules"):
            return False
        if (page == "webhooks" or page in RULE_PANELS) and not access.view_policies:
            return False
        if page in {"issues", "similar", "requirements", "dependencies"} and not check(
            "permission", "view_issues"
        ):
            return False
        if page == "weekly" and (
            (
                options.get("kind") == "violation"
                or options.get("category") == "unused_tools"
            )
            and not access.view_policies
            or (
                options.get("kind") == "inefficiency"
                or options.get("category") == "spend_outlier"
            )
            and not access.view_cost
        ):
            return False
        if page == "devices" and "inventory" in options and not access.view_agents:
            return False
        if page == "map":
            # A tracker-only Flows entry and a teams-only People entry do
            # not grant access to Flow or Person nodes.
            sources = {key for key, tabs in children.items() if key in tabs}
            if "members" in children.get("people", []):
                sources.add("people")
            source = MAP_SOURCES.get(options.get("kind", ""))
            if source and source not in sources:
                return False
            if "person" in options and "people" not in sources:
                return False
            if (
                options.get("evidence") == "observed"
                and not {"agents", "tools"} <= sources
            ):
                return False
        if page == "ci" or (
            page == "connections"
            and (
                options.get("kind") == "ci"
                or options.get("state") in {"retired", "no_key", "paused"}
            )
        ):
            if not check("ci", ""):
                return False
        if page in {"sets", "grants"} and not check("manage", ""):
            return False
        if page == "rules" and "tools" not in children:
            return False
        if page == "compliance" and not access.view_policies:
            return False
        if page == "invitations" and "members" not in children.get("people", []):
            return False
        if page == "tools" and "mcp_workflow" in options and not access.view_approvals:
            return False
        if page == "tools" and not check("permission", "view_mcp_servers"):
            return False
        if (
            page == "tools"
            and ("mcp_rule" in options or "mcp_workflow" in options)
            and not access.view_policies
        ):
            return False
        entry, child = {
            "map": ("home", "map"),
            "workers": ("sessions", "sessions"),
            "webhooks": ("settings", "personal"),
            "chat": ("settings", "personal"),
            "subscriptions": ("spend", "spend"),
            "roles": ("people", "members"),
            "inventory": ("reports", "compliance"),
            "sets": ("tools", "tools"),
            "native": ("tools", "tools"),
            "workflows": ("inbox", "approvals"),
            "keys": ("settings", "personal"),
            "runners": ("flows", "runners"),
            "trackers": ("flows", "trackers"),
            "proposals": ("flows", "flows"),
            "extensions": ("agents", "agents"),
            "providers": ("models", "models"),
            "gateway": ("spend", "spend"),
            "budgets": ("spend", "spend"),
            "connections": ("agents", "agents"),
            "ci": ("agents", "agents"),
        }.get(page, (self.list, self.tab or self.list))
        if self.list == "briefing":
            entry, child = "home", "briefing"
            if not self._briefing_allowed(children, access):
                return False
        if page in RULE_PANELS:
            entry, child = "rules", "rules"
        if self.list == "trackers":
            entry, child = "flows", "trackers"
        if child not in children.get(entry, []):
            return False
        if page == "requirements" and not check("requirement", options["prompt"]):
            return False
        for key, value in options.items():
            rule = OPTIONS[page][key].split()[-1]
            if key == "subject_id":
                subject = {
                    "user": "person",
                    "managed_agent": "agent",
                    "ai_model": "model",
                    "team": "team",
                }[options["subject_type"]]
                if not check(subject, value):
                    return False
            elif key == "project":
                if not check("project:" + options["tracker"], value):
                    return False
            elif rule.startswith("@"):
                for item in value.split(","):
                    if item not in OPTIONS[page][key].split() and not check(
                        rule[1:], item
                    ):
                        return False
        return True


def canonical(pins: list[PinnedView]) -> list[PinnedView]:
    """The last pin wins, in the order the caller chose."""
    unique: dict[str, PinnedView] = {}
    for pin in pins:
        key = pin.model_dump_json()
        unique.pop(key, None)
        unique[key] = pin
    return list(unique.values())


def read_pins(raw: Any) -> list[PinnedView]:
    """Revalidate stored JSON in full before checking any references."""
    if not isinstance(raw, list):
        return []
    selected: list[PinnedView] = []
    for item in raw[-20:]:
        try:
            selected.append(PinnedView.model_validate(item))
        except ValidationError:
            continue
    return canonical(selected)
