"""Shared enrollment fixtures and HTTP requests for organization device tests.

Import the fixtures each suite needs. The org fixture uses the consuming
module's client, so importing org never replaces the full application.
"""

from __future__ import annotations

import hashlib
from typing import Any, Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.app import create_app
from preloop.models import models
from preloop.models.crud import crud_account
from preloop.models.db.session import get_db_session

# Requests reach these modules through HTTP. ci_import_graph reads dotted
# module strings in tests, so these edges keep the consuming suites within
# the two-hop PR selection limit without extra runtime imports.
HTTP_DEPENDENCIES = (
    "preloop.api.auth.jwt",
    "preloop.api.auth.key_scopes",
    "preloop.api.auth.router",
    "preloop.api.endpoints.claude_org_connections",
    "preloop.api.endpoints.claude_org_devices",
    "preloop.models.crud.claude_org_plugin_install",
    "preloop.models.models.api_key",
    "preloop.models.models.audit_log",
    "preloop.schemas.claude_org_device",
    "preloop.services.claude_org_devices",
    "preloop.services.rate_limit",
)

API = "/api/v1/account/claude-org-connections"
CLAIM = "/api/v1/claude-org/devices/claim"
STATUS = "/api/v1/claude-org/devices/status"
ORG = "11111111-2222-4333-8444-555555555555"


@pytest.fixture(autouse=True)
def account_admin(db_session: Session, test_user: models.User) -> None:
    """The test user is the account's primary user, so an account admin."""
    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    db_session.commit()


def _ref(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def _connect(client: TestClient, **extra: Any) -> dict[str, Any]:
    payload = {"name": "Example Team", "claude_organization_uuid": ORG, **extra}
    response = client.post(API, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _enable(client: TestClient, connection_id: str) -> str:
    response = client.patch(f"{API}/{connection_id}", json={"discovery_enabled": True})
    assert response.status_code == 200, response.text
    key = response.json()["enrollment_key"]
    assert key.startswith("enro_")
    return key


@pytest.fixture
def org(client: TestClient) -> dict[str, Any]:
    """Use the requesting module's client, including in sibling suites."""
    return _create_org(client)


def _create_org(client: TestClient) -> dict[str, Any]:
    connection = _connect(client)
    return {"id": connection["id"], "key": _enable(client, connection["id"])}


def _claim_body(org_id: str, **overrides: Any) -> dict[str, Any]:
    body = {
        "org": org_id,
        "plugin_device_ref": _ref("machine-1"),
        "user_ref": _ref("uid-501"),
        "seat_email": "jane@example.com",
        "claude_org_id": ORG,
        "session_id": "5f0c2a8e-0000-4000-8000-000000000001",
        "os": "darwin",
        "arch": "arm64",
        "plugin_version": "1.0.0",
    }
    body.update(overrides)
    return body


def _claim(client: TestClient, key: str, body: dict[str, Any]) -> Any:
    return client.post(CLAIM, json=body, headers={"Authorization": f"Bearer {key}"})


def _status(client: TestClient, token: str, state: str, **extra: Any) -> Any:
    return client.post(
        STATUS,
        json={"bootstrap": {"state": state, **extra}},
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.fixture
def real_client(db_session: Session) -> Iterator[TestClient]:
    """The app with only the database overridden: real bearer auth everywhere."""
    app: FastAPI = create_app()
    app.dependency_overrides[get_db_session] = lambda: db_session
    with TestClient(app) as client:
        yield client
