"""Resolve a saved filter only inside the current list reader's scope."""

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, lazyload

from preloop.models import models
from preloop.models.crud import console_inbox, console_map, session_collection
from preloop.plugins import account_hooks
from preloop.schemas.session_reader import SessionQuery


def visible_tool(
    db: Session,
    user: models.User,
    access: console_inbox.InboxAccess,
    kind: str | None,
    state: str,
    name: str,
) -> bool:
    """Check a Decided picker choice without fetching arguments or search text."""
    result = console_inbox._approvals_query(
        db,
        user,
        access,
        state=state,
        kind=kind,
        search=None,
        since=None,
        now=datetime.now(UTC),
        tool=name or None,
    )
    return result is not None and bool(db.scalar(select(result[0].exists())))


def session_filter(
    db: Session, scope: session_collection.ReaderScope, kind: str, value: str
) -> bool:
    """Use only the reader predicate, never ranked search or its audit writer."""
    now = datetime.now(UTC)
    key = "workspace_id" if kind == "workspace" else "agent_id"
    request = SessionQuery.model_validate(
        {"filters": {} if kind == "session" else {key: value}}
    )
    query, _, _ = session_collection._filtered_sessions(
        db, scope, request, now, now, value if kind == "session" else None
    )
    return bool(db.scalar(select(query.exists())))


def visible_reference(
    db: Session, user: models.User, owner: UUID | None, kind: str, value: str
) -> bool:
    """Check an exact reference without returning names or a cross-scope result."""
    if kind == "outcome":
        definition = models.OutcomeDefinition
        return (
            db.scalar(
                select(definition.id).where(
                    definition.id == UUID(value),
                    definition.account_id == user.account_id,
                    definition.is_enabled.is_(True),
                )
            )
            is not None
        )
    if kind == "parent":
        from preloop.models.crud.session_supervision import _worker_query

        query, _ = _worker_query(
            db, str(user.account_id), owner_id=owner, parent_id=UUID(value)
        )
        return bool(db.scalar(select(query.exists())))
    if kind == "project" or kind.startswith("project:"):
        from preloop.models.crud.tracker import visible_projects

        projects = visible_projects(db, user.account_id).filter(
            models.Project.id == UUID(value)
        )
        if ":" in kind:
            projects = projects.filter(models.Tracker.id == UUID(kind.split(":")[1]))
        return bool(db.scalar(select(projects.exists())))
    if kind in ("person", "agent", "flow", "server", "model"):
        scope = console_map.MapScope(
            user=user, kinds={cast(console_map.Kind, kind)}, owner_id=owner
        )
        return console_map.read_node(db, scope, f"{kind}:{value}") is not None
    if kind == "preset":
        preset = db.scalar(
            select(models.Flow)
            .options(lazyload("*"))
            .where(
                models.Flow.id == UUID(value),
                models.Flow.is_preset.is_(True),
                (models.Flow.account_id == user.account_id)
                | models.Flow.account_id.is_(None),
            )
        )
        return preset is not None and bool(
            account_hooks.filter_viewable(
                db, user, account_hooks.VISIBLE_FLOW, [preset]
            )
        )
    if kind == "runner":
        runner = db.scalar(
            select(models.FlowRunner)
            .options(lazyload("*"))
            .where(
                models.FlowRunner.id == UUID(value),
                models.FlowRunner.account_id == user.account_id,
            )
        )
        return runner is not None and bool(
            account_hooks.filter_viewable(
                db, user, account_hooks.VISIBLE_RUNNER, [runner]
            )
        )
    for key, model in (
        ("set", models.ToolSet),
        ("team", models.Team),
        ("week", models.GovernanceReviewRun),
        ("check", models.ComplianceCheck),
        ("tracker", models.Tracker),
        ("workflow", models.ApprovalWorkflow),
    ):
        if kind == key:
            return (
                db.scalar(
                    select(model.id).where(
                        model.id == UUID(value), model.account_id == user.account_id
                    )
                )
                is not None
            )
    return False
