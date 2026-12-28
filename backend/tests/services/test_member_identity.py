"""A display name is for reading; the username stays the identity."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_person, crud_user
from preloop.plugins import account_hooks
from preloop.services.approval_outcome import approval_user_label
from preloop.services.session_optimization import SessionOptimizationService
from preloop.utils.redaction import omit_preloop_markers
from tests.endpoints.test_resource_detail_authorization import _resource


def _member(db: Session, near: Any, **values: Any) -> models.User:
    """Add a member with a generated username to the account of ``near``."""
    return crud_user.create(
        db,
        obj_in={
            "account_id": near.account_id,
            "username": f"member-{uuid4().hex}",
            "email": f"{uuid4().hex[:8]}@example.com",
            "full_name": "Jane Doe",
            "is_active": True,
            "email_verified": True,
            **values,
        },
    )


def _agent(db: Session, owner: models.User) -> models.ManagedAgent:
    """Add an agent that ``owner`` owns."""
    agent = _resource("managed_agent", owner)
    agent.owner_user_id = owner.id
    agent.session_source_id = uuid4().hex
    db.add(agent)
    db.flush()
    return agent


def _ids(listing: Any) -> set[str]:
    """Read the agent ids of a list response."""
    assert listing.status_code == 200, listing.text
    return {item["id"] for item in listing.json()["items"]}


def test_owner_filter_finds_a_member_with_a_generated_username(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """The name the page shows works as a filter, and so does the username."""
    owner = _member(db_session, test_user)
    agent = _agent(db_session, owner)
    _agent(db_session, test_user)
    [shown] = [
        item
        for item in client.get("/api/v1/agents").json()["items"]
        if item["id"] == str(agent.id)
    ]
    assert shown["owner_username"] == owner.username
    assert shown["owner_display_name"] == "Jane Doe"
    for params in (
        {"owner": shown["owner_display_name"]},
        {"owner": "  jane   doe "},
        {"owner": owner.email.upper()},
        {"owner": owner.username},
        {"owner_username": shown["owner_username"]},
    ):
        assert _ids(client.get("/api/v1/agents", params=params)) == {str(agent.id)}
    # The username parameter is an exact identity and never a display name.
    for params in ({"owner_username": "Jane Doe"}, {"owner": "Jane"}):
        assert _ids(client.get("/api/v1/agents", params=params)) == set()


def test_owner_filter_stays_in_the_account(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """A member of another account with that name gives no result."""
    account = models.Account(organization_name="Other")
    db_session.add(account)
    db_session.flush()
    other = _member(db_session, account_near(account))
    _agent(db_session, other)
    response = client.get("/api/v1/agents", params={"owner": "Jane Doe"})
    assert _ids(response) == set()


def account_near(account: models.Account) -> Any:
    """Give ``_member`` the account id under the name it reads."""
    return type("Near", (), {"account_id": account.id})


def test_members_with_one_display_name_stay_separate(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Equal names keep their own usernames, labels and owner filters."""
    owners = [_member(db_session, test_user) for _ in range(2)]
    agents = [_agent(db_session, owner) for owner in owners]
    items = {i["id"]: i for i in client.get("/api/v1/agents").json()["items"]}
    for owner, agent in zip(owners, agents, strict=True):
        shown = items[str(agent.id)]
        assert shown["owner_username"] == owner.username
        assert shown["owner_display_name"] == f"Jane Doe ({owner.email})"
        for params in (
            {"owner": shown["owner_display_name"]},
            {"owner_username": owner.username},
        ):
            assert _ids(client.get("/api/v1/agents", params=params)) == {str(agent.id)}


def test_directory_finds_owners_by_the_name_it_shows(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """The search term and the filter take a name with spaces, or a username."""
    owner = _member(db_session, test_user)
    agent = _agent(db_session, owner)
    _agent(db_session, test_user)
    path = "/api/v1/agents/directory"
    for params in (
        {"query": 'owner:"Jane Doe"'},
        {"query": f"owner:{owner.username}"},
        {"owner": "Jane Doe"},
        {"owner": owner.username},
    ):
        response = client.get(path, params=params)
        assert _ids(response) == {str(agent.id)}, params
        [item] = response.json()["items"]
        assert item["owner"] == "Jane Doe"
    assert _ids(client.get(path, params={"query": 'owner:"Jane"'})) == set()


def test_a_new_display_name_changes_no_authorization_attribute(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """A member cannot take another owner's name to match an access rule."""
    owner = _member(db_session, test_user, full_name="Jane Doe")
    target = _member(db_session, test_user, full_name="John Doe")
    agent = _agent(db_session, owner)
    seen: list[dict[str, Any]] = []

    def record(ctx: Any, action: str, resource: Any = None) -> Any:
        if action == account_hooks.ACTION_RESOURCE_VIEW:
            seen.append(dict(resource))
        return account_hooks.Decision("allow")

    def attributes() -> list[dict[str, Any]]:
        seen.clear()
        assert client.get("/api/v1/agents").status_code == 200
        assert client.get(f"/api/v1/agents/{agent.id}").status_code == 200
        assert len(seen) >= 2
        return [dict(item) for item in seen]

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(record)
    try:
        before = attributes()
        for name in ("John Doe", target.username, None):
            owner.full_name = name
            db_session.flush()
            db_session.expire_all()
            assert attributes() == before
        assert {item["owner_username"] for item in before} == {owner.username}
        assert "Jane Doe" not in str(before)
    finally:
        account_hooks.register_authorizer(previous)


def test_who_answered_an_agent_stays_unambiguous(
    db_session: Session, test_user: Any
) -> None:
    """The agent reads the verified address, which nobody can copy."""
    answered = _member(db_session, test_user)
    account_id = str(test_user.account_id)
    for name in ("Jane Doe", test_user.full_name, None):
        answered.full_name = name
        db_session.flush()
        label = approval_user_label(
            db_session, account_id, answered.id, prefer_email=True
        )
        assert label == answered.email


def test_an_unverified_address_never_names_who_answered(
    db_session: Session, test_user: Any
) -> None:
    """A member can type another person's address into their own profile."""
    account_id = str(test_user.account_id)
    target = "colleague@example.com"
    _member(db_session, test_user, email=target, email_verified=False)
    chosen = _member(db_session, test_user, username="jane.doe")
    generated = _member(db_session, test_user, full_name=target)
    lookalike = _member(db_session, test_user, username="other@example.com")
    for member, expected in (
        (chosen, "jane.doe"),
        (generated, f"member {generated.id}"),
        (lookalike, f"member {lookalike.id}"),
    ):
        crud_person.update_profile(
            db_session,
            membership_id=member.id,
            changes={"email": target},
            commit=False,
        )
        db_session.flush()
        db_session.expire(member)
        assert member.email == target
        label = approval_user_label(
            db_session, account_id, member.id, prefer_email=True
        )
        assert label == expected


def test_applier_names_take_one_query(db_session: Session, test_user: Any) -> None:
    """A page of applied actions does not query once per action."""
    people = [_member(db_session, test_user) for _ in range(5)]
    account = models.Account(organization_name="Other")
    db_session.add(account)
    db_session.flush()
    outsider = _member(db_session, account_near(account))
    own = db_session.get(models.Account, test_user.account_id)
    assert own is not None
    rows = [SimpleNamespace(applied_by=p.username) for p in [*people, outsider]] * 3
    rows.append(SimpleNamespace(applied_by=None))
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        names = SessionOptimizationService(db_session)._applier_names(rows, account=own)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert names == {p.username: f"Jane Doe ({p.email})" for p in people}
    assert len(statements) == 1


def test_approval_arguments_hide_only_the_generated_handle() -> None:
    """The name stays, and an argument with another value is never hidden."""
    handle = f"member-{uuid4().hex}"
    args = {
        "requested_by_username": handle,
        "requested_by_display_name": "Jane Doe",
    }
    assert omit_preloop_markers(args) == {"requested_by_display_name": "Jane Doe"}
    chosen = {**args, "requested_by_username": "member-support"}
    assert omit_preloop_markers(chosen) == chosen
    alone = {"requested_by_username": handle}
    assert omit_preloop_markers(alone) == alone
