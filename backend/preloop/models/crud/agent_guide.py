"""Stored guide steps, their completion records and public issue titles.

Completion reads the audit log with one first-match query per open step: the
account, the exact action, success and a time after the offer. The scan is
bounded by that index range and by the thirty minutes a step lives.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models

Step = models.AgentGuideStep
UNFINISHED = ("waiting", "open")
# The most steps one read returns: a few proposals of five steps each.
KEEP = 50


def propose(
    db: Session,
    *,
    account_id: UUID,
    user_id: UUID,
    conversation_id: UUID,
    turn: int,
    steps: Sequence[dict[str, Any]],
) -> list[models.AgentGuideStep]:
    """Store one ordered proposal and replace what was left of earlier ones.

    Args:
        db: A session whose transaction this call commits.
        account_id: The account the steps belong to.
        user_id: The only person who sees and finishes them.
        conversation_id: The conversation that proposed them.
        turn: The admitted turn number.
        steps: Checked ``destination``, ``fields``, ``withheld`` and
            ``sentence`` of each step, in order.

    Returns:
        The stored steps, in order. None of them is open yet.
    """
    db.execute(
        update(Step)
        .where(Step.conversation_id == conversation_id, Step.state.in_(UNFINISHED))
        .values(state="replaced")
        .execution_options(synchronize_session=False)
    )
    batch = uuid4()
    # One time for the batch, read from the clock: the latest batch is current.
    created = datetime.now(UTC).replace(tzinfo=None)
    rows = [
        Step(
            account_id=account_id,
            user_id=user_id,
            conversation_id=conversation_id,
            turn=turn,
            batch=batch,
            position=position,
            created_at=created,
            state="waiting",
            **step,
        )
        for position, step in enumerate(steps)
    ]
    db.add_all(rows)
    db.commit()
    return rows


def conversation_steps(
    db: Session, conversation_id: UUID, *, lock: bool = False
) -> list[models.AgentGuideStep]:
    """Read the steps of a conversation in order, the latest proposals only."""
    query = (
        select(Step)
        .where(Step.conversation_id == conversation_id)
        .order_by(Step.created_at.desc(), Step.batch, Step.position.desc())
        .limit(KEEP)
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(reversed(db.scalars(query).all()))


def first_record(
    db: Session,
    *,
    account_id: UUID,
    user_id: UUID,
    action: str,
    after: datetime,
    until: datetime,
    config_type: str | None = None,
    verbs: tuple[str, ...] = (),
) -> models.AuditLog | None:
    """Find the first change this person made after a step was offered.

    Args:
        db: Session to read with.
        account_id: The account the change was made in.
        user_id: The person who must have made it.
        action: The exact audit action.
        after: The offer. Audit times are naive UTC.
        until: The end of the step's life, which bounds the scan.
        config_type: The kind of configuration that changed, any when None.
        verbs: What happened to it, any when empty.

    Returns:
        The earliest match, or None.
    """
    log = models.AuditLog
    query = select(log).where(
        log.account_id == account_id,
        log.action == action,
        log.status == "success",
        log.timestamp > after.astimezone(UTC).replace(tzinfo=None),
        log.timestamp <= until.astimezone(UTC).replace(tzinfo=None),
        log.user_id == user_id,
    )
    if config_type:
        query = query.where(log.resource_id == config_type)
    if verbs:
        query = query.where(log.details["action"].astext.in_(verbs))
    return db.scalar(query.order_by(log.timestamp).limit(1))


def attached_installation(
    db: Session,
    *,
    account_id: UUID,
    user_id: UUID,
    after: datetime,
    until: datetime,
) -> models.OAuthAppInstallation | None:
    """Find a GitHub installation this person attached while a step was open.

    The sign-in callback records who proved access to the installation and
    when. An account has a handful of installations.
    """
    rows = db.scalars(
        select(models.OAuthAppInstallation)
        .where(
            models.OAuthAppInstallation.account_id == account_id,
            models.OAuthAppInstallation.provider == "github",
        )
        .limit(50)
    )
    for row in rows:
        proof = row.provider_metadata or {}
        try:
            at = datetime.fromisoformat(str(proof.get("access_verified_at")))
        except ValueError:
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        if str(proof.get("access_verified_by")) == str(user_id) and after < at <= until:
            return row
    return None


def public_issues(db: Session, repository: str) -> models.PublicIssueList | None:
    """Read the local copy of a repository's open issue titles."""
    return db.scalar(
        select(models.PublicIssueList)
        .filter_by(repository=repository)
        .execution_options(populate_existing=True)
    )


def agent_in_use(db: Session) -> bool:
    """Whether somebody talked with the Preloop agent in the last week.

    Stops at the first match: accounts with the agent on, then the
    conversations of each one's own host.
    """
    host, thread = models.AgentSettings, models.FlowConversation
    recent = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=7)
    return bool(
        db.scalar(
            select(1)
            .select_from(host)
            .join(
                thread,
                (thread.flow_id == host.flow_id)
                & (thread.account_id == host.account_id),
            )
            .where(host.enabled.is_(True), thread.created_at > recent)
            .limit(1)
        )
    )


def store_public_issues(
    db: Session, repository: str, issues: list[dict[str, Any]], fetched_at: datetime
) -> None:
    """Replace the local copy of the titles as a whole."""
    values = {"issues": issues, "fetched_at": fetched_at}
    db.execute(
        insert(models.PublicIssueList)
        .values(repository=repository, **values)
        .on_conflict_do_update(index_elements=["repository"], set_=values)
    )
    db.commit()


# Counting stops here. The answer only says none, some or many.
MANY = 100


def setup_counts(db: Session, account_id: UUID) -> dict[str, int]:
    """Count what an account has set up, by kind, up to ``MANY`` of each.

    Every table here holds configuration, not traffic, and each count stops
    at its bound. Agents and flows are counted by ``account_inventory``, the
    way the console lists them.
    """
    from .server_access import private_sql, visible_rule_sql

    kinds: dict[str, tuple[Any, list[Any]]] = {
        "trackers": (models.Tracker, [models.Tracker.is_deleted.is_(False)]),
        "github": (
            models.OAuthAppInstallation,
            [models.OAuthAppInstallation.provider == "github"],
        ),
        "models": (models.AIModel, []),
        "servers": (
            models.MCPServer,
            [models.MCPServer.status != "disabled", ~private_sql(models.MCPServer)],
        ),
        "chat": (models.ChatConnection, [models.ChatConnection.enabled.is_(True)]),
        "runners": (models.FlowRunner, [models.FlowRunner.retired_at.is_(None)]),
        "budgets": (models.BudgetPolicy, []),
        "rules": (
            models.ToolAccessRule,
            [models.ToolAccessRule.is_enabled.is_(True), visible_rule_sql()],
        ),
    }
    return {
        name: int(
            db.scalar(
                select(func.count()).select_from(
                    select(model.id)
                    .where(model.account_id == account_id, *where)
                    .limit(MANY)
                    .subquery()
                )
            )
            or 0
        )
        for name, (model, where) in kinds.items()
    }
