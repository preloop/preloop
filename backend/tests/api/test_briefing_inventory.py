"""Inventory paging, permission and evidence tests."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_briefing, console_navigation, flows
from preloop.models import models
from preloop.plugins import account_hooks
from tests.api.test_briefing_traffic import ROOT
from tests.api.test_console_navigation import _seed
from tests.api.test_console_preferences import _save
from tests.models.crud.test_overview_pulse import _audit
from tests.test_discovery_progress import observe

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
            if source == "device":
                row.workstation_fingerprint = "a" * 64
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
    held.total_tokens = 100
    _audit(db_session, test_user.account_id, "tool_call", "executed", datetime.now(UTC))
    server = _seed(db_session, test_user, "server")
    db_session.add(
        models.MCPTool(
            mcp_server_id=server.id,
            name="search",
            input_schema={},
            discovered_at=datetime.now(UTC),
        )
    )
    db_session.flush()
    counts = client.get(URL).json()
    assert counts["headline"] == 1 and counts["details"]["first"] == "agents"
    assert counts["details"]["counts"] == {
        "agents": 1,
        "flows": 1,
        "tools": 1,
        "models": 1,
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
            # Traffic under a name nobody registered is on Spend, not here.
            assert [item["spend"] for item in data["items"]] == [None]
        if tab in ("agents", "people"):
            # One of the two is priced: its cost shows, the other is counted.
            assert row["spend"] == 0.001
            assert row["unpriced"] == 1 and row["requests"] == 2
        if tab == "flows":
            assert row["subject"] == "sample/project#23" and "private" not in page.text
            assert row["runs"] == 1 and row["status"] == "SUCCEEDED"
        if tab == "devices":
            assert "_device" not in row
    monkeypatch.setattr(manager, "get_enabled_features", lambda: {"features": {}})
    assert "people" not in client.get(URL).json()["details"]["counts"]
    assert client.get(URL + "/page?tab=devices").status_code == 403


def test_inventory_counts_and_agent_seen_use_their_stated_sources(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discovery adds candidates to the directory without changing runtime dates."""
    monkeypatch.setattr(
        console_navigation.get_plugin_manager(),
        "get_enabled_features",
        lambda: {"features": {"fleet_coverage": True}},
    )
    _save(client, new_console=True)
    now = datetime.now(UTC).replace(tzinfo=None)
    agent = _seed(db_session, test_user, "agent")
    agent.last_seen_at = now - timedelta(days=7)
    linked = _seed(db_session, test_user, "candidate")
    linked.managed_agent_id = agent.id
    linked.last_seen_at = now
    discovered = _seed(db_session, test_user, "candidate")
    linked.workstation_fingerprint = discovered.workstation_fingerprint = "b" * 64
    device = _seed(db_session, test_user, "device")
    device.workstation_fingerprint = "b" * 64
    assert device.reported_by_user_id is None
    active = _seed(db_session, test_user, "flow")
    _seed(db_session, test_user, "flow").retired_at = datetime.now(UTC)
    db_session.flush()

    counts = client.get(URL).json()["details"]["counts"]
    assert {tab: counts[tab] for tab in ("agents", "flows", "devices")} == {
        "agents": 1,
        "flows": 1,
        "devices": 1,
    }
    classic_flows = client.get("/api/v1/flows/summary")
    assert [row["id"] for row in classic_flows.json()] == [str(active.id)]
    directory = client.get("/api/v1/agents/directory").json()["items"]
    assert len(directory) == 2
    managed = next(row for row in directory if row["agent_id"])
    candidate = next(row for row in directory if not row["agent_id"])
    assert candidate["owner"] is None
    assert datetime.fromisoformat(candidate["seen"]).replace(tzinfo=None) == (
        discovered.last_seen_at
    )
    classic = client.get("/api/v1/agents").json()["items"]
    assert len(classic) == 1
    assert managed["owner_id"] == classic[0]["owner_user_id"]
    assert datetime.fromisoformat(managed["seen"]).replace(tzinfo=None) == (
        datetime.fromisoformat(classic[0]["last_seen_at"]).replace(tzinfo=None)
    )
    assert datetime.fromisoformat(managed["last_seen_at"]).replace(tzinfo=None) == now


def test_home_counts_every_machine_the_devices_page_lists(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A machine known without an inventory report is counted, and said to be so."""
    monkeypatch.setattr(
        console_navigation.get_plugin_manager(),
        "get_enabled_features",
        lambda: {"features": {"fleet_coverage": True}},
    )
    _save(client, new_console=True)
    silent = _seed(db_session, test_user, "candidate")
    silent.workstation_fingerprint = "c" * 64
    known = _seed(db_session, test_user, "device")
    known.workstation_fingerprint = "d" * 64
    observe(db_session, test_user, "d" * 64)
    observe(db_session, test_user, "e" * 64, age=24 * 9)
    # Another account's machine is in nobody else's total.
    foreign = _seed(db_session, test_viewer_user, "device")
    foreign.workstation_fingerprint = "f" * 64
    db_session.flush()

    details = client.get(URL).json()["details"]
    progress = client.get("/api/v1/agents/discovery-progress?count=true").json()
    assert details["counts"]["devices"] == progress["total"] == 3
    assert details["reported"] == {"machines": 1, "days": 7}
    assert progress["reporting"] == 1
    rows = client.get(URL + "/page?tab=devices").json()["items"]
    assert {row["name"]: bool(row["last_seen"]) for row in rows} == {
        "Machine dddddddd": True,
        "Machine cccccccc": False,
        "Machine eeeeeeee": False,
    }
    assert "c" * 64 not in str(rows)


def test_home_counts_equal_the_pages_they_open(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Flows, models and tools: one definition for Home and for the page."""
    _save(client, new_console=True)
    preset = _seed(db_session, test_user, "flow")
    preset.is_preset = True
    _seed(db_session, test_user, "flow")
    _seed(db_session, test_user, "flow").retired_at = datetime.now(UTC)
    _seed(db_session, test_user, "model")
    # Traffic under a name nobody registered has no row on the Models page.
    _seed(db_session, test_user, "paid").model_alias = "unregistered"
    server = _seed(db_session, test_user, "server")
    for name in ("search", "switched-off"):
        db_session.add(
            models.MCPTool(
                mcp_server_id=server.id,
                name=name,
                input_schema={},
                discovered_at=datetime.now(UTC),
            )
        )
    db_session.add(
        models.ToolConfiguration(
            account_id=test_user.account_id,
            mcp_server_id=server.id,
            tool_name="switched-off",
            tool_source="mcp",
            is_enabled=False,
        )
    )
    db_session.flush()

    counts = client.get(URL).json()["details"]["counts"]
    flows = client.get("/api/v1/flows/summary?limit=0").headers["X-Total-Count"]
    directory = client.get("/api/v1/ai-models/directory?count_only=true").json()
    tools = client.get("/api/v1/mcp-servers/inventory?count=true").json()
    assert counts["flows"] == int(flows) == 2
    assert counts["models"] == directory["total"]
    assert counts["tools"] == tools["tools"] == 2
    for tab in ("flows", "models", "tools"):
        page = client.get(URL + "/page", params={"tab": tab, "limit": 50}).json()
        assert len(page["items"]) == counts[tab]


def test_a_member_sees_figures_of_their_own_flows_only(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another member's flow is listed by name, as on the Flows page, no more."""
    _save(client, new_console=True)
    colleague = _seed(db_session, test_user, "member")
    names = {}
    for label, owner in (("mine", test_user), ("theirs", colleague)):
        run = _seed(db_session, test_user, "run")
        run.trigger_event_details = {"_subject": {"text": f"sample/{label}#1"}}
        run.status = "FAILED"
        flow = db_session.get(models.Flow, run.flow_id)
        flow.name, flow.created_by_user_id = label, owner.id
        receipt = _seed(db_session, test_user, "paid")
        receipt.flow_id, receipt.flow_execution_id = flow.id, run.id
        receipt.estimated_cost, receipt.total_tokens = 0.25, 100
        names[label] = str(flow.id)
    db_session.flush()
    figures = ("runs", "failures", "requests", "tokens", "spend", "last_run")

    def rows(sort: str = "spend") -> dict[str, Any]:
        page = client.get(URL + "/page", params={"tab": "flows", "sort": sort})
        assert page.status_code == 200, page.text
        return {row["name"]: row for row in page.json()["items"]}

    both = rows()
    assert both["mine"]["spend"] == both["theirs"]["spend"] == 0.25
    assert both["theirs"]["runs"] == 1

    for module in (console_briefing, flows):
        monkeypatch.setattr(module, "own_work_user_id", lambda *_: test_user.id)
    listed = client.get("/api/v1/flows/summary?limit=50&include_stats=true")
    page = {row["name"]: row for row in listed.json()}
    assert page["mine"]["execution_stats"] and not page["theirs"]["execution_stats"]
    counts = client.get(URL).json()["details"]["counts"]
    assert counts["flows"] == int(listed.headers["X-Total-Count"]) == 2
    for sort in ("spend", "runs", "failures", "last-run", "name"):
        mine = rows(sort)
        assert list(mine) == ["mine", "theirs"]
        assert mine["mine"] == both["mine"]
        assert {key: mine["theirs"][key] for key in figures} == dict.fromkeys(figures)
        for key in ("status", "subject", "execution_id", "unpriced", "covered"):
            assert mine["theirs"][key] is None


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


def test_agent_session_totals_and_latest_visible_model(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A session veto excludes its cost and model without hiding other usage."""
    _save(client, new_console=True)
    agent = _seed(db_session, test_user, "agent")
    at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5)
    allowed = _seed(db_session, test_user, "runtime")
    blocked = _seed(db_session, test_user, "runtime")
    private = _seed(db_session, test_user, "flow")
    private.builtin_agent = True
    old = _seed(db_session, test_user, "paid")
    old.timestamp = at - timedelta(days=90)
    old.runtime_session_id = blocked.id
    old.flow_id = private.id
    receipts = []
    for i, session in enumerate((allowed, None, blocked)):
        row = _seed(db_session, test_user, "paid")
        row.timestamp = at + timedelta(microseconds=int(i == 2))
        row.id = UUID(int=100 + i)
        row.runtime_session_id = session.id if session else None
        row.runtime_principal_type = "managed_agent"
        row.runtime_principal_id = str(agent.id)
        row.estimated_cost = 2**i
        row.total_tokens = 100 * (2**i)
        row.model_alias = f"model-{i}"
        receipts.append(row)
    db_session.flush()
    url = URL + "/page?tab=agents&sort=last-active&range=30d"
    (summary,) = client.get(url).json()["items"]
    assert (summary["requests"], summary["tokens"], summary["spend"]) == (2, 300, 3)
    assert (summary["model"], summary["unpriced"]) == ("model-1", 0)
    receipts[0].estimated_cost = None
    receipts[1].model_alias = None
    db_session.flush()
    (summary,) = client.get(url).json()["items"]
    assert summary["model"] is None
    # The priced part stays, as on the Agents page, with what it leaves out.
    assert summary["spend"] == 2
    assert summary["unpriced"] == 1
    assert summary["covered"] == 0
    # A subscription's requests are counted, so their zero is not a price.
    receipts[1].cost_source, receipts[1].estimated_cost = "subscription", 0
    db_session.flush()
    (summary,) = client.get(url).json()["items"]
    assert (summary["spend"], summary["covered"]) == (0, 1)


def test_agent_state_matches_the_agents_page(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An active agent shows its activity; a suspended one its lifecycle."""
    _save(client, new_console=True)
    now = datetime.now(UTC).replace(tzinfo=None)
    ended, suspended = (_seed(db_session, test_user, "agent") for _ in range(2))
    session = _seed(db_session, test_user, "runtime")
    session.ended_at = now
    ended.runtime_session_id = session.id
    ended.lifecycle_state = "active"
    suspended.lifecycle_state = "suspended"
    db_session.flush()
    items = client.get(URL + "/page?tab=agents").json()["items"]
    states = {row["id"]: row["state"] for row in items}
    assert states == {str(ended.id): "ended", str(suspended.id): "suspended"}


def test_agent_tied_and_zero_cost_pages(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Identity paging and metric paging report the same visible, priced rows."""
    _save(client, new_console=True)
    at = datetime.now(UTC) - timedelta(minutes=5)
    agents = sorted(
        (_seed(db_session, test_user, "agent") for _ in range(4)), key=lambda a: a.id
    )
    amounts = (0, 0.125, 0.125, 0)
    for i, agent in enumerate(agents):
        agent.last_seen_at = at
        agent.display_name = f"Agent {i}"
        for j in (0, 1):
            receipt = _seed(db_session, test_user, "paid")
            receipt.runtime_principal_type = "managed_agent"
            receipt.runtime_principal_id = str(agent.id)
            if j:
                receipt.runtime_session_id = _seed(db_session, test_user, "runtime").id
            receipt.timestamp = at.replace(tzinfo=None) + timedelta(microseconds=j)
            receipt.estimated_cost = amounts[i]
            receipt.model_alias = f"model-{i}-{j}"
    db_session.flush()

    pages = []
    for sort, order in (
        ("last-active", [0, 1, 2, 3]),
        ("spend", [1, 2, 0, 3]),
        ("name", [3, 2, 1, 0]),
    ):
        url = URL + f"/page?tab=agents&sort={sort}&direction=desc&limit=2"
        first = client.get(url).json()
        last = client.get(url + "&cursor=" + first["next_cursor"]).json()
        assert not last.get("next_cursor")
        rows = first["items"] + last["items"]
        assert [row["id"] for row in rows] == [str(agents[i].id) for i in order]
        assert [row["spend"] for row in rows] == [2 * amounts[i] for i in order]
        assert [row["model"] for row in rows] == [f"model-{i}-1" for i in order]
        pages.append({row["id"]: row for row in rows})
    assert pages[0] == pages[1] == pages[2]


@pytest.mark.parametrize("own_only", [False, True])
def test_flow_page_matches_receipt_visibility(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    own_only: bool,
) -> None:
    """Compare every figure and page to the previous per-receipt predicate."""
    from sqlalchemy import String, and_, select

    from preloop.models.crud import briefing_inventory as inventory
    from preloop.models.crud.spend_visibility import ordinary_usage

    _save(client, new_console=True)
    colleague = _seed(db_session, test_user, "member")
    shared = _seed(db_session, test_viewer_user, "flow")
    shared.name = "shared"
    monkeypatch.setattr(account_hooks, "extra_visible_ids", lambda *_: [shared.id])
    if own_only:
        monkeypatch.setattr(
            console_briefing, "own_work_user_id", lambda *_: test_user.id
        )

    def deny(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        if action == "resource:view" and resource.id == private.id:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    flows = {}
    for name in ("own", "other", "private", "builtin", "retired"):
        run = _seed(db_session, test_user, "run")
        flow = db_session.get(models.Flow, run.flow_id)
        assert flow
        flows[name] = flow
        flow.name = name
        flow.created_by_user_id = colleague.id if name == "other" else test_user.id
        receipt = _seed(db_session, test_user, "paid")
        receipt.flow_id, receipt.flow_execution_id = flow.id, run.id
    private = flows["private"]
    flows["builtin"].builtin_agent = True
    flows["retired"].retired_at = datetime.now(UTC)
    monkeypatch.setattr(account_hooks, "_authorizer", deny)
    parent = _seed(db_session, test_user, "runtime")
    blocked = _seed(db_session, test_user, "runtime")
    blocked.parent_session_id = parent.id
    ordinary = _seed(db_session, test_user, "runtime")
    old = _seed(db_session, test_user, "paid")
    old.timestamp = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=90)
    old.runtime_session_id, old.flow_id = parent.id, flows["builtin"].id
    for session in (ordinary, ordinary, blocked, None):
        receipt = _seed(db_session, test_user, "paid")
        receipt.flow_id = flows["own"].id
        if session:
            receipt.runtime_session_id = session.id
        else:
            receipt.runtime_principal_type = "flow_execution"
            receipt.runtime_principal_id = "invalid"
    db_session.flush()

    def legacy(read: inventory.Read, tab: str, selected: Any = None) -> Any:
        usage = models.ApiUsage
        scope = and_(
            inventory.model_scope(read, read.window),
            usage.flow_id.in_(select(models.Flow.id).where(read.flows())),
        )
        key = usage.flow_id.cast(String)
        return (
            select(key.label("key"), *inventory._metrics())
            .where(scope, ordinary_usage(read.account, scope))
            .group_by(key)
            .subquery()
        )

    def rows(sort: str) -> list[dict[str, Any]]:
        params = {"tab": "flows", "sort": sort, "limit": "2"}
        result = []
        while True:
            response = client.get(URL + "/page", params=params)
            assert response.status_code == 200, response.text
            page = response.json()
            result.extend(page["items"])
            if not page["next_cursor"]:
                return result
            params["cursor"] = page["next_cursor"]

    for sort in ("last-run", "runs", "failures", "name", "spend"):
        with monkeypatch.context() as patch:
            patch.setattr(inventory, "_usage", legacy)
            expected = rows(sort)
        assert rows(sort) == expected
        assert {r["name"]: r["requests"] for r in expected} == {
            "own": 3,
            "other": None if own_only else 1,
            "shared": None,
        }
