"""Agent projections respect the independent grants for sessions and prices."""

import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints import account
from preloop.models import crud, models
from preloop.plugins import account_hooks
from preloop.utils import permissions

AGENTS = "/api/v1/agents"


def _reader(db: Session, user: models.User) -> TestClient:
    """Run the registered endpoints and their validators without starting services."""
    app = FastAPI()
    app.include_router(account.router, prefix="/api/v1")
    app.dependency_overrides[account.get_db_session] = lambda: db
    app.dependency_overrides[account.get_current_active_user] = lambda: user
    return TestClient(app)


def _grant(db: Session, user: models.User, *names: str) -> models.Role:
    """Give the fixture an account-local role with exactly these grants."""
    role = crud.crud_role.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "name": uuid4().hex,
            "is_system_role": False,
        },
    )
    for name in names:
        permission = crud.crud_permission.get_by_name(db, name=name)
        assert permission is not None
        crud.crud_role.assign_permission(
            db, role_id=role.id, permission_id=permission.id
        )
    crud.crud_user_role.assign_role(db, user_id=user.id, role_id=role.id)
    return role


def _member(db: Session, owner: models.User, *grants: str) -> models.User:
    """Create a synthetic member in the same account."""
    name = f"member-{uuid4().hex[:8]}"
    user = crud.crud_user.create(
        db,
        obj_in={
            "account_id": owner.account_id,
            "username": name,
            "email": f"{name}@example.com",
            "is_active": True,
            "email_verified": True,
            "user_source": "local",
        },
    )
    if grants:
        _grant(db, user, *grants)
    return user


def _agent(db: Session, user: models.User) -> models.ManagedAgent:
    """Create an idle registry row with no credential or live connection."""
    return crud.crud_managed_agent.create_custom_agent(
        db,
        account_id=user.account_id,
        display_name="Example agent",
        owner_user_id=user.id,
    )


@pytest.fixture
def projections(monkeypatch: pytest.MonkeyPatch) -> dict[str, Mock]:
    """Supply synthetic metering on real registry results and spy on section reads."""
    agent = crud.crud_managed_agent
    original = agent.list_for_account
    usage = dict(
        total_requests=2,
        successful_requests=2,
        failed_requests=0,
        total_tokens=34,
        estimated_cost=45.67,
        latest_model_alias=None,
        latest_provider_name=None,
        last_request_at=None,
        subscription_usage={"request_count": 1, "api_equivalent_cost": 98.76},
    )

    def listed(*args: Any, **kwargs: Any) -> dict[str, Any]:
        page = original(*args, **kwargs)
        for row in page["items"]:
            row.update(
                usage,
                token_usage={"total_tokens": 34},
                subscription_usage_computed=True,
            )
        return page

    monkeypatch.setattr(agent, "list_for_account", listed)
    monkeypatch.setattr(
        account,
        "_managed_agent_control_fields",
        lambda *args, **kw: {
            "control_enabled": True,
            "control_online": True,
        },
    )
    session = dict(
        id=str(uuid4()),
        session_source_type="custom",
        session_source_id="example",
        session_reference=None,
        runtime_principal_type="custom",
        runtime_principal_id="example",
        runtime_principal_name=None,
        started_at=datetime.now(UTC),
        last_activity_at=None,
        ended_at=None,
        flow_id=None,
        flow_name=None,
        flow_execution_id=None,
        latest_model_alias=None,
        latest_provider_name=None,
        last_request_at=None,
        total_requests=1,
        successful_requests=1,
        failed_requests=0,
        total_tokens=34,
        estimated_cost=12.34,
        cost_is_known=True,
    )
    spies: dict[str, Mock] = {}
    for target, name, result in (
        (agent, "get_usage_aggregate_for_account", dict(usage, session_count=1)),
        (
            agent,
            "get_usage_by_model_for_account",
            [
                dict(
                    ai_model_id=None,
                    model_alias="example",
                    provider_name=None,
                    request_count=2,
                    estimated_cost=32.10,
                    last_request_at=None,
                )
            ],
        ),
        (
            crud.crud_runtime_session,
            "list_account_sessions",
            {"total": 1, "items": [session]},
        ),
        (
            crud.crud_runtime_session_activity,
            "get_tool_summary_for_principal",
            [{"call_count": 3}],
        ),
        (
            crud.crud_runtime_session_activity,
            "get_server_summary_for_principal",
            [{"call_count": 3}],
        ),
        (
            account.RuntimeSessionExplorerService,
            "schedule_missing_session_titles",
            None,
        ),
    ):
        spies[name] = Mock(return_value=result)
        monkeypatch.setattr(target, name, spies[name])
    return spies


@pytest.mark.parametrize(
    "role", ["viewer", "agents", "agents_cost", "full", "oss", "veto"]
)
def test_agent_readers(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    projections: dict[str, Mock],
    role: str,
) -> None:
    """An agent, its sessions and its spend have separate authorization decisions."""
    monkeypatch.setattr(
        permissions, "_plugin_require_permission", None if role == "oss" else object()
    )
    user = test_viewer_user if role in {"viewer", "oss"} else test_user
    if role in {"agents", "agents_cost"}:
        user = _member(db_session, user, "view_agents")
        if role == "agents_cost":
            _grant(db_session, user, "view_cost")
    if role == "veto":
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
    assert has_permission(user, "view_agents", db_session)
    cost = has_permission(user, "view_cost", db_session) and role != "veto"
    sessions = has_permission(user, "view_runtime_sessions", db_session)
    assert cost == (role in {"agents_cost", "full", "oss"})
    assert sessions == (role not in {"agents", "agents_cost"})
    agent = _agent(db_session, user)
    path = f"{AGENTS}/{agent.id}"
    with _reader(db_session, user) as client:
        responses = [
            client.get(url)
            for url in (
                AGENTS,
                f"{AGENTS}/control?online_only=true",
                f"{path}?include=sessions,aggregate&lightweight=true",
                path,
            )
        ]
        for response in responses:
            assert response.status_code == 200, response.text
        listing, controls, light, detail = (response.json() for response in responses)
        for page in (listing, controls):
            assert page["total"] == 1
            row = page["items"][0]
            assert row["token_usage"]["total_tokens"] == 34
            assert row["estimated_cost"] == (45.67 if cost else None)
            assert row.get("cost_withheld", False) is not cost
            assert row["subscription_usage_computed"] is cost
            if cost:
                assert row["subscription_usage"]["api_equivalent_cost"] == 98.76
            else:
                assert row["subscription_usage"] is None
        for data in (light, detail):
            assert data["agent"]["id"] == str(agent.id)
            assert data.get("sessions_withheld", False) is not sessions
            if cost:
                assert data["aggregate"]["estimated_cost"] == 45.67
            else:
                assert data["agent"]["cost_withheld"] is True
                assert data["agent"]["estimated_cost"] is None
                assert data["aggregate"] is None and data["usage_by_model"] == []
            if sessions:
                row = data["sessions"][0]
                assert data["session_total"] == 1
                assert row["token_usage"]["total_tokens"] == 34
                assert row["estimated_cost"] == (12.34 if cost else None)
                assert row["cost_is_known"] is cost
                assert row.get("cost_withheld", False) is not cost
            else:
                assert data["sessions"] == [] and data["session_total"] is None
                assert data["activity_by_tool"] == data["activity_by_server"] == []
        if sessions:
            assert detail["activity_by_server"][0]["call_count"] == 3
        if cost:
            assert detail["usage_by_model"][0]["estimated_cost"] == 32.10
        else:
            for response in responses:
                # Check numbers throughout the response without matching
                # incidental digits in timestamps or IDs.
                numbers: list[str] = []
                json.loads(response.content, parse_float=numbers.append)
                assert {"45.67", "12.34", "32.1", "98.76"}.isdisjoint(numbers)
        for name, spy in projections.items():
            assert spy.called == (cost if name.startswith("get_usage") else sessions), (
                name
            )
        if role == "agents":
            # The OSS decorators were registered without the plugin. Exercise
            # the same role decision at the direct session endpoint as well.
            monkeypatch.setattr(
                account_hooks,
                "_authorizer",
                lambda ctx, action, resource: account_hooks.Decision(
                    "allow"
                    if action == account_hooks.ACTION_RESOURCE_VIEW
                    or has_permission(ctx.user, action, db_session)
                    else "deny"
                ),
            )
            assert client.get("/api/v1/runtime-sessions").status_code == 403
            assert client.get(path).json()["sessions"] == []


@pytest.mark.parametrize(
    "role",
    ["cost", "none", "inactive", "inactive_oss", "suspended", "closed", "veto"],
)
def test_agent_read_grant_required(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    projections: dict[str, Mock],
) -> None:
    """Cost by itself and a previous membership never grant a resource read."""
    monkeypatch.setattr(
        permissions,
        "_plugin_require_permission",
        None if role == "inactive_oss" else object(),
    )
    user = _member(db_session, test_user)
    if role == "cost":
        _grant(db_session, user, "view_cost")
    elif role != "none":
        _grant(db_session, user, "view_agents", "view_cost", "view_runtime_sessions")
    if role.startswith("inactive"):
        crud.crud_user.update(db_session, db_obj=user, obj_in={"is_active": False})
    agent = _agent(db_session, test_user)
    if role == "suspended":
        crud.crud_person.set_status(
            db_session, person_id=user.person_id, status="suspended", commit=False
        )
    elif role == "closed":
        crud.crud_account.update(
            db_session, db_obj=user.account, obj_in={"is_active": False}
        )
    elif role == "veto":
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: account_hooks.Decision(
                "deny" if action == "view_agents" else "allow"
            ),
        )
    with _reader(db_session, user) as client:
        for route in ("", "/control", f"/{agent.id}", f"/{agent.id}/shared-sessions"):
            assert client.get(AGENTS + route).status_code == 403
    assert not any(spy.called for spy in projections.values())


def test_current_team_grants_and_account_veto(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    projections: dict[str, Mock],
) -> None:
    """Team changes, foreign rows and an independent session veto apply immediately."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    user = _member(db_session, test_user, "view_agents")
    role = _grant(db_session, test_user, "view_runtime_sessions", "view_cost")
    team = crud.crud_team.create(
        db_session, obj_in={"account_id": user.account_id, "name": "Readers"}
    )
    crud.crud_team_role.assign_role(db_session, team_id=team.id, role_id=role.id)
    crud.crud_team.add_member(db_session, team_id=team.id, user_id=user.id)
    agent = _agent(db_session, user)
    foreign = _agent(db_session, test_viewer_user)
    with _reader(db_session, user) as client:
        path = f"{AGENTS}/{agent.id}"
        assert client.get(f"{AGENTS}/{foreign.id}").status_code == 404
        assert client.get(AGENTS).json()["total"] == 1
        assert client.get(path).json()["sessions"][0]["estimated_cost"] == 12.34
        with monkeypatch.context() as veto:
            veto.setattr(
                account_hooks,
                "_authorizer",
                lambda ctx, action, resource: account_hooks.Decision(
                    "deny" if action == "view_runtime_sessions" else "allow"
                ),
            )
            assert client.get("/api/v1/runtime-sessions").status_code == 403
            data = client.get(path).json()
            assert data["sessions"] == [] and data["sessions_withheld"] is True
            assert data["aggregate"]["estimated_cost"] == 45.67
        crud.crud_team.remove_member(db_session, team_id=team.id, user_id=user.id)
        data = client.get(path).json()
        assert data["agent"]["cost_withheld"] and data["sessions_withheld"]
        assert data["aggregate"] is None and data["sessions"] == []
        assert client.get(f"{path}?include=bad").status_code == 422


def test_scoped_pages_and_peer_identity(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    projections: dict[str, Mock],
) -> None:
    """Keep peer identity while restricting work and count only visible agents."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    user = _member(
        db_session, test_user, "view_agents", "view_cost", "view_runtime_sessions"
    )
    crud.crud_account.update(
        db_session, db_obj=test_user.account, obj_in={"members_view_others_work": False}
    )
    own, hidden, peer = (
        _agent(db_session, user),
        _agent(db_session, test_user),
        _agent(db_session, test_user),
    )

    def authorize(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        refused = action == account_hooks.ACTION_RESOURCE_VIEW and str(
            resource["id"]
        ) == str(hidden.id)
        return account_hooks.Decision("deny" if refused else "allow")

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    from preloop.models.crud.resource_share import crud_resource_share

    shared = Mock(return_value=[{"id": "example"}])
    monkeypatch.setattr(crud_resource_share, "owner_agent_sessions", shared)
    with _reader(db_session, user) as client:
        for route in ("", "/control"):
            rows = {}
            for offset in range(2):
                result = client.get(
                    AGENTS + route, params={"limit": 1, "offset": offset}
                ).json()
                assert result["total"] == 2 and len(result["items"]) == 1
                row = result["items"][0]
                rows[row["id"]] = row
            assert rows[str(own.id)]["estimated_cost"] == 45.67
            assert rows[str(peer.id)]["estimated_cost"] is None
            assert rows[str(peer.id)]["cost_withheld"] is True
        assert client.get(f"{AGENTS}/{hidden.id}").status_code == 404
        detail = client.get(f"{AGENTS}/{peer.id}").json()
        assert detail["agent"]["id"] == str(peer.id)
        assert detail["agent"]["cost_withheld"] and detail["sessions_withheld"]
        assert detail["aggregate"] is None and detail["sessions"] == []
        assert client.get(f"{AGENTS}/{peer.id}/shared-sessions").json() == []
        shared.assert_not_called()
        assert not any(spy.called for spy in projections.values())
        assert (
            client.get(f"{AGENTS}/{own.id}/shared-sessions").json()
            == shared.return_value
        )
        assert (
            client.get(f"{AGENTS}/{own.id}").json()["sessions"][0]["estimated_cost"]
            == 12.34
        )


def test_summary_projection_is_non_mutating(projections: dict[str, Mock]) -> None:
    """Mask USD savings too, preserving a genuine zero and nonmonetary facts."""
    raw = projections["list_account_sessions"].return_value["items"][0]
    row = account.RuntimeSessionExplorerService._summary_row_to_schema(raw)
    row.optimization_potential_savings_tokens = 5
    row.optimization_potential_savings_usd = 7.65
    masked = row.with_cost_visibility(can_view_cost=False)
    assert masked.cost_withheld and not masked.cost_is_known
    assert (
        masked.estimated_cost is None
        and masked.optimization_potential_savings_usd is None
    )
    assert masked.optimization_potential_savings_tokens == 5
    assert masked.with_cost_visibility(can_view_cost=True).cost_withheld
    assert (
        row.estimated_cost == 12.34 and row.optimization_potential_savings_usd == 7.65
    )
    row.estimated_cost = 0
    assert row.with_cost_visibility(can_view_cost=True).estimated_cost == 0
    row.cost_is_known = False
    unknown = row.with_cost_visibility(can_view_cost=True)
    assert unknown.estimated_cost is None and not unknown.cost_withheld


def _session_usage(
    db: Session,
    agent: models.ManagedAgent,
    amount: float | None,
    *,
    source: models.ManagedAgent | None = None,
) -> str:
    """Create synthetic session and metering rows through CRUD alone."""
    session = crud.crud_runtime_session.create(
        db,
        obj_in={
            "account_id": agent.account_id,
            "session_source_type": agent.session_source_type,
            "session_source_id": f"{(source or agent).session_source_id}:{uuid4().hex}",
            "runtime_principal_type": agent.session_source_type,
            "runtime_principal_id": agent.session_source_id,
            "started_at": datetime.now(UTC).replace(tzinfo=None),
        },
    )
    crud.crud_api_usage.create(
        db,
        obj_in={
            "account_id": agent.account_id,
            "action_type": "model_gateway",
            "endpoint": "/v1/messages",
            "method": "POST",
            "duration": 0.1,
            "status_code": 200,
            "runtime_session_id": session.id,
            "runtime_principal_type": agent.session_source_type,
            "runtime_principal_id": agent.session_source_id,
            "total_tokens": 34,
            "estimated_cost": amount,
            "model_alias": "example",
        },
    )
    return str(session.id)


@pytest.mark.parametrize(("amount", "unpriced"), [(None, 1), (0.0, 0), (2.5, 0)])
def test_real_agent_price_coverage(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    amount: float | None,
    unpriced: int,
) -> None:
    """Compare agent, aggregate, model and session pricing with the live query."""
    from preloop.models.crud import managed_agent

    monkeypatch.setattr(managed_agent, "_stored_totals_ready", lambda db: False)
    monkeypatch.setattr(
        account.RuntimeSessionExplorerService, "schedule_missing_session_titles", Mock()
    )
    agent = _agent(db_session, test_user)
    _session_usage(db_session, agent, amount)
    with _reader(db_session, test_user) as client:
        data = client.get(f"{AGENTS}/{agent.id}").json()
        for row in (client.get(AGENTS).json()["items"][0], data["agent"]):
            assert row["estimated_cost"] == amount
            assert row["cost_unpriced_requests"] == unpriced
            assert not row["cost_withheld"]
        assert data["aggregate"]["estimated_cost"] == amount
        assert data["aggregate"]["unpriced_requests"] == unpriced
        assert data["usage_by_model"][0]["estimated_cost"] == amount
        assert data["usage_by_model"][0]["unpriced_request_count"] == unpriced
        session = data["sessions"][0]
        assert session["estimated_cost"] == amount
        assert session["cost_is_known"] is (amount is not None)
        assert not session["cost_withheld"]
        assert (
            client.get(f"{AGENTS}/{agent.id}?lightweight=true&include=").json()[
                "agent"
            ]["estimated_cost"]
            is None
        )


def test_own_session_scope_precedes_paging(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session attributed by source to another member cannot take a page slot."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    monkeypatch.setattr(
        account.RuntimeSessionExplorerService, "schedule_missing_session_titles", Mock()
    )
    user = _member(db_session, test_user, "view_agents", "view_runtime_sessions")
    crud.crud_account.update(
        db_session, db_obj=test_user.account, obj_in={"members_view_others_work": False}
    )
    mine, peer = _agent(db_session, user), _agent(db_session, test_user)
    own_session = _session_usage(db_session, mine, 2.5)
    other_session = _session_usage(db_session, mine, 4.2, source=peer)
    for session_id in (own_session, other_session):
        crud.crud_runtime_session_activity.create(
            db_session,
            obj_in={
                "account_id": user.account_id,
                "runtime_session_id": session_id,
                "server_name": "example",
                "tool_name": "example",
                "activity_type": "tool_call",
                "status": "success",
            },
        )
    with _reader(db_session, user) as client:
        path = f"{AGENTS}/{mine.id}?lightweight=true&include=sessions&session_limit=1"
        data = client.get(path).json()
        assert data["session_total"] == 1
        assert [row["id"] for row in data["sessions"]] == [own_session]
        assert data["sessions"][0]["estimated_cost"] is None
        assert client.get(path + "&session_offset=1").json()["sessions"] == []
        activity = client.get(
            f"{AGENTS}/{mine.id}?lightweight=true&include=activity"
        ).json()
        for key in ("activity_by_server", "activity_by_tool"):
            assert activity[key][0]["call_count"] == 1


def test_lightweight_refusal_is_not_an_identity_request(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    projections: dict[str, Mock],
) -> None:
    """A denied tab must not load other tabs, credentials or enrollments."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    user = _member(db_session, test_user, "view_agents")
    agent = _agent(db_session, user)
    for target in (
        crud.crud_managed_agent_credential,
        crud.crud_managed_agent_enrollment,
    ):
        monkeypatch.setattr(target, "list_for_agent", Mock(side_effect=AssertionError))
    with _reader(db_session, user) as client:
        for sections in ("aggregate", "usage_by_model", "sessions", "activity"):
            response = client.get(
                f"{AGENTS}/{agent.id}?lightweight=true&include={sections}"
            )
            assert response.status_code == 200
            data = response.json()
            assert data["sessions_withheld"] and data["agent"]["cost_withheld"]
            assert data["aggregate"] is data["session_total"] is None
            for key in (
                "usage_by_model",
                "activity_by_server",
                "activity_by_tool",
                "sessions",
                "devices",
                "credentials",
                "enrollments",
            ):
                assert data[key] == []
    assert not any(spy.called for spy in projections.values())


def test_public_agent_has_no_private_summary(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A public share stays in the closed recipient shape, even in the control list."""
    from preloop.models.crud.resource_share import crud_resource_share
    from preloop.schemas.resource_share import SharedResourceRead

    row = SharedResourceRead(
        id=uuid4(),
        resource_type="managed_agent",
        name="Example",
        owner_name="Example workspace",
        price={"example": 45.67},
        control_enabled=True,
    )
    monkeypatch.setattr(crud_resource_share, "public_read", Mock(return_value=row))
    monkeypatch.setattr(
        crud.crud_managed_agent,
        "list_for_account",
        Mock(return_value={"items": [row.model_dump(mode="json")], "total": 1}),
    )
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == "view_cost" else "allow"
        ),
    )
    with _reader(db_session, test_user) as client:
        for route in ("", "/control", f"/{row.id}"):
            response = client.get(AGENTS + route)
            assert response.status_code == 200
            data = response.json()
            shared = data["items"][0] if "items" in data else data
            assert shared == {**row.model_dump(mode="json"), "price": None}


@pytest.mark.parametrize("allowed", [False, True])
def test_agent_write_responses_and_events(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    allowed: bool,
) -> None:
    """Inert write results cannot grant spend or broadcast it to other readers."""
    # Load route decorators before installing the non-callable role sentinel.
    # This route is otherwise imported lazily only on a cold test shard.
    from preloop.api.endpoints import agent_control  # noqa: F401
    from preloop.services.managed_agent_identity import IdentityMutationCounts
    from preloop.services import managed_agent_onboarding_cleanup as cleanup

    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    user = _member(db_session, test_user, "view_agents", "manage_own_agents")
    if allowed:
        _grant(db_session, user, "view_cost")
    agent, duplicate = _agent(db_session, user), _agent(db_session, user)
    _session_usage(db_session, agent, 45.67)
    _session_usage(db_session, duplicate, 45.67)
    counts = IdentityMutationCounts(
        budget_policies_dropped=1,
        dropped_budget_policies=[{"kept_hard_limit_usd": 99.87}],
    )
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(account, "emit_account_event", emitted.append)
    monkeypatch.setattr(cleanup, "emit_account_event", emitted.append)
    monkeypatch.setattr(
        account, "rekey_managed_agent", Mock(return_value=(agent, counts))
    )
    monkeypatch.setattr(
        account, "merge_managed_agents", Mock(return_value=(agent, duplicate, counts))
    )
    monkeypatch.setattr(
        crud.crud_managed_agent, "create_custom_agent", Mock(return_value=agent)
    )
    monkeypatch.setattr(
        crud.crud_managed_agent, "update_operator_state", Mock(return_value=agent)
    )
    monkeypatch.setattr(crud.crud_audit_log, "log_action", Mock())
    monkeypatch.setattr(account.billing, "lock_account", Mock())
    monkeypatch.setattr(db_session, "commit", Mock())
    monkeypatch.setattr(
        crud.crud_runtime_session,
        "list_account_sessions",
        Mock(side_effect=AssertionError),
    )
    path = f"{AGENTS}/{agent.id}"
    with _reader(db_session, user) as client:
        created = client.post(AGENTS, json={"display_name": "Example"})
        patched = client.patch(path, json={"display_name": "Example"})
        rekey = client.post(path + "/rekey", json={"new_session_source_id": "updated"})
        merge = client.post(
            path + "/merge",
            json={"duplicate_agent_id": str(duplicate.id), "dry_run": True},
        )
        assert created.status_code == 201
        assert patched.status_code == rekey.status_code == merge.status_code == 200
        for row in (
            created.json(),
            patched.json(),
            rekey.json()["agent"],
            merge.json()["survivor"],
            merge.json()["duplicate"],
        ):
            assert row["estimated_cost"] == (45.67 if allowed else None)
            assert row["cost_withheld"] is not allowed
        for data in (rekey.json(), merge.json()):
            assert data["counts"]["budget_policies_dropped"] == 1
            assert data["counts"]["dropped_budget_policies"] == (
                counts.dropped_budget_policies if allowed else []
            )
    cleanup.emit_agent_decommissioned(
        db_session, account_id=user.account_id, agent_id=str(agent.id)
    )
    events = [
        event
        for event in emitted
        if event["topic"] == account.ACCOUNT_TOPIC_MANAGED_AGENTS
    ]
    assert {event["type"] for event in events} >= {
        "managed_agent_updated",
        "managed_agent_decommissioned",
    }
    for event in events:
        assert (
            not {"estimated_cost", "subscription_usage", "cost_unpriced_requests"}
            & event["payload"].keys()
        )


def test_stored_coverage_and_partial_prices(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stored and live coverage distinguish a missing price from a partial price."""
    from preloop.models.crud import managed_agent

    agent = _agent(db_session, test_user)
    _session_usage(db_session, agent, None)
    with _reader(db_session, test_user) as client:
        path = f"{AGENTS}/{agent.id}?include="
        monkeypatch.setattr(managed_agent, "_stored_totals_ready", lambda db: True)
        row = client.get(AGENTS).json()["items"][0]
        assert row["token_usage"]["total_tokens"] == 34
        assert row["estimated_cost"] is None
        assert row["cost_unpriced_requests"] == 1
        assert not row["cost_withheld"]
        _session_usage(db_session, agent, 1.25)
        data = client.get(path).json()
        assert data["aggregate"]["estimated_cost"] == 1.25
        assert data["aggregate"]["unpriced_requests"] == 1
        monkeypatch.setattr(managed_agent, "_stored_totals_ready", lambda db: False)
        data = client.get(path).json()
        assert data["agent"]["estimated_cost"] == 1.25
        assert data["agent"]["cost_unpriced_requests"] == 1
        assert data["aggregate"]["unpriced_requests"] == 1


def test_agent_list_retains_history_without_cost(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The legacy client checks request history on the ordinary list receipt."""
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    agent = _agent(db_session, test_viewer_user)
    _session_usage(db_session, agent, 2.5)
    _session_usage(db_session, agent, None)
    with _reader(db_session, test_viewer_user) as client:
        response = client.get(f"{AGENTS}?limit=100")
    assert response.status_code == 200
    (row,) = response.json()["items"]
    assert row["id"] == str(agent.id)
    assert row["total_requests"] == 2
    assert row["token_usage"]["total_tokens"] == 68
    assert row["estimated_cost"] is None
    assert row["cost_withheld"] is True
