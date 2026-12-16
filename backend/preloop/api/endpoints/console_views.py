"""Closed vocabulary for personal saved views. Clients derive names and routes."""

from collections.abc import Mapping, Sequence
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from preloop.api.endpoints.console_inbox import HistoryStatus, Kind, Range
from preloop.models.crud.console_inbox import InboxAccess

Destination = Literal[
    "inbox",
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
]
STATES = {
    "inbox": {"waiting", "decided"},
    "agents": {"active", "suspended", "decommissioned"},
    "flows": {"enabled", "paused", "draft", "retired", "failing", "scheduled"},
    "runs": {
        "failed",
        "running",
        "succeeded",
        "pending",
        "cancelled",
        "queued",
        "paused",
        "timeout",
    },
    "runners": {"online", "offline", "retired"},
    "sessions": {"live", "idle", "ended", "active", "continuable"},
    "people": {"active", "inactive", "pending"},
    "models": {"priced", "unpriced"},
    "tools": {"enabled", "disabled", "held", "refused", "allowed"},
    "rules": {"enabled", "disabled"},
    "devices": {"online", "offline", "missing", "reported"},
    "extensions": {"approved", "unapproved", "unknown", "changed"},
    "trackers": {"connected", "failed"},
    "spend": {"allowed", "failed", "rate_limited", "unpriced"},
    "audit": {"allowed", "denied", "failed", "held"},
}
TABS = {
    "people": {"members", "teams", "invitations", "grants"},
    "reports": {"delivery", "weekly", "compliance"},
    "audit": {"events", "records", "artifacts"},
    "spend": {"spend", "models", "agents", "flows", "keys"},
    "agents": {"agents", "connections"},
    "sessions": {"live", "idle", "can-continue", "all"},
}
SORTS = {
    "agents": {"last-active", "requests", "spend", "name"},
    "flows": {"last-run", "runs", "spend", "failures", "name"},
    "runs": {"start_time", "end_time", "status", "duration", "tokens", "cost"},
    "models": {"spend", "requests", "name"},
    "tools": {"calls", "failures", "name"},
    "people": {"last-login", "spend", "name"},
    "devices": {"last-seen", "agents", "name"},
    "sessions": {"last_activity_at", "started_at", "tokens", "cost"},
    "spend": {"spend", "requests", "tokens"},
    "audit": {"newest", "oldest"},
    "runners": {"name", "last-seen"},
    "trackers": {"name"},
    "extensions": {"name", "last-seen"},
    "rules": {"name", "priority"},
}


class ViewFilters(BaseModel):
    """Structured selections only. Never persist search text, cursors or rows."""

    model_config = ConfigDict(extra="forbid")
    state: str | None = Field(default=None, max_length=24)
    kind: Kind | None = None
    range: Range = "30d"
    status: HistoryStatus | None = None
    tool: str | None = Field(default=None, min_length=1, max_length=255)


class PinnedView(BaseModel):
    """A restorable selection on one canonical list."""

    model_config = ConfigDict(extra="forbid")
    list: Destination
    filters: ViewFilters
    tab: str | None = Field(default=None, max_length=24)
    sort: str | None = Field(default=None, max_length=24)
    direction: Literal["asc", "desc"] | None = None

    @model_validator(mode="after")
    def check_selection(self) -> Self:
        """Reject unknown combinations in full, including obsolete stored filters."""
        if self.list == "inbox" and self.filters.state is None:
            self.filters.state = "waiting"
        if (self.filters.status is not None or self.filters.tool is not None) and (
            self.list != "inbox"
            or self.filters.state != "decided"
            or self.filters.kind not in (None, "approvals", "questions")
        ):
            raise ValueError("These filters require approval or question history.")
        if self.tab is None and self.list in ("audit", "reports", "people"):
            self.tab = {"audit": "events", "reports": "delivery", "people": "members"}[
                self.list
            ]
        if (
            self.filters.state is not None
            and self.filters.state not in STATES.get(self.list, set())
            or self.filters.kind is not None
            and self.list != "inbox"
            or self.tab is not None
            and self.tab not in TABS.get(self.list, set())
            or self.sort is not None
            and self.sort not in SORTS.get(self.list, set())
            or self.direction is not None
            and self.sort is None
        ):
            raise ValueError("Unsupported view selection.")
        if self.sort and not self.direction:
            self.direction = "asc" if self.sort == "name" else "desc"
        return self

    def allowed(
        self, children: Mapping[str, Sequence[str]], access: InboxAccess
    ) -> bool:
        """Match destination, subtab, source and financial permissions."""
        if self.list == "inbox":
            if "inbox" not in children:
                return False
            if self.filters.tool is not None or self.filters.status is not None:
                return "approvals" in children["inbox"] and access.view_approvals
            return {
                None: True,
                "approvals": "approvals" in children["inbox"] and access.view_approvals,
                "questions": access.view_approvals and "approvals" in children["inbox"],
                "access": self.filters.state in children.get("access", []),
                "discoveries": access.manage_agents,
                "assignments": True,
                "failures": (
                    access.view_agents
                    and (access.manage_agents or access.manage_own_agents)
                )
                or (access.view_flows and "runs" in children)
                or (access.view_cost and "spend" in children)
                or access.view_policies,
                "limits": access.view_cost and "spend" in children,
            }[self.filters.kind]
        if (
            self.sort in {"cost", "spend", "tokens", "requests"}
            and "spend" not in children
        ):
            return False
        if (
            self.list == "devices"
            and self.sort == "agents"
            and "agents" not in children
        ):
            return False
        if (
            self.list == "tools"
            and self.sort in {"calls", "failures"}
            and "events" not in children.get("audit", ())
        ):
            return False
        if (
            self.list == "spend"
            and self.tab in {"agents", "flows", "models"}
            and self.tab not in children
        ):
            return False
        if self.list in ("people", "reports", "audit"):
            return self.tab in children.get(self.list, [])
        entry = {"runners": "flows", "trackers": "flows", "extensions": "agents"}.get(
            self.list, self.list
        )
        child = "agents" if self.list == "extensions" else self.list
        return child in children.get(entry, [])


def canonical(pins: list[PinnedView]) -> list[PinnedView]:
    """The last pin wins, in the order the caller chose."""
    unique: dict[str, PinnedView] = {}
    for pin in pins:
        key = pin.model_dump_json()
        unique.pop(key, None)
        unique[key] = pin
    return list(unique.values())


def read_pins(
    raw: Any,
    children: dict[str, list[str]],
    access: InboxAccess,
    *,
    visible: bool = True,
) -> list[PinnedView]:
    """Validate whole descriptors and partition them by current accessibility."""
    if not isinstance(raw, list):
        return []
    selected: list[PinnedView] = []
    for item in raw[-20:]:
        try:
            pin = PinnedView.model_validate(item)
        except ValidationError:
            continue
        if pin.allowed(children, access) == visible:
            selected.append(pin)
    return canonical(selected)
