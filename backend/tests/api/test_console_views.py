"""Home choices keep account and membership boundaries across revisions."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_preferences
from preloop.models import models
from preloop.models.crud import console_preference
from tests.api.test_console_preferences import ME, _member, _save

PIN: dict[str, Any] = {"list": "inbox", "filters": {"kind": "limits", "range": "7d"}}


def test_views(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Canonical identity, ordering, sparse writes and live revocation."""
    first = _save(client, new_console=True)
    assert first["usage_unit"] is None and first["pins"] == []
    second = {"list": "flows", "filters": {"state": "enabled"}, "sort": "runs"}
    saved = _save(
        client,
        usage_unit="tokens",
        pins=[
            PIN,
            second,
            {"list": "inbox", "filters": {**PIN["filters"], "state": "waiting"}},
        ],
    )
    assert [v["list"] for v in saved["pins"]] == ["flows", "inbox"]
    assert (
        client.patch(ME, json={"revision": first["revision"], "pins": []}).status_code
        == 409
    )
    assert _save(client, sections={"usage": False})["pins"] == saved["pins"]
    assert _save(client, new_console=False)["pins"] == []
    assert _save(client, new_console=True)["usage_unit"] == "tokens"
    other = _member(db_session, test_viewer_user.account_id, test_user.person_id)
    app.dependency_overrides[get_current_active_user] = lambda: other
    assert client.get(ME).json()["pins"] == []
    assert client.get(ME).json()["usage_unit"] is None
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    with monkeypatch.context() as patch:
        patch.setattr(
            console_preferences,
            "permitted_children",
            lambda *_: {"inbox": ["attention"]},
        )
        assert client.get(ME).json()["pins"] == []
        assert (
            client.patch(
                ME, json={"revision": client.get(ME).json()["revision"], "pins": [PIN]}
            ).status_code
            == 403
        )
    assert _save(client, pins=[second])["usage_unit"] == "tokens"
    assert _save(client, pins=[])["pins"] == []


def test_decided_filters_follow_approval_visibility(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Save distinct structured history views and hide them after access loss."""
    _save(client, new_console=True)
    filters = {"state": "decided", "status": "declined", "tool": "read_report"}
    pins = [
        {"list": "inbox", "filters": filters},
        {"list": "inbox", "filters": {**filters, "status": "pending"}},
    ]
    _save(client, pins=pins)
    stored = client.get(ME).json()["pins"]
    assert [pin["filters"]["status"] for pin in stored] == ["declined", "pending"]
    assert all(pin["filters"]["tool"] == "read_report" for pin in stored)
    monkeypatch.setattr(
        console_preferences, "permitted_children", lambda *_: {"inbox": ["attention"]}
    )
    hidden = client.get(ME).json()
    assert hidden["pins"] == []
    assert (
        client.patch(
            ME, json={"revision": hidden["revision"], "pins": pins}
        ).status_code
        == 403
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"href": "https://example.com"},
        {"name": "free text"},
        {"list": "other"},
        {"filters": {"q": "search"}},
        {"filters": {"state": "decided", "status": "unknown"}},
        {"filters": {"state": "decided", "tool": ""}},
        {"filters": {"state": "decided", "tool": "a" * 256}},
        {"filters": {"state": "decided", "tool": "read_report", "q": "query"}},
        {"filters": {"state": "waiting", "tool": "read_report"}},
        {"filters": {"state": "decided", "kind": "limits", "status": "approved"}},
        {"list": "flows", "filters": {"state": "enabled", "tool": "read_report"}},
        {"filters": {"selected": ["rows"]}},
        {"filters": {"cursor": "x"}},
        {"filters": {"kind": "unknown"}},
        {"filters": {"range": "yesterday"}},
        {"filters": {"state": "enabled"}},
        {"filters": {"agent_id": str(uuid4())}},
        {"sort": "runs"},
        {"tab": "people"},
    ],
)
def test_bad_view(client: TestClient, bad: dict[str, Any]) -> None:
    """Never accept a bypass through text, foreign ids, routes or stale filters."""
    rev = _save(client, new_console=True)["revision"]
    assert (
        client.patch(ME, json={"revision": rev, "pins": [{**PIN, **bad}]}).status_code
        == 422
    )


def test_stale_descriptor(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Validate persisted JSON again before returning any filter."""
    _save(client, new_console=True, pins=[PIN])
    row = console_preference.get(db_session, test_user).account
    assert row
    key = next(iter(row.views))
    row.views = {
        key: {
            "pins": [
                {**PIN, "filters": {"kind": "removed"}},
                None,
                {"list": "inbox", "href": "/"},
            ]
        }
    }
    db_session.flush()
    assert client.get(ME).json()["pins"] == []


def test_personal_switch(
    client: TestClient, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing scope masks saved choices and rejects old intents without erasure."""
    account = _save(client, new_console=True, pins=[PIN], usage_unit="tokens")
    with monkeypatch.context() as patch:
        patch.setattr(console_preferences, "own_work_user_id", lambda *_: test_user.id)
        personal = client.get(ME).json()
        assert personal["pins"] == [] and personal["usage_unit"] is None
        assert (
            client.patch(
                ME, json={"revision": account["revision"], "pins": []}
            ).status_code
            == 409
        )
        _save(
            client,
            usage_unit="dollars",
            pins=[{"list": "inbox", "filters": {"kind": "assignments"}}],
        )
    restored = client.get(ME).json()
    assert restored["usage_unit"] == "tokens" and restored["pins"] == account["pins"]


def test_live_kind_grants(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Revocation hides the affected kinds even if their navigation groups remain."""
    from preloop.plugins import account_hooks

    pins = [
        {"list": "tools", "filters": {"state": "enabled"}},
        {"list": "inbox", "filters": {"kind": "approvals"}},
        {"list": "inbox", "filters": {"kind": "failures"}},
        {"list": "inbox", "filters": {"kind": "assignments"}},
    ]
    saved = _save(client, new_console=True, pins=pins)
    assert len(saved["pins"]) == 4
    revoked = {"view_approvals", "view_tools", "view_flows", "view_cost"}

    def grant(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        if action in revoked:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", grant)
    assert client.get(ME).json()["pins"] == saved["pins"][2:]
    revoked.add("view_policies")
    assert client.get(ME).json()["pins"] == saved["pins"][2:]
    revoked.add("manage_agents")
    assert client.get(ME).json()["pins"] == saved["pins"][2:]
    revoked.add("manage_own_agents")
    assert client.get(ME).json()["pins"] == saved["pins"][3:]
    assert (
        client.patch(
            ME, json={"revision": saved["revision"], "pins": pins[:1]}
        ).status_code
        == 403
    )
    assert _save(client, pins=[])["pins"] == []
    revoked.clear()
    assert client.get(ME).json()["pins"] == saved["pins"][:3]
    disabled = _save(client, new_console=False)
    assert (
        client.patch(
            ME, json={"revision": disabled["revision"], "pins": []}
        ).status_code
        == 403
    )


def test_access_pin_matches_request_scope(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Personal decisions survive loss of reviewer rights without hierarchy."""
    from preloop.models.crud import tool_sets

    monkeypatch.setattr(
        console_preferences, "permitted_children", lambda *_: {"inbox": ["attention"]}
    )
    pins = [
        {"list": "inbox", "filters": {"kind": "access", "state": state}}
        for state in ("decided", "waiting")
    ]
    monkeypatch.setattr(tool_sets, "can_manage", lambda *_: True)
    saved = _save(client, new_console=True, pins=pins)
    assert len(saved["pins"]) == 2
    monkeypatch.setattr(tool_sets, "can_manage", lambda *_: False)
    assert client.get(ME).json()["pins"] == saved["pins"][:1]
    assert (
        client.patch(ME, json={"revision": saved["revision"], "pins": pins}).status_code
        == 403
    )
    assert _save(client, pins=[])["pins"] == []
    monkeypatch.setattr(tool_sets, "can_manage", lambda *_: True)
    assert client.get(ME).json()["pins"] == saved["pins"][1:]
