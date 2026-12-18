"""Saved questions run with the reader's current content and cost permissions."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints import session_saved_searches as endpoint
from preloop.models import crud, models
from preloop.models.crud.session_search_document import SessionSearchChunk
from preloop.plugins import account_hooks
from preloop.services import (
    session_search,
    session_search_audit,
    session_search_semantic,
)
from preloop.services.session_search_fusion import ranking_identity
from preloop.utils import permissions

SAVED = "/runtime-sessions/search/saved"
SEARCH = "search_session_content"
COST = "view_cost"
GATEWAY = """request.input: invoice
response.usage.cost: 27.89
response.usage.prompt_tokens_details.cost: 4.56
response.cost: 0.00
response.content.cost: 74.26
response.content.note: payment recorded"""


@pytest.fixture
def viewer(
    db_session: Session, test_viewer_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    """Use seeded grants and real account checks under a plugin stand-in."""
    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    assert has_permission(user, "view_runtime_sessions", db)
    assert not has_permission(user, SEARCH, db)
    assert not has_permission(user, COST, db)
    app = FastAPI()
    app.include_router(endpoint.router)
    app.dependency_overrides[endpoint.get_db_session] = lambda: db
    app.dependency_overrides[endpoint.get_current_active_user] = lambda: user
    return TestClient(app)


def _grant(db: Session, user: models.User, name: str) -> models.Role:
    """Add exactly one permission without changing work visibility."""
    permission = crud.crud_permission.get_by_name(db, name=name)
    assert permission
    role = crud.crud_role.create(
        db, obj_in={"name": name, "account_id": user.account_id}
    )
    crud.crud_role.assign_permission(db, role_id=role.id, permission_id=permission.id)
    crud.crud_user_role.assign_role(db, role_id=role.id, user_id=user.id)
    assert has_permission(user, name, db)
    return role


def _index(
    db: Session,
    user: models.User,
    *,
    gateway: bool = False,
    principal: str | None = None,
) -> models.SessionSearchDocument:
    """Index a historical passage under an otherwise unrelated identity."""
    now = datetime.now(UTC)
    row = crud.crud_runtime_session.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "session_source_type": "custom",
            "session_source_id": str(uuid4()),
            "runtime_principal_type": "custom" if principal else None,
            "runtime_principal_id": principal,
            "started_at": now,
            "last_activity_at": now,
        },
    )
    (chunk,) = crud.crud_session_search_document.replace_source_chunks(
        db,
        account_id=user.account_id,
        runtime_session_id=row.id,
        source_kind="gateway_interaction" if gateway else "transcript_message",
        source_id=str(uuid4()),
        occurred_at=now,
        chunks=[
            SessionSearchChunk(
                content=GATEWAY if gateway else "quasar transcript excerpt",
                role="assistant",
            )
        ],
        commit=True,
    )
    return chunk


def _saved(
    db: Session,
    author: models.User,
    query: str,
    *,
    mode: str = "keyword",
    shared: bool = False,
    filters: dict[str, Any] | None = None,
) -> str:
    """Load a pre-existing definition independently of the save handler."""
    row = crud.crud_session_saved_search.create_for_user(
        db,
        account_id=author.account_id,
        owner_user_id=author.id,
        name=query,
        query=query,
        mode=mode,
        visibility="account" if shared else "private",
        filters=filters or {},
        ranking_identity=ranking_identity(),
        include_snippet_text=True,
        max_snippets_per_session=3,
        commit=True,
    )
    return f"{SAVED}/{row.id}"


def _audits(db: Session, user: models.User) -> list[models.AuditLog]:
    """Get only the account's search attempts."""
    return crud.crud_audit_log.get_by_account(
        db,
        account_id=user.account_id,
        resource_type=session_search_audit.AUDIT_RESOURCE_TYPE,
        action=session_search_audit.AUDIT_ACTION,
    )


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_viewer_refused_before_search_or_history(
    db_session: Session, test_viewer_user: models.User, viewer: TestClient, mode: str
) -> None:
    """Reading a question does not grant permission to run it."""
    db, user = db_session, test_viewer_user
    _index(db, user)
    url = _saved(db, user, "quasar", mode=mode)
    assert viewer.get(url).json()["query"] == "quasar"
    with (
        patch.object(
            session_search, "search_sessions", wraps=session_search.search_sessions
        ) as rank,
        patch.object(
            session_search_semantic,
            "embed_query",
            wraps=session_search_semantic.embed_query,
        ) as embed,
        patch.object(
            crud.crud_session_saved_search,
            "record_run",
            wraps=crud.crud_session_saved_search.record_run,
        ) as count,
    ):
        response = viewer.post(f"{url}/run", json={"limit": 1})
        assert response.status_code == 403, response.text
        assert "quasar" not in response.text
        rank.assert_not_called()
        embed.assert_not_called()
        count.assert_not_called()
    history = viewer.get(url).json()
    assert history["run_count"] == 0 and history["last_run_at"] is None
    (entry,) = _audits(db, user)
    assert entry.status == "denied" and entry.user_id == user.id
    details = entry.details
    assert details and details["mode"] == mode and details["limit"] == 1
    assert details["reason"] == f"permission:{SEARCH}"
    assert details["query_hash"] == session_search_audit.query_hash("quasar")
    assert details["result_count"] == 0 and "total_matched" not in details
    assert "quasar" not in str(details) and "excerpt" not in str(details)


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_search_only_excludes_generated_matches_and_snippets(
    db_session: Session, test_viewer_user: models.User, viewer: TestClient, mode: str
) -> None:
    """Stored charges are excluded before counting, even on a matching passage."""
    db, user = db_session, test_viewer_user
    document = _index(db, user, gateway=True)
    invoice = _saved(db, user, "invoice", mode=mode)
    _grant(db, user, SEARCH)
    assert not has_permission(user, COST, db)
    vector = [1.0] + [0.0] * 1535
    crud.crud_session_search_document.store_embeddings(
        db, vectors=[(document, vector)], model_identity="example", commit=True
    )
    outcome = session_search_semantic.QueryEmbeddingOutcome(
        embedding=session_search_semantic.QueryEmbedding(vector, "example")
    )
    with patch.object(session_search_semantic, "embed_query", return_value=outcome):
        page = viewer.post(f"{invoice}/run").json()["search"]
    assert page["effective_mode"] == mode
    assert page["total"] == 1
    (hit,) = page["results"]
    assert hit["match_reason"] == ("both" if mode == "hybrid" else mode)
    text = hit["snippets"][0]["text"]
    assert "27.89" not in text and "4.56" not in text and "0.00" not in text
    assert "74.26" in text


@pytest.mark.parametrize(("term", "total"), [("27.89", 0), ("4.56", 0), ("74.26", 1)])
def test_gateway_keyword_counts(
    db_session: Session,
    test_viewer_user: models.User,
    viewer: TestClient,
    term: str,
    total: int,
) -> None:
    """An ordinary application field stays searchable when metering is hidden."""
    db, user = db_session, test_viewer_user
    _index(db, user, gateway=True)
    url = _saved(db, user, term)
    _grant(db, user, SEARCH)
    result = viewer.post(f"{url}/run").json()
    assert result["search"]["total"] == len(result["search"]["results"]) == total
    assert result["saved_search"]["run_count"] == 1
    (entry,) = _audits(db, user)
    assert entry.details and entry.details["total_matched"] == total


def test_replay_rechecks_both_grants_and_vetoes(
    db_session: Session,
    test_viewer_user: models.User,
    viewer: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored question and earlier runs confer no authority on later reads."""
    db, user = db_session, test_viewer_user
    _index(db, user, gateway=True)
    url = _saved(db, user, "invoice")
    search = _grant(db, user, SEARCH)
    cost = _grant(db, user, COST)
    veto = ""
    decisions: list[str] = []

    def authorize(
        context: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Refuse one particular action despite the reader's grant."""
        assert context.user is user and context.account_id == user.account_id
        assert context.db is db and resource is None
        decisions.append(action)
        if action == veto:
            return account_hooks.Decision("deny", reason="internal detail")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    for phase in ("full", COST, SEARCH, "remove cost", "remove search"):
        veto = phase
        if phase == "remove cost":
            assert crud.crud_user_role.remove_role(db, user_id=user.id, role_id=cost.id)
        if phase == "remove search":
            assert crud.crud_user_role.remove_role(
                db, user_id=user.id, role_id=search.id
            )
        decisions.clear()
        response = viewer.post(f"{url}/run")
        assert decisions.count(SEARCH) == int(phase != "remove search")
        assert decisions.count(COST) == int(phase in ("full", COST, SEARCH))
        assert "internal detail" not in response.text
        if phase in (SEARCH, "remove search"):
            assert response.status_code == 403
            continue
        assert (
            response.status_code == 200
            and "no-store" in response.headers["cache-control"]
        )
        text = response.json()["search"]["results"][0]["snippets"][0]["text"]
        for amount in ("27.89", "4.56", "0.00"):
            assert (amount in text) == (phase == "full")
    assert viewer.get(url).json()["run_count"] == 3
    entries = _audits(db, user)
    assert sorted(row.status for row in entries) == ["denied"] * 2 + ["success"] * 3
    for row in entries:
        assert row.user_id == user.id and row.details
        assert not row.details["query_text_stored"]
        for private in ("invoice", "27.89", "internal detail"):
            assert private not in str(row.details)


def test_shared_replay_uses_reader_scope_and_opt_in(
    db_session: Session,
    test_viewer_user: models.User,
    test_user: models.User,
    viewer: TestClient,
) -> None:
    """A shared question keeps its filters and runs as the current reader."""
    db, user = db_session, test_viewer_user
    account = crud.crud_account.get(db, id=user.account_id)
    assert account
    crud.crud_account.update(
        db,
        db_obj=account,
        obj_in={
            "members_view_others_work": False,
            "meta_data": {session_search_audit.QUERY_TEXT_OPT_IN_KEY: True},
        },
    )
    author = crud.crud_user.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "username": "author",
            "email": "author@example.com",
            "is_active": True,
            "hashed_password": "unused",
        },
    )
    agent = crud.crud_managed_agent.create_custom_agent(
        db, account_id=user.account_id, display_name="Example", owner_user_id=user.id
    )
    mine = _index(db, user, principal=agent.session_source_id)
    # A matched principal cannot override the session's actual owner.
    other = crud.crud_managed_agent.create_custom_agent(
        db, account_id=user.account_id, display_name="Other", owner_user_id=author.id
    )
    hidden = _index(db, author, principal=agent.session_source_id)
    row = crud.crud_runtime_session.get(db, id=hidden.runtime_session_id)
    assert row
    crud.crud_runtime_session.update(
        db, db_obj=row, obj_in={"session_source_id": other.session_source_id}
    )
    _index(db, test_user, principal=agent.session_source_id)
    url = _saved(
        db, author, "quasar", shared=True, filters={"source_kind": "transcript_message"}
    )
    private = _saved(db, author, "private")
    foreign = _saved(db, test_user, "other", shared=True)
    assert viewer.post(f"{private}/run").status_code == 404
    assert viewer.post(f"{foreign}/run").status_code == 404
    assert not _audits(db, user)
    assert viewer.get(url).status_code == 200
    assert viewer.post(f"{url}/run").status_code == 403
    _grant(db, user, SEARCH)
    result = viewer.post(f"{url}/run", json={"limit": 1}).json()
    assert result["saved_search"]["owned_by_caller"] is False
    assert result["saved_search"]["run_count"] == 1
    assert result["saved_search"]["filters"]["session_principals"] is None
    assert result["search"]["total"] == 1
    (hit,) = result["search"]["results"]
    assert hit["runtime_session_id"] == str(mine.runtime_session_id)
    assert "transcript excerpt" in hit["snippets"][0]["text"]
    assert str(hidden.runtime_session_id) not in str(result)
    entries = _audits(db, user)
    assert len(entries) == 2
    (denied,) = [row for row in entries if row.status == "denied"]
    assert denied.details and "query_text" not in denied.details
    (success,) = [row for row in entries if row.status == "success"]
    assert success.user_id == user.id and success.details
    assert success.details["filters"]["source_kind"] == "transcript_message"
    assert success.details["query_text"] == "quasar"
    assert success.details["result_count"] == success.details["total_matched"] == 1
    assert "excerpt" not in str(success.details)


def test_personal_management_and_oss_replay(
    db_session: Session,
    test_viewer_user: models.User,
    viewer: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reader can manage definitions and core members retain unrestricted search."""
    db, user = db_session, test_viewer_user
    _index(db, user, gateway=True)
    saved = viewer.post(SAVED, json={"name": "old", "query": "invoice"})
    assert saved.status_code == 201
    url = f"{SAVED}/{saved.json()['id']}"
    assert viewer.patch(url, json={"name": "new"}).status_code == 200
    assert viewer.get(SAVED).json()["items"][0]["name"] == "new"
    assert viewer.post(f"{url}/run").status_code == 403
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    replay = viewer.post(f"{url}/run")
    assert replay.status_code == 200
    assert "27.89" in replay.json()["search"]["results"][0]["snippets"][0]["text"]
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    assert viewer.delete(url).status_code == 204


def test_failed_search_is_audited_without_counting_a_run(
    db_session: Session, test_viewer_user: models.User, viewer: TestClient
) -> None:
    """A search exception records its type without copying its message."""
    db, user = db_session, test_viewer_user
    url = _saved(db, user, "quasar")
    _grant(db, user, SEARCH)
    with (
        patch.object(
            session_search, "search_sessions", side_effect=RuntimeError("private")
        ),
        pytest.raises(RuntimeError, match="private"),
    ):
        viewer.post(f"{url}/run")
    assert viewer.get(url).json()["run_count"] == 0
    (entry,) = _audits(db, user)
    assert entry.status == "failure" and entry.details
    assert entry.details["error_type"] == "RuntimeError"
    assert "private" not in str(entry.details) and "quasar" not in str(entry.details)


def test_collection_replay_checks_each_action_once(
    db_session: Session,
    test_viewer_user: models.User,
    viewer: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Versioned views retain identity-only search on an independent veto."""
    db, user = db_session, test_viewer_user
    _index(db, user, gateway=True)
    _grant(db, user, SEARCH)
    _grant(db, user, COST)
    params = {"max_filters_version": 2}
    created = viewer.post(
        SAVED,
        params=params,
        json={"name": "Receipts", "query": "invoice", "filters": {"version": 2}},
    )
    assert created.status_code == 201
    url = f"{SAVED}/{created.json()['id']}/run"
    assert viewer.post(url).status_code == 404
    assert not _audits(db, user)
    decisions: list[str] = []

    def authorize(
        context: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Observe the effective decision on the authenticated request."""
        assert context.user is user and context.account_id == user.account_id
        decisions.append(action)
        return account_hooks.Decision("deny" if action == veto else "allow")

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    for count, veto in enumerate(("", SEARCH, COST), 1):
        decisions.clear()
        response = viewer.post(url, params=params)
        assert response.status_code == 200
        assert decisions.count(SEARCH) == decisions.count(COST) == 1
        body = response.json()
        assert body["saved_search"]["run_count"] == count
        page = body["search"]
        assert page["total"] == int(veto != SEARCH)
        assert len(_audits(db, user)) == count
        if veto == SEARCH:
            assert page["coverage"] == "names_only" and not page["items"]
            assert _audits(db, user)[0].status == "denied"
        else:
            assert page["cost_withheld"] == (veto == COST)
            excerpt = page["items"][0]["excerpt"]
            assert "invoice" in excerpt
            for price in ("27.89", "4.56"):
                assert (price in excerpt) == (veto != COST)
