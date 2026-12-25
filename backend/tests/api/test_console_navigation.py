"""Navigation projects only evidence from readable children in this membership."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_navigation as api
from preloop.models import models
from preloop.models.crud import console_navigation as crud
from preloop.plugins import account_hooks

NAV = "/api/v1/console/navigation"
ME = "/api/v1/console/me"

SOURCES = {
    "agents": ("agent", "candidate", "client", "credential", "ci"),
    "people": ("member", "invite"),
    "devices": ("expected", "device"),
    "tools": ("server", "set"),
    "models": ("model", "tokens", "free"),
    "rules": ("tool_rule", "access_rule", "workflow", "applied"),
    "flows": ("flow", "tracker", "runner"),
    "runs": ("run",),
    "sessions": ("runtime", "conversation"),
    "spend": ("paid", "budget"),
    "reports": ("delivery", "failed", "weekly", "agent_check", "extension_check"),
}


@pytest.fixture
def features(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Enable optional children independently of installed plugins."""
    flags = dict.fromkeys(
        [
            "user_management",
            "team_management",
            "account_hierarchy",
            "fleet_coverage",
            "governance_review",
            "policies_console",
        ],
        True,
    )
    manager = SimpleNamespace(get_enabled_features=lambda: {"features": flags})
    monkeypatch.setattr(api, "get_plugin_manager", lambda: manager)
    return flags


def _seed(db: Session, user: models.User, source: str) -> Any:
    """Insert one minimal source with all required references."""
    now = datetime.now(UTC)
    naive = now.replace(tzinfo=None)
    name = uuid4().hex

    def add(model: Any, **values: Any) -> Any:
        row = model(account_id=user.account_id, **values)
        db.add(row)
        db.flush()
        return row

    if source == "agent":
        return add(
            models.ManagedAgent,
            session_source_type="client",
            session_source_id=name,
            display_name=name,
            agent_kind="example",
            owner_user_id=user.id,
            lifecycle_updated_at=naive,
            last_seen_at=naive,
        )
    if source in ("candidate", "agent_check"):
        row = add(
            models.DiscoveredAgentCandidate,
            workstation_fingerprint=name,
            agent_kind="example",
            config_path_hash=name,
            first_seen_at=naive,
            last_seen_at=naive,
        )
        if source == "agent_check":
            return add(
                models.AgentApproval, agent_kind="example", approval_state="approved"
            )
        return row
    if source == "extension_check":
        key = {"agent_kind": "example", "extension_kind": "skill", "extension_id": name}
        add(
            models.DiscoveredExtension,
            **key,
            workstation_fingerprint=name,
            scope="user",
            source_kind="file",
            first_seen_at=now,
            last_seen_at=now,
        )
        return add(models.ExtensionApproval, **key, approval_state="unapproved")
    if source == "client":
        return add(
            models.OAuthMCPAccessToken, user_id=user.id, client_id=name, token_hash=name
        )
    if source == "credential":
        agent = _seed(db, user, "agent")
        key = add(models.ApiKey, name=name, key_hash=name)
        return add(
            models.ManagedAgentCredential,
            managed_agent_id=agent.id,
            api_key_id=key.id,
            name=name,
            last_issued_at=naive,
        )
    if source == "ci":
        tracker = _seed(db, user, "tracker")
        org = models.Organization(name=name, identifier=name, tracker_id=tracker.id)
        db.add(org)
        db.flush()
        project = models.Project(name=name, identifier=name, organization_id=org.id)
        db.add(project)
        db.flush()
        return add(
            models.CiPrincipal,
            name=name,
            project_id=project.id,
            tracker_id=tracker.id,
            repository_identifier=name,
            repository_binding={},
            grant={},
        )
    if source == "member":
        return add(models.User, username=name, email=f"{name}@example.com")
    if source == "invite":
        return add(models.UserInvitation, invited_by=user.id, email="jane@example.com")
    if source == "expected":
        return add(
            models.ExpectedDevice, device_ref_hash=name, platform="linux", attributes={}
        )
    if source == "device":
        return add(
            models.DiscoveryDevice, workstation_fingerprint=name, reported_at=now
        )
    if source == "server":
        return add(models.MCPServer, name=name, url="https://example.com")
    if source == "set":
        return add(models.ToolSet, name=name, slug=name)
    if source == "model":
        return add(
            models.AIModel, name=name, provider_name="fake", model_identifier=name
        )
    if source in ("paid", "free", "tokens", "empty"):
        return add(
            models.ApiUsage,
            endpoint="/example",
            method="POST",
            status_code=200,
            duration=1,
            action_type="model_gateway",
            total_tokens=0 if source == "tokens" else None,
            estimated_cost={"paid": 0.001, "free": 0}.get(source),
        )
    if source == "tool_rule":
        tool = add(models.ToolConfiguration, tool_name=name)
        return add(models.ToolAccessRule, tool_configuration_id=tool.id, action="deny")
    if source == "access_rule":
        return add(
            models.AccessRule, name=name, effect="forbid", actions=["resource:view"]
        )
    if source == "workflow":
        return add(models.ApprovalWorkflow, name=name)
    if source == "applied":
        return add(
            models.PolicySnapshot, version_number=1, snapshot_data={}, is_active=True
        )
    if source == "tracker":
        return add(models.Tracker, name=name, tracker_type="github")
    if source == "runner":
        return add(models.FlowRunner, name=name, token_hash=name)
    if source in ("flow", "run", "delivery", "failed", "conversation"):
        config = (
            {"report_kind": "delivery_report"}
            if source in ("delivery", "failed")
            else {}
        )
        flow = add(
            models.Flow,
            name=name,
            prompt_template="test",
            agent_config=config,
            created_by_user_id=user.id,
        )
        if source == "flow":
            return flow
        if source == "conversation":
            return add(
                models.FlowConversation,
                flow_id=flow.id,
                owner_user_id=user.id,
                max_turns=1,
                idle_timeout_seconds=60,
            )
        run = models.FlowExecution(
            flow_id=flow.id,
            status="FAILED" if source == "failed" else "SUCCEEDED",
            result={} if source == "delivery" else None,
        )
        db.add(run)
        db.flush()
        return run
    if source == "runtime":
        return add(
            models.RuntimeSession,
            session_source_type="client",
            session_source_id=name,
            started_at=naive,
        )
    if source == "budget":
        return add(
            models.BudgetPolicy,
            subject_type="account",
            period="monthly",
            hard_limit_usd=1,
        )
    if source == "weekly":
        return add(
            models.GovernanceReviewRun, window_start=now, window_end=now, started_at=now
        )
    raise AssertionError(source)


@pytest.mark.parametrize(
    ("entry", "source"), [(e, s) for e, names in SOURCES.items() for s in names]
)
def test_each_source(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    features: dict[str, bool],
    entry: str,
    source: str,
) -> None:
    """Absent, unrelated, present and unavailable for every growth trigger."""
    children = api.permitted_children(db_session, test_user)

    def bits() -> dict[str, bool]:
        return crud.existence(db_session, test_user, children, None)[0]

    assert not bits()[entry]
    _seed(db_session, test_viewer_user, source)
    assert not bits()[entry]
    _seed(db_session, test_user, source)
    assert bits()[entry]
    del children[entry]
    assert entry not in bits()


@pytest.mark.parametrize(
    ("entry", "source", "field", "value"),
    [
        ("agents", "client", "is_revoked", True),
        ("agents", "client", "expires_at", 1),
        ("people", "member", "is_active", False),
        ("people", "invite", "status", "accepted"),
        ("people", "invite", "expires_at", datetime.now(UTC) - timedelta(days=1)),
        ("rules", "applied", "is_active", False),
        ("flows", "tracker", "is_deleted", True),
        ("flows", "flow", "is_preset", True),
        ("reports", "delivery", "result", None),
        ("reports", "agent_check", "approval_state", "unknown"),
        ("reports", "extension_check", "approval_state", "unknown"),
    ],
)
def test_unqualified_evidence(
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    entry: str,
    source: str,
    field: str,
    value: Any,
) -> None:
    """Inactive evidence alone does not grow the tree."""
    setattr(_seed(db_session, test_user, source), field, value)
    db_session.flush()
    children = api.permitted_children(db_session, test_user)
    assert not crud.existence(db_session, test_user, children, None)[0][entry]


def test_bounded_and_metered(
    db_session: Session, test_user: models.User, features: dict[str, bool]
) -> None:
    """Regardless of traffic volume the projection returns a single row once."""
    children = api.permitted_children(db_session, test_user)
    for _ in range(50):
        _seed(db_session, test_user, "empty")
    statements = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        bits, _ = crud.existence(db_session, test_user, children, None)
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert len(statements) == 1
    assert "count(" not in statements[0].lower()
    assert not bits["models"] and not bits["spend"]
    _seed(db_session, test_user, "free")
    bits, sections = crud.existence(db_session, test_user, children, None)
    assert bits["models"] and not bits["spend"] and "usage" in sections
    _seed(db_session, test_user, "paid")
    assert crud.existence(db_session, test_user, children, None)[0]["spend"]


def test_resource_checks_use_one_snapshot(
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The resource hook inspects bounded witnesses from the same statement."""
    for source in ("agent", "model", "server", "delivery", "runner"):
        _seed(db_session, test_user, source)
    db_session.expire_all()
    children = api.permitted_children(db_session, test_user)
    seen = set()

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        assert action == account_hooks.ACTION_RESOURCE_VIEW
        assert resource.account_id == test_user.account_id
        kind = ctx.attributes["resource_type"]
        seen.add(kind)
        if kind == account_hooks.VISIBLE_MANAGED_AGENT:
            return account_hooks.ALLOW
        return account_hooks.Decision("deny")

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    statements = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        bits, _ = crud.existence(db_session, test_user, children, None)
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert len(statements) == 1
    assert seen == {"managed_agent", "ai_model", "mcp_server", "flow", "runner"}
    assert bits["agents"]
    assert not any(bits[key] for key in ("tools", "models", "flows", "runs", "reports"))


def test_access_and_restore(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Audit is permanent for readers. Lost children mask saved pins immediately."""
    _seed(db_session, test_user, "device")
    full = client.get(NAV).json()
    assert full["exists"]["audit"] and full["exists"]["devices"]
    assert full["scope"] == client.get(ME).json()["scope"]
    patch = {"revision": client.get(ME).json()["revision"], "revealed": ["devices"]}
    assert client.patch(ME, json=patch).status_code == 200
    features["fleet_coverage"] = False
    partial = client.get(NAV).json()
    assert "devices" not in partial["exists"]
    assert "devices" not in partial["children"]
    assert partial["permission_revision"] != full["permission_revision"]
    assert client.get(ME).json()["revealed"] == []
    assert client.patch(ME, json=patch).status_code == 403
    features["fleet_coverage"] = True
    assert client.get(ME).json()["revealed"] == ["devices"]
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: [])
    restricted = client.get(NAV).json()
    assert restricted["children"] == {
        "home": ["briefing"],
        "inbox": ["attention"],
        "settings": ["personal"],
    }
    assert restricted["sections"] == []


@pytest.mark.parametrize(
    ("permission", "entry", "expected"),
    [
        ("view_policies", "audit", ["records"]),
        ("view_runtime_sessions", "audit", ["artifacts"]),
        ("view_audit_logs", "audit", ["events", "records"]),
        ("view_cost", "reports", ["weekly"]),
        ("view_flows", "reports", ["delivery"]),
        ("view_agents", "reports", ["compliance"]),
        ("view_teams", "people", ["teams"]),
        ("invite_users", "people", ["invitations"]),
        ("view_users", "people", ["members", "invitations", "grants"]),
        ("manage_users", "people", ["grants"]),
        ("view_trackers", "flows", ["trackers"]),
        ("view_flows", "flows", ["flows", "runners"]),
        ("manage_kill_switch", "emergency", ["emergency"]),
        ("invite_users", "invite", ["invite"]),
    ],
)
def test_permitted_children(
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
    permission: str,
    entry: str,
    expected: list[str],
) -> None:
    """A single permission opens only the corresponding siblings."""
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: [permission])
    assert api.permitted_children(db_session, test_user)[entry] == expected


def test_refused_audit_log_leaves_the_menu(
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The role grants the audit log, but the account authorizer refuses it."""
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        api, "get_user_permissions", lambda *_: ["view_audit_logs", "view_policies"]
    )
    assert api.permitted_children(db_session, test_user)["audit"] == [
        "events",
        "records",
    ]

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action == "view_audit_logs":
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    assert api.permitted_children(db_session, test_user)["audit"] == ["records"]


def test_roles_without_user_management(
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The role catalogue needs its own feature and an authorized reader."""
    features.update(user_management=False, team_management=False, rbac=True)
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: ["view_users"])
    assert api.permitted_children(db_session, test_user)["people"] == ["roles"]
    features["rbac"] = False
    assert "people" not in api.permitted_children(db_session, test_user)
    features["rbac"] = True
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: [])
    assert "people" not in api.permitted_children(db_session, test_user)


def test_scope_and_denied_siblings(
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A visible reports or flows group cannot expose an unreadable sibling."""
    _seed(db_session, test_user, "delivery")
    _seed(db_session, test_user, "runtime")
    _seed(db_session, test_user, "conversation")
    children = api.permitted_children(db_session, test_user)
    bits, _ = crud.existence(db_session, test_user, children, uuid4())
    assert not bits["runs"] and not bits["reports"] and bits["sessions"]
    children["reports"] = ["compliance"]
    children["flows"] = ["trackers"]
    bits, _ = crud.existence(db_session, test_user, children, None)
    assert not bits["flows"] and not bits["reports"]
    monkeypatch.setattr(
        account_hooks, "_authorizer", lambda *args: account_hooks.Decision("deny")
    )
    assert not crud.existence(db_session, test_user, children, None)[0]["runs"]


def test_disabled_features(
    db_session: Session, test_user: models.User, features: dict[str, bool]
) -> None:
    """Feature-disabled routes remain absent even for a fully privileged user."""
    features.update(dict.fromkeys(features, False))
    children = api.permitted_children(db_session, test_user)
    assert not {"people", "devices", "rules", "invite"}.intersection(children)
    assert children["reports"] == ["delivery", "compliance"]
    test_user.is_superuser = True
    assert "rules" in api.permitted_children(db_session, test_user)


def test_other_members_work(
    db_session: Session, test_user: models.User, features: dict[str, bool]
) -> None:
    """A private run, report, conversation or session cannot promote a sibling."""
    member = _seed(db_session, test_user, "member")
    _seed(db_session, member, "delivery")
    _seed(db_session, member, "conversation")
    agent = _seed(db_session, member, "agent")
    session = _seed(db_session, member, "runtime")
    session.session_source_id = agent.session_source_id
    db_session.flush()
    children = api.permitted_children(db_session, test_user)
    bits, _ = crud.existence(db_session, test_user, children, test_user.id)
    assert not bits["runs"] and not bits["reports"] and not bits["sessions"]
    bits, _ = crud.existence(db_session, member, children, member.id)
    assert bits["runs"] and bits["reports"] and bits["sessions"]


def test_find_names(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Search only visible names, even on a role change or stale scope."""
    from preloop.models.crud import crud_account

    for kind in ("agent", "model", "server", "flow"):
        row = _seed(db_session, test_user, kind)
        if kind == "agent":
            row.display_name = "Sample"
        else:
            row.name = "Sample"
    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    db_session.add(
        models.Flow(
            account_id=other.id, name="Sample", agent_config={}, prompt_template="x"
        )
    )
    db_session.flush()
    scope = client.get(NAV).json()["scope"]

    def find(query: str) -> list[dict[str, str]]:
        result = client.post(
            "/api/v1/console/search", json={"query": query, "scope": scope}
        )
        assert result.status_code == 200
        assert "no-store" in result.headers["cache-control"]
        rows: list[dict[str, str]] = result.json()
        return rows

    rows = find("sample")
    assert sorted(row["kind"] for row in rows) == ["agent", "flow", "model", "server"]
    assert all(set(row) == {"kind", "id", "label", "detail"} for row in rows)
    assert find("%") == []
    assert find("testuser")[0]["id"] == str(test_user.id)
    assert find("example.com") == []
    assert (
        client.post(
            "/api/v1/console/search", json={"query": "s", "scope": "0" * 64}
        ).status_code
        == 403
    )
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        api, "get_user_permissions", lambda *_: ["view_flows", "view_tools"]
    )
    assert [row["kind"] for row in find("Sample")] == ["flow"]
    assert find("testuser") == []

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action == account_hooks.ACTION_RESOURCE_VIEW:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    assert find("Sample") == []


def test_find_access_preview(
    client: TestClient, features: dict[str, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Find uses the same administrator check as the Connections preview."""
    monkeypatch.setattr(api.tool_sets, "can_manage", lambda *_: True)
    full = client.get(NAV).json()
    assert full["preview_access"]
    monkeypatch.setattr(api.tool_sets, "can_manage", lambda *_: False)
    member = client.get(NAV).json()
    assert not member["preview_access"]
    assert full["permission_revision"] != member["permission_revision"]


def test_find_matches_the_visible_flow_list(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Search the same account presets and shares as the default list."""
    from preloop.models.crud import crud_account, crud_flow

    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    preset = _seed(db_session, test_user, "flow")
    preset.name = "Review package"
    preset.is_preset = True
    hidden = _seed(db_session, test_user, "flow")
    hidden.name = "Review internal"
    hidden.builtin_agent = True
    retired = _seed(db_session, test_user, "flow")
    retired.name = "Review archived"
    retired.retired_at = datetime.now(UTC)
    shared = _seed(db_session, test_user, "flow")
    shared.name = "Review shared"
    shared.account_id = other.id
    denied = _seed(db_session, test_user, "flow")
    denied.name = "Review private"
    denied.account_id = other.id
    db_session.flush()

    def shares(db: Session, account_id: Any, resource_type: str) -> list[Any]:
        if (
            str(account_id) == str(test_user.account_id)
            and resource_type == account_hooks.VISIBLE_FLOW
        ):
            return [shared.id]
        return []

    monkeypatch.setattr(account_hooks, "extra_visible_ids", shares)
    listed = crud_flow.get_multi(
        db_session,
        account_id=str(test_user.account_id),
        include_shared=True,
        include_retired=False,
        name_query="Review",
    )
    assert {row.id for row in listed} == {preset.id, shared.id}
    scope = client.get(NAV).json()["scope"]

    def find(query: str) -> list[str]:
        response = client.post(
            "/api/v1/console/search",
            json={"scope": scope, "query": query, "kinds": ["flow"]},
        )
        assert response.status_code == 200
        return [row["id"] for row in response.json()]

    assert set(find("Review")) == {str(row.id) for row in listed}
    for row in listed:
        assert find(str(row.name)) == [str(row.id)]
    monkeypatch.setattr(account_hooks, "extra_visible_ids", lambda *_: [])
    assert find(shared.name) == []


def test_find_exact_and_authorized_page(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rank before paging, and keep looking past a page of denied names."""
    for index in range(20):
        row = _seed(db_session, test_user, "flow")
        row.name = f"Example {index:02}"
    exact = _seed(db_session, test_user, "flow")
    exact.name = "Example"
    db_session.flush()
    scope = client.get(NAV).json()["scope"]

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action == account_hooks.ACTION_RESOURCE_VIEW and resource.name.startswith(
            "Example 0"
        ):
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    result = client.post(
        "/api/v1/console/search",
        json={"scope": scope, "query": "example", "kinds": ["flow"]},
    )
    assert result.status_code == 200
    assert [row["label"] for row in result.json()] == [
        "Example",
        *(f"Example {index}" for index in range(10, 17)),
    ]


def _started_by(
    db: Session,
    flow: models.Flow,
    number: int,
    *,
    title: str = "",
    age: int = 0,
    path: str = "pull",
) -> models.FlowExecution:
    """Store a run with the subject its trigger left on it."""
    reference = f"#{number}"
    run = models.FlowExecution(
        flow_id=flow.id,
        status="SUCCEEDED",
        start_time=datetime(2026, 1, 2) - timedelta(minutes=age),
        trigger_event_details={
            "_subject": {
                "text": f"example/shop {reference} · Updated · abc{number}",
                "title": title,
                "repo": "example/shop",
                "reference": reference,
                "url": f"https://example.com/example/shop/{path}/{number}",
            }
        },
    )
    db.add(run)
    db.flush()
    return run


def _find_work(client: TestClient, query: str, *kinds: str) -> list[dict[str, Any]]:
    """Ask Find for runs and pull requests, as the console does."""
    scope = client.get(NAV).json()["scope"]
    response = client.post(
        "/api/v1/console/search",
        json={
            "scope": scope,
            "query": query,
            "kinds": kinds or ("run", "pull_request"),
        },
    )
    assert response.status_code == 200
    rows: list[dict[str, Any]] = response.json()
    return rows


def test_find_runs_and_pull_requests(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A number, title, link or run id finds the work, newest first."""
    flow = _seed(db_session, test_user, "flow")
    flow.name = "Reviewer"
    old = _started_by(db_session, flow, 3473, title="Fold sign-ins", age=60)
    new = _started_by(db_session, flow, 3473, title="Fold sign-ins")
    issue = _started_by(db_session, flow, 88, path="issues", age=5)
    _started_by(db_session, flow, 4000, title="Other", age=1)

    pull, *runs = _find_work(client, "3473")
    assert pull == {
        "kind": "pull_request",
        "id": str(new.id),
        "label": "example/shop #3473",
        "detail": "Fold sign-ins",
        "at": "2026-01-02T00:00:00",
        "runs": "example/shop #3473",
    }
    assert [row["id"] for row in runs] == [str(new.id), str(old.id)]
    assert (runs[0]["detail"], runs[0]["state"]) == ("Reviewer", "SUCCEEDED")
    for words in (
        "PR #3473",
        "fold SIGN-INS",
        "https://example.com/example/shop/pull/3473",
    ):
        found = _find_work(client, words)
        assert [row["id"] for row in found] == [row["id"] for row in (pull, *runs)]
    assert [row["kind"] for row in _find_work(client, "example/shop #88")] == ["run"]
    for run_id in (str(issue.id), str(issue.id)[:8]):
        assert str(issue.id) in [row["id"] for row in _find_work(client, run_id)]
    assert [row["kind"] for row in _find_work(client, "3473", "run")] == ["run", "run"]
    assert _find_work(client, "Reviewer") == []
    assert _find_work(client, "%") == []

    # Only the newest subjects are read; the pull request index finds the rest.
    monkeypatch.setattr("preloop.models.crud.console_search.RECENT_RUNS", 1)
    assert [row["id"] for row in _find_work(client, "3473", "run")] == [str(new.id)]
    db_session.add(
        models.IssueCostExecution(
            account_id=test_user.account_id,
            execution_id=old.id,
            flow_id=flow.id,
            pr_key="https://example.com/example/shop/pull/3473",
            link="unassigned",
            status="SUCCEEDED",
            start_time=old.start_time,
        )
    )
    db_session.flush()
    both = [str(new.id), str(old.id)]
    assert [row["id"] for row in _find_work(client, "pr 3473", "run")] == both
    assert [row["id"] for row in _find_work(client, "shop 3473", "run")] == both
    # The index is asked for the whole number.
    assert _find_work(client, "shop 473", "run") == []


def test_find_runs_only_as_the_runs_list_does(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another account, member, a denied flow or a missing grant shows nothing."""
    from preloop.models.crud import crud_account

    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    foreign = models.Flow(
        account_id=other.id, name="Theirs", agent_config={}, prompt_template="x"
    )
    db_session.add(foreign)
    db_session.flush()
    hidden = _started_by(db_session, foreign, 3473)
    db_session.add(
        models.IssueCostExecution(
            account_id=other.id,
            execution_id=hidden.id,
            flow_id=foreign.id,
            pr_key="https://example.com/example/shop/pull/3473",
            link="unassigned",
            status="SUCCEEDED",
            start_time=hidden.start_time,
        )
    )
    flow = _seed(db_session, test_user, "flow")
    run = _started_by(db_session, flow, 12)
    assert _find_work(client, "3473") == []
    assert _find_work(client, str(hidden.id)) == []
    assert {row["id"] for row in _find_work(client, "12")} == {str(run.id)}

    with monkeypatch.context() as patch:
        # A member who sees only their own work, and did not make the flow.
        patch.setattr(
            "preloop.services.console_groups.own_work_user_id", lambda *_: uuid4()
        )
        assert _find_work(client, "12") == []
        assert _find_work(client, str(run.id)) == []

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action == account_hooks.ACTION_RESOURCE_VIEW:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    with monkeypatch.context() as patch:
        patch.setattr(account_hooks, "_authorizer", authorize)
        assert _find_work(client, "12") == []
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: ["view_agents"])
    assert _find_work(client, "12") == []


def test_find_normalized_full_name_before_limit(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
) -> None:
    """Compatibility characters and spacing do not demote an exact label."""
    for index in range(12):
        _seed(db_session, test_user, "flow").name = f"Review release notes {index}"
    exact = _seed(db_session, test_user, "flow")
    exact.name = "Review  Ｒelease Notes"
    db_session.flush()
    scope = client.get(NAV).json()["scope"]
    data = client.post(
        "/api/v1/console/search",
        json={"scope": scope, "query": "review release notes", "kinds": ["flow"]},
    ).json()
    assert data[0]["id"] == str(exact.id)
    _seed(db_session, test_user, "flow").name = "Processor review"
    target = _seed(db_session, test_user, "flow")
    target.name = "Review-SSO"
    db_session.flush()
    results = client.post(
        "/api/v1/console/search",
        json={"scope": scope, "query": "sso", "kinds": ["flow"]},
    ).json()
    assert [row["id"] for row in results] == [str(target.id)]


def _signup_workflow(db: Session, user: models.User) -> models.ApprovalWorkflow:
    """Create the approval workflow signup creates for every new account."""
    from preloop.models.crud import crud_approval_workflow

    return crud_approval_workflow.create(
        db,
        obj_in={
            "name": "Default Approval Route",
            "approval_type": "standard",
            "approval_mode": "standard",
            "is_default": True,
            "approvals_required": 1,
            "approver_user_ids": [str(user.id)],
        },
        account_id=str(user.account_id),
    )


def test_signup_account_has_nothing(
    db_session: Session, test_user: models.User, features: dict[str, bool]
) -> None:
    """A fresh account shows only the permanent entries, not Rules."""
    _signup_workflow(db_session, test_user)
    children = api.permitted_children(db_session, test_user)
    assert "rules" in children
    bits, _ = crud.existence(db_session, test_user, children, None)
    assert {entry for entry, shown in bits.items() if shown} == (
        crud.PERMANENT & bits.keys()
    )


def test_account_workflow_counts_as_rules(
    db_session: Session, test_user: models.User, features: dict[str, bool]
) -> None:
    """A second workflow the account made does count."""
    _signup_workflow(db_session, test_user)
    _seed(db_session, test_user, "workflow")
    children = api.permitted_children(db_session, test_user)
    assert crud.existence(db_session, test_user, children, None)[0]["rules"]


def _roles_on(monkeypatch: pytest.MonkeyPatch, on: bool = True) -> None:
    """Resolve permissions from roles, as with the roles plugin installed."""
    from preloop.utils import permissions

    monkeypatch.setattr(api, "members_have_full_access", lambda: not on)
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: not on)


def _with_role(db: Session, user: models.User, role: str) -> models.User:
    """Give ``user`` exactly one system role."""
    from preloop.models.crud import crud_role, crud_user_role

    db.query(models.UserRole).filter_by(user_id=user.id).delete()
    db.flush()
    crud_user_role.create(
        db,
        obj_in={
            "user_id": user.id,
            "role_id": crud_role.get_by_name(db, name=role).id,
        },
    )
    db.flush()
    db.refresh(user)
    return user


@pytest.mark.parametrize(
    ("role", "basis"),
    [
        ("executor", "personal"),
        ("viewer", "personal"),
        ("developer", "personal"),
        ("analyst", "personal"),
        ("tracker_manager", "personal"),
        ("owner", "account"),
        ("admin", "account"),
        ("editor", "account"),
    ],
)
def test_basis_by_role(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    basis: str,
) -> None:
    """Only a person who can set the account up sees the account's sidebar."""
    _roles_on(monkeypatch)
    _with_role(db_session, test_user, role)
    first = client.get(NAV).json()
    assert first["basis"] == basis
    # Without roles every member can set the account up.
    _roles_on(monkeypatch, False)
    assert client.get(NAV).json()["basis"] == "account"


def test_member_sections_unchanged(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    features: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Home's sections read the account for a member, as before the basis."""
    for source in ("flow", "delivery", "runtime", "paid", "device", "agent"):
        _seed(db_session, test_user, source)
    member = _seed(db_session, test_user, "member")
    _with_role(db_session, member, "executor")
    _roles_on(monkeypatch)
    assert api.navigation_basis(db_session, member) == "personal"
    children = api.permitted_children(db_session, member)
    _, account = crud.existence(db_session, member, children, None, "account")
    bits, personal = crud.existence(db_session, member, children, None, "personal")
    assert personal == account
    assert {"delivery", "inventory", "usage"} <= set(personal)
    assert not bits["flows"] and not bits["runs"] and not bits["reports"]


def test_personal_evidence_is_the_persons_own(
    db_session: Session, test_user: models.User, features: dict[str, bool]
) -> None:
    """Flows, runs, reports and devices count only when the person made them."""
    member = _seed(db_session, test_user, "member")
    children = api.permitted_children(db_session, test_user)
    for source in ("flow", "delivery", "device", "workflow", "paid", "model"):
        _seed(db_session, test_user, source)
    _seed(db_session, member, "member")
    account, _ = crud.existence(db_session, member, children, None, "account")
    assert all(
        account[e] for e in ("flows", "runs", "reports", "rules", "spend", "models")
    )
    mine, _ = crud.existence(db_session, member, children, None, "personal")
    for entry in ("flows", "runs", "reports", "devices", "rules", "spend", "models"):
        assert not mine[entry], entry
    assert not mine["people"]
    _seed(db_session, member, "flow")
    mine, _ = crud.existence(db_session, member, children, None, "personal")
    assert mine["flows"] and not mine["runs"]
    _seed(db_session, member, "delivery")
    device = _seed(db_session, member, "device")
    device.reported_by_user_id = member.id
    db_session.flush()
    mine, _ = crud.existence(db_session, member, children, None, "personal")
    assert mine["runs"] and mine["reports"] and mine["devices"]


def test_personal_probes_stay_one_statement(
    db_session: Session, test_user: models.User, features: dict[str, bool]
) -> None:
    """The four personal checks join the same single statement."""
    children = api.permitted_children(db_session, test_user)
    statements = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        crud.existence(db_session, test_user, children, None, "personal")
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert len(statements) == 1
    for name in ("my_device", "my_flow", "my_run", "my_delivery"):
        assert name in statements[0]


def test_basis_changes_the_revision(
    client: TestClient, features: dict[str, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A role change that flips the basis refreshes cached copies."""
    account = client.get(NAV).json()
    monkeypatch.setattr(api, "navigation_basis", lambda *_: "personal")
    personal = client.get(NAV).json()
    assert personal["basis"] == "personal"
    assert personal["children"] == account["children"]
    assert personal["permission_revision"] != account["permission_revision"]
