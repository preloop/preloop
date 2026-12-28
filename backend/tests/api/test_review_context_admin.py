"""Owner-only HTTP contract for pinned review comparisons."""

import inspect
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import ci_identities
from preloop.models import models
from preloop.models.db.session import get_db_session
from preloop.services import event_review
from tests.services.test_event_review_posting import (
    HEAD,
    OTHER,
    _document,
    account_owner,  # noqa: F401
    arm,
    github_app_signing,  # noqa: F401
    world_for,
)
from tests.services.test_review_context_checkout import (
    _allow_organization,
    _review_model,
)

ROOT = "/api/v1/ci-identities/review-context"


def test_review_context_writes_run_on_fastapi_workers() -> None:
    """Preview and approval both use synchronous CRUD around the provider read."""
    assert not inspect.iscoroutinefunction(ci_identities.preview_pinned_review)
    assert not inspect.iscoroutinefunction(ci_identities.approve_pinned_review)


def test_owner_approval_over_http(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check actual HTTP errors, preview freshness and the full owner lifecycle."""
    db = db_session
    monkeypatch.setattr(event_review, "CONTEXT_RUNTIME_AVAILABLE", True)
    world = world_for(db, test_user)
    deps = world_for(db, test_user)
    _allow_organization(db, world)
    _allow_organization(db, deps)
    _, audience = _review_model(db, world)
    flow = world.flow
    flow.git_clone_config = {**flow.git_clone_config, "ci_project_selection": False}
    db.flush()
    broker = arm(monkeypatch, world)
    project = world.projects[0]
    broker.add(str(project.identifier), 7, _document(project, draft=True))
    proposal: dict[str, Any] = {
        "flow_id": str(flow.id),
        "head_sha": HEAD,
        "pr_number": 7,
        "action": "ready_for_review",
        "sources": [
            {
                "project_id": str(deps.projects[0].id),
                "kind": "gitlink",
                "path": "lib",
                "commit": OTHER,
                "files": ["api.h"],
            }
        ],
        "audience": audience.model_dump(mode="json"),
    }
    app = FastAPI()
    app.include_router(ci_identities.router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db
    status = f"{ROOT}/flows/{flow.id}"
    preview = f"{ROOT}/preview"
    approve = f"{ROOT}/approve"
    with TestClient(app) as api:
        assert api.get(status).status_code in {401, 403}
        app.dependency_overrides[get_current_active_user] = lambda: test_user
        world.account.primary_user_id = None
        db.flush()
        assert api.get(status).status_code == 403
        assert api.post(preview, json=proposal).status_code == 403
        world.account.primary_user_id = test_user.id
        db.flush()
        assert api.post(approve, json=proposal).status_code == 422
        assert (
            api.post(preview, json={**proposal, "head_sha": OTHER}).status_code == 400
        )
        broker.mint_error = RuntimeError("private-provider-error")
        denied = api.post(preview, json=proposal)
        assert denied.status_code == 503 and "private-provider-error" not in denied.text
        broker.mint_error = None
        response = api.post(preview, json=proposal)
        assert response.status_code == 200, response.text
        assert api.get(status).json()["grant_id"] is None
        payload = {
            **proposal,
            "preview_sha256": response.json()["preview_sha256"],
            "authorize_one_paid_comparison_per_execution": True,
        }
        assert (
            api.post(approve, json={**payload, "preview_sha256": "a" * 64}).status_code
            == 403
        )
        granted = api.post(approve, json=payload)
        assert granted.status_code == 200, granted.text
        grant_id = granted.json()["grant_id"]
        approved = api.get(status).json()
        assert approved["grant_id"] == grant_id
        stale = {"revision": approved["flow_revision"]}
        assert api.delete(status, params=stale).status_code == 403
        flow.is_enabled = False
        db.flush()
        current = {"revision": api.get(status).json()["flow_revision"]}
        assert api.delete(status, params=current).status_code == 403
        assert api.delete(f"{ROOT}/{grant_id}").status_code == 204
        assert api.get(status).json()["grant_id"] is None
        assert (
            api.delete(status, params={"revision": current["revision"] + 1}).status_code
            == 403
        )
        assert api.delete(status, params=current).status_code == 200
        db.refresh(flow)
        assert not flow.is_enabled
        assert "context_repositories" not in flow.git_clone_config["repositories"][0]
