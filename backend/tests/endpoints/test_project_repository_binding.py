"""Bind an issue project to a repository without losing other settings."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_project
from preloop.services.repository_binding import resolve_repository_binding
from tests.endpoints.test_review_setup import _project, _tracker

OTHER_SETTINGS = {
    "readiness": {"mode": "observe", "min_score": 3},
    "labels": ["agent-ready"],
}


@pytest.fixture
def jira(db_session: Session, test_user: models.User) -> models.Project:
    """A Jira project that already has unrelated settings."""
    project = _project(db_session, _tracker(db_session, test_user, "jira"), "APP")
    project.settings = dict(OTHER_SETTINGS)
    db_session.flush()
    return project


@pytest.fixture
def repository(db_session: Session, test_user: models.User) -> models.Project:
    """A repository synced from a Bitbucket tracker."""
    return _project(db_session, _tracker(db_session, test_user, "bitbucket"), "app")


def _binding(repository: models.Project, **extra: Any) -> dict[str, Any]:
    return {
        "tracker_id": str(repository.organization.tracker_id),
        "repository": repository.slug,
        **extra,
    }


def _put(client: TestClient, project_id: Any, *bindings: dict[str, Any]) -> Any:
    return client.put(
        f"/api/v1/projects/{project_id}/repository-binding",
        json={"repository_bindings": list(bindings)},
    )


def test_binding_merges_into_settings(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    jira: models.Project,
    repository: models.Project,
) -> None:
    """Saving, replacing and removing the binding leave other keys alone."""
    saved = _put(client, jira.id, _binding(repository, base_branch="develop"))
    assert saved.status_code == 200, saved.text
    settings = saved.json()["settings"]
    assert settings.pop("repository_bindings") == [
        _binding(repository, base_branch="develop", default=False)
    ]
    assert settings == OTHER_SETTINGS

    # The next ticket on this project works on the bound repository.
    applied = resolve_repository_binding(
        db_session,
        account_id=str(test_user.account_id),
        git_clone_config={"enabled": True},
        trigger_tracker_id=str(jira.organization.tracker_id),
        trigger_source="jira",
        trigger_project_id=str(jira.id),
    )
    assert applied is not None
    assert applied.project_id == str(repository.id)
    assert applied.base_branch == "develop"

    removed = _put(client, jira.id)
    assert removed.status_code == 200, removed.text
    assert removed.json()["settings"] == OTHER_SETTINGS


def test_binding_keeps_settings_written_since_the_project_was_read(
    db_session: Session, test_user: models.User, jira: models.Project
) -> None:
    """The merge reads the row again instead of trusting a loaded copy."""
    db_session.query(models.Project).filter_by(id=jira.id).update(
        {"settings": {**OTHER_SETTINGS, "added": True}}, synchronize_session=False
    )
    assert "added" not in jira.settings
    merged = crud_project.merge_settings(
        db_session,
        project_id=jira.id,
        account_id=test_user.account_id,
        changes={"repository_bindings": []},
    )
    assert merged is not None
    assert merged.settings == {
        **OTHER_SETTINGS,
        "added": True,
        "repository_bindings": [],
    }


def test_binding_refuses_what_a_run_could_not_use(
    client: TestClient,
    db_session: Session,
    jira: models.Project,
    repository: models.Project,
) -> None:
    """Nothing is stored for an unusable repository, tracker or project."""
    unsynced = {**_binding(repository), "repository": "example/unknown"}
    issue_tracker = {
        **_binding(repository),
        "tracker_id": str(jira.organization.tracker_id),
    }
    foreign = {**_binding(repository), "tracker_id": str(uuid.uuid4())}
    for bad in (unsynced, issue_tracker, foreign):
        assert _put(client, jira.id, bad).status_code == 422
    other = _project(db_session, repository.organization.tracker, "other")
    undecided = _put(client, jira.id, _binding(repository), _binding(other))
    assert undecided.status_code == 422
    assert "default" in undecided.json()["detail"]
    db_session.refresh(jira)
    assert jira.settings == OTHER_SETTINGS

    assert _put(client, repository.id, _binding(other)).status_code == 422
    assert _put(client, uuid.uuid4(), _binding(repository)).status_code == 404
