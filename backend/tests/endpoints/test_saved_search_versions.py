"""Saved search protocol boundaries for Classic and version-aware readers."""

from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    console_preference,
    crud_account,
    crud_audit_log,
    crud_session_saved_search,
)
from preloop.plugins import account_hooks
from preloop.schemas.session_saved_search import SessionSavedSearchRead
from preloop.schemas.session_search import SessionSearchFilters, SessionSearchResponse
from preloop.services.session_search_audit import (
    AUDIT_ACTION,
    AUDIT_RESOURCE_TYPE,
    STATUS_SUCCESS,
    query_hash,
)
from tests.endpoints.test_session_saved_search_api import (
    SAVED_URL,
    VIEW_PARAMS,
    _act_as,
    _colleague,
    _create,
    _indexed_session,
)
from tests.permission_helpers import grant_permission

VIEW = {
    "name": "Filtered",
    "query": "",
    "filters": {"version": 2, "agent_kind": "custom"},
}


def _view(client: TestClient, **changes: Any) -> dict[str, Any]:
    """Save a versioned definition through the public endpoint."""
    response = client.post(SAVED_URL, params=VIEW_PARAMS, json={**VIEW, **changes})
    assert response.status_code == 201, response.text
    result = response.json()
    assert isinstance(result, dict)
    return result


def test_mixed_pages_and_runs(
    client: TestClient, app: FastAPI, db_session: Session, test_user: models.User
) -> None:
    """An off member can use both protocols without changing preferences."""
    peer = _colleague(db_session, test_user.account_id)
    console_preference.update(
        db_session,
        peer,
        revision=console_preference.get(db_session, peer).revision,
        changes={"new_console": False},
    )
    for source in ("one", "two"):
        _indexed_session(db_session, test_user.account_id, "billing", source_id=source)
    shared = _create(
        client, name="Shared", query="billing", visibility="account"
    ).json()
    _create(client, name="Private")
    view = _view(client, visibility="account")
    _view(client, name="Private view")
    _act_as(app, peer)
    mine = _create(client, name="Mine", query="billing").json()
    run = f"{SAVED_URL}/{view['id']}/run"
    first = client.post(run, params=VIEW_PARAMS, json={"limit": 1}).json()["search"]
    assert first["total"] == 2 and first["next_cursor"]
    second = client.post(
        run, params=VIEW_PARAMS, json={"limit": 1, "cursor": first["next_cursor"]}
    ).json()["search"]
    assert first["items"][0]["id"] != second["items"][0]["id"]
    assert second["next_cursor"] is None
    for invalid in ({"offset": 1}, {"limit": 51}, {"cursor": "invalid"}):
        assert client.post(run, params=VIEW_PARAMS, json=invalid).status_code == 422

    # The most recently run row must not displace a ranked search on either page.
    ids = set()
    for offset in range(2):
        page = client.get(SAVED_URL, params={"limit": 1, "offset": offset}).json()
        assert page["total"] == 2 and page["offset"] == offset and page["limit"] == 1
        (row,) = page["items"]
        assert row["query"] == "billing"
        SessionSearchFilters.model_validate(row["filters"])
        ids.add(row["id"])
    assert ids == {mine["id"], shared["id"]}
    current = client.get(SAVED_URL, params=VIEW_PARAMS).json()
    assert current["total"] == 3
    assert current["items"][0]["id"] == view["id"]
    assert current["items"][0]["run_count"] == 2
    assert not current["items"][0]["owned_by_caller"]
    grant_permission(db_session, peer, "search_session_content")
    ranked = f"{SAVED_URL}/{shared['id']}/run"
    for params in ({}, {"max_filters_version": "1"}, VIEW_PARAMS):
        result = client.post(ranked, params=params, json={"offset": 1, "limit": 1})
        search = SessionSearchResponse.model_validate(result.json()["search"])
        assert search.total == 2 and search.offset == 1 and len(search.results) == 1
        assert (
            client.post(ranked, params=params, json={"cursor": "x"}).status_code == 422
        )


@pytest.mark.parametrize("query", ["", "billing"])
def test_hidden_definitions_are_untouched(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    query: str,
) -> None:
    """An ID or a nonempty query cannot bypass version and account scope."""
    saved = _view(client, query=query, visibility="account")
    path = f"{SAVED_URL}/{saved['id']}"
    assert _create(client, name=saved["name"]).status_code == 409
    peer = _colleague(db_session, test_user.account_id, role_name="admin")
    for user in (test_user, peer):
        _act_as(app, user)
        assert client.get(path).status_code == 404
        assert client.post(path + "/run").status_code == 404
        assert client.patch(path, json={"name": "Replacement"}).status_code == 404
        assert client.delete(path).status_code == 404
    assert client.get(path, params=VIEW_PARAMS).status_code == 200
    assert (
        client.patch(path, params=VIEW_PARAMS, json={"name": "Replacement"}).status_code
        == 403
    )
    assert client.delete(path, params=VIEW_PARAMS).status_code == 403

    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    _act_as(app, _colleague(db_session, other.id, email="outside@example.com"))
    assert client.get(SAVED_URL, params=VIEW_PARAMS).json()["total"] == 0
    assert client.get(path, params=VIEW_PARAMS).status_code == 404
    assert client.post(path + "/run", params=VIEW_PARAMS).status_code == 404
    assert (
        client.patch(path, params=VIEW_PARAMS, json={"name": "Replacement"}).status_code
        == 404
    )
    assert client.delete(path, params=VIEW_PARAMS).status_code == 404
    _act_as(app, test_user)
    assert client.get(path, params=VIEW_PARAMS).json() == saved


def test_explicit_protocol_changes(client: TestClient) -> None:
    """Validate the effective question and prevent accidental conversions."""
    assert client.post(SAVED_URL, json=VIEW).status_code == 422
    saved = _create(client).json()
    path = f"{SAVED_URL}/{saved['id']}"
    for params in ({}, {"max_filters_version": "1"}, {"max_filters_version": "3"}):
        assert client.patch(path, params=params, json=VIEW).status_code == 422
    assert client.get(path).json() == saved
    assert client.post(path + "/run", json={"cursor": None}).status_code == 422
    ranked = client.post(path + "/run", params=VIEW_PARAMS, json={"cursor": None})
    assert "results" in ranked.json()["search"]
    converted = client.patch(path, params=VIEW_PARAMS, json=VIEW).json()
    assert converted["query"] == "" and converted["filters"]["agent_kind"] == "custom"
    assert client.get(path).status_code == 404
    assert (
        client.patch(path, json={"filters": {}, "query": "billing"}).status_code == 404
    )
    invalid_edits: list[dict[str, Any]] = [
        {"filters": {}},
        {"filters": {"version": 2}},
        {"mode": "hybrid"},
    ]
    for invalid in invalid_edits:
        assert client.patch(path, params=VIEW_PARAMS, json=invalid).status_code == 422
    assert client.get(path, params=VIEW_PARAMS).json() == converted
    assert (
        client.patch(path, params=VIEW_PARAMS, json={"name": "Renamed"}).status_code
        == 200
    )
    back = client.patch(
        path, params=VIEW_PARAMS, json={"filters": {}, "query": "billing"}
    )
    assert back.status_code == 200 and client.get(path).json() == back.json()
    assert client.delete(path).status_code == 204
    view = _view(client)
    assert (
        client.delete(f"{SAVED_URL}/{view['id']}", params=VIEW_PARAMS).status_code
        == 204
    )


def test_missing_or_denied_session_scope(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negotiation grants neither session visibility nor permission to run."""
    _indexed_session(db_session, test_user.account_id, "billing")
    ranked = _create(client, query="billing", visibility="account").json()
    view = _view(client, visibility="account")
    peer = _colleague(db_session, test_user.account_id)
    grant_permission(db_session, peer, "search_session_content")
    _act_as(app, peer)
    monkeypatch.setattr(
        "preloop.services.member_scope.can_view_others_work", lambda db, user: False
    )
    for saved, key in ((ranked, "results"), (view, "items")):
        path = f"{SAVED_URL}/{saved['id']}"
        run = client.post(path + "/run", params=VIEW_PARAMS).json()
        assert run["search"]["total"] == 0 and not run["search"][key]
        with monkeypatch.context() as denied:
            denied.setattr(
                account_hooks, "_authorizer", lambda *_: account_hooks.Decision("deny")
            )
            assert client.get(SAVED_URL, params=VIEW_PARAMS).status_code == 403
            assert client.get(path, params=VIEW_PARAMS).status_code == 403
            assert client.post(path + "/run", params=VIEW_PARAMS).status_code == 403
        assert client.get(path, params=VIEW_PARAMS).json() == run["saved_search"]


@pytest.mark.parametrize("version", [1, 2])
def test_stored_blank_cannot_run_without_restrictive_filters(
    client: TestClient, db_session: Session, test_user: models.User, version: int
) -> None:
    """Refuse an invalid stored question before searching or counting a run."""
    row = crud_session_saved_search.create_for_user(
        db_session,
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        name="Invalid",
        query="",
        mode="keyword",
        filters_version=version,
        filters={"version": 2} if version == 2 else {},
        ranking_identity="original",
        max_snippets_per_session=1,
        include_snippet_text=False,
    )
    path = f"{SAVED_URL}/{row.id}/run"
    assert client.post(path, params=VIEW_PARAMS).status_code == 422
    assert row.run_count == 0 and row.last_run_at is None and row.query == ""


def test_future_definition_is_never_reinterpreted(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Unknown versions remain reserved under their author's original name."""
    row = crud_session_saved_search.create_for_user(
        db_session,
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        name="Later",
        query="billing",
        mode="keyword",
        filters_version=3,
        filters={"future": True},
        ranking_identity="future",
        max_snippets_per_session=1,
        include_snippet_text=False,
    )
    path = f"{SAVED_URL}/{row.id}"
    params: dict[str, str]
    for params in ({}, VIEW_PARAMS):
        assert client.get(SAVED_URL, params=params).json()["total"] == 0
        assert client.get(path, params=params).status_code == 404
        assert client.post(path + "/run", params=params).status_code == 404
        assert (
            client.patch(path, params=params, json={"name": "Other"}).status_code == 404
        )
        assert client.delete(path, params=params).status_code == 404
    assert _create(client, name="Later").status_code == 409
    assert row.run_count == 0 and row.filters == {"future": True}


@pytest.mark.parametrize("version", [1, 2])
def test_response_precedes_unlock(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    version: int,
) -> None:
    """Create, edit and run must not reload another protocol after commit."""
    from preloop.services import session_saved_search as service

    events: list[str] = []
    snapshots: list[dict[str, Any]] = []
    original = service.to_read
    log_action = crud_audit_log.log_action
    connection = db_session.get_bind()

    def snapshot(
        saved: models.SessionSavedSearch, *, caller_user_id: UUID
    ) -> SessionSavedSearchRead:
        result = original(saved, caller_user_id=caller_user_id)
        snapshots.append(result.model_dump(mode="json"))
        events.append(f"{result.name}/{result.run_count}")
        return result

    def audit(db: Session, **kwargs: Any) -> models.AuditLog:
        """Only attribute a commit to the audit while its CRUD write runs."""
        events.append("audit start")
        row = log_action(db, **kwargs)
        events.append("audit end")
        return row

    def releasing(db: Session) -> None:
        if db.bind is not connection or db.in_nested_transaction():
            return
        if db is db_session:
            events.append("commit")
        else:
            assert db.join_transaction_mode == "create_savepoint"
            events.append("reader commit")

    def observe_lock(
        conn: Any, cursor: Any, sql: str, params: Any, context: Any, many: bool
    ) -> None:
        if "session_saved_search" in sql and "FOR UPDATE" in sql:
            events.append("lock")

    monkeypatch.setattr(service, "to_read", snapshot)
    monkeypatch.setattr(crud_audit_log, "log_action", audit)
    event.listen(connection, "before_cursor_execute", observe_lock)
    event.listen(Session, "before_commit", releasing)
    try:
        params = {} if version == 1 else VIEW_PARAMS
        saved = (
            _create(client).json() if version == 1 else _view(client, query="billing")
        )
        assert events == [saved["name"] + "/0", "commit"]
        assert saved == snapshots[-1]
        path = f"{SAVED_URL}/{saved['id']}"
        events.clear()
        edited = client.patch(path, params=params, json={"name": "Updated"})
        assert edited.status_code == 200
        assert events == ["lock", saved["name"] + "/0", "Updated/0", "commit"]
        assert edited.json() == snapshots[-1]
        events.clear()
        run = client.post(path + "/run", params=params)
        assert run.status_code == 200
        # Classic audits after releasing the definition. Views audit inside
        # the reader savepoint while the request still holds the row lock.
        if version == 1:
            assert events == [
                "lock",
                "Updated/1",
                "commit",
                "audit start",
                "commit",
                "audit end",
            ]
        else:
            assert events == [
                "lock",
                "audit start",
                "reader commit",
                "audit end",
                "Updated/1",
                "commit",
            ]
        assert run.json()["saved_search"] == snapshots[-1]
    finally:
        event.remove(Session, "before_commit", releasing)
        event.remove(connection, "before_cursor_execute", observe_lock)

    stored = crud_session_saved_search.get_visible(
        db_session,
        account_id=test_user.account_id,
        user_id=test_user.id,
        saved_search_id=UUID(saved["id"]),
        versions=(version,),
    )
    assert stored is not None and stored.run_count == 1 and stored.last_run_at
    assert (
        original(stored, caller_user_id=test_user.id).model_dump(mode="json")
        == snapshots[-1]
    )
    assert (
        crud_audit_log.count_by_account(
            db_session,
            account_id=test_user.account_id,
            action=AUDIT_ACTION,
            resource_type=AUDIT_RESOURCE_TYPE,
        )
        == 1
    )
    (entry,) = crud_audit_log.get_by_account(
        db_session,
        account_id=test_user.account_id,
        action=AUDIT_ACTION,
        resource_type=AUDIT_RESOURCE_TYPE,
    )
    assert entry.user_id == test_user.id and entry.status == STATUS_SUCCESS
    assert entry.resource_id == query_hash(saved["query"])
