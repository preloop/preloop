"""Who can allow an unanswered question to end with its default, and where."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.key_scopes import _changes_approval_configuration
from preloop.models import models
from preloop.plugins.account_hooks import (
    ALLOW,
    AuthorizationContext,
    Decision,
    get_authorizer,
    register_authorizer,
)
from preloop.services import question_defaults

SETTING = question_defaults.SETTING
ACCOUNT = "/api/v1/account/governance-defaults"
ROUTES = "/api/v1/approval-routes"


def _route(client: TestClient, **values: Any) -> dict[str, Any]:
    created = client.post(
        ROUTES, json={"name": "Review", "approval_type": "standard", **values}
    )
    assert created.status_code in (200, 201), created.text
    return dict(created.json())


def test_answer_window_settings(client: TestClient) -> None:
    """An account can choose both windows and clear route overrides."""
    settings = {"question_window_seconds": 7200, "approval_window_seconds": 600}
    saved = client.put(ACCOUNT, json=settings)
    assert saved.status_code == 200, saved.text
    for key, value in settings.items():
        assert client.get(ACCOUNT).json()["defaults"][key] == value
        assert client.put(ACCOUNT, json={key: 299}).status_code == 422
    route = _route(client)
    path = f"{ROUTES}/{route['id']}"
    assert route["timeout_seconds"] is None
    assert client.put(path, json={"timeout_seconds": 299}).status_code == 422
    assert client.put(path, json={"timeout_seconds": 300}).status_code == 200
    assert client.get(path).json()["timeout_seconds"] == 300
    assert client.get(path).json()["expired_unanswered_30d"] == 0
    assert client.put(path, json={"timeout_seconds": None}).status_code == 200
    assert client.get(path).json()["timeout_seconds"] is None


def test_the_account_setting_is_off_and_audited(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Nobody chose it, so it is off; a change says who made it."""
    assert not client.get(ACCOUNT).json()["defaults"].get(SETTING)
    saved = client.put(ACCOUNT, json={SETTING: True})
    assert saved.json()["defaults"][SETTING] is True
    # Another setting does not touch it.
    client.put(ACCOUNT, json={"justification_mode": "optional"})
    assert client.get(ACCOUNT).json()["defaults"][SETTING] is True
    assert client.put(ACCOUNT, json={SETTING: "yes please"}).status_code == 422
    entries = [
        row
        for row in db_session.query(models.AuditLog).filter_by(
            account_id=test_user.account_id
        )
        if SETTING in json.dumps(row.details or {})
    ]
    assert len(entries) == 1 and entries[0].user_id == test_user.id


def test_a_route_says_yes_no_or_follows_the_account(client: TestClient) -> None:
    """Null is a stored choice of its own and an update can go back to it."""
    route = _route(client)
    assert route[SETTING] is None
    path = f"{ROUTES}/{route['id']}"
    for value in (True, False, None):
        assert client.put(path, json={SETTING: value}).json()[SETTING] is value
        assert client.get(path).json()[SETTING] is value
        # An update that does not name it keeps it.
        assert client.put(path, json={"timeout_seconds": 400}).json()[SETTING] is value


@pytest.mark.parametrize(
    "method,path",
    [
        ("PUT", ACCOUNT),
        ("PUT", f"{ROUTES}/route-id"),
        ("POST", ROUTES),
        ("POST", "/api/v1/policies/upload"),
    ],
)
def test_an_agent_key_cannot_switch_it_on(method: str, path: str) -> None:
    """Every write that carries the setting is closed to agent credentials."""
    request: Any = SimpleNamespace(method=method, scope={"path": path})
    assert _changes_approval_configuration(request)


def _document(**workflow: Any) -> dict[str, Any]:
    return {
        "version": "1.0",
        "metadata": {"name": "Example policy"},
        "approval_workflows": [{"name": "Review", **workflow}],
    }


def _upload(client: TestClient, document: dict[str, Any]) -> Any:
    return client.post(
        "/api/v1/policies/upload",
        data={"dry_run": "false"},
        files={"file": ("policy.json", json.dumps(document))},
    )


def _stored(client: TestClient) -> Any:
    [route] = [r for r in client.get(ROUTES).json() if r["name"] == "Review"]
    return route[SETTING]


def test_policy_files_carry_the_route_setting(client: TestClient) -> None:
    """Export, import and rollback keep it; an older file leaves it alone."""
    assert _upload(client, _document()).status_code == 200
    assert _stored(client) is None
    version = client.get("/api/v1/policies/versions").json()["versions"][0]
    assert _upload(client, _document(**{SETTING: True})).status_code == 200
    assert _stored(client) is True
    assert _upload(client, _document(description="Later")).status_code == 200
    assert _stored(client) is True
    exported = client.get("/api/v1/policies/export", params={"format": "json"}).json()
    [route] = [r for r in exported["approval_routes"] if r["name"] == "Review"]
    assert route[SETTING] is True
    rolled = client.post(
        f"/api/v1/policies/versions/{version['id']}/rollback",
        json={"preview_only": False},
    )
    assert rolled.status_code == 200, rolled.text
    assert _stored(client) is None


def test_a_policy_file_needs_the_route_permission(client: TestClient) -> None:
    """Managing rules is not enough to let questions answer themselves."""

    def authorizer(
        context: AuthorizationContext, action: str, resource: Any
    ) -> Decision:
        if action == "manage_approval_routes":
            return Decision("deny", reason="Route management denied")
        return ALLOW

    previous = get_authorizer()
    register_authorizer(authorizer)
    try:
        refused = _upload(client, _document(**{SETTING: True}))
        assert refused.status_code == 403
    finally:
        register_authorizer(previous)
    assert _upload(client, _document(**{SETTING: True})).status_code == 200


def _question(**values: Any) -> Any:
    now = datetime.utcnow()
    return SimpleNamespace(
        **{
            "tool_name": "ask_user",
            "tool_args": {"default_option": "eu-west-1", "is_question": True},
            "rule_context": {"tool_source": "builtin", "default_on_timeout": True},
            "timeout_decision": "approve",
            "status": "pending",
            "expires_at": now + timedelta(minutes=3),
            "defaulted_at": None,
            "answered_via": None,
            **values,
        }
    )


def test_the_notice_is_short_bounded_and_redacted() -> None:
    """The option is an agent's text: one line, and no credential in it."""
    row = _question(tool_args={"default_option": "eu\nwest " + "x" * 400})
    notice = question_defaults.person_notice(row)
    assert "\n" not in notice and len(notice) < 290 and notice.endswith("…")
    at = datetime(2027, 1, 2, 16, 20)
    assert question_defaults.deadline_text(at, now=at) == "16:20 UTC"
    later = question_defaults.deadline_text(at, now=at - timedelta(days=1))
    assert later == "2027-01-02 16:20 UTC"


@pytest.mark.parametrize(
    "changed",
    [
        {"tool_name": "request_approval"},
        {"timeout_decision": "decline"},
        {"rule_context": {"tool_source": "builtin"}},
        {"rule_context": {"tool_source": "mcp", "default_on_timeout": True}},
        {"tool_args": {}},
    ],
)
def test_only_an_allowed_question_has_a_default(changed: dict[str, Any]) -> None:
    """Every other request is described and settled as before."""
    assert question_defaults.has_timeout_default(_question())
    assert not question_defaults.has_timeout_default(_question(**changed))


def test_policy_without_timeout_preserves_route(client: TestClient) -> None:
    """An omitted field leaves an override alone, an explicit null clears it."""
    route = _route(client, timeout_seconds=900)
    path = f"{ROUTES}/{route['id']}"
    assert _upload(client, _document()).status_code == 200
    assert client.get(path).json()["timeout_seconds"] == 900
    assert _upload(client, _document(timeout_seconds=None)).status_code == 200
    assert client.get(path).json()["timeout_seconds"] is None
