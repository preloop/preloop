"""Facts about an account for the first answer of the Preloop agent.

Every statement reads configuration or one rollup row, is bounded and is
served by an index on the account. None of them reads the usage or audit log.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    console_outcome,
    crud_account,
    crud_user_role,
    user_guide_preference,
)
from preloop.models.crud.budget import crud_budget_spend, get_period_start
from preloop.models.crud.console_inbox import (
    InboxAccess,
    waiting_decisions,
    web_only_counts,
)
from preloop.models.models.budget import BudgetPeriod
from preloop.services.subject_governance import has_scoped_tool_rules

# Counting stops here.
MANY = 100
# The older sign-up question, in the words of the Start cards.
INTENTS = {"govern": "govern", "flows": "automate"}


@dataclass(frozen=True)
class Facts:
    """States and amounts. The caller decides which ones a person may see."""

    # A role that ships with Preloop, or None for one a member named.
    role: str | None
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
    rule = models.ToolAccessRule
    access, tool = models.AccessRule, models.ToolConfiguration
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


@dataclass(frozen=True)
class Waiting:
    """What waits for one person, counted the way Home and the Inbox count it."""

    # Approvals and questions. None when they may not see approvals.
    asked: int | None = None
    # Requests for access and for servers.
    access: int = 0
    # Proposed rule changes, which Home lists beside the requests.
    reviews: int = 0

    @property
    def decisions(self) -> int | None:
        """The number Home shows as requests that need a decision."""
        if self.asked is None and not self.access:
            return None
        return (self.asked or 0) + self.access


def waiting(
    db: Session, user: models.User, access: InboxAccess, *, review_rules: bool
) -> Waiting:
    """Count what waits for this person's decision.

    Args:
        db: Session to read with.
        user: The person whose decisions are counted.
        access: Their rights per source, resolved by the caller.
        review_rules: Whether they may review proposed rule changes.

    Returns:
        The counts. Approvals and questions stop at ``MANY``.
    """
    more = web_only_counts(
        db,
        user,
        access,
        connect_servers=access.connect_servers,
        review_rules=review_rules,
    )
    return Waiting(
        asked=waiting_decisions(db, user, access, limit=MANY),
        access=more["access"] + more["server_requests"],
        reviews=more["rule_reviews"],
    )


def goals(db: Session, user: models.User) -> tuple[str, ...]:
    """Read what this person said they came for, in the order of the cards.

    Their own choices on Start or at sign-up come first. Without any, the
    account's choices count. Each is one of a few fixed words.

    Args:
        db: Session to read with.
        user: The person who asks.

    Returns:
        ``OUTCOME_CHOICES`` values, empty when nothing was chosen.
    """
    rows = console_outcome.list_outcomes(db, user.account_id)
    own = [row.choice for row in rows if row.chosen_by_id == user.id]
    if own:
        return tuple(own)
    guide = user_guide_preference.get(db, user_id=user.id)
    if guide and guide.intent in INTENTS:
        return (INTENTS[guide.intent],)
    return tuple(row.choice for row in rows)
