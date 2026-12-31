"""Members ask for a server, admins answer, and nobody else can do either."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.endpoints import server_requests as api
from preloop.models import models
from preloop.models.crud import console_inbox, server_request
from preloop.plugins import account_hooks
from preloop.services.mcp_catalog import load_catalog
from preloop.utils import permissions
from tests.api.access_request_support import member

PATH = "/api/v1/server-requests"
INBOX = "/api/v1/console/inbox"
ASK = {"catalog_id": "github", "reason": "Review pull requests"}


@pytest.fixture
def roles(monkeypatch: pytest.MonkeyPatch, test_user: models.User) -> set[Any]:
    """Only people in this set hold ``create_mcp_servers``."""
    admins = {test_user.id}

    def holds(db: Session, user: models.User, name: str) -> bool:
        return name != "create_mcp_servers" or user.id in admins

    monkeypatch.setattr(api, "user_holds_permission", holds)
    monkeypatch.setattr(permissions, "user_holds_permission", holds)
    return admins


@contextmanager
def signed_in(app: FastAPI, user: models.User) -> Iterator[TestClient]:
    """Send requests as another person."""
    before = app.dependency_overrides[get_current_active_user]
    app.dependency_overrides[get_current_active_user] = lambda: user
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides[get_current_active_user] = before


def connected(db: Session, owner: models.User, **values: Any) -> models.MCPServer:
    """A server whose tools were read."""
    row = models.MCPServer(
        **{
            "name": f"server-{uuid4().hex[:6]}",
            "url": "https://mcp.example.com/mcp",
            "transport": "http-streaming",
            "auth_type": "none",
            "account_id": owner.account_id,
            "status": "active",
            "last_scan_at": datetime.now(UTC),
            **values,
        }
    )
    db.add(row)
    db.flush()
    return row


def test_two_people_are_one_item_and_both_get_the_answer(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
) -> None:
    """Asking twice changes nothing. One answer closes the server for everyone."""
    first, second = member(db_session, test_user), member(db_session, test_user)
    with signed_in(app, first) as c:
        sent = c.post(PATH, json=ASK)
        assert sent.status_code == 200, sent.text
        again = c.post(PATH, json={**ASK, "reason": "Other words"})
        assert again.json()["id"] == sent.json()["id"]
        assert again.json()["reason"] == "Review pull requests"
    with signed_in(app, second) as c:
        assert c.post(PATH, json=ASK).status_code == 200
    rows = client.get(f"{INBOX}?kind=access").json()["items"]
    assert len(rows) == 1
    assert rows[0]["title"].endswith("and 1 more ask for GitHub")
    assert [r["reason"] for r in rows[0]["evidence"]["reasons"]] == [
        "Review pull requests"
    ] * 2
    assert client.get(f"{INBOX}/count").json()["by_kind"]["access"] == 1

    request_id = rows[0]["evidence"]["request_id"]
    assert client.get(f"{PATH}/{request_id}").json()["url"].startswith("https://api")
    server = connected(
        db_session, test_user, url=client.get(f"{PATH}/{request_id}").json()["url"]
    )
    done = client.post(
        f"{PATH}/{request_id}/answer", json={"server_id": str(server.id)}
    )
    assert done.status_code == 200, done.text
    assert done.json()["people"] == 2
    assert client.get(f"{INBOX}/count").json()["by_kind"]["access"] == 0
    for person in (first, second):
        with signed_in(app, person) as c:
            own = c.get(PATH).json()["items"]
            assert [(r["state"], r["server_id"]) for r in own] == [
                ("connected", str(server.id))
            ]
            shown = c.get(f"{INBOX}?state=decided&kind=access").json()["items"]
            assert [r["title"] for r in shown] == ["GitHub is connected"]
    repeat = client.post(f"{PATH}/{request_id}/answer", json={"reason": "Late"})
    assert repeat.status_code == 409


def test_a_decline_needs_a_reason_and_the_member_reads_it(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
) -> None:
    person = member(db_session, test_user)
    with signed_in(app, person) as c:
        key = c.post(PATH, json=ASK).json()["id"]
    assert client.post(f"{PATH}/{key}/answer", json={}).status_code == 422
    assert client.post(f"{PATH}/{key}/answer", json={"reason": " "}).status_code == 422
    answer = client.post(f"{PATH}/{key}/answer", json={"reason": "We use GitLab"})
    assert answer.json()["state"] == "declined"
    with signed_in(app, person) as c:
        [row] = c.get(f"{INBOX}?state=decided&kind=access").json()["items"]
        assert (row["title"], row["detail"]) == ("GitHub was declined", "We use GitLab")
        # A new request after an answer is a new item.
        assert c.post(PATH, json=ASK).json()["id"] != key
    actions = db_session.scalars(
        select(models.AuditLog.action).where(models.AuditLog.resource_id == key)
    ).all()
    assert set(actions) == {"server.requested", "server.request_answered"}


def test_members_cannot_answer_or_read_other_requests(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    roles: set[Any],
) -> None:
    """The permission is checked on the server, per account and per person."""
    person, colleague = member(db_session, test_user), member(db_session, test_user)
    with signed_in(app, person) as c:
        key = c.post(PATH, json=ASK).json()["id"]
        server = connected(db_session, test_user)
        for body in ({"reason": "No"}, {"server_id": str(server.id)}):
            assert c.post(f"{PATH}/{key}/answer", json=body).status_code == 403
        assert c.get(f"{PATH}/{key}").status_code == 403
    with signed_in(app, colleague) as c:
        assert c.get(PATH).json()["items"] == []
        assert c.post(f"{PATH}/{key}/withdraw").status_code == 404
    # An admin of another account sees and answers nothing here.
    roles.add(test_viewer_user.id)
    assert test_viewer_user.account_id != test_user.account_id
    with signed_in(app, test_viewer_user) as c:
        assert c.get(f"{PATH}/{key}").status_code == 404
        assert c.post(f"{PATH}/{key}/answer", json={"reason": "No"}).status_code == 404
        assert c.get(f"{INBOX}?kind=access").json()["items"] == []
    # The waiting row is only for people who can connect a server.
    assert not console_inbox.read_page(
        db_session, colleague, console_inbox.InboxAccess(), kind="access"
    )[0]
    assert client.post(PATH, json=ASK).status_code == 409


def test_the_account_authorizer_outranks_a_role_grant(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
) -> None:
    """A role that may connect servers shows nothing the account refuses."""
    person = member(db_session, test_user)
    with signed_in(app, person) as c:
        key = c.post(PATH, json=ASK).json()["id"]

    def refuse(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        assert ctx.account_id == test_user.account_id
        return (
            account_hooks.Decision("deny")
            if action == "create_mcp_servers"
            else account_hooks.ALLOW
        )

    assert client.get(f"{INBOX}?kind=access").json()["items"]
    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(refuse)
    try:
        inbox = client.get(f"{INBOX}?kind=access")
        assert inbox.json()["items"] == [] and key not in inbox.text
        assert client.get(f"{INBOX}/count").json()["by_kind"]["access"] == 0
        assert client.get(f"{PATH}/{key}").status_code == 403
        answer = client.post(f"{PATH}/{key}/answer", json={"reason": "No"})
        assert answer.status_code == 403
        # The same rule makes this person someone who asks.
        assert client.post(PATH, json=ASK).status_code == 200
    finally:
        account_hooks.register_authorizer(previous)
    assert client.get(f"{PATH}/{key}").json()["state"] == "pending"


def test_an_api_key_cannot_ask_or_answer(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
) -> None:
    """An agent must not raise or settle a request in a person's name."""
    person = member(db_session, test_user)
    with signed_in(app, person) as c:
        key = c.post(PATH, json=ASK).json()["id"]
        person._auth_api_key = object()
        assert c.post(PATH, json=ASK).status_code == 403
        assert c.get(PATH).status_code == 403
        del person._auth_api_key
    test_user._auth_api_key = object()
    try:
        answer = client.post(f"{PATH}/{key}/answer", json={"reason": "No"})
        assert answer.status_code == 403
    finally:
        del test_user._auth_api_key


def test_only_a_verified_server_of_this_account_answers(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    roles: set[Any],
) -> None:
    person = member(db_session, test_user)
    with signed_in(app, person) as c:
        key = c.post(PATH, json=ASK).json()["id"]
    unread = connected(db_session, test_user, last_scan_at=None, status="error")
    foreign = connected(db_session, test_viewer_user)
    for server, status in ((unread, 409), (foreign, 404)):
        answer = client.post(f"{PATH}/{key}/answer", json={"server_id": str(server.id)})
        assert answer.status_code == status
    with signed_in(app, person) as c:
        assert c.get(PATH).json()["items"][0]["state"] == "pending"
        assert c.post(f"{PATH}/{key}/withdraw").json()["state"] == "withdrawn"
        assert c.post(f"{PATH}/{key}/withdraw").status_code == 409


def test_a_listed_server_is_answered_with_that_server_only(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
) -> None:
    """Another vendor's server never counts as the listed one that was asked for."""
    entry = load_catalog().servers[0]
    with signed_in(app, member(db_session, test_user)) as c:
        key = c.post(PATH, json={"catalog_id": entry.id, "reason": "Need it"}).json()[
            "id"
        ]
    other = connected(db_session, test_user, url="https://mcp.other.example/mcp")
    refused = client.post(f"{PATH}/{key}/answer", json={"server_id": str(other.id)})
    assert refused.status_code == 409
    assert "not the server" in refused.json()["detail"]
    assert client.get(f"{PATH}/{key}").json()["state"] == "pending"
    asked = connected(db_session, test_user, url=entry.url + "?variant=1")
    answer = client.post(f"{PATH}/{key}/answer", json={"server_id": str(asked.id)})
    assert answer.json()["state"] == "connected"


def test_an_admin_may_answer_a_named_server_with_another_address(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
) -> None:
    body = {"name": "Tickets", "url": "https://old.example/mcp", "reason": "Need it"}
    with signed_in(app, member(db_session, test_user)) as c:
        key = c.post(PATH, json=body).json()["id"]
    server = connected(db_session, test_user, url="https://new.example/mcp")
    answer = client.post(f"{PATH}/{key}/answer", json={"server_id": str(server.id)})
    assert answer.json()["state"] == "connected"


@pytest.mark.parametrize("url", ["http://[fd00::10]:8080/mcp", "http://[fd00::10]/mcp"])
def test_an_ipv6_address_keeps_its_brackets(
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
    url: str,
) -> None:
    body = {"name": "Internal", "url": url, "reason": "Need it"}
    with signed_in(app, member(db_session, test_user)) as c:
        reply = c.post(PATH, json=body).json()
    assert reply["url"] == url
    row = db_session.get(models.ServerRequest, UUID(reply["id"]))
    assert row and row.server_key == "host:fd00::10"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/mcp",
        "https://user:secret@example.com/mcp",
        "https://example.com/mcp?token=secret",
        "https://example.com/mcp#secret",
        "javascript:alert(1)",
        "https://exa mple.com/",
        "https://example.com:bad/",
    ],
)
def test_an_address_never_carries_a_secret(
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
    url: str,
) -> None:
    with signed_in(app, member(db_session, test_user)) as c:
        body = {"name": "Internal", "url": url, "reason": "Need it"}
        assert c.post(PATH, json=body).status_code == 422
        assert c.get(PATH).json()["items"] == []


def test_requests_are_limited(
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A person has a bounded number waiting. Names group without case."""
    monkeypatch.setattr(server_request, "WAITING_LIMIT", 2)
    with signed_in(app, member(db_session, test_user)) as c:
        ask = lambda name: c.post(PATH, json={"name": name, "reason": "Need it"})  # noqa: E731
        assert ask("Wiki").json()["id"] == ask("wiki").json()["id"]
        assert ask("Billing").status_code == 200
        refused = ask("Payroll")
        assert refused.status_code == 409
        assert "requests waiting" in refused.json()["detail"]
        assert ask("two\nlines").status_code == 422


def test_requests_are_rate_limited(
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    roles: set[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_SERVER_REQUEST", "2/3600")
    with signed_in(app, member(db_session, test_user)) as c:
        codes = [c.post(PATH, json=ASK).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
