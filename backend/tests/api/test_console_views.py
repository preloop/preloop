"""Home choices keep account and membership boundaries across revisions."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_preferences
from preloop.models import models
from preloop.models.crud import console_preference
from preloop.models.crud.base import CRUDBase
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
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
) -> None:
    """Save distinct structured history views and hide them after access loss."""
    _save(client, new_console=True)
    from tests.api.console_inbox_support import request, workflow

    request(
        db_session,
        test_user,
        workflow(db_session, test_user),
        tool_name="read_report",
        responses=[{"user_id": str(test_user.id), "approved": True}],
    )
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


def test_the_problems_of_the_inbox_can_be_pinned(client: TestClient) -> None:
    """The whole list of problems is a view of its own, next to the requests."""
    _save(client, new_console=True)
    problems = {"list": "inbox", "filters": {"state": "problems", "range": "7d"}}
    saved = _save(client, pins=[problems, {"list": "inbox", "filters": {}}])
    assert [pin["filters"]["state"] for pin in saved["pins"]] == [
        "problems",
        "waiting",
    ]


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
        {"filters": {"state": "problems", "kind": "limits"}},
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


def test_filter_vocabulary() -> None:
    """Every destination uses the same browser and server selection vocabulary."""
    import json
    from pathlib import Path

    from preloop.api.endpoints.console_pin_options import DEFAULTS, OPTIONS
    from preloop.api.endpoints.console_views import TABS, PinnedView

    generated = (
        Path(__file__).resolve().parents[3] / "frontend/src/console-pin-options.ts"
    )
    if generated.parent.is_dir():
        source = generated.read_text().split("export default ")[1]
        assert json.loads(source.split(" as const;")[0]) == OPTIONS
        assert (
            json.loads(
                source.split("export const defaults = ")[1].split(" as const;")[0]
            )
            == DEFAULTS
        )
    for page in OPTIONS:
        destination = next((name for name, tabs in TABS.items() if page in tabs), page)
        tab = page if destination != page else None
        options = {}
        if page == "objects":
            destination, tab = "briefing", "inventory"
            options = {"tab": "agents", "sort": "name", "direction": "asc"}
        if page == "inventory":
            destination, tab = "reports", "inventory"
        if page in ("issues", "projects", "pulls"):
            options["tracker"] = str(uuid4())
            if page != "projects":
                options["project"] = str(uuid4())
        if page in ("similar", "dependencies", "requirements"):
            options["projects"] = str(uuid4())
        if page == "requirements":
            options["prompt"] = "example"
        view = PinnedView.model_validate(
            {"list": destination, "tab": tab, "filters": {"options": options}}
        )
        assert view.page == page


def test_pin_revalidation_and_order(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A temporarily hidden view is never erased by a stale replacement."""
    first = {
        "list": "sessions",
        "filters": {
            "options": {"state": "live", "sort": "live", "relative_minutes": "10080"}
        },
    }
    other = {
        "list": "map",
        "filters": {
            "options": {"kind": "agent", "window": "7d", "idle": "0", "view": "table"}
        },
    }
    third = {"list": "inbox", "filters": {"kind": "assignments"}}
    original = _save(
        client, new_console=True, pins=[first, other, third], usage_unit="tokens"
    )
    with monkeypatch.context() as patch:
        patch.setattr(
            console_preferences,
            "permitted_children",
            lambda *_: {
                "home": ["map"],
                "sessions": ["sessions"],
                "inbox": ["attention"],
            },
        )
        hidden = client.get(ME).json()
        assert [p["list"] for p in hidden["pins"]] == ["sessions", "inbox"]
        assert hidden["revision"] != original["revision"]
        assert (
            client.patch(
                ME, json={"pins": [first], "revision": original["revision"]}
            ).status_code
            == 409
        )
        assert (
            client.patch(
                ME, json={"pins": [other], "revision": hidden["revision"]}
            ).status_code
            == 403
        )
        assert _save(client, usage_unit="dollars")["pins"] == hidden["pins"]
        edited = _save(client, pins=[first])
    assert (
        client.patch(ME, json={"pins": [], "revision": edited["revision"]}).status_code
        == 409
    )
    restored = client.get(ME).json()
    assert restored["pins"] == original["pins"][:2]
    assert restored["usage_unit"] == "dollars"


def test_canonical_sort_and_relative_time(client: TestClient) -> None:
    """Normalize sets, preserve sort precedence and reject unknown predicates."""

    def runs(status: str, sort: str) -> dict[str, Any]:
        return {
            "list": "runs",
            "filters": {"options": {"status": status, "sort": sort, "range": "7d"}},
        }

    result = _save(
        client,
        new_console=True,
        pins=[
            runs("failed,waiting,failed", "-started,flow"),
            runs("waiting,failed", "flow,-started"),
            runs("waiting,failed", "-started,flow"),
        ],
    )
    assert [v["filters"]["options"]["sort"] for v in result["pins"]] == [
        "flow,-started",
        "-started,flow",
    ]
    for bad in [
        runs("failed", "started,-started"),
        runs("waiting,unsupported", "flow"),
        {
            "list": "sessions",
            "filters": {"options": {"workspace_id": "example/private"}},
        },
        {"list": "map", "filters": {"options": {"node": "selected"}}},
        {"list": "trackers", "tab": "issues", "filters": {"options": {"sort": "name"}}},
        {"list": "audit", "filters": {"options": {"event_type": "query,private"}}},
        {"list": "tools", "filters": {"options": {"mcp_rule": "custom"}}},
        {"list": "sessions", "filters": {"options": {"relative_minutes": "0"}}},
        {"list": "sessions", "filters": {"options": {"query": "private"}}},
        {"list": "sessions", "filters": {"options": {"provider": {"id": "private"}}}},
    ]:
        assert (
            client.patch(
                ME, json={"revision": result["revision"], "pins": [bad]}
            ).status_code
            == 422
        )
    assert client.get(ME).json()["pins"] == result["pins"]


def test_denied_reference_rejects_whole_pin(client: TestClient) -> None:
    """Never relax an unavailable reference to an unscoped destination."""
    saved = _save(client, new_console=True, pins=[PIN])
    for page, key in [
        ("workers", "parent"),
        ("map", "person"),
        ("sessions", "workspace_id"),
        ("sessions", "agent_id"),
        ("runs", "flow_id"),
        ("runs", "runner_id"),
        ("proposals", "flow_id"),
        ("runs", "tracker_id"),
        ("tools", "mcp_server"),
        ("tools", "mcp_workflow"),
    ]:
        ref = str(uuid4())
        pin = {"list": page, "filters": {"options": {key: ref}}}
        response = client.patch(
            ME, json={"revision": saved["revision"], "pins": [PIN, pin]}
        )
        assert response.status_code == 403, (page, key, response.status_code)
        assert ref not in response.text
    tool = {"list": "inbox", "filters": {"state": "decided", "tool": "unknown_tool"}}
    assert (
        client.patch(
            ME, json={"revision": saved["revision"], "pins": [tool]}
        ).status_code
        == 403
    )
    assert client.get(ME).json()["pins"] == saved["pins"]


def test_worker_parent_pin_scope(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the exact parent and result together on both read and submission."""
    from preloop.api.endpoints.console_views import PinnedView
    from preloop.models.crud.console_inbox import InboxAccess

    account = CRUDBase(models.Account).create(db_session, obj_in={}, commit=False)
    user = models.User(id=uuid4(), account_id=account.id)
    children = {"sessions": ["sessions"]}
    monkeypatch.setattr(
        console_preferences, "inbox_access", lambda *_: InboxAccess(view_sessions=True)
    )
    monkeypatch.setattr(console_preferences, "own_work_user_id", lambda *_: None)
    ended = datetime(2025, 1, 1)

    def worker_pin(parent_id: UUID) -> PinnedView:
        """Select a specific parent's failed results."""
        options = {"parent": str(parent_id), "result": "failed"}
        return PinnedView.model_validate(
            {"list": "workers", "filters": {"options": options}}
        )

    def finished_worker(execution_id: UUID | None = None) -> PinnedView:
        """Insert historical metadata without issuing a claim ticket."""
        parent = CRUDBase(models.RuntimeSession).create(
            db_session,
            obj_in={
                "account_id": account.id,
                "session_source_type": "flow_execution" if execution_id else "local",
                "session_source_id": str(execution_id or uuid4()),
                "started_at": ended,
                "ended_at": ended,
            },
            commit=False,
        )
        CRUDBase(models.SessionSpawn).create(
            db_session,
            obj_in={
                "account_id": account.id,
                "parent_session_id": parent.id,
                "alias": "worker",
                "ticket_hash": f"expired-{parent.id}",
                "ticket_expires_at": ended,
                "finalized_at": ended,
                "exit_code": 1,
            },
            commit=False,
        )
        return worker_pin(parent.id)

    visible = finished_worker()
    flow = CRUDBase(models.Flow).create(
        db_session,
        obj_in={
            "account_id": account.id,
            "name": "Private",
            "builtin_agent": True,
            "is_enabled": False,
            "prompt_template": "",
            "agent_config": {},
        },
        commit=False,
    )
    run = CRUDBase(models.FlowExecution).create(
        db_session,
        obj_in={
            "flow_id": flow.id,
            "status": "FAILED",
            "start_time": ended,
            "end_time": ended,
        },
        commit=False,
    )
    private = finished_worker(run.id)
    missing = worker_pin(uuid4())
    partition = console_preferences._partition
    saved = [visible, private, missing]
    assert partition(db_session, user, children, saved, [visible]) == (
        [visible],
        [private, missing],
    )
    for denied in (private, missing):
        with pytest.raises(HTTPException) as exc:
            partition(db_session, user, children, saved, [visible, denied])
        assert exc.value.status_code == 403
        assert denied.filters.options["parent"] not in exc.value.detail

    other = models.User(id=uuid4(), account_id=uuid4())
    assert partition(db_session, other, children, [visible]) == ([], [visible])
    assert partition(db_session, user, {}, [visible]) == ([], [visible])
    monkeypatch.setattr(console_preferences, "own_work_user_id", lambda *_: user.id)
    assert partition(db_session, user, children, [visible]) == ([], [visible])


def test_exact_resources_and_restricted_sort(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check current row grants as well as source and cost capabilities."""
    from preloop.plugins import account_hooks
    from tests.api.test_console_map import agent

    selected = agent(db_session, test_user)
    selection = {
        "list": "agents",
        "tab": "connections",
        "filters": {"options": {"agent": str(selected.id)}},
    }
    ordered = {"list": "sessions", "filters": {"options": {"sort": "cost"}}}
    original = _save(client, new_console=True, pins=[selection, ordered])
    assert len(original["pins"]) == 2
    with monkeypatch.context() as patch:
        patch.setattr(account_hooks, "filter_viewable", lambda *args: [])
        hidden = client.get(ME)
        assert str(selected.id) not in hidden.text
        assert hidden.json()["pins"] == original["pins"][1:]
        assert (
            client.patch(
                ME, json={"pins": [selection], "revision": hidden.json()["revision"]}
            ).status_code
            == 403
        )
    with monkeypatch.context() as patch:
        patch.setattr(
            console_preferences,
            "permitted_children",
            lambda *_: {"sessions": ["sessions"], "agents": ["agents"]},
        )
        assert client.get(ME).json()["pins"] == original["pins"][:1]
    assert client.get(ME).json()["pins"] == original["pins"]


def test_pin_limit_requires_explicit_unpin(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The visible replacement cannot evict an inaccessible selection."""
    pins = [
        {"list": "sessions", "filters": {"options": {"relative_minutes": str(i)}}}
        for i in range(1, 21)
    ]
    original = _save(client, new_console=True, pins=pins)
    with monkeypatch.context() as patch:
        patch.setattr(
            console_preferences,
            "permitted_children",
            lambda *_: {"inbox": ["attention"]},
        )
        hidden = client.get(ME).json()
        assert hidden["pins"] == []
        replacement = {"list": "inbox", "filters": {"kind": "assignments"}}
        assert (
            client.patch(
                ME, json={"revision": hidden["revision"], "pins": [replacement]}
            ).status_code
            == 409
        )
    assert client.get(ME).json()["pins"] == original["pins"]
    assert _save(client, pins=[])["pins"] == []


def test_saved_home_filters(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Removing a source or sort hides just its shortcut without changing Home."""
    saved = [
        {"list": "briefing", "tab": tab, "filters": {"options": options}}
        for tab, options in [
            ("activity", {"kind": "session", "range": "7d", "filter": "work"}),
            ("activity", {"kind": "tool", "filter": "errors"}),
            ("delivery", {"kind": "review"}),
            ("inventory", {"tab": "agents", "sort": "spend", "direction": "desc"}),
        ]
    ]
    first = _save(client, new_console=True, pins=saved, usage_unit="tokens")
    assert len(first["pins"]) == 4
    with monkeypatch.context() as patch:
        patch.setattr(
            console_preferences,
            "permitted_children",
            lambda *_: {"home": ["briefing"], "agents": ["agents"]},
        )
        restricted = client.get(ME).json()
        assert restricted["pins"] == first["pins"][1:2]
        assert restricted["usage_unit"] == "tokens"
        assert (
            client.patch(
                ME, json={"revision": restricted["revision"], "pins": saved}
            ).status_code
            == 403
        )
    assert client.get(ME).json()["pins"] == first["pins"]


@pytest.mark.parametrize(
    ("tab", "options", "status"),
    [
        ("inventory", {"tab": "flows", "sort": "requests", "direction": "desc"}, 403),
        ("inventory", {"tab": "agents"}, 422),
        ("activity", {"agent_id": str(uuid4())}, 403),
        ("activity", {"q": "private"}, 422),
        ("delivery", {"outcome_id": str(uuid4())}, 403),
        ("delivery", {"kind": "review", "outcome_id": str(uuid4())}, 422),
    ],
)
def test_refuse_unavailable_home_filters(
    client: TestClient, tab: str, options: dict[str, str], status: int
) -> None:
    """Never drop part of an inaccessible or malformed Home selection."""
    first = _save(client, new_console=True)
    view = {"list": "briefing", "tab": tab, "filters": {"options": options}}
    assert (
        client.patch(
            ME, json={"revision": first["revision"], "pins": [view]}
        ).status_code
        == status
    )
    assert client.get(ME).json()["pins"] == []


def test_map_and_device_filters_follow_source_grants(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tracker does not grant Flow nodes and inventory requires agent access."""
    from preloop.api.endpoints import console_navigation
    from preloop.plugins import account_hooks

    monkeypatch.setattr(
        console_navigation.get_plugin_manager(),
        "get_enabled_features",
        lambda: {"features": {"fleet_coverage": True}},
    )
    saved = _save(
        client,
        new_console=True,
        pins=[
            {"list": "map", "filters": {"options": {"kind": "flow", "view": "table"}}},
            {
                "list": "devices",
                "filters": {"options": {"inventory": "needs_decision", "view": "list"}},
            },
            {
                "list": "devices",
                "filters": {"options": {"window": "5m", "view": "canvas", "idle": "1"}},
            },
        ],
    )

    def grant(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        if action in ("view_flows", "view_agents"):
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", grant)
    current = client.get(ME)
    assert current.headers["cache-control"] == "private, no-store"
    assert current.json()["pins"] == saved["pins"][2:]


def test_directory_pins_follow_current_access() -> None:
    """Recheck panel features and source permissions even on visible routes."""
    from preloop.api.endpoints.console_views import PinnedView
    from preloop.models.crud.console_inbox import InboxAccess

    children = {"agents": ["agents"], "rules": ["rules"]}
    access = InboxAccess(view_agents=True, view_policies=True)
    view = PinnedView.model_validate(
        {
            "list": "extensions",
            "filters": {
                "options": {
                    "source": "git",
                    "state": "needs_decision",
                    "person_id": str(uuid4()),
                }
            },
        }
    )
    assert view.filters.options["source_kind"] == "git"
    assert view.filters.options["state"] == "waiting"
    assert view.allowed(children, access, lambda *_: True)
    assert not view.allowed(children, InboxAccess(), lambda *_: True)
    assert not view.allowed(children, access, lambda k, v: v != "view_users")
    assert not view.allowed(children, access, lambda k, v: k != "person")

    for tab in ("files", "tools-seen", "sensitive-data", "access-rules"):
        panel = PinnedView.model_validate({"list": "rules", "tab": tab, "filters": {}})
        assert panel.allowed(children, access, lambda *_: True)
        assert not panel.allowed(children, InboxAccess(), lambda *_: True)
        assert panel.allowed(children, access, lambda k, v: v != "abac_rules") == (
            tab != "access-rules"
        )
