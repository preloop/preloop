"""Model and account reads of stored interactions and linked sessions."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_user
from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints import account, ai_models, session_search
from preloop.models import crud, models
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.session_search_document import SessionSearchChunk
from preloop.plugins import account_hooks
from preloop.services.model_gateway_usage import ModelGatewayUsageService
from preloop.utils import permissions


def _reader(
    db: Session, user: models.User, monkeypatch: pytest.MonkeyPatch, veto: str = ""
) -> TestClient:
    """Resolve seeded roles and optionally refuse a separately granted action."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    if veto:
        assert has_permission(user, veto, db)
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource: account_hooks.Decision(
                "deny" if action == veto else "allow"
            ),
        )
    app = FastAPI()
    app.include_router(session_search.router)
    app.include_router(ai_models.router)
    app.include_router(account.router)
    app.dependency_overrides[ai_models.get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def _model(db: Session, user: models.User) -> models.AIModel:
    """Store an account model without any external configuration."""
    return CRUDBase(models.AIModel).create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            name="Example",
            provider_name="example",
            model_identifier="sample",
        ),
    )


def _session(db: Session, user: models.User, label: str) -> models.RuntimeSession:
    """Store an attributed session with distinct authored fields."""
    agent = crud.crud_managed_agent.create_custom_agent(
        db, account_id=user.account_id, display_name=label, owner_user_id=user.id
    )
    return CRUDBase(models.RuntimeSession).create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            session_source_type="example",
            session_source_id=str(uuid4()),
            runtime_principal_type="custom",
            runtime_principal_id=agent.session_source_id,
            title=f"{label} invoice $19",
            summary=f"{label} notes",
            session_reference=f"{label} reference",
            started_at=datetime.now(UTC) - timedelta(hours=1),
            last_activity_at=datetime.now(UTC),
        ),
    )


def _usage(
    db: Session,
    model: models.AIModel,
    minutes: int = 1,
    estimated_cost: float | None = 12.34,
    **fields: Any,
) -> models.ApiUsage:
    """Create one synthetic ledger entry."""
    return crud.crud_api_usage.create(
        db,
        obj_in=dict(
            account_id=model.account_id,
            ai_model_id=model.id,
            endpoint="/chat",
            method="POST",
            status_code=200,
            duration=0.1,
            action_type="model_gateway",
            model_alias="sample",
            provider_name="example",
            prompt_tokens=21,
            completion_tokens=13,
            total_tokens=34,
            estimated_cost=estimated_cost,
            timestamp=datetime.now(UTC) - timedelta(minutes=minutes),
            **fields,
        ),
    )


@pytest.mark.parametrize("access", ["viewer", "veto", "owner"])
def test_metering_across_readers(
    db_session: Session,
    test_viewer_user: models.User,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    """The same receipt keeps token detail, application fields and raw values."""
    db = db_session
    user = test_viewer_user if access == "viewer" else test_user
    allowed = access == "owner"
    client = _reader(db, user, monkeypatch, "view_cost" if access == "veto" else "")
    assert has_permission(user, "view_ai_models", db)
    assert has_permission(user, "view_runtime_sessions", db)
    assert has_permission(user, "view_cost", db) == (access != "viewer")
    if access == "viewer":
        with pytest.raises(HTTPException) as refusal:
            permissions.ensure_permission_in_oss(db, user, "view_cost")
        assert refusal.value.status_code == 403
    if access == "veto":
        assert (
            client.get(
                "/account/gateway-usage/summary?include_breakdown=false"
            ).status_code
            == 403
        )
    model = _model(db, user)
    session = _session(db, user, "Example")
    invoice = {"cost": 86.41, "invoice_usd": 73, "text": "The invoice cost was 19"}
    counts: dict[str, Any] = {
        "total_tokens": 34,
        "prompt_tokens_details": {
            "cached_tokens": 5,
            "cache_creation": {"ephemeral_5m_input_tokens": 2},
        },
        "completion_tokens_details": {"reasoning_tokens": 0},
        "input_tokens_details": {"cached_tokens": 2},
        "output_tokens_details": {"reasoning_tokens": 3},
    }
    details = deepcopy(counts)
    details["cost"] = 9.87
    details["prompt_tokens_details"]["cost"] = 4.56
    details["prompt_tokens_details"]["cache_creation"]["cost"] = 0.25
    details["completion_tokens_details"]["cost_usd"] = "3.45"
    details["input_tokens_details"]["cost_details"] = {"upstream_inference_cost": 2.34}
    details["output_tokens_details"]["estimated_cost"] = 1.23

    def metadata(usage: dict[str, Any]) -> dict[str, Any]:
        """Repeat provider facts alongside an unrelated tool argument."""
        return {
            "usage_details": usage,
            "prompt_tokens_details": usage["prompt_tokens_details"],
            "request_payload": {"usage": invoice},
            "response_payload": {
                "content": invoice,
                "stream_events": [{"data": {"response": {"usage": usage}}}],
                "choices": [{"message": {"tool_calls": [{"arguments": invoice}]}}],
            },
        }

    row = _usage(
        db, model, runtime_session_id=session.id, meta_data=deepcopy(metadata(details))
    )
    # A row written before the index was limited to content.
    text = (
        "request.cost: 86.41\n"
        "request.invoice_usd: 73\n"
        "request.text: The invoice cost was 19\n"
        "response.usage.cost: 9.87\n"
        "response.usage.input_tokens_details.cost_details"
        ".upstream_inference_cost: 2.34\n"
        "response.usage.prompt_tokens_details.cached_tokens: 5"
    )
    crud.crud_gateway_usage_search_document.upsert_for_api_usage(
        db, api_usage=row, searchable_text=text
    )
    expected = metadata(details if allowed else counts)
    paths = [
        (f"/runtime-sessions/{session.id}/interactions", "interaction_query"),
        (f"/ai-models/{model.id}/interactions", "query"),
    ]
    for path, key in paths:
        for params in ({}, {key: "invoice"}):
            result = client.get(path, params=params)
            assert result.status_code == 200
            page = result.json()
            assert page["total"] == 1 and not page["has_more"]
            assert page["cost_withheld"] is not allowed
            (hit,) = page["items"]
            assert hit["api_usage_id"] == str(row.id)
            assert hit["estimated_cost"] == (12.34 if allowed else None)
            assert hit["token_usage"]["total_tokens"] == 34
            assert hit["meta_data"] == expected
            assert "86.41" in hit["excerpt"]
    assert row.meta_data == metadata(details)


@pytest.mark.parametrize("allowed", [False, True])
def test_existing_metering_lines(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    allowed: bool,
) -> None:
    """Check positive, negative and ordinary matches before clipping or counting."""
    db = db_session
    client = _reader(db, test_user, monkeypatch, "" if allowed else "view_cost")
    model = _model(db, test_user)
    session = _session(db, test_user, "Example")
    row = _usage(db, model, runtime_session_id=session.id)
    # Model a stored document with paths intact. Today's writer masks token keys.
    text = (
        "request.input: invoice\n"
        "response.usage.prompt_tokens_details.cost: 4.56\n"
        "response.stream_events.0.data.usage.input_tokens_details.cost_usd: 2.34\n"
        "response.usage.prompt_tokens_details.cached_tokens: 12345\n"
        "response.content.cost: 74.26\n"
        "request.tools.0.arguments.usage.cost: 86.41\n"
        "response.output_text: The invoice cost was 19"
    )
    doc = crud.crud_gateway_usage_search_document.upsert_for_api_usage(
        db, api_usage=row, searchable_text=text
    )
    crud.crud_session_search_document.replace_source_chunks(
        db,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        source_kind="gateway_interaction",
        source_id=str(row.id),
        occurred_at=datetime.now(UTC),
        chunks=[SessionSearchChunk(content=text, role="assistant")],
    )
    for path, key in (
        (f"/ai-models/{model.id}/interactions", "query"),
        (f"/runtime-sessions/{session.id}/interactions", "interaction_query"),
    ):
        for query, match in (
            ("", True),
            ("invoice", True),
            ("4.56", allowed),
            ("2.34", allowed),
            ("invoice -4.56", not allowed),
            ("74.26", True),
            ("86.41", True),
            ("12345", True),
        ):
            result = client.get(path, params={key: query} if query else {})
            assert result.status_code == 200
            page = result.json()
            assert page["total"] == len(page["items"]) == int(match)
            assert not page["has_more"]
            if match:
                excerpt = page["items"][0]["excerpt"]
                if query in ("", "invoice"):
                    assert ("4.56" in excerpt) is allowed
                    assert ("2.34" in excerpt) is allowed
                if not allowed:
                    assert "4.56" not in excerpt and "2.34" not in excerpt
    for query, match in (("4.56", allowed), ("invoice", True), ("74.26", True)):
        response = client.post(
            "/runtime-sessions/search", json={"query": query, "mode": "keyword"}
        )
        assert response.status_code == 200
        assert response.json()["total"] == int(match)
        if not allowed:
            assert "4.56" not in str(response.json()["results"])
    for query, match in (
        ("4.56", allowed),
        ("2.34", allowed),
        ("invoice", True),
        ("74.26", True),
        ("86.41", True),
    ):
        for count in (True, False):
            response = client.post(
                "/sessions/query", json={"query": query, "count_only": count}
            )
            assert response.status_code == 200
            page = response.json()
            assert page["total"] == int(match)
            if count or not match:
                assert not page["items"]
                continue
            (item,) = page["items"]
            assert item["match_id"] == str(row.id)
            assert ("4.56" in item["excerpt"]) is allowed
            assert ("2.34" in item["excerpt"]) is allowed
            assert "86.41" in item["excerpt"]
    assert doc.searchable_text == text


def _members(
    db: Session, *grants: str, shared: bool = False
) -> tuple[models.User, models.User]:
    """Create peers with independent work and role settings."""
    organization = crud.crud_account.create(
        db, obj_in=dict(organization_name="Example", members_view_others_work=shared)
    )
    user, other = [
        crud.crud_user.create(
            db,
            obj_in=dict(
                account_id=organization.id,
                username=name,
                email=f"{name}@example.com",
            ),
        )
        for name in ("reader", "colleague")
    ]
    role = crud.crud_role.create(
        db, obj_in=dict(account_id=user.account_id, name="Model reader")
    )
    for name in grants:
        permission = crud.crud_permission.get_by_name(db, name=name)
        assert permission is not None
        crud.crud_role.assign_permission(
            db, role_id=role.id, permission_id=permission.id
        )
    crud.crud_user_role.assign_role(db, user_id=user.id, role_id=role.id)
    return user, other


@pytest.mark.parametrize(
    ("access", "shared"),
    [
        ("model_only", False),
        ("missing", False),
        ("veto", False),
        ("own", False),
        ("all", False),
        ("model_only", True),
        ("missing", True),
        ("veto", True),
    ],
)
def test_model_session_scope(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
    shared: bool,
) -> None:
    """Apply session access before grouping, paging and matching model receipts."""
    db = db_session
    grants = ["view_ai_models"]
    if access != "model_only":
        grants.append("view_cost")
    if access in {"veto", "own", "all"}:
        grants.append("view_runtime_sessions")
    if access == "all":
        grants.append("view_others_work")
    user, other = _members(db, *grants, shared=shared)
    private = not shared and access != "all"
    client = _reader(
        db, user, monkeypatch, "view_runtime_sessions" if access == "veto" else ""
    )
    assert has_permission(user, "view_cost", db) == ("view_cost" in grants)
    assert has_permission(user, "view_runtime_sessions", db) == (
        "view_runtime_sessions" in grants
    )

    model = _model(db, user)
    mine = _session(db, user, "Mine")
    theirs = _session(db, other, "Theirs")
    foreign = _session(db, test_user, "Foreign")
    for minutes, (session, label) in enumerate(
        [(foreign, "foreign"), (theirs, "theirs"), (mine, "mine"), (None, "plain")], 1
    ):
        usage = _usage(
            db, model, minutes, runtime_session_id=session.id if session else None
        )
        crud.crud_gateway_usage_search_document.upsert_for_api_usage(
            db, api_usage=usage, searchable_text=f"invoice {label}"
        )
    base = f"/ai-models/{model.id}"
    sessions = {"own": [mine], "all": [theirs, mine]}.get(access, [])
    linked = client.get(base + "/runtime-sessions")
    assert linked.status_code == (200 if sessions else 403)
    response = client.get(base + "/summary")
    assert response.status_code == 200
    summary = response.json()
    assert summary["total_requests"] == 4
    assert summary["token_usage"]["total_tokens"] == 136
    withheld = private or access == "model_only"
    assert summary["cost_withheld"] == withheld
    assert summary["estimated_cost"] == (None if withheld else pytest.approx(49.36))
    expected = [str(session.id) for session in sessions]
    path = base + "/interactions"
    if private:
        # Private-work model pages refuse captures, including unlinked ones.
        # Check the narrower service projection independently below.
        assert not summary["usage_by_session"]
        if sessions:
            assert [item["id"] for item in linked.json()["items"]] == expected
        summary = (
            ModelGatewayUsageService(db)
            .get_ai_model_summary(
                ai_model=model,
                can_view_cost=False,
                session_scope=ai_models._model_session_scope(db, user),
            )
            .model_dump(mode="json")
        )

    def read(**params: Any) -> dict[str, Any]:
        """Check the HTTP ceiling and the linked receipt scope together."""
        response = client.get(path, params=params)
        if private:
            assert response.status_code == 403
            return _scoped_receipts(db, user, model, **params)
        assert response.status_code == 200
        page = response.json()
        assert isinstance(page, dict)
        return page

    recent = read(limit=1)
    matches = read(query="invoice")
    filtered = read(session_source_type="example")
    assert [
        row["runtime_session_id"] for row in summary["usage_by_session"]
    ] == expected
    for row, session in zip(summary["usage_by_session"], sessions, strict=True):
        assert row["title"] == session.title
        assert row["session_summary"] == session.summary
    assert recent["items"][0]["runtime_session_id"] == (expected + [None])[0]
    assert recent["has_more"] == bool(sessions)
    assert matches["total"] == len(sessions) + 1
    assert [hit["runtime_session_id"] for hit in matches["items"]] == expected + [None]
    assert matches["items"][-1]["excerpt"] == "invoice plain"
    assert filtered["total"] == len(sessions)
    last = read(offset=len(sessions), limit=1)
    assert last["total"] == len(sessions) + 1 and not last["has_more"]
    assert last["items"][0]["excerpt"] == "invoice plain"
    assert read(query="theirs")["total"] == int(access == "all")
    result = read(runtime_session_id=str(mine.id))
    assert result["total"] == int(bool(sessions))

    # Naming an exact session in the account report keeps the model's scope.
    search = "/account/gateway-usage/search"
    scoped = client.get(
        search, params={"runtime_session_id": str(mine.id), "query": "invoice"}
    )
    if access == "model_only":
        assert scoped.status_code == 403
    else:
        assert scoped.status_code == 200
        assert scoped.json()["total"] == result["total"]
        assert [hit["api_usage_id"] for hit in scoped.json()["items"]] == [
            hit["api_usage_id"] for hit in result["items"]
        ]
        if access == "own":
            peer = client.get(search, params={"runtime_session_id": str(theirs.id)})
            assert peer.status_code == 404


def _scoped_receipts(
    db: Session, user: models.User, model: models.AIModel, **params: Any
) -> dict[str, Any]:
    """Exercise the private-work filter below the account-wide HTTP gate."""
    organization = crud.crud_account.get(db, id=user.account_id)
    assert organization
    return (
        ModelGatewayUsageService(db)
        .search_account_interactions(
            account=organization,
            ai_model_id=str(model.id),
            model_cost_visible=False,
            session_scope=ai_models._model_session_scope(db, user),
            **params,
        )
        .model_dump(mode="json")
    )


@pytest.mark.parametrize("surface", ["model", "account"])
def test_legacy_execution_links(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    """Preserve the session boundary when only a legacy execution link remains."""
    db = db_session
    grant = "view_cost" if surface == "account" else "view_ai_models"
    user, _ = _members(db, grant, "view_runtime_sessions")
    model = _model(db, user)
    for label, owner in (("mine", user.id), ("unowned", None)):
        flow = CRUDBase(models.Flow).create(
            db,
            obj_in=dict(
                account_id=user.account_id,
                created_by_user_id=owner,
                name=label,
                prompt_template="",
                agent_config={},
                is_enabled=False,
            ),
        )
        run = CRUDBase(models.FlowExecution).create(
            db,
            obj_in=dict(
                flow_id=flow.id,
                status="SUCCEEDED",
                start_time=datetime.now(UTC).replace(tzinfo=None),
                agent_session_reference=label,
            ),
        )
        for link in (
            {"flow_execution_id": run.id},
            {
                "runtime_principal_type": "flow_execution",
                "runtime_principal_id": f"{run.id}:client",
            },
        ):
            receipt = _usage(db, model, **link)
            crud.crud_gateway_usage_search_document.upsert_for_api_usage(
                db, api_usage=receipt, searchable_text=f"invoice {label}"
            )

    base = (
        "/account/gateway-usage" if surface == "account" else f"/ai-models/{model.id}"
    )
    interactions = "/search" if surface == "account" else "/interactions"
    for veto, expected in (("", ["mine"]), ("view_runtime_sessions", [])):
        client = _reader(db, user, monkeypatch, veto)
        if surface == "account":
            rows = client.get(base + "/summary").json()["usage_by_session"]
            assert [row["session_reference"] for row in rows] == expected
        else:
            assert client.get(base + "/summary").json()["usage_by_session"] == []
            summary = ModelGatewayUsageService(db).get_ai_model_summary(
                ai_model=model,
                can_view_cost=False,
                session_scope=ai_models._model_session_scope(db, user),
            )
            assert [
                row.session_reference for row in summary.usage_by_session
            ] == expected
        for query in (None, "invoice"):
            params = {"query": query} if query else {}
            response = client.get(base + interactions, params=params)
            if surface == "account":
                assert response.status_code == 200
                page = response.json()
            else:
                assert response.status_code == 403
                page = _scoped_receipts(db, user, model, **params)
            assert page["total"] == len(expected) * 2
            assert all(hit["excerpt"] == "invoice mine" for hit in page["items"])


def test_model_requires_current_membership(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old person claim cannot read usage through a still-active user id."""
    model = _model(db_session, test_user)
    stale = models.User(
        id=test_user.id,
        account_id=test_user.account_id,
        person_id=uuid4(),
        is_active=True,
    )
    client = _reader(db_session, stale, monkeypatch)
    assert client.get("/ai-models/directory").status_code == 403
    for route in ("summary", "runtime-sessions", "interactions"):
        assert client.get(f"/ai-models/{model.id}/{route}").status_code == 403


@pytest.fixture(params=["cost_only", "veto", "own", "all", "oss"])
def account_receipts(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> tuple[TestClient, list[models.ApiUsage]]:
    """Interleave receipts and return only those the reader should see in order."""
    db = db_session
    access = request.param
    grants = ["view_cost"]
    if access in {"veto", "own", "all"}:
        grants.append("view_runtime_sessions")
    if access == "all":
        grants.append("view_others_work")
    user, peer = _members(db, *grants)
    client = _reader(
        db, user, monkeypatch, "view_runtime_sessions" if access == "veto" else ""
    )
    if access == "oss":
        monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    assert has_permission(user, "view_cost", db)
    assert has_permission(user, "view_runtime_sessions", db) == (access != "cost_only")

    model = _model(db, user)
    mine = _session(db, user, "Paid")
    theirs = _session(db, peer, "Other")
    # A source owned by the peer takes precedence over the reader's principal.
    crud.crud_runtime_session.update(
        db,
        db_obj=theirs,
        obj_in=dict(
            session_source_type="custom",
            session_source_id=theirs.runtime_principal_id,
            runtime_principal_id=mine.runtime_principal_id,
        ),
    )
    history = [
        (_session(db, test_user, "Foreign"), "foreign", 0.0),
        (theirs, "other", 0.0),
        (mine, "paid", 12.34),
        (None, "plain", 0.0),
        (_session(db, user, "Unpriced"), "unpriced", None),
    ]
    visible = []
    for minutes, (session, label, cost) in enumerate(history, 1):
        text = f"invoice {label}"
        row = _usage(
            db,
            model,
            minutes,
            estimated_cost=cost,
            runtime_session_id=session.id if session else None,
            meta_data={"request_payload": {"input": text}},
        )
        crud.crud_gateway_usage_search_document.upsert_for_api_usage(
            db, api_usage=row, searchable_text=text
        )
        if (
            session is None
            or (label in {"paid", "unpriced"} and access in {"own", "all", "oss"})
            or (label == "other" and access in {"all", "oss"})
        ):
            visible.append(row)
    return client, visible


def test_account_session_breakdowns(
    account_receipts: tuple[TestClient, list[models.ApiUsage]],
) -> None:
    """Keep ledger facts while paging only identifiable sessions the reader can open."""
    client, receipts = account_receipts
    sessions = [r.runtime_session for r in receipts if r.runtime_session is not None]
    path = "/account/gateway-usage/summary"
    for query, expected, count in (
        ("?include_breakdown=false&breakdown=sessions&session_limit=1", [], None),
        ("", sessions, None),
        ("?breakdown=sessions", sessions, None),
        ("?breakdown=sessions&session_limit=1", sessions[:1], len(sessions)),
        ("?session_limit=1&session_offset=1", sessions[1:2], None),
    ):
        response = client.get(path + query)
        assert response.status_code == 200
        body = response.json()
        assert body["total_requests"] == body["successful_requests"] == 5
        assert body["token_usage"]["total_tokens"] == 170
        assert body["estimated_cost"] == body["budget"]["current_spend_usd"] == 12.34
        assert body["unpriced_requests"] == 1 and body["unpriced_tokens"] == 34
        if not query:
            assert body["usage_by_model"][0]["estimated_cost"] == 12.34
            assert sum(day["request_count"] for day in body["requests_by_day"]) == 5
        assert body["total_sessions"] == count
        assert [
            (row["runtime_session_id"], row["title"], row["session_summary"])
            for row in body["usage_by_session"]
        ] == [(str(s.id), s.title, s.summary) for s in expected]


def test_account_interaction_pages(
    account_receipts: tuple[TestClient, list[models.ApiUsage]],
) -> None:
    """Use the same visible rows for text matches, totals, lookahead and captures."""
    client, receipts = account_receipts
    path = "/account/gateway-usage/search"
    for suffix in ("", "&query=invoice"):
        for offset in sorted({0, len(receipts) - 1, len(receipts)}):
            for include_total in ("true", "false"):
                result = client.get(
                    f"{path}?limit=1&offset={offset}&include_total={include_total}{suffix}"
                )
                assert result.status_code == 200
                page = result.json()
                assert page["total"] == (
                    len(receipts) if include_total == "true" else None
                )
                assert page["has_more"] == (offset + 1 < len(receipts))
                expected = receipts[offset : offset + 1]
                for hit, row in zip(page["items"], expected, strict=True):
                    assert hit["api_usage_id"] == str(row.id)
                    assert hit["runtime_session_id"] == (
                        str(row.runtime_session_id) if row.runtime_session_id else None
                    )
                    assert row.meta_data is not None
                    assert hit["meta_data"] == row.meta_data
                    assert hit["excerpt"] == row.meta_data["request_payload"]["input"]
    for term in ("paid", "other", "foreign", "plain"):
        page = client.get(path, params={"query": term}).json()
        matches = [
            r
            for r in receipts
            if r.meta_data and term in r.meta_data["request_payload"]["input"]
        ]
        assert page["total"] == len(matches) and not page["has_more"]
        assert [hit["api_usage_id"] for hit in page["items"]] == [
            str(r.id) for r in matches
        ]


@pytest.mark.parametrize("access", ["missing", "veto", "inactive", "suspended"])
def test_account_usage_requires_spend_reader(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, access: str
) -> None:
    """Session access alone cannot open a spend report or its search results."""
    grants = ["view_runtime_sessions"]
    if access != "missing":
        grants.append("view_cost")
    user, _ = _members(db_session, *grants)
    client = _reader(
        db_session, user, monkeypatch, "view_cost" if access == "veto" else ""
    )
    if access == "inactive":
        monkeypatch.setattr(permissions, "_plugin_require_permission", None)
        crud.crud_user.update(db_session, db_obj=user, obj_in={"is_active": False})
    elif access == "suspended":
        crud.crud_person.set_status(
            db_session, person_id=user.person_id, status="suspended", commit=False
        )
    for route in ("summary?include_breakdown=false", "summary", "search"):
        assert client.get(f"/account/gateway-usage/{route}").status_code == 403


def test_model_session_query_respects_content_veto(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model filter must not restore a refused opening prompt."""
    db = db_session
    user, _ = _members(
        db,
        "view_ai_models",
        "view_runtime_sessions",
        "search_session_content",
        shared=True,
    )
    model = _model(db, user)
    session = _session(db, user, "Example")
    _usage(db, model, runtime_session_id=session.id)
    crud.crud_session_search_document.replace_source_chunks(
        db,
        account_id=user.account_id,
        runtime_session_id=session.id,
        source_kind="transcript_message",
        source_id=str(uuid4()),
        occurred_at=datetime.now(UTC),
        chunks=[SessionSearchChunk(content="opening example", role="user")],
        commit=True,
    )
    client = _reader(db, user, monkeypatch, "search_session_content")
    path = f"/ai-models/{model.id}/runtime-sessions"
    page = client.get(path, params={"query": "Example"}).json()
    assert [row["first_prompt"] for row in page["items"]] == [None]
    assert client.get(path).json()["items"][0]["first_prompt"] == "opening example"
