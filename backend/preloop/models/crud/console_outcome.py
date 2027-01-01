"""Chosen outcomes: an idempotent union per account, never a grant or setup."""

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import exists, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from .server_access import private_sql
from preloop.models.crud.agent_note_policy import seeded_rule

# Display and tree order; Start shows the cards in this order.
CHOICES: tuple[str, ...] = models.OUTCOME_CHOICES


def list_outcomes(db: Session, account_id: UUID) -> list[models.ConsoleOutcome]:
    """Return the account's chosen outcomes in card order.

    Args:
        db: Active session.
        account_id: The account.

    Returns:
        Chosen outcome rows, ordered as the Start cards.
    """
    rows = db.scalars(
        select(models.ConsoleOutcome)
        .where(models.ConsoleOutcome.account_id == account_id)
        .execution_options(populate_existing=True)
    ).all()
    return sorted(rows, key=lambda row: CHOICES.index(row.choice))


def revision(rows: Sequence[models.ConsoleOutcome], account_id: UUID) -> str:
    """An opaque revision of the whole selection, bound to the account.

    Args:
        rows: The account's outcome rows.
        account_id: The account, so a revision never matches another one.

    Returns:
        A 64 character hex digest.
    """
    parts = ",".join(f"{row.choice}:{row.revision}" for row in rows)
    return sha256(f"{account_id}:{parts}".encode()).hexdigest()


def lock_selection(db: Session, account_id: UUID) -> list[models.ConsoleOutcome]:
    """Lock in stable order before replacing a target another editor may have seen."""
    db.execute(
        select(models.ConsoleOutcome.id)
        .where(models.ConsoleOutcome.account_id == account_id)
        .order_by(models.ConsoleOutcome.choice)
        .with_for_update()
    ).all()
    return list_outcomes(db, account_id)


def merge(
    db: Session,
    user: models.User,
    choices: Iterable[str],
    targets: dict[str, dict[str, Any]] | None = None,
) -> list[models.ConsoleOutcome]:
    """Add choices to the account's selection without removing any.

    Merging is commutative and idempotent, so two editors saving stale
    selections both end with the union, and a repeated save changes nothing.
    A running outcome is never discarded.

    Args:
        db: Active session.
        user: The editor; recorded as the first chooser of new rows.
        choices: Outcome keys to add.
        targets: Optional resume references per choice. Merged key by key.

    Returns:
        The full selection after the merge.

    Raises:
        ValueError: On an unknown choice.
    """
    wanted = list(dict.fromkeys(choices))
    unknown = [choice for choice in wanted if choice not in CHOICES]
    if unknown:
        raise ValueError(f"Unknown outcome: {unknown[0]}")
    now = datetime.now(UTC)
    targets = targets or {}
    for choice in wanted:
        db.execute(
            insert(models.ConsoleOutcome)
            .values(
                id=models.ConsoleOutcome.generate_id(),
                account_id=user.account_id,
                choice=choice,
                chosen_by_id=user.id,
                chosen_at=now,
                targets=targets.get(choice, {}),
                revision=1,
            )
            .on_conflict_do_nothing(constraint="uq_console_outcome_choice")
        )
    for choice, refs in targets.items():
        if choice not in wanted or not refs:
            continue
        row = db.scalar(
            select(models.ConsoleOutcome)
            .where(
                models.ConsoleOutcome.account_id == user.account_id,
                models.ConsoleOutcome.choice == choice,
            )
            .with_for_update()
        )
        if row is not None and {**row.targets, **refs} != row.targets:
            row.targets = {**row.targets, **refs}
            row.revision += 1
    db.flush()
    return list_outcomes(db, user.account_id)


def remove(db: Session, account_id: UUID, choice: str) -> models.ConsoleOutcome | None:
    """Stop tracking one outcome. Setup and plan step rows stay untouched.

    Choosing it again later brings back the same step owners, skip reasons
    and history, because only the choice is removed.

    Args:
        db: Active session; the caller locked the selection first.
        account_id: The account.
        choice: The outcome to stop tracking.

    Returns:
        The removed row, or ``None`` when it was not chosen.
    """
    row = db.scalar(
        select(models.ConsoleOutcome).where(
            models.ConsoleOutcome.account_id == account_id,
            models.ConsoleOutcome.choice == choice,
        )
    )
    if row is None:
        return None
    db.delete(row)
    db.flush()
    return row


def remove_all(db: Session, account_id: UUID) -> None:
    """Forget the selection (account reset only). Setup stays untouched.

    Args:
        db: Active session.
        account_id: The account.
    """
    db.query(models.ConsoleOutcome).filter(
        models.ConsoleOutcome.account_id == account_id
    ).delete(synchronize_session=False)


# Before this date the rules every account is created with counted as setup.
# Accounts from before keep the landing page they have.
SEEDED_RULES_IGNORED_SINCE = datetime(2026, 12, 22, tzinfo=UTC)


def has_setup(db: Session, account_id: UUID) -> bool:
    """Whether the account already set anything up, read as cheap probes.

    Only owned objects count, never an empty filtered list: a server, an
    agent, a flow of its own, a tracker or a tool rule. The rules every
    account is created with are not setup; one of the account's own is.

    Args:
        db: Active session.
        account_id: The account.

    Returns:
        True when any setup object exists.
    """
    rule = models.ToolAccessRule
    created = models.Account.created_at
    probes = [
        exists().where(
            models.MCPServer.account_id == account_id, ~private_sql(models.MCPServer)
        ),
        exists().where(models.ManagedAgent.account_id == account_id),
        exists().where(
            models.Flow.account_id == account_id,
            models.Flow.is_preset.is_(False),
        ),
        exists().where(
            models.Tracker.account_id == account_id,
            models.Tracker.is_deleted.is_(False),
        ),
        exists().where(rule.account_id == account_id, ~seeded_rule()),
        exists().where(
            rule.account_id == account_id,
            models.Account.id == rule.account_id,
            created < SEEDED_RULES_IGNORED_SINCE.replace(tzinfo=None),
        ),
    ]
    return bool(db.scalar(select(or_(*probes))))


def was_invited(db: Session, user: models.User) -> bool:
    """Whether this membership came from an accepted invitation.

    Args:
        db: Active session.
        user: The membership.

    Returns:
        True when an invitation to this account was accepted by this user.
    """
    invitation = models.UserInvitation
    return bool(
        db.scalar(
            select(
                exists().where(
                    invitation.account_id == user.account_id,
                    invitation.accepted_by == user.id,
                )
            )
        )
    )
