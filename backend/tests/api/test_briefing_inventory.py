"""Inventory paging, permission and evidence tests."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_navigation
from preloop.api.endpoints.console_briefing import DEFAULT_TOOLS
from preloop.models import models
from preloop.plugins import account_hooks
from tests.api.test_briefing_traffic import ROOT
from tests.api.test_console_navigation import _seed
from tests.api.test_console_preferences import _save
from tests.models.crud.test_overview_pulse import _audit

URL = ROOT + "inventory"


def test_six_tabs(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full counts, default priority, sorts, missing costs and optional sources."""
    manager = console_navigation.get_plugin_manager()
    monkeypatch.setattr(
        manager,
        "get_enabled_features",
        lambda: {"features": {"user_management": True, "fleet_coverage": True}},
    )
    _save(client, new_console=True)
    for user in [test_viewer_user, test_user]:
        for source in ["agent", "run", "model", "device", "tool_rule"]:
            row = _seed(db_session, user, source)
            if source == "run":
                row.trigger_event_details = {
                    "_subject": {
                        "text": "sample/project#23",
                        "url": "https://example.com/private",
                    }
                }
    use = _seed(db_session, test_user, "paid")
    agent = (
        db_session.query(models.ManagedAgent)
        .filter_by(account_id=test_user.account_id)
        .one()
    )
    use.runtime_principal_type = "managed_agent"
    use.runtime_principal_id = str(agent.id)
    use.model_alias = "sample"
    held = _seed(db_session, test_user, "paid")
    held.runtime_principal_type = "managed_agent"
    held.runtime_principal_id = str(agent.id)
    held.model_alias = "sample"
    held.estimated_cost = None
    _audit(db_session, test_user.account_id, "tool_call", "executed", datetime.now(UTC))
    db_session.flush()
    counts = client.get(URL).json()
    assert counts["headline"] == 1 and counts["details"]["first"] == "agents"
    assert counts["details"]["counts"] == {
        "agents": 1,
        "flows": 1,
        "tools": 1 + len(DEFAULT_TOOLS),
        "models": 2,
        "people": 1,
        "devices": 1,
    }
    for tab, sort in zip(
        ("agents", "flows", "models", "tools", "people", "devices"),
        ("last-active", "last-run", "spend", "calls", "last-login", "last-seen"),
        strict=True,
    ):
        page = client.get(URL + "/page", params={"tab": tab})
        assert page.status_code == 200, page.text
        data = page.json()
        assert data["details"]["sort"] == sort and "counts" not in data["details"]
        row = data["items"][0]
        if tab == "models":
            assert all(item["spend"] is None for item in data["items"])
        if tab in ("agents", "people"):
            assert (
                row["spend"] is None and row["unpriced"] == 1 and row["requests"] == 2
            )
        if tab == "flows":
            assert row["subject"] == "sample/project#23" and "private" not in page.text
            assert row["runs"] == 1 and row["status"] == "SUCCEEDED"
        if tab == "devices":
            assert "_device" not in row
    monkeypatch.setattr(manager, "get_enabled_features", lambda: {"features": {}})
    assert "people" not in client.get(URL).json()["details"]["counts"]
    assert client.get(URL + "/page?tab=devices").status_code == 403


def test_large_cursor(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Tie-breakers, fresh counts, stale movement and filter drift on large lists."""
    _save(client, new_console=True)
    db_session.execute(
        insert(models.AIModel),
        [
            {
                "account_id": test_user.account_id,
                "name": "x" * 210 + str(i),
                "model_identifier": str(uuid4()),
                "provider_name": "fake",
            }
            for i in range(1201)
        ],
    )
    assert client.get(URL).json()["details"]["counts"]["models"] == 1201
    page = URL + "/page?tab=models&limit=50"
    data = client.get(page).json()
    ids = {row["id"] for row in data["items"]}
    assert len(ids) == 50
    cursor = "&cursor=" + data["next_cursor"]
    more = client.get(page + cursor).json()
    assert len(more["items"]) == 50
    assert ids.isdisjoint(row["id"] for row in more["items"])
    assert more["until"] == data["until"]
    assert client.get(page + "&range=7d" + cursor).status_code == 409
    assert client.get(page + "&sort=name" + cursor).status_code == 409
    assert client.get(page + "&cursor=invalid").status_code == 409
    db_session.delete(db_session.get(models.AIModel, data["items"][-1]["id"]))
    db_session.flush()
    assert client.get(page + cursor).status_code == 409
    assert client.get(URL).json()["headline"] == 1200


def test_resource_gate(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A denied agent cannot affect the default tab, list or history."""
    _save(client, new_console=True)
    agent = _seed(db_session, test_user, "agent")
    _seed(db_session, test_user, "flow")
    assert client.get(URL).json()["details"]["first"] == "agents"

    def deny(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        if action == "resource:view" and resource.id == agent.id:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", deny)
    result = client.get(URL).json()
    assert "series" not in result and result["details"]["first"] == "flows"
    assert client.get(URL + "/page?tab=agents").json()["items"] == []
