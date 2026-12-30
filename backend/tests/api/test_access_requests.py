"""Access scope, race and rollback regressions on the PostgreSQL fixtures."""

from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import access_requests as api
from preloop.models import crud, models
from preloop.models.crud import (
    access_directory,
    access_request,
    console_inbox,
    tool_sets,
)
from tests.api.console_inbox_support import request, workflow
from tests.api.test_tool_sets import server
from tests.permission_helpers import grant_permission


@pytest.fixture
def reviewer(db_session: Session, test_user: models.User) -> models.User:
    """Make the viewer an independent account administrator."""
    account = crud.crud_account.get(db_session, id=test_user.account_id)
    assert account
    crud.crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    return test_user


def selection(db: Session, user: models.User, name: str) -> models.ToolSet:
    """Save an editable selection with built-ins off."""
    return tool_sets.save(
        db,
        user.account_id,
        user.id,
        None,
        name=name,
        slug=name,
        description="",
        enabled=True,
        include_builtins=False,
        members=set(),
    )


def member(db: Session, owner: models.User) -> models.User:
    """An active independent membership in this account."""
    name = f"member-{uuid4().hex[:8]}"
    return crud.crud_user.create(
        db,
        obj_in=dict(
            username=name,
            email=f"{name}@example.com",
            account_id=owner.account_id,
            is_active=True,
            user_source="local",
            email_verified=True,
        ),
    )


def refusal(db: Session, owner: models.User) -> models.ApprovalRequest:
    """Use a real prefixed upstream tool and a server-stamped requester."""
    route = server(db, owner)
    config = models.ToolConfiguration(
        account_id=owner.account_id,
        tool_name="desk_read",
        tool_source="mcp",
        upstream_name="read",
        mcp_server_id=route.id,
        is_enabled=True,
    )
    db.add(config)
    db.flush()
    return request(
        db,
        owner,
        workflow(db, owner),
        status="declined",
        tool_name="desk_read",
        tool_configuration_id=config.id,
        rule_context={"requester_user_id": str(owner.id)},
    )


def test_self_scope_and_repeat(
    client: TestClient,
    db_session: Session,
    reviewer: models.User,
    test_viewer_user: models.User,
) -> None:
    """No subject override or foreign refusal. Withdrawal closes one pending item."""
    case = refusal(db_session, reviewer)
    foreign = refusal(db_session, test_viewer_user)
    path = "/api/v1/access-requests"
    payload = {"target": str(case.id), "reason": "Need to read tickets"}
    assert client.get("/api/v1/me/effective-access?subject_id=other").status_code == 422
    assert (
        client.post(path, json={**payload, "subject_id": str(reviewer.id)}).status_code
        == 422
    )
    assert (
        client.post(path, json={**payload, "target": str(foreign.id)}).status_code
        == 404
    )
    first = client.post(path, json=payload)
    assert first.status_code == 200, first.text
    assert client.post(path, json=payload).json() == first.json()
    key = first.json()["id"]
    assert client.get(f"{path}/{key}/preview").status_code == 403
    assert client.post(f"{path}/{key}/withdraw").json()["state"] == "withdrawn"
    assert client.post(f"{path}/{key}/withdraw").status_code == 409
    assert client.post(path, json=payload).json()["id"] != key


def test_private_decision_and_inbox(
    db_session: Session, reviewer: models.User, client: TestClient
) -> None:
    """Another reviewer, stale input and a shared set cannot widen the grant."""
    db = db_session
    user = member(db, reviewer)
    grant_permission(db, user, "view_approvals")
    old = selection(db, user, "shared")
    tool_sets.bind_principal(db, user.account_id, "users", user.id, old.id)
    case = refusal(db, user)
    pending = api.ask(api.Ask(target=case.id, reason="Review one tool"), user, db)
    rid = pending["id"]
    path = f"/api/v1/access-requests/{rid}"
    assert client.get(path).status_code == 404
    assert (
        client.get(f"/api/v1/me/effective-access?request_id={rid}").status_code == 404
    )
    assert client.post(path + "/withdraw").status_code == 404
    rows = client.get("/api/v1/console/inbox?kind=access").json()["items"]
    assert len(rows) == 1 and rows[0]["evidence"]["requested"] == "read"
    assert "cus_example" not in str(rows)
    assert client.get("/api/v1/console/inbox/count").json()["by_kind"]["access"] == 1
    assert not console_inbox.read_page(
        db, user, console_inbox.InboxAccess(), kind="access"
    )[0]
    review = client.get(path + "/preview").json()
    assert review.get("can_grant"), review
    old.name = "Changed"
    db.commit()
    assert (
        client.post(
            path + "/decision", json={"revision": review["revision"], "approved": True}
        ).status_code
        == 409
    )
    assert user.tool_set_id == old.id
    review = client.get(path + "/preview").json()
    choice = {"revision": review["revision"], "approved": True}
    assert client.post(path + "/decision", json=choice).json()["state"] == "granted"
    assert client.post(path + "/decision", json=choice).status_code == 409
    assert user.tool_set_id != old.id and not old.members
    assert not client.get("/api/v1/console/inbox?kind=access").json()["items"]
    decided = console_inbox.read_page(
        db, user, console_inbox.InboxAccess(), kind="access", state="decided"
    )[0]
    assert len(decided) == 1 and not decided[0]["eligible"]
    assert case.status == "declined"


def test_binding_revision_revoke_and_clear(
    client: TestClient, db_session: Session, reviewer: models.User
) -> None:
    """A stale assignment cannot replace another grant, and clear differs from deny."""
    db = db_session
    item = selection(db, reviewer, "start")
    path = "/api/v1/access-bindings"
    payload: dict[str, Any] = dict(
        kind="users", subject_id=str(reviewer.id), action="revoke"
    )

    def save() -> Any:
        """Use exactly the server revision."""
        review = client.post(path + "/preview", json=payload).json()
        return client.put(path, json={**payload, "revision": review["revision"]})

    stale = client.post(path + "/preview", json=payload).json()
    tool_sets.bind_principal(db, reviewer.account_id, "users", reviewer.id, item.id)
    assert (
        client.put(path, json={**payload, "revision": stale["revision"]}).status_code
        == 409
    )
    assert save().json()["current"] == "No tools"
    empty = reviewer.tool_set_id
    surface = tool_sets.resolve(
        db, reviewer.account_id, None, None, user_id=reviewer.id
    )
    assert empty and surface and not surface.allows(None, "read")
    assert all(
        row["name"] != "No tools"
        for row in tool_sets.export_policy_sets(db, reviewer.account_id)
    )
    assert (
        client.put(
            f"/api/v1/tool-sets/principals/users/{reviewer.id}",
            json={"tool_set_id": str(item.id), "revision": stale["revision"]},
        ).status_code
        == 409
    )
    assert (
        client.put(
            f"/api/v1/tool-sets/{empty}", json={"name": "Test", "slug": "test"}
        ).status_code
        == 409
    )
    payload["action"] = "clear"
    assert save().json()["current"] == "No assigned set"
    assert reviewer.tool_set_id is None


def test_team_review_and_directory(
    client: TestClient, db_session: Session, reviewer: models.User
) -> None:
    """Page and count independently. A membership edit invalidates a removal."""
    db = db_session
    team = crud.crud_team.create(
        db,
        obj_in=dict(
            account_id=reviewer.account_id,
            name="Support",
            tool_set_id=selection(db, reviewer, "limited").id,
        ),
    )
    crud.crud_team.add_member(db, team_id=team.id, user_id=reviewer.id)
    path = f"/api/v1/teams/{team.id}"
    review = client.get(path + "/review?action=delete").json()
    assert review["members"][0]["affected"]
    assert client.get("/api/v1/team-directory?count=true").json()["matched"] == 1
    page = client.get("/api/v1/access-directory?limit=1").json()
    more = client.get(
        "/api/v1/access-directory", params={"cursor": page["next_cursor"]}
    ).json()
    assert page["items"][0]["id"] not in [r["id"] for r in more["items"]]
    assert (
        client.get("/api/v1/access-directory?source=inherited&count=true").json()[
            "matched"
        ]
        == 1
    )
    crud.crud_team.add_member(db, team_id=team.id, user_id=member(db, reviewer).id)
    assert (
        client.delete(path, params={"revision": review["revision"]}).status_code == 409
    )
    assert (
        client.get(f"/api/v1/person-access/{reviewer.id}").json()["limits"][0]["name"]
        == "limited"
    )


def test_inherited_refusal_and_decline(
    client: TestClient, db_session: Session, reviewer: models.User
) -> None:
    """An inherited ceiling survives a private exception and blocks confirmation."""
    db = db_session
    user = member(db, reviewer)
    grant_permission(db, user, "view_approvals")
    old = selection(db, user, "direct")
    tool_sets.bind_principal(db, user.account_id, "users", user.id, old.id)
    team = crud.crud_team.create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            name="Support",
            tool_set_id=selection(db, user, "strict").id,
        ),
    )
    crud.crud_team.add_member(db, team_id=team.id, user_id=user.id)
    case = refusal(db, user)
    pending = api.ask(api.Ask(target=case.id, reason="Read one tool"), user, db)
    path = f"/api/v1/access-requests/{pending['id']}"
    comparison = client.get(path + "/preview").json()
    assert not comparison["can_grant"] and comparison["blocked_by"] == "strict"
    assert "cus_example" not in str(comparison)
    choice = {"approved": True, "revision": comparison["revision"]}
    assert client.post(path + "/decision", json=choice).status_code == 409
    choice["approved"] = False
    assert client.post(path + "/decision", json=choice).status_code == 422
    response = client.post(
        path + "/decision", json={**choice, "reason": "Needs a different workflow"}
    )
    assert response.json()["state"] == "declined"
    assert (
        api.status(pending["id"], user, db)["decision_reason"]
        == "Needs a different workflow"
    )
    assert user.tool_set_id == old.id
    assert api.assignments(api.DirectoryQuery(), user, db)["items"] == []
    with pytest.raises(HTTPException) as denied:
        api.compare(pending["id"], user, db)
    assert denied.value.status_code == 403


def test_sign_in_and_lost_membership(
    client: TestClient, db_session: Session, reviewer: models.User
) -> None:
    """A missing connection is conditional and is never projected as access given."""
    db = db_session
    user = member(db, reviewer)
    grant_permission(db, user, "view_approvals")
    old = selection(db, user, "direct")
    tool_sets.bind_principal(db, user.account_id, "users", user.id, old.id)
    case = refusal(db, user)
    target = access_request.refusal(db, user, case.id)
    assert target.server
    target.server.connection_mode = "per_member"
    target.server.auth_type = "bearer"
    db.commit()
    pending = api.ask(api.Ask(target=case.id, reason="Read one tool"), user, db)
    path = f"/api/v1/access-requests/{pending['id']}"
    comparison = client.get(path + "/preview").json()
    assert comparison["can_grant"], comparison
    assert comparison["after"]["if_signed_in"] == "allowed"
    choice = {"approved": True, "revision": comparison["revision"]}
    assert (
        client.post(path + "/decision", json=choice).json()["state"]
        == "sign_in_required"
    )
    own = api.own_access(api.SelfScope(), user, db)
    assert own["servers"] == [
        dict(id=target.server.id, name="Support", state="disconnected")
    ]
    assert not own["can_manage"]
    user.is_active = False
    db.commit()
    with pytest.raises(HTTPException) as expired:
        api.status(pending["id"], user, db)
    assert expired.value.status_code == 404


def test_team_role_and_tool_deltas(
    client: TestClient, db_session: Session, reviewer: models.User
) -> None:
    """A second independent role source cancels role loss but still widens reach."""
    db = db_session
    server(db, reviewer)
    user = member(db, reviewer)
    team = crud.crud_team.create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            name="Support",
            tool_set_id=selection(db, user, "none").id,
        ),
    )
    role = crud.crud_role.create(
        db, obj_in=dict(account_id=user.account_id, name="Reader")
    )
    crud.crud_team_role.assign_role(db, team_id=team.id, role_id=role.id)
    crud.crud_team.add_member(db, team_id=team.id, user_id=user.id)
    url = f"/api/v1/teams/{team.id}/review?action=remove&user_id={user.id}"
    row = client.get(url).json()["members"][0]
    assert row["lost"] == ["Reader"] and (row["before"], row["after"]) == (0, 1)
    crud.crud_user_role.assign_role(db, user_id=user.id, role_id=role.id)
    updated = client.get(url).json()
    assert updated["members"][0]["lost"] == []
    assert (
        client.delete(
            f"/api/v1/teams/{team.id}/members/{user.id}",
            params={"revision": updated["revision"]},
        ).status_code
        == 204
    )
    assert tool_sets.resolve(db, user.account_id, None, None, user_id=user.id) is None


def test_first_call_and_recent_page(
    client: TestClient, db_session: Session, reviewer: models.User
) -> None:
    """Keep the original first call even when a newer page or another actor exists."""
    from datetime import UTC, datetime, timedelta

    db = db_session
    user = member(db, reviewer)
    now = datetime.now(UTC)
    db.add(
        models.UserInvitation(
            account_id=user.account_id,
            email="member@example.com",
            invited_by=reviewer.id,
            status="accepted",
            accepted_by=user.id,
            accepted_at=now,
            expires_at=now + timedelta(days=1),
        )
    )
    for actor in [reviewer, user]:
        session = models.RuntimeSession(
            account_id=actor.account_id,
            session_source_type="custom",
            session_source_id=str(actor.id),
            runtime_principal_type="user",
            runtime_principal_id=str(actor.id),
            started_at=now,
        )
        db.add(session)
        db.flush()
        for i in [-1, 1, 2]:
            db.add(
                models.RuntimeSessionActivity(
                    account_id=actor.account_id,
                    runtime_session_id=session.id,
                    activity_type="tool_call",
                    server_name="Support",
                    tool_name=f"read{i}",
                    summary="hidden value",
                    timestamp=now + timedelta(seconds=i),
                )
            )
    db.commit()
    path = f"/api/v1/person-access/{user.id}/activity"
    page = client.get(path + "?limit=1").json()
    assert page["first"]["tool_name"] == "read1"
    assert page["items"][0]["tool_name"] == "read2"
    assert "hidden value" not in str(page)
    assert client.get(path + "?count=true").json()["total"] == 3
    assert (
        client.get(path, params={"cursor": page["next_cursor"]}).json()["items"][0][
            "tool_name"
        ]
        == "read1"
    )


def test_member_calls_without_a_session_are_listed(
    client: TestClient, db_session: Session, reviewer: models.User
) -> None:
    """A signed-in app or personal key leaves audit rows and no session."""
    from datetime import UTC, datetime, timedelta

    db = db_session
    user, other = member(db, reviewer), member(db, reviewer)
    shop = models.MCPServer(
        account_id=user.account_id, name="Shop", url="https://shop.example.com/mcp"
    )
    db.add(shop)
    db.flush()
    start = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=1)

    def call(minute: int, name: str, status: str, **details: Any) -> None:
        actor = details.pop("actor", user)
        db.add(
            models.AuditLog(
                account_id=user.account_id,
                user_id=actor.id,
                action="tool_call",
                resource_type="tool",
                resource_id=name,
                status=status,
                timestamp=start + timedelta(minutes=minute),
                details={
                    "tool_name": name,
                    "tool_args": {"note": "hidden value"},
                    "upstream_identity": {
                        "owner_kind": "server",
                        "owner_id": str(shop.id),
                    },
                    **details,
                },
            )
        )

    call(
        0,
        "list_orders",
        "executed",
        api_key_name="Laptop",
        runtime_principal_type="api_key",
    )
    call(1, "refund", "pending_approval", correlation_id="call-1")
    call(2, "refund", "declined", correlation_id="call-1")
    call(3, "held", "pending_approval", correlation_id="call-2")
    # Its session row is the one listed; the audit copy must not repeat it.
    call(4, "in_session", "executed", runtime_session_id=str(uuid4()))
    call(5, "someone_else", "executed", actor=other)
    # An agent and a flow run use this member's key; the calls are not theirs.
    for kind in ("managed_agent", "flow_execution"):
        call(6, kind, "denied", runtime_principal_type=kind)
    call(7, "older_agent_row", "denied", managed_agent_id=str(uuid4()))
    db.commit()

    path = f"/api/v1/person-access/{user.id}/activity"
    page = client.get(path + "?limit=2").json()
    assert page["first"]["tool_name"] == "list_orders"
    assert page["first"]["connection"] == "Laptop"
    assert [(r["tool_name"], r["status"]) for r in page["items"]] == [
        ("held", "pending_approval"),
        ("refund", "declined"),
    ]
    assert page["items"][0]["server_name"] == "Shop"
    assert page["items"][0]["runtime_session_id"] is None
    assert "hidden value" not in str(page)
    rest = client.get(path, params={"cursor": page["next_cursor"]}).json()
    assert [r["tool_name"] for r in rest["items"]] == ["list_orders"]
    assert client.get(path + "?count=true").json() == {"total": 3, "matched": 3}
    with patch.object(access_directory, "ACTIVITY_COUNT_LIMIT", 2):
        assert client.get(path + "?count=true").json() == {
            "total": 2,
            "matched": 2,
            "total_more": True,
            "matched_more": True,
        }


def test_changed_saved_result_rolls_back(
    client: TestClient,
    db_session: Session,
    reviewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refusal at final verification rolls back the copy, status and delivery."""
    db = db_session
    owner = member(db, reviewer)
    grant_permission(db, owner, "view_approvals")
    old = selection(db, owner, "limited")
    tool_sets.bind_principal(db, owner.account_id, "users", owner.id, old.id)
    case = refusal(db, owner)
    row = api.ask(api.Ask(target=case.id, reason="Lookup"), owner, db)
    path = f"/api/v1/access-requests/{row['id']}"
    review = client.get(path + "/preview").json()
    assert review["can_grant"]
    original = api._call

    def changed(
        db: Session,
        user: models.User,
        target: access_request.Refusal,
        proposal: api.ProposedSet | None,
    ) -> dict[str, Any]:
        """Simulate a newly effective block after saving the private copy."""
        if user.tool_set_id != old.id:
            return dict(outcome="blocked", if_signed_in=None)
        return original(db, user, target, proposal)

    monkeypatch.setattr(api, "_call", changed)
    assert (
        client.post(
            path + "/decision", json={"revision": review["revision"], "approved": True}
        ).status_code
        == 409
    )
    assert api.status(row["id"], owner, db)["state"] == "pending"
    assert owner.tool_set_id == old.id
    assert len(tool_sets.list_sets(db, reviewer.account_id)) == 1
    assert client.get("/api/v1/console/inbox/count").json()["by_kind"]["access"] == 1


def test_reviewer_visibility_and_stale_refusal(
    client: TestClient,
    db_session: Session,
    reviewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Own-work restrictions, changed approval and hidden case cannot leak detail."""
    db = db_session
    user = member(db, reviewer)
    grant_permission(db, user, "view_approvals")
    case = refusal(db, user)
    pending = api.ask(api.Ask(target=case.id, reason="Read one tool"), user, db)
    path = f"/api/v1/access-requests/{pending['id']}"
    with monkeypatch.context() as patch:
        patch.setattr(api, "can_view_others_work", lambda *args: False)
        patch.setattr(
            "preloop.services.member_scope.can_view_others_work", lambda *args: False
        )
        assert client.get(path + "/preview").status_code == 403
        assert (
            client.get("/api/v1/console/inbox/count").json()["by_kind"]["access"] == 0
        )
        assert not client.get(f"/api/v1/person-access/{user.id}").json()[
            "can_view_activity"
        ]
        assert (
            client.get(f"/api/v1/person-access/{user.id}/activity").json()["items"]
            == []
        )
    revision = client.get(path + "/preview").json()["revision"]
    case.status = "expired"
    db.commit()
    assert (
        client.post(
            path + "/decision", json={"revision": revision, "approved": True}
        ).status_code
        == 404
    )
    me = api.own_access(api.SelfScope(request_id=pending["id"]), user, db)
    assert me["request"]["state"] == "pending" and "tool" not in me
    assert api.withdraw(pending["id"], user, db)["state"] == "withdrawn"


def test_two_reviewers_cannot_exchange_or_replay_decisions(
    db_session: Session, reviewer: models.User
) -> None:
    """Interleave two authorized reviews and keep the first confirmed result."""
    db = db_session
    owner = member(db, reviewer)
    grant_permission(db, owner, "view_approvals")
    other = member(db, reviewer)
    grant_permission(db, other, "view_approvals")
    other.is_superuser = True
    db.commit()
    old = selection(db, owner, "restricted")
    tool_sets.bind_principal(db, owner.account_id, "users", owner.id, old.id)
    case = refusal(db, owner)
    rid = api.ask(api.Ask(target=case.id, reason="Review one tool"), owner, db)["id"]
    first = api.compare(rid, reviewer, db)
    second = api.compare(rid, other, db)
    assert first["can_grant"] and second["can_grant"]
    assert first["revision"] != second["revision"]
    grant = api.AccessDecision(revision=first["revision"], approved=True)
    with pytest.raises(HTTPException) as exchanged:
        api.decide(rid, grant, other, db)
    assert exchanged.value.status_code == 409
    decline = api.AccessDecision(
        revision=second["revision"], approved=False, reason="Keep the current limit"
    )
    assert api.decide(rid, decline, other, db)["state"] == "declined"
    with pytest.raises(HTTPException) as stale:
        api.decide(rid, grant, reviewer, db)
    assert stale.value.status_code == 409
    assert api.status(rid, owner, db)["state"] == "declined"
    assert owner.tool_set_id == old.id
    decided, _ = console_inbox.read_page(
        db, owner, console_inbox.InboxAccess(), kind="access", state="decided"
    )
    assert [entry["id"] for entry in decided] == [f"access:{rid}"]


def test_agent_access_review_cannot_grant_a_role(
    db_session: Session,
    reviewer: models.User,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviewers may close a refusal, never apply a tool binding or toggle the agent."""
    from preloop.models.crud import console_preference

    db = db_session
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    user = member(db, reviewer)
    row = access_request.submit_agent(db, user, "no_access", "Review scheduled work")
    db.commit()
    path = f"/api/v1/access-requests/{row.id}"
    assert client.get(path + "/preview").status_code == 404
    console_preference.update(
        db,
        reviewer,
        revision=console_preference.get(db, reviewer).revision,
        changes={"new_console": True},
    )
    (item,) = client.get("/api/v1/console/inbox?kind=access").json()["items"]
    assert item["evidence"]["agent_access"] and not item["evidence"]["refused_case_id"]
    review = client.get(path + "/preview").json()
    assert review["agent_access"] and not review["can_grant"]
    choice = dict(revision=review["revision"], approved=True)
    assert client.post(path + "/decision", json=choice).status_code == 409
    choice.update(approved=False, reason="Unavailable")
    result = client.post(path + "/decision", json=choice)
    assert result.status_code == 200 and result.json()["state"] == "declined"
    assert result.json()["case_id"] is None and not user.tool_set_id
    assert not client.get("/api/v1/console/inbox?kind=access").json()["items"]


def test_person_summary_carries_scoped_identity(
    client: TestClient, db_session: Session, reviewer: models.User
) -> None:
    """A permitted viewer sees email, username and member since, as Classic did."""
    user = member(db_session, reviewer)
    db_session.commit()
    data = client.get(f"/api/v1/person-access/{user.id}").json()
    assert data["email"] == user.email
    assert data["username"] == user.username
    assert data["member_since"]


def test_person_summary_withholds_identity_from_unpermitted_viewer(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Without view_users the summary, and so the identity, stays refused."""
    user = member(db_session, test_user)
    db_session.commit()
    with patch(
        "preloop.api.endpoints.access_requests.user_holds_permission",
        return_value=False,
    ):
        response = client.get(f"/api/v1/person-access/{user.id}")
    assert response.status_code == 403
    assert user.email not in response.text
