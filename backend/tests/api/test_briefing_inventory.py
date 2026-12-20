"""Inventory paging, permission and evidence tests."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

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


def test_agent_receipts_follow_one_account_local_identity(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Explicit principals win over session fallback before sorting and paging."""
    _save(client, new_console=True)
    session = _seed(db_session, test_user, "runtime")
    first, second = sorted(
        [_seed(db_session, test_user, "agent") for _ in range(2)],
        key=lambda agent: agent.id,
    )
    foreign = _seed(db_session, test_viewer_user, "agent")
    foreign.id = UUID(int=1)  # Earlier than either local UUID in the same session.
    for agent in (first, second, foreign):
        agent.runtime_session_id = session.id
        agent.display_name = "shared"
    # Same source id in two namespaces, also equal to a managed id.
    first.session_source_type = "managed_agent"
    first.session_source_id = second.session_source_id = str(second.id)
    foreign.session_source_id = second.session_source_id
    at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5)
    for i, (kind, principal, amount) in enumerate(
        [
            ("managed_agent", str(second.id), 2),
            ("client", second.session_source_id, 3),
            ("managed_agent", None, 7),
            ("unknown", second.session_source_id, 11),
            ("managed_agent", str(foreign.id), 13),
        ]
    ):
        row = _seed(db_session, test_user, "paid")
        row.timestamp = at + timedelta(seconds=i)
        row.runtime_session_id = session.id
        row.runtime_principal_type = kind
        row.runtime_principal_id = principal
        row.estimated_cost = amount
        row.total_tokens = amount * 10
        row.model_alias = f"model-{i}"
    other = _seed(db_session, test_viewer_user, "paid")
    other.runtime_principal_type = "managed_agent"
    other.runtime_principal_id = str(second.id)
    db_session.flush()

    url = URL + "/page?tab=agents&sort=requests&limit=1"
    page = client.get(url).json()
    (top,) = page["items"]
    assert top["id"] == str(second.id)
    assert (top["requests"], top["tokens"], top["spend"], top["model"]) == (
        2,
        50,
        5,
        "model-1",
    )
    assert page["next_cursor"]
    more = client.get(url + "&cursor=" + page["next_cursor"]).json()
    (fallback,) = more["items"]
    assert fallback["id"] == str(first.id)
    assert (fallback["requests"], fallback["tokens"], fallback["spend"]) == (1, 70, 7)
    assert not more.get("next_cursor")


def test_agent_hidden_fallback_and_older_ancestor_veto(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Never reassign a hidden fallback or ignore a private ancestor outside the range."""
    _save(client, new_console=True)
    ancestor = _seed(db_session, test_user, "runtime")
    session = _seed(db_session, test_user, "runtime")
    session.parent_session_id = ancestor.id
    denied, visible = sorted(
        [_seed(db_session, test_user, "agent") for _ in range(2)],
        key=lambda agent: agent.id,
    )
    denied.runtime_session_id = visible.runtime_session_id = session.id

    def deny(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        if action == "resource:view" and resource.id == denied.id:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", deny)
    for principal in (None, denied.id, visible.id):
        receipt = _seed(db_session, test_user, "paid")
        receipt.runtime_session_id = session.id
        if principal is not None:
            receipt.runtime_principal_type = "managed_agent"
            receipt.runtime_principal_id = str(principal)
        receipt.estimated_cost = 4
    direct = _seed(db_session, test_user, "paid")
    direct.runtime_principal_type = "managed_agent"
    direct.runtime_principal_id = str(visible.id)
    direct.estimated_cost = 1
    # A direct receipt can belong to a visible agent but use a private key.
    private_key = models.ApiKey(
        account_id=test_user.account_id,
        name="private",
        key_hash=uuid4().hex,
        context_data={"builtin_agent": True},
    )
    db_session.add(private_key)
    db_session.flush()
    unlinked = _seed(db_session, test_user, "paid")
    unlinked.runtime_principal_type = "managed_agent"
    unlinked.runtime_principal_id = str(visible.id)
    unlinked.estimated_cost = 8
    unlinked.api_key_id = private_key.id
    db_session.flush()
    url = URL + "/page?tab=agents&range=24h"
    (before,) = client.get(url).json()["items"]
    assert before["id"] == str(visible.id)
    assert (before["requests"], before["spend"]) == (2, 5)

    private = _seed(db_session, test_user, "flow")
    private.builtin_agent = True
    old = _seed(db_session, test_user, "paid")
    old.timestamp = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=90)
    old.runtime_session_id = ancestor.id
    old.flow_id = private.id
    db_session.flush()
    (after,) = client.get(url).json()["items"]
    assert after["id"] == str(visible.id)
    assert (after["requests"], after["spend"]) == (1, 1)
