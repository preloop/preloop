"""Parity of the badge and Home with the original historical key predicate."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import CRUDBase
from preloop.models.crud import console_inbox as inbox
from preloop.models.crud import console_inbox_notices as notices
from tests.api.console_inbox_support import person, request, workflow
from tests.api.test_console_inbox_actions import answer, failed, used
from tests.permission_helpers import grant_permission


def original_owner(user: models.User) -> Any:
    """Reproduce the previous set membership check including expired keys."""
    key = models.ApiKey
    ids = select(key.id).where(
        key.user_id == user.id, key.account_id == user.account_id
    )
    ref = models.ApprovalRequest.api_key_id
    return and_(ref.is_not(None), ref.in_(ids))


def test_historical_owners(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the entire Home response and badge across three routing scopes."""
    db = db_session
    member = person(db, test_user, "Member")
    approver = person(db, test_user, "Approver")
    for user in (member, approver):
        grant_permission(db, user, "view_approvals")
    grant_permission(db, approver, "decide_approvals")
    route = workflow(db, test_user, users=[approver.id])
    now = datetime.now(UTC)
    for owner in (member, test_user):
        key = CRUDBase(models.ApiKey).create(
            db,
            obj_in=dict(
                account_id=owner.account_id,
                user_id=owner.id,
                name=uuid4().hex,
                key_hash=uuid4().hex,
                is_active=False,
                expires_at=now.replace(tzinfo=None) - timedelta(days=1),
            ),
            commit=False,
        )
        request(db, owner, route, api_key_id=key.id)
        request(db, owner, route, api_key_id=key.id, status="approved")
    request(db, test_user, route)
    request(db, test_user, workflow(db, test_user, users=[test_user.id]))

    for user in (test_user, member, approver):
        access = inbox.InboxAccess(
            view_approvals=True,
            decide_approvals=user is not member,
            name_people=user is not member,
            view_cost=user is test_user,
        )

        def home(
            user: models.User = user, access: inbox.InboxAccess = access
        ) -> inbox.HomeInbox:
            """Read the same page at the same instant for both implementations."""
            return inbox.read_home(
                db,
                user,
                access,
                since=now - timedelta(days=30),
                cursor_scope=str(user.id),
                period="30d",
                limit=10,
                behind_limit=50,
                now=now,
            )

        with monkeypatch.context() as old:
            old.setattr(inbox, "_own_key", original_owner)
            expected = home()
            named = inbox.read_page(db, user, access, now=now, routed_to_me=True)[0]
        assert not expected.failed
        assert home() == expected
        counts = inbox.read_counts(db, user, access, since=now - timedelta(days=30))
        assert counts == expected.counts
        assert counts["routed_to_me"] == len(named)
        assert counts["mine"] == int(user is not approver)
        assert counts["routed_to_me"] == (
            3 if user is approver else int(user is test_user)
        )


def test_only_usage_is_reused(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new approval is live even when the usage sources are warm."""
    db = db_session
    clock = [100.0]
    monkeypatch.setattr(notices, "monotonic", lambda: clock[0])
    monkeypatch.setattr(notices, "_usage_cache", {})
    access = inbox.InboxAccess(
        view_approvals=True, decide_approvals=True, view_cost=True, manage_budgets=True
    )
    used(db, test_user)
    failed(db, test_user)
    first = inbox.read_counts(db, test_user, access)
    assert first["by_kind"]["failures"] == first["by_kind"]["limits"] == 1
    used(db, test_user, model="second")
    request(db, test_user, workflow(db, test_user))
    second = inbox.read_counts(db, test_user, access)
    assert second["waiting"] == first["waiting"] + 1
    assert second["by_kind"]["approvals"] == 1
    assert second["by_kind"]["limits"] == 1
    assert (
        inbox.read_counts(db, test_user, inbox.InboxAccess())["by_kind"]["limits"] == 0
    )
    answer(db, test_user, "model:example-large", "*")
    assert inbox.read_counts(db, test_user, access)["by_kind"]["failures"] == 0
    assert (
        inbox.read_counts(db, test_user, access, search="second")["by_kind"]["limits"]
        == 1
    )
    clock[0] += 10
    assert inbox.read_counts(db, test_user, access)["by_kind"]["limits"] == 2
