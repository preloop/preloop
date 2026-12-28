"""What an account has, as its own list pages show it to one person.

Home, the Agents and Flows pages and the Preloop agent read these same
scopes, so a count in one place is the count in every other. Configuration
and budget rollups only: nothing here reads the usage or audit log.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session, lazyload, load_only

from preloop.models import models
from preloop.models.crud.budget_notice import policy_query
from preloop.models.crud.flow_list import listing_scope
from preloop.models.crud.tracker import visible_projects
from preloop.plugins import account_hooks


def flow_scope(db: Session, user: models.User) -> ColumnElement[bool]:
    """Match the flows the Flows page lists, shared ones and presets included."""
    condition = listing_scope(
        db, user.account_id, include_shared=True, include_retired=False
    )
    if account_hooks.get_authorizer() is None:
        return condition
    flow = models.Flow
    shown = account_hooks.filter_viewable(
        db,
        user,
        account_hooks.VISIBLE_FLOW,
        db.scalars(select(flow).where(condition).options(lazyload("*"))).all(),
    )
    return flow.id.in_([row.id for row in shown])


def agent_scope(
    visible: ColumnElement[bool], owner: UUID | None
) -> ColumnElement[bool]:
    """Match the agents Home lists: visible ones, in the person's work scope.

    Args:
        visible: The agents of the account this person may see.
        owner: Set for a person who sees only their own work.
    """
    if owner is None:
        return visible
    return visible & (models.ManagedAgent.owner_user_id == owner)


def visible_agents(db: Session, user: models.User) -> ColumnElement[bool]:
    """Match the agents of the account this person may see."""
    agent = models.ManagedAgent
    scoped = agent.account_id == user.account_id
    if account_hooks.get_authorizer() is None:
        return scoped
    rows = db.scalars(select(agent).where(scoped).options(lazyload("*"))).all()
    shown = account_hooks.filter_viewable(
        db, user, account_hooks.VISIBLE_MANAGED_AGENT, rows
    )
    return agent.id.in_([row.id for row in shown])


def agents(
    db: Session, user: models.User, owner: UUID | None
) -> Sequence[models.ManagedAgent]:
    """Read the listed agents, in a stable order."""
    agent = models.ManagedAgent
    return db.scalars(
        select(agent)
        .where(agent_scope(visible_agents(db, user), owner))
        .options(
            lazyload("*"),
            load_only(
                agent.id,
                agent.agent_kind,
                agent.lifecycle_state,
                agent.owner_user_id,
                agent.name_is_default,
                agent.display_name,
            ),
        )
        .order_by(agent.last_seen_at.desc(), agent.id)
    ).all()


def flows(db: Session, user: models.User) -> Sequence[models.Flow]:
    """Read the listed flows with what tells their kind."""
    flow = models.Flow
    return db.scalars(
        select(flow)
        .where(flow_scope(db, user))
        .options(
            lazyload("*"),
            load_only(
                flow.id,
                flow.account_id,
                flow.is_preset,
                flow.source_preset_id,
                flow.trigger_project_ids,
            ),
        )
    ).all()


def in_use(db: Session, user: models.User, owner: UUID | None) -> tuple[int, int]:
    """Count what the lists show and that still works for the account.

    Returns:
        Agents that are not decommissioned, and flows that are not presets.
    """
    agent, flow = models.ManagedAgent, models.Flow
    connected = db.scalar(
        select(func.count(agent.id)).where(
            agent_scope(visible_agents(db, user), owner),
            agent.lifecycle_state != "decommissioned",
        )
    )
    running = db.scalar(
        select(func.count(flow.id)).where(
            flow_scope(db, user), flow.is_preset.is_(False)
        )
    )
    return int(connected or 0), int(running or 0)


def shipped_presets(db: Session, ids: set[UUID]) -> dict[UUID, str]:
    """Name the presets that come with Preloop. A member's own has no name here."""
    if not ids:
        return {}
    flow = models.Flow
    rows = db.execute(
        select(flow.id, flow.name).where(
            flow.id.in_(ids), flow.is_preset, flow.account_id.is_(None)
        )
    )
    return {row.id: row.name for row in rows}


@dataclass(frozen=True)
class Ruled:
    """Where rules and approvals on tool calls apply."""

    # One of them is not limited to a single agent.
    everyone: bool
    agents: frozenset[UUID]


def ruled(db: Session, account_id: UUID) -> Ruled:
    """Read which agents have a rule or an approval of their own."""
    tool, rule = models.ToolConfiguration, models.ToolAccessRule
    access = models.AccessRule
    covered = db.scalars(
        select(tool.managed_agent_id)
        .where(
            tool.account_id == account_id,
            or_(
                tool.approval_workflow_id.is_not(None),
                select(rule.id)
                .where(rule.tool_configuration_id == tool.id, rule.is_enabled.is_(True))
                .exists(),
            ),
        )
        .distinct()
    ).all()
    wide = None in covered or db.scalar(
        select(
            select(access.id)
            .where(access.account_id == account_id, access.is_enabled.is_(True))
            .exists()
        )
    )
    return Ruled(bool(wide), frozenset(key for key in covered if key is not None))


@dataclass(frozen=True)
class Repository:
    """One repository the account's trackers made visible."""

    id: UUID
    # The path the console shows, for example ``example-org/api``.
    name: str
    identifier: str
    tracker_id: UUID
    tracker: str
    tracker_type: str


def _repositories(db: Session, account_id: UUID) -> Any:
    """Select the repositories the console offers, with their tracker."""
    project, tracker = models.Project, models.Tracker
    name = func.coalesce(func.nullif(project.slug, ""), project.name)
    return visible_projects(db, account_id).with_entities(
        project.id,
        name.label("name"),
        project.identifier,
        tracker.id.label("tracker_id"),
        tracker.name.label("tracker"),
        tracker.tracker_type,
    )


def repositories(
    db: Session, account_id: UUID, *, limit: int
) -> tuple[list[Repository], int]:
    """Read the first repositories by name, and how many there are."""
    query = _repositories(db, account_id)
    name = func.coalesce(func.nullif(models.Project.slug, ""), models.Project.name)
    rows = query.order_by(func.lower(name), models.Project.id).limit(limit).all()
    total = len(rows) if len(rows) < limit else query.count()
    return [Repository(*row) for row in rows], total


def find_repositories(
    db: Session, account_id: UUID, wanted: str, *, tracker_id: UUID | None, limit: int
) -> list[Repository]:
    """Find repositories by their whole path, name or identifier.

    The last part of a path is enough. Matches of the whole name come first.
    """
    project = models.Project
    text = wanted.strip().lower()
    name = func.lower(func.coalesce(func.nullif(project.slug, ""), project.name))
    whole = or_(
        name == text,
        func.lower(project.name) == text,
        func.lower(project.identifier) == text,
    )
    query = _repositories(db, account_id).filter(
        or_(whole, name.endswith("/" + text, autoescape=True))
    )
    if tracker_id is not None:
        query = query.filter(models.Tracker.id == tracker_id)
    rows = query.order_by(whole.desc(), name, project.id).limit(limit).all()
    return [Repository(*row) for row in rows]


def trackers(db: Session, account_id: UUID) -> list[models.Tracker]:
    """Read the connected trackers by name, without any credential."""
    tracker = models.Tracker
    return list(
        db.scalars(
            select(tracker)
            .where(
                tracker.account_id == account_id,
                tracker.is_deleted.is_(False),
                tracker.is_active.is_(True),
            )
            .options(
                lazyload("*"),
                load_only(tracker.id, tracker.name, tracker.tracker_type),
            )
            .order_by(func.lower(tracker.name), tracker.id)
        )
    )


@dataclass(frozen=True)
class Budget:
    """One budget with what it has counted in its current period."""

    id: UUID
    # account, user, managed_agent, api_key, team or ai_model.
    scope: str
    # The person, agent, team, key or model. A member may have typed it.
    name: str
    subject_id: UUID | None
    alias: str
    period: str
    warn_usd: float | None
    limit_usd: float | None
    spent_usd: float


def budgets(
    db: Session, account_id: UUID, *, now: datetime, limit: int
) -> list[Budget]:
    """Read the budgets the Budgets page lists, the account's own first."""
    policy = models.BudgetPolicy
    rows = (
        policy_query(db, account_id, now)
        .order_by(
            policy.subject_type.in_(["account", "global"]).desc(),
            policy.period,
            policy.id,
        )
        .limit(limit)
        .all()
    )
    return [
        Budget(
            id=row[0].id,
            scope=row.scope,
            name=row.name,
            subject_id=row[0].subject_id,
            alias=row[0].model_alias or "",
            period=str(getattr(row[0].period, "value", row[0].period)),
            warn_usd=row[0].soft_limit_usd,
            limit_usd=row[0].hard_limit_usd,
            spent_usd=float(row.amount or 0),
        )
        for row in rows
    ]
