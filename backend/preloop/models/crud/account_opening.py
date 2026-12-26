"""Facts about an account for the first answer of the Preloop agent.

Every statement reads configuration or one rollup row, is bounded and is
served by an index on the account. None of them reads the usage or audit log.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_user_role
from preloop.models.crud.budget import crud_budget_spend, get_period_start
from preloop.models.crud.console_inbox import InboxAccess, waiting_decisions
from preloop.models.models.budget import BudgetPeriod
from preloop.services.subject_governance import has_scoped_tool_rules

# Counting stops here.
MANY = 100


@dataclass(frozen=True)
class Facts:
    """States and amounts. The caller decides which ones a person may see."""

    # A role that ships with Preloop, or None for one a member named.
    role: str | None
    agent_kinds: tuple[str, ...]
    guarded: bool
    spent_usd: float


def read(db: Session, user: models.User, *, now: datetime) -> Facts:
    """Read the facts of one account.

    Args:
        db: Session to read with.
        user: The person who asks. Their role is read.
        now: The time that selects the current month.

    Returns:
        The facts, before any permission is applied.
    """
    account = crud_account.get(db, id=user.account_id)
    agent, rule = models.ManagedAgent, models.ToolAccessRule
    access, tool = models.AccessRule, models.ToolConfiguration
    kinds = db.scalars(
        select(agent.agent_kind)
        .where(
            agent.account_id == user.account_id,
            agent.lifecycle_state != "decommissioned",
        )
        .limit(MANY)
    )
    stored = db.scalar(
        select(
            or_(
                exists().where(
                    rule.account_id == user.account_id, rule.is_enabled.is_(True)
                ),
                exists().where(
                    access.account_id == user.account_id, access.is_enabled.is_(True)
                ),
                exists().where(
                    tool.account_id == user.account_id,
                    tool.approval_workflow_id.is_not(None),
                ),
            )
        )
    )
    names = [
        role.name
        for role in crud_user_role.get_user_roles(db, user_id=user.id)
        if role.is_system_role
    ]
    if account is not None and account.primary_user_id == user.id:
        names.insert(0, "owner")
    return Facts(
        role=names[0].replace("_", " ").capitalize() if names else None,
        agent_kinds=tuple(kinds),
        guarded=bool(stored)
        or has_scoped_tool_rules(account.meta_data if account else None),
        spent_usd=crud_budget_spend.get_spend(
            db,
            user.account_id,
            "account",
            None,
            None,
            BudgetPeriod.monthly,
            get_period_start(now, BudgetPeriod.monthly),
        ),
    )


def waiting(db: Session, user: models.User, access: InboxAccess) -> int | None:
    """Count what waits for this person's decision, up to ``MANY``."""
    return waiting_decisions(db, user, access, limit=MANY)
