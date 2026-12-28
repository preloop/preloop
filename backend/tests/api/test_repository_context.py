"""The preview is account-gated, owner-only and inert."""

from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import flow_reviews
from preloop.models import models
from preloop.models.db.session import get_db_session
from tests.permission_helpers import grant_permission
from tests.services.test_event_review_posting import account_owner  # noqa: F401
from tests.services.test_event_review_posting import github_app_signing  # noqa: F401
from tests.services.test_event_review_posting import (
    world_for,
)
from tests.services.test_review_context_checkout import (
    _allow_organization,
    _review_model,
)


def test_preview_only_selected_primary(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_permission(db_session, test_user, "edit_flows")
    world = world_for(db_session, test_user, projects=2)
    extra = world_for(db_session, test_user)
    for project in (world, extra):
        _allow_organization(db_session, project)
    _review_model(db_session, world)
    db_session.flush()
    original = deepcopy(world.flow.git_clone_config)
    primary, sibling = world.projects
    app = FastAPI()
    app.include_router(flow_reviews.router)
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[flow_reviews.human_session] = lambda: test_user
    url = f"/flows/{world.flow.id}/repository-context/preview"
    proposal = dict(
        primary_id=str(primary.id),
        mode="event",
        sources=[
            dict(
                alias="core",
                project_id=str(extra.projects[0].id),
                kind="fixed",
                commit="b" * 40,
                roots=["include"],
                required=[{"path": "include/api.h"}],
            )
        ],
    )
    with TestClient(app) as client:
        assert client.post(url, json=proposal).status_code == 403
        monkeypatch.setenv(
            "PRELOOP_REPOSITORY_CONTEXT_PREVIEW_ACCOUNTS", str(test_user.account_id)
        )
        result = client.post(url, json=proposal)
        assert result.status_code == 200
        data = result.json()
        assert (
            data["preview_only"] and not data["objects_verified"] and data["blockers"]
        )
        assert data["route"]["model"] == "synthetic"
        assert data["selection"]["primary"]["slug"] == primary.slug
        assert sibling.slug not in result.text
        assert (
            client.post(url, json={**proposal, "sources": []}).json()["blockers"] == []
        )
        assert client.post(url, json={**proposal, "mode": "manual"}).status_code == 422
        assert world.flow.git_clone_config == original
