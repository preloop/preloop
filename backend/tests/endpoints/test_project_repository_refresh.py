"""Live repository metadata lookup through a project's GitHub App tracker."""

from collections.abc import Iterator
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.sync.trackers.github import GitHubTracker

REPOSITORY_ID = "987654321"
INSTALLATION_ID = 123456
OWNER_ID = 3003
METADATA = {
    "repository_id": REPOSITORY_ID,
    "full_name": "example-org/current-name",
    "default_branch": "trunk",
}


@pytest.fixture
def organization(db_session: Session, test_user: models.User) -> models.Organization:
    """Create an organization in scope for the account's App installation."""
    installation = crud.crud_oauth_app_installation.create(
        db_session,
        obj_in={
            "provider": "github",
            "external_id": INSTALLATION_ID,
            "target_type": "Organization",
            "target_id": OWNER_ID,
            "target_name": "example-org",
            "account_id": test_user.account_id,
        },
    )
    tracker = crud.crud_tracker.create(
        db_session,
        obj_in={
            "name": "Example GitHub App",
            "tracker_type": "github",
            "url": "https://github.com",
            "account_id": test_user.account_id,
            "auth_type": "oauth_app",
            "oauth_installation_id": installation.id,
        },
    )
    crud.crud_tracker_scope_rule.create(
        db_session,
        obj_in={
            "tracker_id": tracker.id,
            "scope_type": "ORGANIZATION",
            "rule_type": "INCLUDE",
            "identifier": str(OWNER_ID),
        },
    )
    return crud.crud_organization.create(
        db_session,
        obj_in={
            "name": "example-org",
            "identifier": str(OWNER_ID),
            "tracker_id": tracker.id,
        },
    )


@pytest.fixture
def github_lookup(
    monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> Iterator[AsyncMock]:
    """Mock token minting and record all GitHub repository requests."""

    async def installation_token(self: GitHubTracker) -> str:
        assert self.github_installation_id == INSTALLATION_ID
        return "example-installation-token"

    monkeypatch.setattr(GitHubTracker, "_get_installation_token", installation_token)
    projects = AsyncMock(side_effect=AssertionError("Unexpected repository scan"))
    monkeypatch.setattr(GitHubTracker, "get_projects", projects)
    request = AsyncMock(
        return_value=httpx.Response(
            200,
            json={
                **METADATA,
                "id": int(REPOSITORY_ID),
                "owner": {"id": OWNER_ID},
                "name": "current-name",
                "html_url": "https://github.com/example-org/current-name",
            },
        )
    )

    async def github_request(
        _client: httpx.AsyncClient, *args: object, **kwargs: object
    ) -> httpx.Response:
        assert not db_session.in_transaction()
        return await request(*args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "request", github_request)
    yield request
    projects.assert_not_awaited()


def _assert_only_repository_lookup(request: AsyncMock) -> None:
    """Verify one authenticated lookup by immutable GitHub repository ID."""
    request.assert_awaited_once()
    assert request.await_args.args == (
        "GET",
        f"https://api.github.com/repositories/{REPOSITORY_ID}",
    )
    assert (
        request.await_args.kwargs["headers"]["Authorization"]
        == "token example-installation-token"
    )


def test_refresh_writes_only_the_target_repository(
    client: TestClient,
    db_session: Session,
    organization: models.Organization,
    github_lookup: AsyncMock,
) -> None:
    """Refresh a renamed repository and preserve unrelated project data."""
    target = crud.crud_project.create(
        db_session,
        obj_in={
            "name": "Project display name",
            "identifier": REPOSITORY_ID,
            "organization_id": organization.id,
            "slug": "example-org/old-name",
            "meta_data": {"repository_transfers": []},
        },
    )
    other = crud.crud_project.create(
        db_session,
        obj_in={
            "name": "Other project",
            "identifier": "987654322",
            "organization_id": organization.id,
            "slug": "example-org/other",
            "meta_data": {"default_branch": "main"},
        },
    )
    response = client.post(f"/api/v1/projects/{target.id}/refresh")

    assert response.status_code == 200, response.text
    assert response.json()["repository_slug"] == METADATA["full_name"]
    assert response.json()["repository_metadata"] == METADATA
    _assert_only_repository_lookup(github_lookup)

    stored = crud.crud_project.get(db_session, target.id)
    assert stored.slug == METADATA["full_name"]
    assert stored.name == "Project display name"
    assert stored.meta_data.items() >= METADATA.items()
    assert stored.meta_data["repository_transfers"] == []
    assert stored.meta_data["former_slugs"] == ["example-org/old-name"]
    stored_other = crud.crud_project.get(db_session, other.id)
    assert stored_other.slug == "example-org/other"
    assert stored_other.meta_data == {"default_branch": "main"}


@pytest.mark.parametrize("provider_status", [200, 404])
def test_registration_reports_verified_metadata_or_lookup_failure(
    client: TestClient,
    db_session: Session,
    organization: models.Organization,
    github_lookup: AsyncMock,
    provider_status: int,
) -> None:
    """Persist verified metadata on create and report failures on a 201."""
    if provider_status == 404:
        github_lookup.return_value = httpx.Response(404, text="provider-only detail")
    response = client.post(
        "/api/v1/projects",
        json={
            "name": "Project display name",
            "identifier": REPOSITORY_ID,
            "organization_id": str(organization.id),
        },
    )

    assert response.status_code == 201, response.text
    _assert_only_repository_lookup(github_lookup)
    body = response.json()
    stored = crud.crud_project.get(db_session, UUID(body["id"]))
    readback = client.get(f"/api/v1/projects/{body['id']}").json()
    assert stored.name == "Project display name"
    if provider_status == 200:
        assert body["repository_slug"] == stored.slug == METADATA["full_name"]
        assert (
            body["repository_metadata"] == readback["repository_metadata"] == METADATA
        )
        assert readback["repository_slug"] == stored.slug
        assert body["repository_metadata_error"] is None
        assert stored.meta_data.items() >= METADATA.items()
    else:
        assert body["repository_metadata_error"]["code"] == "repository_inaccessible"
        assert "provider-only detail" not in response.text
        assert body["repository_slug"] is None
        assert body["repository_metadata"] is None
        assert stored.slug is None
        assert stored.meta_data == {}


@pytest.mark.parametrize(
    ("field", "value", "status"),
    [
        ("id", 321, 502),
        ("owner", {"id": 3100}, 422),
        ("default_branch", None, 502),
    ],
)
def test_refresh_rejects_unverified_metadata(
    client: TestClient,
    db_session: Session,
    organization: models.Organization,
    github_lookup: AsyncMock,
    field: str,
    value: object,
    status: int,
) -> None:
    """A different repository, owner, or missing branch leaves stored data intact."""
    project = crud.crud_project.create(
        db_session,
        obj_in={
            "name": "Project display name",
            "organization_id": organization.id,
            "identifier": REPOSITORY_ID,
            "slug": "example-org/old-name",
            "meta_data": {"default_branch": "main"},
        },
    )
    payload = github_lookup.return_value.json()
    payload[field] = value
    github_lookup.return_value = httpx.Response(200, json=payload)

    response = client.post(f"/api/v1/projects/{project.id}/refresh")

    assert response.status_code == status, response.text
    _assert_only_repository_lookup(github_lookup)
    stored = crud.crud_project.get(db_session, project.id)
    assert stored.slug == "example-org/old-name"
    assert stored.meta_data == {"default_branch": "main"}


@pytest.mark.parametrize(
    ("restriction", "status", "code"),
    [
        ("other_account", 404, None),
        ("excluded_repository", 403, "repository_out_of_scope"),
        ("gitlab", 400, "unsupported_tracker"),
        ("jira", 400, "unsupported_tracker"),
        ("azure_devops", 400, "unsupported_tracker"),
        ("api_token", 400, "unsupported_tracker"),
    ],
)
def test_refresh_checks_scope_before_looking_up_any_repository(
    client: TestClient,
    db_session: Session,
    organization: models.Organization,
    github_lookup: AsyncMock,
    restriction: str,
    status: int,
    code: str | None,
) -> None:
    """Refused refreshes make no provider request and leave metadata intact."""
    tracker = organization.tracker
    if restriction == "other_account":
        account = crud.crud_account.create(
            db_session, obj_in={"organization_name": "Another Example Organization"}
        )
        crud.crud_tracker.update(
            db_session, db_obj=tracker, obj_in={"account_id": account.id}
        )
    elif restriction == "excluded_repository":
        crud.crud_tracker_scope_rule.create(
            db_session,
            obj_in={
                "tracker_id": tracker.id,
                "scope_type": "PROJECT",
                "rule_type": "EXCLUDE",
                "identifier": REPOSITORY_ID,
            },
        )
    else:
        changes = (
            {"auth_type": restriction}
            if restriction == "api_token"
            else {"tracker_type": restriction}
        )
        crud.crud_tracker.update(db_session, db_obj=tracker, obj_in=changes)
    project = crud.crud_project.create(
        db_session,
        obj_in={
            "name": "Project display name",
            "organization_id": organization.id,
            "identifier": REPOSITORY_ID,
        },
    )
    response = client.post(f"/api/v1/projects/{project.id}/refresh")

    assert response.status_code == status, response.text
    if code:
        assert response.json()["detail"]["code"] == code
    github_lookup.assert_not_awaited()
    stored = crud.crud_project.get(db_session, project.id)
    assert stored.slug is None
    assert stored.meta_data == {}


def test_registration_and_refresh_share_the_account_lookup_budget(
    client: TestClient,
    organization: models.Organization,
    github_lookup: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refresh returns 429 when a registration used up the provider lookup budget."""
    from preloop.services import project_repository
    from preloop.services.rate_limit import Rule

    monkeypatch.setattr(
        project_repository,
        "REPOSITORY_METADATA_LOOKUP",
        Rule("projects.repository_metadata_lookup", 1, 60),
    )
    created = client.post(
        "/api/v1/projects",
        json={
            "name": "Project display name",
            "identifier": REPOSITORY_ID,
            "organization_id": str(organization.id),
        },
    )
    response = client.post(f"/api/v1/projects/{created.json()['id']}/refresh")

    assert response.status_code == 429, response.text
    assert int(response.headers["Retry-After"]) > 0
    rate_limited_registration = client.post(
        "/api/v1/projects",
        json={
            "name": "Other project",
            "identifier": "987654322",
            "organization_id": str(organization.id),
        },
    )
    assert rate_limited_registration.status_code == 201
    result = rate_limited_registration.json()
    assert result["repository_slug"] is None
    assert result["repository_metadata_error"]["code"] == "rate_limited"
    _assert_only_repository_lookup(github_lookup)


@pytest.mark.parametrize("existing_in_same_org", [True, False])
def test_duplicate_registration_skips_github_lookup(
    client: TestClient,
    db_session: Session,
    organization: models.Organization,
    test_tracker: models.Tracker,
    github_lookup: AsyncMock,
    existing_in_same_org: bool,
) -> None:
    """Reject duplicate registrations before spending the provider lookup budget."""
    existing_org = organization
    if not existing_in_same_org:
        existing_org = crud.crud_organization.create(
            db_session,
            obj_in={
                "name": "another-example-org",
                "identifier": "3004",
                "tracker_id": test_tracker.id,
            },
        )
    existing = crud.crud_project.create(
        db_session,
        obj_in={
            "name": "Existing project",
            "identifier": REPOSITORY_ID,
            "organization_id": existing_org.id,
            "slug": "example-org/existing",
            "meta_data": {"default_branch": "main"},
        },
    )
    response = client.post(
        "/api/v1/projects",
        json={
            "name": "Duplicate project",
            "identifier": REPOSITORY_ID,
            "organization_id": str(organization.id),
        },
    )

    assert response.status_code == (400 if existing_in_same_org else 409), response.text
    if not existing_in_same_org:
        detail = response.json()["detail"]
        assert detail["code"] == "repository_already_registered"
        assert detail["existing_project_id"] == str(existing.id)
    github_lookup.assert_not_awaited()
    stored = crud.crud_project.get(db_session, existing.id)
    assert stored.slug == "example-org/existing"
    assert stored.meta_data == {"default_branch": "main"}


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        ("installation_missing", 409, "installation_unavailable"),
        ("invalid_id", 422, "invalid_repository_id"),
        ("authentication", 502, "installation_authentication_failed"),
        ("timeout", 502, "github_lookup_failed"),
        ("upstream_error", 502, "github_lookup_failed"),
        ("upstream_rate_limit", 503, "github_rate_limited"),
    ],
)
def test_refresh_reports_lookup_failure(
    client: TestClient,
    db_session: Session,
    organization: models.Organization,
    github_lookup: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    status: int,
    code: str,
) -> None:
    """Report stable API errors for an unavailable binding or lookup."""
    from preloop.sync.exceptions import TrackerAuthenticationError

    if failure == "installation_missing":
        crud.crud_tracker.update(
            db_session,
            db_obj=organization.tracker,
            obj_in={"oauth_installation_id": None},
        )
    elif failure == "authentication":
        monkeypatch.setattr(
            GitHubTracker,
            "_get_installation_token",
            AsyncMock(side_effect=TrackerAuthenticationError("provider-only detail")),
        )
    elif failure == "timeout":
        monkeypatch.setattr(
            GitHubTracker,
            "get_installation_project",
            AsyncMock(side_effect=TimeoutError()),
        )
    elif failure in ("upstream_error", "upstream_rate_limit"):
        github_lookup.return_value = httpx.Response(
            429 if failure == "upstream_rate_limit" else 500,
            text="provider-only detail",
        )
    project = crud.crud_project.create(
        db_session,
        obj_in={
            "name": "Project display name",
            "organization_id": organization.id,
            "identifier": "example-org/current-name"
            if failure == "invalid_id"
            else REPOSITORY_ID,
            "slug": "example-org/old-name",
            "meta_data": {"default_branch": "main"},
        },
    )

    response = client.post(f"/api/v1/projects/{project.id}/refresh")

    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code
    assert "provider-only detail" not in response.text
    if failure in ("upstream_error", "upstream_rate_limit"):
        _assert_only_repository_lookup(github_lookup)
    else:
        github_lookup.assert_not_awaited()
    stored = crud.crud_project.get(db_session, project.id)
    assert stored.slug == "example-org/old-name"
    assert stored.meta_data == {"default_branch": "main"}
