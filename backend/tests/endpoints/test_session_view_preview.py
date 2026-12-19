"""A draft share uses the same member, visibility and turn checks as a read."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_preference, crud_account, crud_user
from preloop.plugins import account_hooks
from tests.endpoints.test_agent_sessions import _session
from tests.endpoints.test_session_saved_search_api import (
    SAVED_URL,
    VIEW_PARAMS,
    _act_as,
    _colleague,
)
from tests.permission_helpers import grant_permission
from tests.services import test_flow_conversations

thread = test_flow_conversations.thread
PREVIEW = SAVED_URL + "/preview"
MEMBERS = PREVIEW + "/members"


@pytest.fixture
def member(db_session: Session, test_user: models.User) -> models.User:
    """Enable the author's new console and add an independent reader."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    return _colleague(db_session, test_user.account_id)


def _body(member: models.User, **changes: Any) -> dict[str, Any]:
    """Build the same definition used on save."""
    return {
        "member_id": str(member.id),
        "draft": {
            "name": "Example view",
            "query": "",
            "filters": {"version": 2, "state": "live"},
            "visibility": "account",
            **changes,
        },
    }


def test_preview_matches_actual_view_and_turn(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    member: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No preview writes. Saving rechecks visibility and reruns as the reader."""
    row = _session(db_session, test_user, prompt="hidden message")
    row.title = "specific search"
    db_session.commit()
    body = _body(member, query="specific")
    response = client.post(PREVIEW, json=body)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"definition": "allowed", "turn": "allowed"}
    assert client.get(SAVED_URL, params=VIEW_PARAMS).json()["items"] == []
    assert client.post(PREVIEW, json=_body(member, query="other")).json() == {
        "definition": "allowed",
        "turn": "indeterminate",
    }
    assert client.post(PREVIEW, json=_body(member, visibility="private")).json() == {
        "definition": "blocked",
        "turn": "indeterminate",
    }
    saved = client.post(SAVED_URL, params=VIEW_PARAMS, json=body["draft"]).json()
    path = SAVED_URL + "/" + saved["id"]
    body["saved_search_id"] = saved["id"]
    assert client.post(PREVIEW, json=body).status_code == 404
    monkeypatch.setattr(
        "preloop.services.member_scope.members_have_full_access", lambda: False
    )
    monkeypatch.setattr(
        "preloop.services.member_scope.user_holds_permission", lambda *args: False
    )
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    crud_account.update(
        db_session, db_obj=account, obj_in={"members_view_others_work": False}
    )
    assert client.post(PREVIEW, params=VIEW_PARAMS, json=body).json() == {
        "definition": "allowed",
        "turn": "blocked",
    }
    assert client.get(path, params=VIEW_PARAMS).json()["run_count"] == 0
    _act_as(app, member)
    assert client.get(path, params=VIEW_PARAMS).status_code == 200
    assert (
        client.post(path + "/run", params=VIEW_PARAMS).json()["search"]["items"] == []
    )
    assert client.get(f"/api/v1/runtime-sessions/{row.id}/turns").status_code == 404
    monkeypatch.undo()
    # The account still restricts members to their own work.
    grant_permission(db_session, member, "view_others_work")
    assert client.post(path + "/run", params=VIEW_PARAMS).json()["search"]["items"][0][
        "id"
    ] == str(row.id)
    assert client.get(f"/api/v1/runtime-sessions/{row.id}/turns").json()["items"]


def test_preview_never_probes_another_directory(
    client: TestClient, db_session: Session, member: models.User, test_user: models.User
) -> None:
    """Only selectable, active peers are visible and errors reveal no membership."""
    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    foreign = _colleague(db_session, other.id, email="outside@example.com")
    choices = client.get(MEMBERS)
    assert choices.status_code == 200
    assert choices.headers["cache-control"] == "no-store"
    assert [r["id"] for r in choices.json()["items"]] == [str(member.id)]
    assert set(choices.json()["items"][0]) == {"id", "name"}
    crud_user.deactivate(db_session, user_id=member.id)
    assert not client.get(MEMBERS).json()["items"]
    for unavailable in (test_user.id, uuid4(), foreign.id, member.id):
        result = client.post(
            PREVIEW, json={**_body(member), "member_id": str(unavailable)}
        )
        assert result.status_code == 404
        assert result.json() == {"detail": "Preview unavailable"}


def test_member_gate_and_authorizer(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    member: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A denied member gets no definition even when the author can read it."""

    def decide(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action == "view_runtime_sessions" and ctx.user.id == member.id:
            return account_hooks.Decision("deny", reason="hidden detail")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", decide)
    assert client.post(PREVIEW, json=_body(member)).json() == {
        "definition": "blocked",
        "turn": "blocked",
    }


@pytest.mark.parametrize("denied", ["view_users", "share_session_searches"])
def test_operator_denial_hides_directory(
    client: TestClient,
    member: models.User,
    monkeypatch: pytest.MonkeyPatch,
    denied: str,
) -> None:
    """The authorizer may withdraw a permission even for the primary member."""

    def deny_action(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action == denied:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", deny_action)
    assert client.get(MEMBERS).status_code == 404
    assert client.post(PREVIEW, json=_body(member)).status_code == 404


def test_hosted_sample_and_invalid_draft(
    client: TestClient,
    member: models.User,
    thread: models.FlowConversation,
) -> None:
    """Typed hosted samples resolve without an invented runtime or a fallback."""
    body = _body(member, filters={"version": 2, "source": "hosted"})
    assert client.post(PREVIEW, json=body).json() == {
        "definition": "allowed",
        "turn": "allowed",
    }
    body["draft"]["filters"]["source"] = "cli"
    assert client.post(PREVIEW, json=body).json()["turn"] == "indeterminate"
    body["draft"]["filters"] = {"version": 2}
    assert client.post(PREVIEW, json=body).status_code == 422
    invalid = {**_body(member, query="sensitive words"), "session_id": str(thread.id)}
    response = client.post(PREVIEW, json=invalid)
    assert response.status_code == 422
    assert (
        "sensitive words" not in response.text and str(thread.id) not in response.text
    )


def test_permission_revoked_after_preview(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    member: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The role resolver, actual saved view and preview agree after revocation."""
    from preloop.models.crud import crud_role, crud_user_role
    from preloop.utils import permissions

    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    body = _body(member)
    saved = client.post(SAVED_URL, params=VIEW_PARAMS, json=body["draft"]).json()
    path = SAVED_URL + "/" + saved["id"]
    assert client.post(PREVIEW, json=body).json()["definition"] == "allowed"
    role = crud_role.get_by_name(db_session, name="viewer")
    assert role
    assert crud_user_role.remove_role(db_session, user_id=member.id, role_id=role.id)
    assert client.post(PREVIEW, json=body).json() == {
        "definition": "blocked",
        "turn": "blocked",
    }
    _act_as(app, member)
    assert client.get(path, params=VIEW_PARAMS).status_code == 403
    assert client.post(path + "/run", params=VIEW_PARAMS).status_code == 403
    assert client.get(MEMBERS).status_code == 403
    assert client.post(PREVIEW, json=body).status_code == 403


def test_hidden_matches_are_indistinguishable_from_absence(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    member: models.User,
    thread: models.FlowConversation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prefer a restricted example among mixed matches, never a hidden one."""
    _session(db_session, test_user)
    db_session.commit()
    hidden = {member.id}

    def decide(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if ctx.user.id in hidden and isinstance(resource, models.Flow):
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", decide)
    assert client.post(PREVIEW, json=_body(member)).json()["turn"] == "blocked"
    runtime = _body(member, filters={"version": 2, "source": "codex"})
    assert client.post(PREVIEW, json=runtime).json()["turn"] == "allowed"
    hidden.add(test_user.id)
    hosted = _body(member, filters={"version": 2, "source": "hosted"})
    absent = _body(member, query="missing")
    result = client.post(PREVIEW, json=hosted)
    assert (
        result.json()
        == client.post(PREVIEW, json=absent).json()
        == {"definition": "allowed", "turn": "indeterminate"}
    )
    assert str(thread.id) not in result.text


def test_off_switch_delegation_and_wrong_author(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    member: models.User,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No privilege to preview another author's draft, even as administrator."""
    grant_permission(db_session, member, "share_session_searches")
    _act_as(app, member)
    body = _body(member)
    shared = client.post(SAVED_URL, params=VIEW_PARAMS, json=body["draft"]).json()
    private = client.post(
        SAVED_URL,
        params=VIEW_PARAMS,
        json={**body["draft"], "name": "Private", "visibility": "private"},
    ).json()
    assert client.get(MEMBERS).status_code == 404
    _act_as(app, test_user)
    for saved in (private["id"], shared["id"], str(uuid4())):
        assert (
            client.post(
                PREVIEW, params=VIEW_PARAMS, json={**body, "saved_search_id": saved}
            ).status_code
            == 404
        )
    monkeypatch.setattr(test_user, "_auth_impersonated", True, raising=False)
    assert client.get(MEMBERS).status_code == 404
    assert client.post(PREVIEW, json=body).status_code == 404
    monkeypatch.undo()
    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": False},
    )
    assert client.get(MEMBERS).status_code == 404
    assert client.post(PREVIEW, json=body).status_code == 404
    assert client.get(SAVED_URL).status_code == 200


def test_unprovable_and_legacy_reads_never_execute_search(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    member: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing sign-in evidence and old search modes cannot authorize a turn."""
    from preloop.services import (
        session_saved_search,
        session_search_audit,
        session_view_preview,
    )

    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("A preview must not run a saved search or record a search")

    monkeypatch.setattr(session_saved_search, "run_saved_search", unexpected)
    monkeypatch.setattr(session_search_audit, "record_search", unexpected)
    legacy = _body(member, filters={}, query="example", mode="semantic")
    assert client.post(PREVIEW, json=legacy).json() == {
        "definition": "allowed",
        "turn": "indeterminate",
    }
    _session(db_session, test_user, prompt=None)
    db_session.commit()
    assert client.post(PREVIEW, json=_body(member)).json()["turn"] == "indeterminate"
    monkeypatch.setattr(
        session_view_preview, "verification_required", lambda *args: True
    )
    assert client.post(PREVIEW, json=_body(member)).json() == {
        "definition": "indeterminate",
        "turn": "indeterminate",
    }


def test_member_pages_exclude_suspended_identities(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    member: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unavailable peer cannot be counted, picked or checked by identifier."""
    from preloop.models.crud import crud_person
    from preloop.services import session_view_preview

    peer = _colleague(db_session, test_user.account_id, email="peer@example.com")
    monkeypatch.setattr(session_view_preview, "PAGE_SIZE", 1)
    first = client.get(MEMBERS).json()
    assert first["next_offset"] == 1
    second = client.get(MEMBERS, params={"offset": 1}).json()
    assert second["next_offset"] is None
    ids = {first["items"][0]["id"], second["items"][0]["id"]}
    assert ids == {str(member.id), str(peer.id)}
    crud_person.set_status(db_session, person_id=peer.person_id, status="suspended")
    remaining = client.get(MEMBERS).json()
    assert remaining["next_offset"] is None
    assert remaining["items"][0]["id"] == str(member.id)
    assert client.post(PREVIEW, json=_body(peer)).status_code == 404


def test_withheld_turn_cannot_produce_a_positive_read(
    client: TestClient, db_session: Session, test_user: models.User, member: models.User
) -> None:
    """An indexed session with no remaining public turn text is unprovable."""
    from preloop.models.crud import crud_session_search_document
    from preloop.models.crud.session_search_document import SessionSearchChunk

    row = _session(db_session, test_user, prompt="hidden sample")
    db_session.commit()
    url = f"/api/v1/runtime-sessions/{row.id}/turns"
    turn = client.get(url).json()["items"][0]
    assert turn["prompt"]
    crud_session_search_document.replace_source_chunks(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=row.id,
        source_kind="transcript_message",
        source_id=turn["id"],
        occurred_at=row.started_at,
        chunks=[
            SessionSearchChunk(content="hidden sample", chunk_index=0, role="user")
        ],
    )
    crud_session_search_document.withhold_source_text(
        db_session, source_kind="transcript_message", source_id=turn["id"]
    )
    db_session.commit()
    assert not client.get(url).json()["items"][0]["prompt"]
    assert client.post(PREVIEW, json=_body(member)).json() == {
        "definition": "allowed",
        "turn": "indeterminate",
    }


def test_read_only_preview_and_gateway_admin_boundary(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    member: models.User,
) -> None:
    """No database mutations or locks while evaluating a real matching draft."""
    from sqlalchemy import event

    runtime = _session(db_session, test_user)
    runtime.title = "Visible example"
    db_session.commit()
    body = _body(member, query="Visible")
    engine = db_session.get_bind()
    writes: list[str] = []

    def observe(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        many: bool,
    ) -> None:
        verb = statement.lstrip().partition(" ")[0].upper()
        if verb in {"INSERT", "UPDATE", "DELETE"} or "FOR UPDATE" in statement.upper():
            writes.append(verb)

    event.listen(engine, "before_cursor_execute", observe)
    try:
        assert client.get(MEMBERS).status_code == 200
        assert client.post(PREVIEW, json=body).json()["turn"] == "allowed"
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert not writes

    # In core, sharing is possible without the effective-access admin grant.
    grant_permission(db_session, member, "share_session_searches")
    console_preference.update(
        db_session,
        member,
        revision=console_preference.get(db_session, member).revision,
        changes={"new_console": True},
    )
    _act_as(app, member)
    assert client.get(MEMBERS).status_code == 404
    assert client.post(PREVIEW, json=_body(test_user)).status_code == 404
    assert (
        client.post(SAVED_URL, params=VIEW_PARAMS, json=body["draft"]).status_code
        == 201
    )
