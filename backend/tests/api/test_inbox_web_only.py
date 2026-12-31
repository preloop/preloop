"""A paired phone learns how many decisions wait in the web console, only that."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_inbox as api
from preloop.models import models
from preloop.models.crud import access_request, policy_proposal, server_request
from tests.api.access_request_support import member, refusal
from tests.api.test_phone_console_reads import DECIDING, PAIRED, api_key

INBOX = "/api/v1/console/inbox"
COUNT = INBOX + "/count"
PROPOSALS = "/api/v1/policies/proposals"


def propose(
    db: Session, user: models.User, *, hours: int = 1, status: str = "pending"
) -> models.PolicyProposal:
    """Queue one rule change for review."""
    return policy_proposal.create(
        db,
        account_id=user.account_id,
        proposer={"user_id": str(user.id)},
        author="example",
        base_digest="0" * 64,
        patch={},
        review={"summary": {"added": 1}, "diff": {"changes": []}},
        status=status,
        expires_at=datetime.now(UTC) + timedelta(hours=hours),
    )


@pytest.fixture
def waiting(db_session: Session, test_user: models.User) -> list[str]:
    """Two people wait for each kind of web-only decision. Returns their words."""
    db = db_session
    account = db.get(models.Account, test_user.account_id)
    assert account is not None
    account.primary_user_id = test_user.id
    for name in ("Example Wiki", "Example Tracker"):
        person = member(db, test_user)
        access_request.submit(
            db,
            person,
            access_request.refusal(db, person, refusal(db, person).id),
            "Private access reason",
        )
        server_request.submit(
            db,
            person,
            server_key=name,
            name=name,
            reason="Private server reason",
        )
    # Asked for twice, one row in the console.
    server_request.submit(
        db,
        member(db, test_user),
        server_key="Example Wiki",
        name="Example Wiki",
        reason="Private server reason",
    )
    propose(db, test_user)
    propose(db, test_user, status="conflict")
    propose(db, test_user, hours=-1)
    propose(db, test_user, status="applied")
    db.commit()
    return ["Example Wiki", "Example Tracker", "Private"]


RIGHTS = {
    "view_approvals": "access",
    "create_mcp_servers": "server_requests",
    "manage_policies": "rule_reviews",
}


@pytest.mark.parametrize("missing", [None, *RIGHTS])
@pytest.mark.parametrize("scopes", [PAIRED, DECIDING])
def test_phone_count_and_web_only_equal_the_console_badge(
    client: TestClient,
    test_user: models.User,
    waiting: list[str],
    monkeypatch: pytest.MonkeyPatch,
    missing: str | None,
    scopes: list[Any],
) -> None:
    """The same person sees one number, with every permission or without one."""
    rights = {*RIGHTS, "decide_approvals"} - {missing}
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: rights)

    # The console: the count, plus the reviews the browser reads by itself.
    monkeypatch.setitem(vars(test_user), "_auth_session_digest", "example")
    console = client.get(COUNT).json()
    assert console["waiting"] and console.get("web_only") is None
    reviews = client.get(PROPOSALS)
    assert reviews.status_code == 200, reviews.text
    badge = console["decisions"] + (
        len(reviews.json()) if "manage_policies" in rights else 0
    )

    monkeypatch.delitem(vars(test_user), "_auth_session_digest")
    monkeypatch.setitem(vars(test_user), "_auth_api_key", api_key(scopes))
    response = client.get(COUNT)
    assert response.status_code == 200, response.text
    phone = response.json()
    expected = {name: 2 for name in RIGHTS.values()}
    if missing:
        expected[RIGHTS[missing]] = 0
    assert phone["web_only"] == expected
    assert phone["by_kind"]["access"] == 0
    assert phone["decisions"] + sum(phone["web_only"].values()) == badge

    # Numbers only, and the list says nothing about them either.
    listed = client.get(INBOX)
    assert listed.status_code == 200 and listed.json()["items"] == []
    for text in (response.text, listed.text):
        assert all(word not in text for word in waiting)
    # A search cannot be used to guess what the numbers stand for.
    found = client.get(COUNT, params={"q": "Example Wiki", "kind": "limits"}).json()
    assert found["web_only"] == expected
    assert client.get(PROPOSALS).status_code == 403


def test_agent_access_requests_count_as_in_the_console(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    waiting: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Requests for the built-in agent count when the person's console has it."""
    from preloop.services import builtin_conversation as agent

    row = db_session.query(models.AccessRequest).first()
    assert row is not None
    row.agent_access = True
    db_session.commit()
    for enabled, expected in ((True, 2), (False, 1)):
        monkeypatch.setattr(agent, "instance_enabled", lambda on=enabled: on)
        monkeypatch.setattr(agent, "new_console", lambda *_: True)
        assert client.get(COUNT).json()["by_kind"]["access"] == expected + 2
        with monkeypatch.context() as patch:
            patch.setitem(vars(test_user), "_auth_api_key", api_key(PAIRED))
            assert client.get(COUNT).json()["web_only"]["access"] == expected
