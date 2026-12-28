"""A REST API warns when its host is not one the OpenAPI document names."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_account, crud_rest_api
from preloop.services.policy.loader import (
    PolicyApplier,
    export_current_policy,
    export_policy_to_yaml,
    load_policy_from_string,
)
from preloop.services.rest_api.hosts import host_of, host_warnings
from tests.rest_api_upstream import SECRET, Upstream, running_upstream

ROOT = "/api/v1/mcp-servers"
ELSEWHERE = "https://api.example.org"
READ = "GET /v1/profiles"


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> Iterator[Upstream]:
    """The example API, with its loopback address opened by the operator."""
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "127.0.0.0/8")
    with running_upstream() as running:
        yield running


@pytest.fixture
def admin(
    client: TestClient, db_session: Session, test_user: models.User
) -> TestClient:
    """A signed-in account owner."""
    account = crud_account.get(db_session, id=test_user.account_id)
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    return client


def create(
    admin: TestClient, source: dict[str, str], base_url: str, **values: Any
) -> dict[str, Any]:
    """Add a service exactly as clients did before the warning existed."""
    shown = admin.post(f"{ROOT}/rest-api/preview", json=source)
    assert shown.status_code == 200, shown.text
    created = admin.post(
        f"{ROOT}/rest-api",
        json={
            "name": "Example CRM",
            "base_url": base_url,
            "auth_type": "bearer",
            "auth_config": {"token": SECRET},
            "operations": [READ],
            "spec_digest": shown.json()["digest"],
            **source,
            **values,
        },
    )
    assert created.status_code == 201, created.text
    body: dict[str, Any] = created.json()
    return body


def test_create_warns_about_another_host(admin: TestClient, upstream: Upstream) -> None:
    """The request still succeeds, and both hosts are named."""
    source = {"spec_url": f"{upstream.url}/openapi.json"}
    same = create(admin, source, f"{upstream.url}/v2", name="Same", tool_prefix="a")
    assert same["server"]["warnings"] == same["rest_api"]["warnings"] == []
    assert same["rest_api"]["base_urls"] == [upstream.url]

    other = create(admin, source, ELSEWHERE, name="Other", tool_prefix="b")
    (warning,) = other["rest_api"]["warnings"]
    assert "api.example.org" in warning
    assert host_of(upstream.url) in warning
    assert other["server"]["warnings"] == [warning]


def test_edit_warns_about_another_host(admin: TestClient, upstream: Upstream) -> None:
    """An address changed later is compared with the stored servers."""
    source = {"spec_url": f"{upstream.url}/openapi.json"}
    server_id = create(admin, source, upstream.url)["server"]["id"]
    sent = len(upstream.requests)
    moved = admin.put(
        f"{ROOT}/{server_id}",
        json={"url": ELSEWHERE, "auth_config": {"token": "another-token"}},
    )
    assert moved.status_code == 200, moved.text
    (warning,) = moved.json()["warnings"]
    assert "api.example.org" in warning
    details = admin.get(f"{ROOT}/{server_id}/rest-api").json()
    assert details["warnings"] == [warning]
    assert len(upstream.requests) == sent


def test_refresh_warns_when_the_document_moves(
    admin: TestClient, upstream: Upstream
) -> None:
    """The saved address stays, and a review of the old servers is refused."""
    source = {"spec_url": f"{upstream.url}/openapi.json"}
    created = create(admin, source, upstream.url)
    path = f"{ROOT}/{created['server']['id']}"
    upstream.spec["servers"] = [{"url": ELSEWHERE}]

    refreshed = admin.post(f"{path}/rest-api/refresh", json={}).json()
    assert refreshed["base_url"] == upstream.url
    assert refreshed["base_urls"] == [ELSEWHERE]
    (warning,) = refreshed["warnings"]
    assert "points to api.example.org" in warning
    assert warning in admin.post(f"{path}/scan").json()["warnings"]

    review = {"revision": created["rest_api"]["revision"], "operations": [READ]}
    assert admin.put(f"{path}/rest-api", json=review).status_code == 409
    review["revision"] = refreshed["revision"]
    saved = admin.put(f"{path}/rest-api", json=review)
    assert saved.status_code == 200, saved.text
    assert saved.json()["warnings"] == [warning]


def test_the_order_of_the_servers_does_not_matter(
    admin: TestClient, upstream: Upstream
) -> None:
    """A review stays valid when the document only lists them differently."""
    servers = [{"url": upstream.url}, {"url": ELSEWHERE}]
    upstream.spec["servers"] = servers
    source = {"spec_url": f"{upstream.url}/openapi.json"}
    created = create(admin, source, upstream.url)
    upstream.spec["servers"] = servers[::-1]
    path = f"{ROOT}/{created['server']['id']}/rest-api"
    refreshed = admin.post(f"{path}/refresh", json={}).json()
    assert refreshed["base_urls"] == [ELSEWHERE, upstream.url]
    assert refreshed["revision"] == created["rest_api"]["revision"]


def test_an_uploaded_document_without_servers(
    admin: TestClient, upstream: Upstream
) -> None:
    """Nothing can be compared, which is said instead of guessed."""
    spec = {key: value for key, value in upstream.spec.items() if key != "servers"}
    created = create(admin, {"content": json.dumps(spec)}, ELSEWHERE)
    assert created["rest_api"]["base_urls"] == []
    (warning,) = created["rest_api"]["warnings"]
    assert "names no server" in warning


def test_a_service_without_a_document_has_no_warning(
    admin: TestClient, upstream: Upstream
) -> None:
    """There is nothing that could disagree with the entered address."""
    created = admin.post(
        f"{ROOT}/rest-api",
        json={
            "name": "Manual",
            "base_url": upstream.url,
            "manual_operations": [{"method": "GET", "path": "/v1/a", "name": "a"}],
            "operations": ["GET /v1/a"],
        },
    ).json()
    assert created["rest_api"]["base_urls"] is None
    assert created["rest_api"]["warnings"] == created["server"]["warnings"] == []


def test_a_service_saved_earlier_learns_its_servers(
    admin: TestClient, upstream: Upstream, db_session: Session
) -> None:
    """Rows from before the column say so until the document is read again."""
    source = {"spec_url": f"{upstream.url}/openapi.json"}
    server_id = create(admin, source, upstream.url)["server"]["id"]
    service = crud_rest_api.service(db_session, server_id=UUID(server_id))
    assert service is not None
    service.spec_base_urls = None
    db_session.commit()

    path = f"{ROOT}/{server_id}/rest-api"
    (warning,) = admin.get(path).json()["warnings"]
    assert "Refresh the document" in warning
    assert admin.post(f"{path}/refresh", json={}).json()["warnings"] == []


def test_a_policy_reports_another_host(
    admin: TestClient, upstream: Upstream, db_session: Session, test_user: models.User
) -> None:
    """A policy file may move the service, and its result says so."""
    source = {"spec_url": f"{upstream.url}/openapi.json"}
    server_id = create(admin, source, upstream.url)["server"]["id"]
    account_id = str(test_user.account_id)
    exported = export_policy_to_yaml(export_current_policy(db_session, account_id))
    policy, checked = load_policy_from_string(exported)
    assert policy is not None and policy.mcp_servers, checked.errors
    definition = policy.mcp_servers[0]
    definition.url = ELSEWHERE
    definition.auth_config = {"token": "another-token"}

    applier = PolicyApplier(db_session, account_id, actor_id=str(test_user.id))
    result = applier.apply(policy)
    assert result.success, result.errors
    assert any("api.example.org" in warning for warning in result.warnings)

    # Another document address makes the stored servers unknown.
    assert definition.rest_api is not None
    definition.rest_api.spec_url = f"{ELSEWHERE}/openapi.json"
    applier = PolicyApplier(db_session, account_id, actor_id=str(test_user.id))
    result = applier.apply(policy)
    assert result.success, result.errors
    assert any("not known yet" in warning for warning in result.warnings)
    db_session.expire_all()
    service = crud_rest_api.service(db_session, server_id=UUID(server_id))
    assert service is not None and service.spec_base_urls is None


@pytest.mark.parametrize(
    ("address", "named", "agree"),
    [
        ("https://API.example.com:443/v1", ["https://api.example.com"], True),
        ("https://api.example.com", ["http://api.example.com/v2"], True),
        ("http://api.example.com", ["http://api.example.com/v2"], True),
        ("http://api.example.com", ["https://api.example.com"], False),
        (
            "https://b.example.com",
            ["https://a.example.com", "https://b.example.com"],
            True,
        ),
        ("https://api.example.com:8443", ["https://api.example.com"], False),
        ("https://api.example.com.example.org", ["https://api.example.com"], False),
        ("https://api.example.com", ["https://["], False),
        ("https://api.example.com", [], False),
    ],
)
def test_hosts_are_compared_whole(address: str, named: list[str], agree: bool) -> None:
    """Default ports and case do not matter. Another port or suffix does."""
    assert (host_warnings(address, named) == []) is agree
