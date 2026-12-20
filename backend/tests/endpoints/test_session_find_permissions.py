"""Access to session identities and searchable transcript text is independent."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints import account, session_search as search_api
from preloop.models import crud, models
from preloop.models.crud import session_discovery
from preloop.models.crud.ci_principal import CiAuthorizationContext
from preloop.models.crud.session_search_document import SessionSearchChunk
from preloop.plugins import account_hooks
from preloop.services import session_find, session_search, session_search_audit
from preloop.services.runtime_session_explorer import RuntimeSessionExplorerService
from preloop.utils import permissions

LIST = "/runtime-sessions"
FIND = f"{LIST}/find"
SEARCH = "search_session_content"


def _reader(db: Session, user: models.User | CiAuthorizationContext) -> TestClient:
    """Exercise the decorated route with only identity and database overrides."""
    app = FastAPI()
    app.include_router(search_api.router)
    app.include_router(account.router)
    app.dependency_overrides[search_api.get_current_active_user] = lambda: user
    app.dependency_overrides[search_api.get_db_session] = lambda: db
    return TestClient(app)


def _session(
    db: Session,
    user: models.User,
    title: str | None,
    *,
    parent: models.RuntimeSession | None = None,
    source: str | None = None,
    principal: str | None = None,
    role: str | None = "assistant",
) -> models.RuntimeSession:
    """Create a session with an optional, separately indexed transcript turn."""
    now = datetime.now(UTC) - timedelta(minutes=1)
    row = crud.crud_runtime_session.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "session_source_type": "custom",
            "session_source_id": source or str(uuid4()),
            "parent_session_id": parent.id if parent else None,
            "runtime_principal_type": "custom" if principal else None,
            "runtime_principal_id": principal,
            "title": title,
            "started_at": now,
            "last_activity_at": now,
        },
    )
    if role is None:
        return row
    crud.crud_session_search_document.replace_source_chunks(
        db,
        account_id=user.account_id,
        runtime_session_id=row.id,
        source_kind="transcript_message",
        source_id=str(uuid4()),
        occurred_at=now,
        chunks=[SessionSearchChunk(content="quasar sample excerpt", role=role)],
        commit=True,
    )
    return row


def _audits(db: Session, user: models.User) -> list[models.AuditLog]:
    """Read only content search decisions for this account."""
    return crud.crud_audit_log.get_by_account(
        db,
        account_id=user.account_id,
        resource_type=session_search_audit.AUDIT_RESOURCE_TYPE,
        action=session_search_audit.AUDIT_ACTION,
    )


def _identity_only(page: dict[str, Any]) -> None:
    """A refused content branch cannot claim a successful empty search."""
    assert page["content_search"] is None
    assert page["matching_snippets"] == page["matching_turns"] == {}
    assert page["search_warning"] == (
        "Content search is unavailable. Showing identity matches."
    )


def _list(
    client: TestClient, method: str, query: str, **filters: Any
) -> dict[str, Any]:
    """Send only the search term in the body on the POST route."""
    response = (
        client.get(LIST, params={"query": query, **filters})
        if method == "GET"
        else client.post(LIST, params=filters, json={"query": query})
    )
    assert (
        response.status_code == 200 and "no-store" in response.headers["cache-control"]
    )
    page = response.json()
    assert isinstance(page, dict)
    return page


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_list_rechecks_opening_prompt_access(
    db_session: Session,
    test_viewer_user: models.User,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    """Only content readers can discover a session by its opening prompt."""
    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    assert has_permission(user, "view_runtime_sessions", db)
    assert not has_permission(user, SEARCH, db)
    assert not has_permission(user, "view_cost", db)
    agent = crud.crud_managed_agent.create_custom_agent(
        db, account_id=user.account_id, display_name="Example", owner_user_id=user.id
    )
    row = _session(
        db, user, "Indigo invoice $19", principal=agent.session_source_id, role="user"
    )
    crud.crud_api_usage.log_gateway_request(
        db,
        account_id=str(user.account_id),
        runtime_session_id=str(row.id),
        model_alias="example",
        provider_name="example",
        endpoint="/v1/example",
        method="POST",
        status_code=200,
        duration=0.1,
        prompt_tokens=30,
        completion_tokens=4,
        total_tokens=34,
        estimated_cost=12.34,
    )
    _session(db, test_user, "Indigo", role="user")
    client = _reader(db, user)
    analyst = crud.crud_role.get_by_name(db, name="analyst")
    assert analyst
    veto = "view_cost"

    def authorize(
        context: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Veto cost or content independently of the role grant."""
        assert context.account_id == user.account_id and context.user is user
        assert context.db is db and resource is None
        return account_hooks.Decision("deny" if action == veto else "allow")

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    for phase in ("viewer", "granted", "veto", "removed", "oss"):
        if phase == "granted":
            crud.crud_user_role.assign_role(db, user_id=user.id, role_id=analyst.id)
        elif phase == "removed":
            assert crud.crud_user_role.remove_role(
                db, user_id=user.id, role_id=analyst.id
            )
        elif phase == "oss":
            monkeypatch.setattr(permissions, "_plugin_require_permission", None)
            monkeypatch.setattr(account_hooks, "_authorizer", None)
        veto = SEARCH if phase == "veto" else "view_cost"
        allowed = phase in {"granted", "oss"}
        page = _list(client, method, "quasar")
        assert page["total"] == int(allowed) and not page["has_more"]
        identity = _list(client, method, str(row.id))
        assert identity["total"] == 1
        (item,) = identity["items"]
        assert item["id"] == str(row.id) and item["title"] == "Indigo invoice $19"
        assert item["first_prompt"] == ("quasar sample excerpt" if allowed else None)
        assert item["token_usage"]["total_tokens"] == 34
        assert item["estimated_cost"] == (12.34 if phase in {"veto", "oss"} else None)
        assert [hit["id"] for hit in page["items"]] == (
            [str(row.id)] if allowed else []
        )
        if allowed:
            assert page["items"][0]["first_prompt"] == "quasar sample excerpt"
    assert not _audits(db, user)


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_identity_list_suppresses_prompt_reads_before_paging_and_family(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
    method: str,
) -> None:
    """A prompt-only hit cannot displace an identity or supply a child title."""
    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    root = _session(db, user, "Quasar", role="user")
    other = _session(db, user, "Quasar project", role=None)
    child = _session(db, user, None, parent=root, role="user")
    client = _reader(db, user)
    options = {"include_related": True} if method == "GET" else {}
    match = mocker.spy(session_discovery, "matching_opening_prompt_ids")
    preview = mocker.spy(session_discovery, "opening_prompts")
    for offset, row in enumerate((other, root)):
        page = _list(client, method, " quasar ", limit=1, offset=offset, **options)
        assert page["total"] == 2 and page["has_more"] == (offset == 0)
        (item,) = page["items"]
        assert item["id"] == str(row.id) and item["first_prompt"] is None
    if method == "GET":
        (related,) = page["related_sessions"]
        assert related["id"] == str(child.id)
        assert related["title"] is related["first_prompt"] is None
    else:
        exact = _list(client, method, "quasar", name_only=True, limit=1)
        assert exact["total"] == 2 and exact["items"][0]["id"] == str(root.id)
        assert exact["items"][0]["first_prompt"] is None
    children = _list(client, method, str(child.id), parent_session_id=str(root.id))
    assert children["items"][0]["title"] is None
    match.assert_not_called()
    preview.assert_not_called()

    plain = _list(client, method, " \t ")
    assert plain["total"] == 3
    assert plain["items"][0]["first_prompt"] == "quasar sample excerpt"
    if method == "GET":
        unfiltered = client.get(LIST).json()
        assert unfiltered["total"] == 3
        assert unfiltered["items"][0]["first_prompt"] == "quasar sample excerpt"
    assert client.get(f"{LIST}/{root.id}").json()["session"]["first_prompt"]
    assert not _audits(db, user)


@pytest.mark.parametrize("access", ["viewer", "veto", "granted"])
def test_keyword_search_checks_content_inside_the_audit(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
    access: str,
) -> None:
    """A refusal must stop ranking and produce exactly one private audit row."""
    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    if access != "viewer":
        analyst = crud.crud_role.get_by_name(db, name="analyst")
        assert analyst
        crud.crud_user_role.assign_role(db, user_id=user.id, role_id=analyst.id)
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if access == "veto" and action == SEARCH else "allow",
            reason="internal detail",
        ),
    )
    row = _session(db, user, "Indigo")
    client = _reader(db, user)
    rank = mocker.spy(session_search, "search_sessions")
    response = client.post(
        f"{LIST}/search", json={"query": "quasar", "mode": "keyword"}
    )
    (audit,) = _audits(db, user)
    assert audit.details and audit.user_id == user.id
    assert audit.details["query_hash"] == session_search_audit.query_hash("quasar")
    assert not audit.details["query_text_stored"]
    assert "quasar" not in str(audit.details) and "excerpt" not in str(audit.details)
    if access == "granted":
        assert response.status_code == 200 and audit.status == "success"
        assert response.json()["results"][0]["runtime_session_id"] == str(row.id)
        rank.assert_called_once()
    else:
        assert response.status_code == 403 and audit.status == "denied"
        assert "internal detail" not in response.text and "quasar" not in response.text
        rank.assert_not_called()


def test_finder_rechecks_grant_and_audits_each_decision(
    db_session: Session,
    test_viewer_user: models.User,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Grant, independent refusal and removal affect the very next request."""
    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    assert has_permission(user, "view_runtime_sessions", db)
    assert not has_permission(user, SEARCH, db)
    analyst = crud.crud_role.get_by_name(db, name="analyst")
    assert analyst
    session = _session(db, user, "Review")
    _session(db, test_user, "Foreign")
    client = _reader(db, user)
    denied = False
    decisions: list[bool] = []
    seen: set[UUID] = set()

    def authorize(
        context: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Veto only content while preserving every seeded grant."""
        if action == SEARCH:
            assert context.account_id == user.account_id and context.user is user
            assert context.db is db and resource is None
            decisions.append(denied)
            if denied:
                return account_hooks.Decision("deny", reason="internal detail")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    for step, phase in enumerate(("viewer", "granted", "veto", "removed"), start=1):
        if phase == "granted":
            crud.crud_user_role.assign_role(db, user_id=user.id, role_id=analyst.id)
        elif phase == "removed":
            assert crud.crud_user_role.remove_role(
                db, user_id=user.id, role_id=analyst.id
            )
        denied = phase == "veto"
        assert has_permission(user, SEARCH, db) == (phase in {"granted", "veto"})
        response = client.post(FIND, json={"query": "quasar"})
        assert (
            response.status_code == 200
            and "no-store" in response.headers["cache-control"]
        )
        assert "internal detail" not in response.text
        page = response.json()
        rows = _audits(db, user)
        assert len(rows) == step
        (entry,) = [row for row in rows if row.id not in seen]
        seen.add(entry.id)
        assert entry.user_id == user.id
        details = entry.details
        assert details and details["mode"] == "keyword"
        assert details["query_hash"] == session_search_audit.query_hash("quasar")
        assert "query_text" not in details and not details["query_text_stored"]
        assert "quasar" not in str(details) and "excerpt" not in str(details)
        if phase == "granted":
            assert page["search_warning"] is None
            assert page["content_search"]["total"] == 1
            assert "quasar" in page["matching_snippets"][str(session.id)]
            assert set(page["matching_turns"]) == {str(session.id)}
            assert entry.status == "success" and details["result_count"] == 1
        else:
            assert page["items"] == [] and page["total"] == 0
            _identity_only(page)
            assert entry.status == "denied" and details["result_count"] == 0
            assert "total_matched" not in details
            assert details["reason"] == f"permission:{SEARCH}"
    assert decisions == [False, True]


def test_refusal_precedes_prompt_matching_paging_and_ranking(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neither exact scope nor a wildcard permits a transcript probe."""
    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    parent = _session(db, user, "Parent", role="user")
    first = _session(db, user, "Review one", parent=parent, role="user")
    second = _session(db, user, "Review two", role="user")
    client = _reader(db, user)
    with (
        patch.object(
            session_discovery,
            "matching_opening_prompt_ids",
            wraps=session_discovery.matching_opening_prompt_ids,
        ) as match,
        patch.object(
            session_discovery,
            "opening_prompts",
            wraps=session_discovery.opening_prompts,
        ) as preview,
        patch.object(
            session_find, "_content_page", wraps=session_find._content_page
        ) as rank,
    ):
        for offset, row in enumerate((second, first)):
            response = client.post(
                FIND,
                json={"query": "Review", "sort": "cost", "limit": 1, "offset": offset},
            )
            page = response.json()
            assert [item["id"] for item in page["items"]] == [str(row.id)]
            assert page["items"][0]["cost_withheld"]
            assert page["total"] == 2 and page["has_more"] == (offset == 0)
            assert page["next_offset"] == (1 if offset == 0 else None)
            assert "quasar" not in response.text
            _identity_only(page)
        assert [row["id"] for row in page["related_sessions"]] == [str(parent.id)]
        empty = client.post(FIND, json={"query": "Review", "session_ids": []}).json()
        assert empty["items"] == [] and empty["total"] == 0
        _identity_only(empty)
        for term in ("quasar", "%", "_", "*", str(first.id)):
            response = client.post(
                FIND, json={"query": term, "session_ids": [str(first.id)]}
            )
            page = response.json()
            _identity_only(page)
            assert [row["id"] for row in page["items"]] == (
                [str(first.id)] if term == str(first.id) else []
            )
        match.assert_not_called()
        preview.assert_not_called()
        rank.assert_not_called()


def test_refusal_never_falls_back_to_content(
    db_session: Session, test_viewer_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An identity failure cannot turn a refusal into a content-only result."""
    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    _session(db, user, "Example")
    original = RuntimeSessionExplorerService.list_account_sessions

    def fail_identity(self: RuntimeSessionExplorerService, **kwargs: Any) -> Any:
        """Fail only the identity predicate, leaving the index healthy."""
        if kwargs.get("query"):
            raise SQLAlchemyError("synthetic identity failure")
        return original(self, **kwargs)

    monkeypatch.setattr(
        RuntimeSessionExplorerService, "list_account_sessions", fail_identity
    )
    response = _reader(db, user).post(FIND, json={"query": "quasar"})
    page = response.json()
    assert page["search_warning"] == "Search is unavailable. Try again."
    assert page["content_search"] is None and not page["items"]
    assert [row.status for row in _audits(db, user)] == ["denied"]


def test_finder_preserves_plain_lists_and_oss_search(
    db_session: Session, test_viewer_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty query is just a list, and OSS still includes content by default."""
    db, user = db_session, test_viewer_user
    row = _session(db, user, "Example")
    client = _reader(db, user)
    with monkeypatch.context() as scoped:
        scoped.setattr(permissions, "_plugin_require_permission", object())
        for query in ("", "  "):
            page = client.post(
                FIND, json={"query": query, "session_ids": [str(row.id)]}
            ).json()
            assert [item["id"] for item in page["items"]] == [str(row.id)]
            assert page["search_warning"] is page["content_search"] is None
        assert not _audits(db, user)
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    assert permissions.members_have_full_access()
    page = client.post(FIND, json={"query": "quasar"}).json()
    assert page["content_search"]["total"] == 1
    assert page["search_warning"] is None
    assert [entry.status for entry in _audits(db, user)] == ["success"]


def test_search_cannot_replace_session_access(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The existing session gate still refuses a veto or a restricted machine."""
    db, user = db_session, test_user
    machine = Mock(spec=CiAuthorizationContext, account_id=user.account_id)
    assert _reader(db, machine).post(FIND, json={"query": "quasar"}).status_code == 403
    assert has_permission(user, SEARCH, db)
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == "view_runtime_sessions" else "allow"
        ),
    )
    assert _reader(db, user).post(FIND, json={"query": "quasar"}).status_code == 403
    assert not _audits(db, user)


def test_search_grant_does_not_expand_work_or_cost_scope(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A search-only addition must leave owner and cost filtering intact."""
    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    holds = permissions.user_holds_permission

    def add_search(db: Session, member: models.User, name: str) -> bool:
        """Grant corpus search without the analyst's other permissions."""
        return (member.id == user.id and name == SEARCH) or holds(db, member, name)

    account = crud.crud_account.get(db, id=user.account_id)
    assert account
    crud.crud_account.update(
        db, db_obj=account, obj_in={"members_view_others_work": False}
    )
    agent = crud.crud_managed_agent.create_custom_agent(
        db, account_id=user.account_id, display_name="Example", owner_user_id=user.id
    )
    mine = _session(db, user, "Review", principal=agent.session_source_id, role="user")
    hidden = _session(db, user, "Other", parent=mine, role="user")
    client = _reader(db, user)
    for method in ("GET", "POST"):
        page = _list(client, method, "custom", owner_user_id=str(uuid4()), limit=1)
        assert page["total"] == 1 and not page["has_more"]
        assert page["items"][0]["id"] == str(mine.id)
        assert page["items"][0]["first_prompt"] is None
        assert _list(client, method, str(hidden.id))["total"] == 0
    monkeypatch.setattr(permissions, "user_holds_permission", add_search)
    for method in ("GET", "POST"):
        page = _list(client, method, "quasar", limit=1)
        assert page["total"] == 1 and not page["has_more"]
        assert page["items"][0]["id"] == str(mine.id)
        assert page["items"][0]["cost_withheld"]
    response = client.post(FIND, json={"query": "quasar", "limit": 1})
    assert response.status_code == 200 and str(hidden.id) not in response.text
    page = response.json()
    assert page["content_search"]["total"] == 1
    assert not page["has_more"] and page["next_offset"] is None
    assert page["items"][0]["id"] == str(mine.id)
    assert page["items"][0]["cost_withheld"]
    assert set(page["matching_snippets"]) == {str(mine.id)}
    collection = client.post("/sessions/query", json={"query": "quasar", "limit": 1})
    assert collection.status_code == 200 and str(hidden.id) not in collection.text
    rows = collection.json()
    assert rows["total"] == 1 and not rows["next_cursor"] and rows["cost_withheld"]
    assert rows["items"][0]["id"] == str(mine.id)
    assert rows["items"][0]["excerpt"] == "quasar sample excerpt"
    assert (
        client.get(
            "/sessions/resolve", params={"session_id": str(hidden.id)}
        ).status_code
        == 404
    )
    assert (
        client.post(
            FIND, json={"query": "quasar", "session_ids": [str(hidden.id)]}
        ).json()["content_search"]["total"]
        == 0
    )


def test_collection_rechecks_content_before_matching_and_hydration(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A denied search keeps identities, never even a prompt-derived title."""
    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    analyst = crud.crud_role.get_by_name(db, name="analyst")
    assert analyst
    client = _reader(db, user)
    path = "/sessions/query"
    agent = crud.crud_managed_agent.create_custom_agent(
        db, account_id=user.account_id, display_name="Records", owner_user_id=user.id
    )
    row = _session(db, user, "", role="user", principal=agent.session_source_id)
    _session(db, user, "Review invoice $19")
    _session(db, user, "Review")
    query = {"query": "quasar", "limit": 1, "filters": {"source": "custom"}}
    cursor = None
    for phase in ("viewer", "allowed", "veto", "removed"):
        if phase == "allowed":
            crud.crud_user_role.assign_role(db, user_id=user.id, role_id=analyst.id)
        elif phase == "removed":
            assert crud.crud_user_role.remove_role(
                db, user_id=user.id, role_id=analyst.id
            )
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource, phase=phase: account_hooks.Decision(
                "deny" if phase == "veto" and action == SEARCH else "allow"
            ),
        )
        granted = phase == "allowed"
        args = {**query, "cursor": cursor if phase == "veto" else None}
        response = client.post(path, json=args)
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["total"] == (3 if granted else 0)
        assert page["coverage"] == ("indexed" if granted else "names_only")
        if granted:
            cursor = page["next_cursor"]
            assert cursor and page["items"][0]["excerpt"] == "quasar sample excerpt"
            without_text = client.post(
                path, json={"query": "quasar", "include_snippet_text": False}
            )
            assert without_text.json()["total"] == 3
            assert "quasar" not in without_text.text
            assert all(item["match_id"] for item in without_text.json()["items"])
        else:
            assert not page["items"] and not page["next_cursor"]
        count = client.post(path, json={**query, "count_only": True}).json()
        assert count["total"] == page["total"] and not count["items"]
        names = client.post(path, json={"query": "Review", "limit": 1}).json()
        assert names["total"] == 2 and names["next_cursor"]
        entry = _audits(db, user)[0]
        assert entry.status == ("success" if granted else "denied")
        if not granted:
            assert entry.details is not None
            assert entry.details["result_count"] == 0
            assert "total_matched" not in entry.details
            assert entry.details["reason"] == f"permission:{SEARCH}"
        selected = client.post(
            path, json={"query": "Records", "filters": {"agent_id": str(agent.id)}}
        ).json()
        assert selected["total"] == 1
        exact = client.get("/sessions/resolve", params={"session_id": str(row.id)})
        assert exact.status_code == 200
        for item in (selected["items"][0], exact.json()):
            assert item["id"] == str(row.id)
            assert item["title"] == ("quasar sample excerpt" if granted else "Records")
            assert item["excerpt"] is None and item["match_id"] is None


def test_session_queries_require_an_active_identity(
    db_session: Session, test_user: models.User
) -> None:
    """The reader must fail closed even if authentication supplied stale claims."""
    db, user = db_session, test_user
    row = _session(db, user, "Records")
    stale = models.User(
        id=user.id, person_id=uuid4(), account_id=user.account_id, is_active=True
    )
    inactive = models.User(
        id=user.id,
        person_id=user.person_id,
        account_id=user.account_id,
        is_active=False,
    )
    for member in (inactive, stale):
        client = _reader(db, member)
        assert client.get(LIST, params={"query": "Records"}).status_code == 403
        assert client.get(f"{LIST}/{row.id}/similar").status_code == 403
        for path in (LIST, FIND, f"{LIST}/search", "/sessions/query"):
            assert client.post(path, json={"query": "Records"}).status_code == 403
        assert (
            client.get(
                "/sessions/resolve", params={"session_id": str(row.id)}
            ).status_code
            == 403
        )


def test_finder_requires_current_membership(
    db_session: Session, test_viewer_user: models.User, test_user: models.User
) -> None:
    """Reject a stale membership before looking up any sessions."""
    db, user = db_session, test_viewer_user
    assert _reader(db, user).post(FIND, json={}).status_code == 200
    assert user.person_id != test_user.person_id
    stale = models.User(
        id=user.id,
        account_id=user.account_id,
        person_id=test_user.person_id,
        is_active=True,
    )
    with patch.object(
        search_api, "find_sessions", side_effect=AssertionError("unexpected lookup")
    ):
        response = _reader(db, stale).post(FIND, json={"query": "Example"})
    assert response.status_code == 403
    assert not _audits(db, user)


def _owned_source(db: Session, owner: models.User, source: str) -> models.ManagedAgent:
    """Register only the metadata needed to resolve a session source."""
    now = datetime.now(UTC).replace(tzinfo=None)
    return crud.crud_managed_agent.create(
        db,
        obj_in={
            "account_id": owner.account_id,
            "owner_user_id": owner.id,
            "display_name": source,
            "agent_kind": "custom",
            "session_source_type": "custom",
            "session_source_id": source,
            "lifecycle_updated_at": now,
            "last_seen_at": now,
        },
    )


def test_finder_recognizes_owned_sources_before_paging(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An owned source can identify a legacy row without granting ranked access."""
    from tests.endpoints.test_model_interaction_visibility import _members

    db = db_session
    user, peer = _members(db, "view_runtime_sessions", SEARCH)
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    _owned_source(db, user, "owned")
    _owned_source(db, peer, "other")
    parent = _session(db, user, "Parent", source="owned:parent", role="user")
    old = _session(db, user, "Known", source="owned", parent=parent)
    recent = _session(db, user, "Known recent", principal="owned:run")
    hidden = _session(
        db,
        user,
        "Known hidden",
        source="other:abcdef12",
        principal="owned",
        parent=parent,
    )
    _session(db, test_user, "Known foreign", source="owned")
    client = _reader(db, user)

    with patch.object(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == SEARCH else "allow"
        ),
    ):
        for offset, row in enumerate((recent, old)):
            response = client.post(
                FIND,
                json={"query": "Known", "limit": 1, "offset": offset, "sort": "cost"},
            )
            assert response.status_code == 200 and str(hidden.id) not in response.text
            page = response.json()
            _identity_only(page)
            assert [item["id"] for item in page["items"]] == [str(row.id)]
            assert page["total"] == 2 and page["has_more"] == (offset == 0)
            assert page["next_offset"] == (1 if offset == 0 else None)
            assert page["items"][0]["cost_withheld"]
            assert "quasar" not in response.text
        assert [item["id"] for item in page["related_sessions"]] == [str(parent.id)]
        assert page["related_sessions"][0]["first_prompt"] is None
        assert [entry.status for entry in _audits(db, user)] == ["denied", "denied"]

    page = client.post(FIND, json={"query": "Known"}).json()
    assert {item["id"] for item in page["items"]} == {str(old.id), str(recent.id)}
    assert page["content_search"]["total"] == 0
    assert [item["id"] for item in page["related_sessions"]] == [str(parent.id)]
    for filters in ({"agent": "owned"}, {"agent_kind": "custom"}):
        page = client.post(FIND, json={"query": "Known", **filters}).json()
        assert [item["id"] for item in page["items"]] == [str(recent.id)]

    prefix = client.post(
        FIND, json={"query": "abcdef12", "session_ids": [str(hidden.id)]}
    ).json()
    assert prefix["items"] == [] and prefix["content_search"]["total"] == 0
    scope = [str(row.id) for row in (old, recent, hidden)]
    page = client.post(
        FIND, json={"query": "quasar", "session_ids": scope, "limit": 1}
    ).json()
    assert page["content_search"]["total"] == 1 and not page["has_more"]
    assert [item["id"] for item in page["items"]] == [str(recent.id)]
    assert (
        set(page["matching_snippets"])
        == set(page["matching_turns"])
        == {str(recent.id)}
    )
    assert [hit["runtime_session_id"] for hit in page["content_search"]["results"]] == [
        str(recent.id)
    ]


def test_source_ownership_precedes_search_counts(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A peer source on an owned principal may not consume a page or a count."""
    from tests.endpoints.test_model_interaction_visibility import _members

    db = db_session
    user, peer = _members(db, "view_runtime_sessions", SEARCH)
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    mine = _owned_source(db, user, "Owned")
    theirs = _owned_source(db, peer, "Peer")
    visible = _session(
        db, user, "Review", principal=mine.session_source_id, role="user"
    )
    hidden = _session(
        db,
        user,
        "Review",
        principal=mine.session_source_id,
        role="user",
        parent=visible,
    )
    crud.crud_runtime_session.update(
        db, db_obj=hidden, obj_in={"session_source_id": theirs.session_source_id}
    )
    client = _reader(db, user)
    for method in ("GET", "POST"):
        page = _list(client, method, "quasar", limit=1)
        assert page["total"] == 1 and not page["has_more"]
        assert [item["id"] for item in page["items"]] == [str(visible.id)]
    for path in (FIND, f"{LIST}/search", "/sessions/query"):
        response = client.post(path, json={"query": "quasar", "limit": 1})
        assert response.status_code == 200 and str(hidden.id) not in response.text
        page = response.json()
        assert page.get("content_search", page)["total"] == 1


def test_collection_counts_only_searchable_prices_before_hydration(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
) -> None:
    """A price-only cursor cannot disclose matches after a cost veto."""
    from preloop.models.crud import session_collection
    from tests.endpoints.test_session_saved_search_permissions import _grant, _index

    db, user = db_session, test_viewer_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    _grant(db, user, SEARCH)
    _grant(db, user, "view_cost")
    for _ in range(2):
        _index(db, user, gateway=True)
    client = _reader(db, user)
    path = "/sessions/query"
    payload = {"query": "4.56", "limit": 1}
    first = client.post(path, json=payload).json()
    assert first["total"] == 2 and first["next_cursor"]
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda context, action, resource: account_hooks.Decision(
            "deny" if action == "view_cost" else "allow"
        ),
    )
    facts = mocker.spy(session_collection, "page_facts")
    for request in (
        {**payload, "cursor": first["next_cursor"]},
        {"query": "27.89", "count_only": True},
    ):
        page = client.post(path, json=request).json()
        assert page["total"] == 0 and not page["items"] and not page["next_cursor"]
        assert not facts.call_args.args[2]
    page = client.post(path, json={"query": "74.26", "limit": 1}).json()
    assert page["total"] == 2 and page["next_cursor"] and page["cost_withheld"]
    assert len(facts.call_args.args[2]) == 1
    excerpt = page["items"][0]["excerpt"]
    assert "74.26" in excerpt and "4.56" not in excerpt and "27.89" not in excerpt


def test_skip_prompt_previews_keeps_session_page_and_search(
    db_session: Session, test_user: models.User, mocker: MockerFixture
) -> None:
    """A dashboard read skips prompt lookup without changing search scope."""
    _session(db_session, test_user, "Example", role="user")
    client = _reader(db_session, test_user)
    prompts = mocker.spy(session_discovery, "opening_prompts")
    params = {"include_prompt_previews": "false"}
    page = client.get(LIST, params=params).json()
    prompts.assert_not_called()
    assert page["items"][0]["first_prompt"] is None
    ordinary = client.get(LIST).json()
    assert ordinary["total"] == page["total"]
    assert ordinary["items"][0]["id"] == page["items"][0]["id"]
    assert ordinary["items"][0]["first_prompt"] == "quasar sample excerpt"
    search = client.get(LIST, params={**params, "query": "quasar"}).json()
    assert search["items"][0]["first_prompt"] == "quasar sample excerpt"
