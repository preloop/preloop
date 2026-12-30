"""A paid membership decision can cover only its own locked write."""

from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from preloop.models.crud import capacity


def test_membership_review_is_single_use_and_transaction_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Subsequent, foreign and post-rollback writes call the ordinary gate."""
    policy = Mock()
    monkeypatch.setattr(capacity, "_authorizer", policy)
    with Session() as db:
        db.begin()
        with capacity.reviewed_membership(db, "root", {"actor": "owner"}):
            capacity.authorize_capacity(db, "root", "users")
            policy.assert_not_called()
            capacity.authorize_capacity(db, "root", "users")
            policy.assert_called_once_with(db, "root", "users")
        with capacity.reviewed_membership(db, "root", {"actor": "owner"}):
            capacity.authorize_capacity(db, "other", "users")
            policy.assert_called_with(db, "other", "users")
        with capacity.reviewed_membership(db, "root", {"actor": "owner"}):
            db.rollback()
            db.begin()
            capacity.authorize_capacity(db, "root", "users")
        assert policy.call_count == 3
