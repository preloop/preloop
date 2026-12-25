"""Change what happens when a tool is called, for one tool or a whole group.

A change replaces at most one plain rule per tool. Tools with conditions,
several rules or rules for single callers are listed as kept and stay as they
are. The outcome reported after a save is read back through the evaluator.
"""

from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    agent_access,
    crud_approval_workflow,
    crud_tool_access_rule,
    crud_tool_configuration,
    tool_inventory,
)
from preloop.models.crud.access_request import digest
from preloop.route_fields import RouteFields
from preloop.services.server_rule_suggestions import (
    DraftRule,
    ExpectedRule,
    save_rules,
)
from preloop.services.tool_access_intent import Action
from preloop.services.tool_outcomes import (
    CallerRules,
    ToolOutcome,
    account_outcomes,
    reads_for,
)

ACTIONS: dict[str, Action] = {
    "allowed": "allow",
    "approval": "require_approval",
    "blocked": "deny",
}
#: One proposal holds at most this many tools.
PROPOSAL_LIMIT = 100


class ChangeConflictError(ValueError):
    """The rules are no longer the ones that were reviewed."""


class RouteMissingError(ValueError):
    """The account has no approval route, so nobody could approve a call."""


class OutcomeChange(RouteFields, extra="forbid"):
    """Exactly one of named tools or one group, and what should happen."""

    outcome: Literal["allowed", "approval", "blocked"]
    tools: list[UUID] | None = Field(None, min_length=1, max_length=5000)
    kind: Literal["read", "change", "unmarked"] | None = None
    approval_workflow_id: UUID | None = None

    @model_validator(mode="after")
    def one_selection(self) -> "OutcomeChange":
        """An empty or missing selection never means every tool."""
        if (self.tools is None) == (self.kind is None):
            raise ValueError("Choose tools or one group")
        return self


class ReviewedOutcomeChange(OutcomeChange):
    """A change bound to the review the person confirmed."""

    revision: str = Field(max_length=64)


class PreviousRule(RouteFields, extra="forbid", from_attributes=True):
    """The plain rule a tool had before a change."""

    action: Action
    approval_workflow_id: UUID | None = None
    description: str | None = Field(None, max_length=10000)


class UndoChange(BaseModel, extra="forbid"):
    """One saved change and the rule that was there before it."""

    tool_id: UUID
    rule_id: UUID
    outcome: Literal["allowed", "approval", "blocked"]
    previous: PreviousRule | None


@dataclass
class Review:
    """What a change does to every selected tool."""

    outcome: str
    route: dict[str, Any] | None
    changes: list[dict[str, Any]] = field(default_factory=list)
    unchanged: list[dict[str, Any]] = field(default_factory=list)
    kept: list[dict[str, Any]] = field(default_factory=list)
    #: The one plain rule per changed tool, or None. Never sent to a client.
    rules: dict[UUID, models.ToolAccessRule | None] = field(default_factory=dict)
    configs: dict[UUID, models.ToolConfiguration | None] = field(default_factory=dict)
    show_route: bool = False
    #: Routes to choose from when none of several is the default.
    routes: list[dict[str, str]] = field(default_factory=list)

    @property
    def revision(self) -> str:
        """Bind a confirmation to these tools, rules and this route."""
        return digest(
            self.outcome,
            self.route,
            self.changes,
            self.unchanged,
            self.kept,
            [
                (key, rule and (rule.id, rule.action, rule.approval_workflow_id))
                for key, rule in self.rules.items()
            ],
        )

    def view(self) -> dict[str, Any]:
        """Return the lists a person reads before they confirm."""
        return {
            "outcome": self.outcome,
            "route": self.route and self.route["workflow_name"]
            if self.show_route
            else None,
            "changes": self.changes,
            "unchanged": self.unchanged,
            "kept": self.kept,
            "revision": self.revision,
            **({"routes": self.routes} if self.routes else {}),
        }

    def require_route(self) -> None:
        """Refuse to save while the person has not chosen between routes.

        Raises:
            ValueError: Several routes exist and none is chosen or the default.
        """
        if self.routes:
            raise ValueError("Choose the approval route first.")


def _rows(
    db: Session, user: models.User, server_id: UUID, **selection: Any
) -> list[dict[str, Any]]:
    """Read the selected tools of one server in name order."""
    rows = tool_inventory.inventory(
        db, user, tools=True, server_id=server_id, everything=True, **selection
    )["items"]
    return sorted(rows, key=lambda row: (row["name"].lower(), str(row["id"])))


def _find_route(
    db: Session, user: models.User, chosen: UUID | None, show_route: bool
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Find where calls that need approval go.

    The chosen route wins, then the default, then the only one there is.

    Returns:
        The route, or None with the routes to choose from.

    Raises:
        LookupError: The chosen route is not there.
        RouteMissingError: The account has no route.
        ValueError: The reader may not see the routes to choose from.
    """
    route = agent_access.workflow_label(db, user.account_id, chosen)
    if route["workflow_id"]:
        return route, []
    if chosen:
        raise LookupError("The approval route is no longer there.")
    found = crud_approval_workflow.get_multi_by_account(
        db, str(user.account_id), limit=None, include_generated=False
    )
    if not found:
        raise RouteMissingError(
            "Set up an approval route first. Without one nobody could "
            "approve these calls."
        )
    if len(found) == 1:
        return agent_access.workflow_label(db, user.account_id, found[0].id), []
    if not show_route:
        raise ValueError(
            "This account has several approval routes and no default. An "
            "account admin can choose the default."
        )
    return None, sorted(
        ({"id": str(row.id), "name": row.name} for row in found),
        key=lambda row: (row["name"].lower(), row["id"]),
    )


def review(
    db: Session,
    user: models.User,
    server: models.MCPServer,
    change: OutcomeChange,
    *,
    caller_rules: CallerRules,
    show_conditions: bool,
    show_route: bool,
) -> Review:
    """Compare the wished outcome with the current one, without saving.

    Raises:
        LookupError: A named tool or the approval route is not there.
        ValueError: The group is empty, or calls would wait for nobody.
    """
    selection = {"kind": change.kind} if change.kind else {"ids": change.tools}
    rows = _rows(db, user, server.id, **selection)
    if change.tools is not None and len(rows) != len(set(change.tools)):
        raise LookupError("A tool is no longer on this server. Reload the list.")
    if not rows:
        raise ValueError("This group has no tools.")
    route, routes = None, []
    if change.outcome == "approval":
        route, routes = _find_route(db, user, change.approval_workflow_id, show_route)
    reads = reads_for(db, user.account_id, rows)
    now = account_outcomes(
        db,
        user.account_id,
        rows,
        caller_rules=caller_rules,
        show_conditions=show_conditions,
        show_routes=show_route,
        reads=reads,
    )
    result = Review(change.outcome, route, show_route=show_route, routes=routes)
    for row in rows:
        current = now[row["id"]]
        item = {"id": str(row["id"]), "name": row["name"], "from": current.outcome}
        if current.control != "choose":
            reason = (
                "Has its own rules"
                if current.control == "rule"
                else current.reason.rstrip(".")
            )
            result.kept.append({**item, "reason": reason, "rule_id": current.rule_id})
        elif current.outcome == change.outcome:
            result.unchanged.append(item)
        else:
            result.changes.append(item)
            config, saved = reads.tool_rules(row["source_id"], row["upstream_name"])
            result.rules[row["id"]] = saved[0] if saved else None
            result.configs[row["id"]] = config
    return result


def outcomes_after(
    db: Session,
    user: models.User,
    server: models.MCPServer,
    ids: list[UUID],
    *,
    caller_rules: CallerRules,
    show_conditions: bool,
    show_route: bool,
) -> list[dict[str, Any]]:
    """Read the saved outcome of these tools through the evaluator."""
    rows = _rows(db, user, server.id, ids=ids)
    now: dict[UUID, ToolOutcome] = account_outcomes(
        db,
        user.account_id,
        rows,
        caller_rules=caller_rules,
        show_conditions=show_conditions,
        show_routes=show_route,
    )
    return [
        {"id": str(row["id"]), "name": row["name"], **now[row["id"]].view()}
        for row in rows
    ]


def apply(
    db: Session,
    user: models.User,
    server: models.MCPServer,
    change: ReviewedOutcomeChange,
    **access: Any,
) -> tuple[Review, dict[str, Any] | None]:
    """Save a confirmed review. The caller holds the server row lock.

    Returns:
        The review that was saved, and how to undo it for a single tool.

    Raises:
        ChangeConflictError: The review is out of date. Nothing was saved.
    """
    crud_tool_configuration.lock_server_rule_configs(
        db, account_id=user.account_id, server_id=server.id
    )
    found = review(db, user, server, change, **access)
    found.require_route()
    if found.revision != change.revision:
        raise ChangeConflictError(
            "The rules changed since you opened this. Review them again."
        )
    if not found.changes:
        return found, None
    action = ACTIONS[change.outcome]
    before = {
        key: PreviousRule.model_validate(rule) if rule else None
        for key, rule in found.rules.items()
    }
    expected = {
        item["name"]: ExpectedRule.model_validate(rule, from_attributes=True)
        if (rule := found.rules[UUID(item["id"])])
        else None
        for item in found.changes
    }
    save_rules(
        db,
        account_id=str(user.account_id),
        server_row=server,
        rules=[
            DraftRule(tool=item["name"], action=action, expression=None)
            for item in found.changes
        ],
        expected_rules=expected,
        approval_workflow_id=found.route["workflow_id"] if found.route else None,
    )
    undo = None
    if len(found.changes) == 1:
        [(key, previous)] = before.items()
        row = _rows(db, user, server.id, ids=[key])
        _, saved = reads_for(db, user.account_id, row).tool_rules(
            server.id, row[0]["upstream_name"]
        )
        if len(saved) == 1:
            undo = UndoChange(
                tool_id=key,
                rule_id=saved[0].id,
                outcome=change.outcome,
                previous=previous,
            ).model_dump(mode="json", by_alias=True)
    return found, undo


def undo_change(
    db: Session, user: models.User, server: models.MCPServer, change: UndoChange
) -> str:
    """Put one tool's rule back. The caller holds the server row lock.

    Returns:
        The tool's name, for the audit record.

    Raises:
        LookupError: The tool or the former approval route is gone.
        ChangeConflictError: Somebody changed the rule since.
    """
    crud_tool_configuration.lock_server_rule_configs(
        db, account_id=user.account_id, server_id=server.id
    )
    rows = _rows(db, user, server.id, ids=[change.tool_id])
    if not rows:
        raise LookupError("The tool is no longer on this server.")
    previous = change.previous
    if (
        previous
        and previous.approval_workflow_id
        and not crud_approval_workflow.get(
            db, id=previous.approval_workflow_id, account_id=str(user.account_id)
        )
    ):
        raise LookupError("The former approval route is no longer there.")
    config, _ = reads_for(db, user.account_id, rows).tool_rules(
        server.id, rows[0]["upstream_name"]
    )
    if config is None or not crud_tool_access_rule.restore_every_call_rule(
        db,
        config=config,
        rule_id=change.rule_id,
        expected_action=ACTIONS[change.outcome],
        previous=previous.model_dump() if previous else None,
    ):
        raise ChangeConflictError(
            "The rule was changed again, so there is nothing to undo."
        )
    return str(rows[0]["name"])
