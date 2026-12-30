"""Optional account-capacity policy called inside the resource transaction."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from typing import Literal
from sqlalchemy.orm import Session

Resource = Literal["agents", "users"]
_authorizer: Callable[[Session, str, Resource], None] | None = None


def register_capacity_authorizer(
    authorizer: Callable[[Session, str, Resource], None] | None,
) -> None:
    """Install the edition policy; core remains unlimited without a policy."""
    global _authorizer
    _authorizer = authorizer


@contextmanager
def reviewed_membership(
    db: Session, account_id: str, terms: dict[str, Any] | None
) -> Iterator[None]:
    """Apply one plugin-approved user claim under its existing account lock.

    No approval survives a failed write or a transaction boundary. Other
    resources and ordinary provisioning still invoke the default policy.
    """
    if not terms:
        yield
        return
    db.info["reviewed_membership"] = (account_id, db.get_transaction())
    try:
        yield
    finally:
        db.info.pop("reviewed_membership", None)


def authorize_capacity(db: Session, account_id: str, resource: Resource) -> None:
    """Reserve by holding the account lock through the caller's transaction."""
    if _authorizer is not None:
        if resource == "users" and db.info.pop("reviewed_membership", None) == (
            account_id,
            db.get_transaction(),
        ):
            return
        _authorizer(db, account_id, resource)


_change_observer: Callable[[Session, str], None] | None = None


def register_capacity_change_observer(
    observer: Callable[[Session, str], None] | None,
) -> None:
    """Register transactional billing-outbox work for a seat mutation."""
    global _change_observer
    _change_observer = observer


def record_capacity_change(db: Session, account_id: str) -> None:
    """Mark pending billing work in the same transaction as a user change."""
    if _change_observer is not None:
        _change_observer(db, account_id)
