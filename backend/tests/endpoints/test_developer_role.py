"""Developer role: own-agent management and visibility of other people's work.

The RBAC plugin is replaced by a stand-in with its decorator checks off,
which is the configuration where core resolves roles itself
(``ensure_permission_in_oss``) and applies the ownership rules. Roles are the
real seeded matrix from ``scripts/init_system_roles.py``.
"""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.ci import get_current_actor
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_flow,
    crud_flow_execution,
    crud_role,
    crud_user,
    crud_user_role,
    provider_subscription,
)
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.plugins import account_hooks
from preloop.services import member_scope
from preloop.utils import permissions

FINGERPRINT_OWN = "a" * 64
FINGERPRINT_OTHER = "b" * 64


def _seed_module() -> Any:
    path = Path(__file__).resolve().parents[3] / "scripts" / "init_system_roles.py"
    spec = importlib.util.spec_from_file_location("seed_roles_for_dev_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SEED = _seed_module()


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _identity_plugin(permission_name: str) -> Any:
    def decorate(func: Any) -> Any:
        return func

    return decorate


@pytest.fixture
def rbac(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Plugin installed, decorator checks off: core resolves roles itself."""
    monkeypatch.setenv("DISABLE_RBAC", "true")
    monkeypatch.setattr(settings, "disable_rbac", True)
    monkeypatch.setattr(permissions, "_plugin_require_permission", _identity_plugin)
    account_hooks.reset_account_hooks()
    yield
    account_hooks.reset_account_hooks()


class People:
    """The account's owner and members, by role."""

    def __init__(self, db: Session, owner: models.User) -> None:
        SEED.initialize_system_roles(db)
        self.db = db
        self.owner = owner
        account = crud_account.get(db, id=owner.account_id)
        crud_account.update(db, db_obj=account, obj_in={"primary_user_id": owner.id})
        self.dev = self._member("dev", "developer")
        self.other_dev = self._member("other-dev", "developer")
        self.admin = self._member("admin", "admin")
        self.analyst = self._member("analyst", "analyst")
        self.editor = self._member("editor", "editor")

    def _member(self, handle: str, role_name: str) -> models.User:
        user = crud_user.create(
            self.db,
            obj_in={
                "account_id": self.owner.account_id,
                "email": f"{handle}@example.com",
                "username": f"example-{handle}",
                "full_name": "Jane Doe",
                "is_active": True,
                "email_verified": True,
                "hashed_password": "unused",
                "user_source": "local",
            },
        )
        role = crud_role.get_by_name(self.db, name=role_name)
        assert role is not None, role_name
        crud_user_role.create(self.db, obj_in={"user_id": user.id, "role_id": role.id})
        self.db.flush()
        return user

    def agent(self, owner: models.User, name: str) -> models.ManagedAgent:
        row = models.ManagedAgent(
            account_id=owner.account_id,
            # A controllable kind, so the sessions-first list shows it too.
            session_source_type="claude_code",
            session_source_id=f"example-{uuid.uuid4().hex}",
            display_name=name,
            agent_kind="custom",
            owner_user_id=owner.id,
            lifecycle_state="active",
            lifecycle_updated_at=datetime.now(UTC),
            last_seen_at=datetime.now(UTC),
        )
        self.db.add(row)
        self.db.flush()
        return row

    def session_of(self, agent: models.ManagedAgent) -> models.RuntimeSession:
        row = models.RuntimeSession(
            account_id=agent.account_id,
            session_source_type=agent.session_source_type,
            session_source_id=agent.session_source_id,
            runtime_principal_type=agent.session_source_type,
            runtime_principal_id=agent.session_source_id,
            # Naive UTC, like the columns: an aware value would be shifted
            # by the connection's time zone and could land in the future.
            started_at=_utcnow() - timedelta(minutes=5),
            last_activity_at=_utcnow() - timedelta(minutes=1),
        )
        self.db.add(row)
        self.db.flush()
        self.db.add(
            models.RuntimeSessionActivity(
                account_id=agent.account_id,
                runtime_session_id=row.id,
                activity_type="user_prompt",
                summary="Example prompt",
                timestamp=_utcnow() - timedelta(minutes=1),
            )
        )
        self.db.flush()
        return row

    def execution_of(self, creator: models.User) -> models.FlowExecution:
        flow = crud_flow.create(
            self.db,
            flow_in=FlowCreate(
                name=f"Example flow {uuid.uuid4().hex[:6]}",
                trigger_event_source="github",
                trigger_event_types=["push"],
                prompt_template="Review",
                agent_type="openhands",
                agent_config={},
                account_id=creator.account_id,
            ),
            account_id=creator.account_id,
        )
        flow.created_by_user_id = creator.id
        self.db.flush()
        return crud_flow_execution.create(
            self.db, obj_in=FlowExecutionCreate(flow_id=flow.id, status="SUCCEEDED")
        )

    def set_visibility(self, value: bool) -> None:
        account = crud_account.get(self.db, id=self.owner.account_id)
        crud_account.update(
            self.db, db_obj=account, obj_in={"members_view_others_work": value}
        )


@pytest.fixture
def people(db_session: Session, test_user: models.User, rbac: None) -> People:
    return People(db_session, test_user)


@pytest.fixture
def as_user(app: Any, db_session: Session) -> Iterator[Any]:
    """Return a function that makes the client act as a given user."""

    def switch(user: models.User) -> None:
        user_id = user.id
        app.dependency_overrides[get_current_active_user] = lambda: crud_user.get(
            db_session, id=user_id
        )
        app.dependency_overrides[get_current_actor] = lambda: crud_user.get(
            db_session, id=user_id
        )

    yield switch


API = "/api/v1"


# --- Seeded role ---------------------------------------------------------


def test_developer_role_can_onboard_but_not_configure_the_account() -> None:
    granted = set(SEED.SYSTEM_ROLES["developer"]["permissions"])
    assert {"manage_own_agents", "report_discovery", "view_agents"} <= granted
    assert {"view_approvals", "view_runtime_sessions", "view_flows"} <= granted
    for withheld in (
        "manage_agents",
        "manage_account",
        "decide_approvals",
        "create_flows",
        "manage_policies",
        "manage_tools",
        "assign_roles",
        "invite_users",
        "view_others_work",
    ):
        assert withheld not in granted, withheld


def test_developer_can_compare_enrollment_seat(
    client: TestClient, people: People, as_user: Any
) -> None:
    """protects: developer seat comparison / fails_when: onboarding requires cost
    visibility or a viewer can inspect the seat / no_claim: live provider access.
    """
    db, account = people.db, people.dev.account_id
    row = crud_ai_model.create_with_account(
        db,
        account_id=account,
        obj_in={
            "name": "Enrollment model",
            "model_identifier": "sample",
            "provider_name": "anthropic",
            "credential_type": "oauth_anthropic_claude_code",
            "credential_payload": {"access": "fixture-grant"},
        },
    )
    key = row.credentials_secret_id
    provider_subscription.attach_login(
        db,
        account,
        key,
        provider_subscription.ProviderIdentity(
            "anthropic", "team", "member", "jane@example.com", "provider_profile"
        ),
    )
    viewer = people._member("enrollment-viewer", "viewer")
    db.commit()
    path = f"/api/v1/account/subscriptions/logins/{key}/identity"
    as_user(people.dev)
    assert "view_cost" not in SEED.SYSTEM_ROLES["developer"]["permissions"]
    response = client.get(path)
    assert response.status_code == 200
    assert response.json()["masked_email"] == "j***@example.com"
    as_user(viewer)
    assert client.get(path).status_code == 403


def test_every_role_that_manages_agents_also_manages_its_own() -> None:
    for name, role in SEED.SYSTEM_ROLES.items():
        if "manage_agents" in role["permissions"]:
            assert "manage_own_agents" in role["permissions"], name


def test_view_others_work_is_held_by_owner_admin_and_analyst_only() -> None:
    holders = {
        name
        for name, role in SEED.SYSTEM_ROLES.items()
        if "view_others_work" in role["permissions"]
    }
    assert holders == {"owner", "admin", "analyst"}


def test_scoped_parameters_match_the_decorator_table() -> None:
    assert set(member_scope.SCOPED_PATH_PARAMETERS) == set(
        permissions._SCOPED_PATH_PARAMETERS
    )


# --- Own agents ----------------------------------------------------------


def test_developer_onboards_an_agent_they_then_own(
    client: TestClient, people: People, as_user: Any, db_session: Session
) -> None:
    as_user(people.dev)
    response = client.post(f"{API}/agents", json={"display_name": "Example agent"})
    assert response.status_code == 201, response.text
    row = db_session.get(models.ManagedAgent, uuid.UUID(response.json()["id"]))
    assert row is not None and row.owner_user_id == people.dev.id

    tags = client.patch(f"{API}/agents/{row.id}", json={"tags": {"team": "example"}})
    assert tags.status_code == 200, tags.text
    credential = client.post(
        f"{API}/agents/{row.id}/credentials", json={"name": "Example credential"}
    )
    assert credential.status_code in (200, 201), credential.text


OTHER_AGENT_ROUTES = [
    ("PATCH", "/agents/{agent}", {"tags": {"team": "example"}}),
    ("PATCH", "/agents/{agent}", {"lifecycle_action": "suspend"}),
    ("DELETE", "/agents/{agent}", None),
    ("POST", "/agents/{agent}/credentials", {"name": "Example credential"}),
    ("DELETE", "/agents/{agent}/credentials/{other}", None),
    ("POST", "/agents/{agent}/enrollments", {"enrollment_type": "manual"}),
    ("POST", "/agents/{agent}/enrollments/{other}/validate", {}),
    ("POST", "/agents/{agent}/enrollments/{other}/restore", {}),
    ("POST", "/agents/{agent}/enrollments/{other}/cancel", {}),
    ("POST", "/agents/{agent}/onboarding-rollback", {}),
    ("POST", "/agents/{agent}/rekey", {"new_session_source_id": "example-x"}),
    ("PUT", "/agents/{agent}/model-bindings", {"bindings": []}),
    ("PUT", "/agents/{agent}/governance", {}),
]


@pytest.mark.parametrize(("method", "path", "body"), OTHER_AGENT_ROUTES)
def test_developer_cannot_act_on_another_members_agent(
    client: TestClient,
    people: People,
    as_user: Any,
    method: str,
    path: str,
    body: Any,
) -> None:
    theirs = people.agent(people.other_dev, "Their agent")
    as_user(people.dev)
    url = API + path.format(agent=theirs.id, other=uuid.uuid4())
    response = client.request(method, url, json=body)
    assert response.status_code == 403, response.text
    assert "own" in response.json()["detail"]


def test_developer_cannot_merge_another_members_agent_into_theirs(
    client: TestClient, people: People, as_user: Any
) -> None:
    mine = people.agent(people.dev, "My agent")
    theirs = people.agent(people.other_dev, "Their agent")
    as_user(people.dev)
    response = client.post(
        f"{API}/agents/{mine.id}/merge",
        json={"duplicate_agent_id": str(theirs.id), "dry_run": True},
    )
    assert response.status_code == 403, response.text


def test_developer_cannot_reassign_or_claim_an_agent(
    client: TestClient, people: People, as_user: Any
) -> None:
    mine = people.agent(people.dev, "My agent")
    as_user(people.dev)
    give = client.patch(
        f"{API}/agents/{mine.id}", json={"owner_user_id": str(people.other_dev.id)}
    )
    assert give.status_code == 403, give.text
    theirs = people.agent(people.other_dev, "Their agent")
    claim = client.patch(
        f"{API}/agents/{theirs.id}", json={"owner_user_id": str(people.dev.id)}
    )
    assert claim.status_code == 403, claim.text


@pytest.mark.parametrize("role", ["admin", "editor"])
def test_members_who_manage_all_agents_still_do(
    client: TestClient, people: People, as_user: Any, role: str
) -> None:
    theirs = people.agent(people.other_dev, "Their agent")
    as_user(getattr(people, role))
    response = client.patch(
        f"{API}/agents/{theirs.id}", json={"tags": {"team": "example"}}
    )
    assert response.status_code == 200, response.text


ACCOUNT_WIDE_ROUTES = [
    ("PUT", "/account/member-visibility", {"members_view_others_work": False}),
    (
        "POST",
        "/agents/extension-approvals/bulk",
        {
            "extensions": [
                {
                    "agent_kind": "claude_code",
                    "extension_kind": "mcp_server",
                    "extension_id": "example",
                }
            ],
            "approval_state": "approved",
        },
    ),
    ("PUT", "/agents/extension-policy/claude_code", {}),
    ("PUT", "/agents/agent-approvals/claude_code", {"approval_state": "approved"}),
    ("POST", "/agents/enrollment/authorities", {"apps": ["claude_code"]}),
    ("PATCH", "/account/details", {"organization_name": "Example"}),
    (
        "POST",
        "/flows",
        {
            "name": "Example flow",
            "trigger_event_source": "github",
            "trigger_event_types": ["push"],
            "prompt_template": "Review",
            "agent_type": "openhands",
            "agent_config": {},
        },
    ),
]


@pytest.mark.parametrize(("method", "path", "body"), ACCOUNT_WIDE_ROUTES)
def test_developer_cannot_change_account_wide_configuration(
    client: TestClient,
    people: People,
    as_user: Any,
    method: str,
    path: str,
    body: Any,
) -> None:
    as_user(people.dev)
    response = client.request(method, API + path, json=body, headers={"If-Match": "0"})
    # Valid bodies, so a 422 cannot stand in for the missing permission.
    assert response.status_code == 403, response.text


def test_developer_reads_extension_decisions(
    client: TestClient, people: People, as_user: Any
) -> None:
    as_user(people.dev)
    response = client.get(f"{API}/agents/extension-decisions")
    assert response.status_code == 200, response.text


# --- Devices and discovery candidates -------------------------------------


def _device(db: Session, people: People, fingerprint: str, user: models.User) -> None:
    db.add(
        models.DiscoveryDevice(
            account_id=people.owner.account_id,
            workstation_fingerprint=fingerprint,
            hostname="example-host",
            reported_by_user_id=user.id,
            reported_at=datetime.now(UTC),
        )
    )
    db.flush()


def test_developer_labels_only_devices_they_report_from(
    client: TestClient, people: People, as_user: Any, db_session: Session
) -> None:
    _device(db_session, people, FINGERPRINT_OWN, people.dev)
    _device(db_session, people, FINGERPRINT_OTHER, people.other_dev)
    as_user(people.dev)
    own = client.put(
        f"{API}/agents/discovery-devices/{FINGERPRINT_OWN}/label",
        json={"label": "My laptop"},
    )
    assert own.status_code == 200, own.text
    other = client.put(
        f"{API}/agents/discovery-devices/{FINGERPRINT_OTHER}/label",
        json={"label": "Not mine"},
    )
    assert other.status_code == 403, other.text


def test_developer_cannot_ignore_a_candidate_on_another_members_device(
    client: TestClient, people: People, as_user: Any, db_session: Session
) -> None:
    _device(db_session, people, FINGERPRINT_OTHER, people.other_dev)
    now = datetime.now(UTC)
    candidate = models.DiscoveredAgentCandidate(
        account_id=people.owner.account_id,
        workstation_fingerprint=FINGERPRINT_OTHER,
        agent_kind="claude_code",
        config_path_hash="c" * 64,
        status="new",
        first_seen_at=now,
        last_seen_at=now,
    )
    db_session.add(candidate)
    db_session.flush()
    as_user(people.dev)
    response = client.patch(
        f"{API}/agents/discovery-candidates/{candidate.id}",
        json={"status": "ignored"},
    )
    assert response.status_code == 403, response.text


# --- Visibility of other people's work --------------------------------------


def _ids(rows: list[dict[str, Any]]) -> set[str]:
    return {str(row["id"]) for row in rows}


@pytest.mark.parametrize("scoped", [False, True])
def test_execution_usage_requires_cost_access(
    client: TestClient, people: People, as_user: Any, scoped: bool
) -> None:
    """Check both list routes and the same resume chain on the detail page."""
    from unittest.mock import patch

    from preloop.services import work_selection
    from tests.endpoints.test_flow_execution_totals import _gateway_row

    root = people.execution_of(people.dev)
    repair = crud_flow_execution.create(
        people.db,
        FlowExecutionCreate(
            flow_id=root.flow_id,
            status="SUCCEEDED",
            trigger_event_details={"_resume": {"resume_root": str(root.id)}},
        ),
    )
    _gateway_row(people.db, people.dev, root.id, 0.0, flow_id=root.flow_id)
    _gateway_row(people.db, people.dev, repair.id, 0.04, flow_id=root.flow_id)
    _gateway_row(people.db, people.dev, repair.id, None, flow_id=root.flow_id)
    path = f"{API}/flows/executions"
    params = {"flow_id": str(root.flow_id)} if scoped else {}
    for user in (people.dev, people.admin):
        as_user(user)
        with (
            patch.object(
                work_selection,
                "holds_permission",
                wraps=work_selection.holds_permission,
            ) as check,
            patch.object(
                crud_flow_execution,
                "get_resume_chain_cost_totals",
                wraps=crud_flow_execution.get_resume_chain_cost_totals,
            ) as totals,
        ):
            response = client.get(path, params=params)
        assert response.status_code == 200
        assert response.headers["X-Total-Count"] == "2"
        rows = {item["id"]: item for item in response.json()}
        assert [c.args[2] for c in check.call_args_list].count("view_cost") == 1
        assert totals.call_count == (0 if user is people.dev else 1)
        detail = client.get(f"{path}/{repair.id}").json()
        original = rows[str(root.id)]
        resumed = rows[str(repair.id)]
        assert detail["resume_of"] == resumed["resume_of"] == str(root.id)
        assert detail["continuation_navigation"]["original_execution_id"] == str(
            root.id
        )
        if user is people.dev:
            for row in (original, resumed, detail):
                assert row["estimated_cost"] is row["cost_priced_at"] is None
                assert row["total_tokens"] is row["token_usage"] is None
                assert row["resume_totals"] is None
                assert not row.get("cost_is_partial")
        else:
            assert original["estimated_cost"] == 0
            assert resumed["cost_is_partial"] is True
            for row in (resumed, detail):
                assert row["estimated_cost"] == 0.04
                assert row["cost_priced_at"] is not None
                assert row["total_tokens"] == row["token_usage"]["total_tokens"] == 30
                assert row["resume_totals"] == {
                    "estimated_cost": 0.04,
                    "total_tokens": 45,
                }


def test_with_the_switch_on_members_see_everyones_work(
    client: TestClient, people: People, as_user: Any
) -> None:
    theirs = people.execution_of(people.other_dev)
    session = people.session_of(people.agent(people.other_dev, "Their agent"))
    as_user(people.dev)
    listed = client.get(f"{API}/flows/executions")
    assert str(theirs.id) in _ids(listed.json())
    assert client.get(f"{API}/flows/executions/{theirs.id}").status_code == 200
    sessions = client.get(f"{API}/runtime-sessions").json()["items"]
    assert str(session.id) in _ids(sessions)
    assert client.get(f"{API}/runtime-sessions/{session.id}").status_code == 200


def test_with_the_switch_off_a_developer_sees_only_their_own_work(
    client: TestClient, people: People, as_user: Any
) -> None:
    mine = people.execution_of(people.dev)
    theirs = people.execution_of(people.other_dev)
    my_session = people.session_of(people.agent(people.dev, "My agent"))
    their_session = people.session_of(people.agent(people.other_dev, "Their agent"))
    people.set_visibility(False)
    as_user(people.dev)

    listed = client.get(f"{API}/flows/executions")
    assert listed.status_code == 200, listed.text
    assert _ids(listed.json()) == {str(mine.id)}
    assert listed.headers["X-Total-Count"] == "1"
    assert client.get(f"{API}/flows/executions/{mine.id}").status_code == 200
    for suffix in ("", "/logs"):
        hidden = client.get(f"{API}/flows/executions/{theirs.id}{suffix}")
        assert hidden.status_code == 404, (suffix, hidden.text)

    sessions = client.get(f"{API}/runtime-sessions").json()["items"]
    assert _ids(sessions) == {str(my_session.id)}
    asked_for_theirs = client.get(
        f"{API}/runtime-sessions", params={"owner_user_id": str(people.other_dev.id)}
    ).json()["items"]
    assert str(their_session.id) not in _ids(asked_for_theirs)
    assert client.get(f"{API}/runtime-sessions/{my_session.id}").status_code == 200
    for suffix in ("", "/interactions", "/activity"):
        hidden = client.get(f"{API}/runtime-sessions/{their_session.id}{suffix}")
        assert hidden.status_code == 404, (suffix, hidden.text)

    agent_sessions = client.get(f"{API}/agent-sessions").json()["items"]
    assert {row["runtime_session_id"] for row in agent_sessions} == {str(my_session.id)}


@pytest.mark.parametrize("viewer", ["owner", "admin", "analyst"])
def test_with_the_switch_off_owners_admins_and_analysts_see_everything(
    client: TestClient, people: People, as_user: Any, viewer: str
) -> None:
    theirs = people.execution_of(people.other_dev)
    their_session = people.session_of(people.agent(people.other_dev, "Their agent"))
    people.set_visibility(False)
    as_user(getattr(people, viewer))
    assert str(theirs.id) in _ids(client.get(f"{API}/flows/executions").json())
    assert client.get(f"{API}/flows/executions/{theirs.id}").status_code == 200
    sessions = client.get(f"{API}/runtime-sessions").json()["items"]
    assert str(their_session.id) in _ids(sessions)
    assert client.get(f"{API}/runtime-sessions/{their_session.id}").status_code == 200


def test_editors_follow_the_switch_like_any_member(
    client: TestClient, people: People, as_user: Any
) -> None:
    theirs = people.execution_of(people.other_dev)
    people.set_visibility(False)
    as_user(people.editor)
    assert client.get(f"{API}/flows/executions/{theirs.id}").status_code == 404


def test_member_visibility_setting_is_readable_and_owner_writable(
    client: TestClient, people: People, as_user: Any, db_session: Session
) -> None:
    as_user(people.dev)
    read = client.get(f"{API}/account/member-visibility")
    assert read.status_code == 200, read.text
    assert read.json() == {
        "members_view_others_work": True,
        "caller_views_others_work": True,
    }
    refused = client.put(
        f"{API}/account/member-visibility", json={"members_view_others_work": False}
    )
    assert refused.status_code == 403, refused.text

    as_user(people.owner)
    changed = client.put(
        f"{API}/account/member-visibility", json={"members_view_others_work": False}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["members_view_others_work"] is False

    as_user(people.dev)
    assert client.get(f"{API}/account/member-visibility").json() == {
        "members_view_others_work": False,
        "caller_views_others_work": False,
    }


def test_core_without_rbac_keeps_every_member_unrestricted(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    account = crud_account.get(db_session, id=test_user.account_id)
    crud_account.update(
        db_session, db_obj=account, obj_in={"members_view_others_work": False}
    )
    assert member_scope.can_view_others_work(db_session, test_user)
    assert member_scope.can_manage_any_agent(db_session, test_user)


def test_with_the_switch_off_session_search_drops_other_members_sessions(
    client: TestClient, people: People, as_user: Any
) -> None:
    my_session = people.session_of(people.agent(people.dev, "Shared name"))
    their_session = people.session_of(people.agent(people.other_dev, "Shared name"))
    people.set_visibility(False)
    as_user(people.dev)

    identity = client.post(f"{API}/runtime-sessions", json={"query": "example"})
    assert identity.status_code == 200, identity.text
    assert str(their_session.id) not in _ids(identity.json()["items"])

    found = client.post(
        f"{API}/runtime-sessions/find",
        json={"session_ids": [str(my_session.id), str(their_session.id)]},
    )
    assert found.status_code == 200, found.text
    assert _ids(found.json()["items"]) == {str(my_session.id)}

    similar = client.get(f"{API}/runtime-sessions/{their_session.id}/similar")
    assert similar.status_code == 404, similar.text


def test_visible_session_ids_keeps_only_the_callers_sessions(
    people: People, db_session: Session
) -> None:
    mine = people.session_of(people.agent(people.dev, "My agent"))
    theirs = people.session_of(people.agent(people.other_dev, "Their agent"))
    people.set_visibility(False)
    visible = member_scope.visible_session_ids(
        db_session, people.dev, [mine.id, theirs.id]
    )
    assert visible == {str(mine.id)}
    people.set_visibility(True)
    assert member_scope.visible_session_ids(db_session, people.dev, [theirs.id]) is None


# --- Session reads outside the decorated REST routes ---------------------


def test_with_the_switch_off_the_session_tree_and_stop_hide_other_members(
    people: People, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    from preloop.api.endpoints import session_supervision

    mine = people.session_of(people.agent(people.dev, "My agent"))
    theirs = people.session_of(people.agent(people.other_dev, "Their agent"))
    people.set_visibility(False)

    def not_a_runtime(_db: Session, _token: str) -> None:
        raise HTTPException(401, "not a runtime credential")

    monkeypatch.setattr(
        session_supervision, "resolve_permission_identity_in_session", not_a_runtime
    )
    monkeypatch.setattr(
        session_supervision, "get_current_user", lambda **_kwargs: people.dev
    )
    for permission in ("view_runtime_sessions", "manage_runtime_sessions"):
        if permission == "manage_runtime_sessions":
            # Developers cannot stop sessions at all; give this caller a role
            # that can, so the visibility rule is what refuses them.
            monkeypatch.setattr(
                session_supervision, "user_holds_permission", lambda *_a: True
            )
        account_id, caller, user = session_supervision._session_access(
            db_session, None, "token", permission, mine.id
        )
        assert (account_id, caller) == (str(people.dev.account_id), None)
        assert user is people.dev
        with pytest.raises(HTTPException) as hidden:
            session_supervision._session_access(
                db_session, None, "token", permission, theirs.id
            )
        assert hidden.value.status_code == 404


def test_with_the_switch_off_session_artifacts_hide_other_members(
    people: People, db_session: Session
) -> None:
    from fastapi import HTTPException

    from preloop.api.endpoints import runtime_session_artifacts

    mine = people.session_of(people.agent(people.dev, "My agent"))
    theirs = people.session_of(people.agent(people.other_dev, "Their agent"))
    people.set_visibility(False)
    check = runtime_session_artifacts._require_view_runtime_sessions
    check(current_user=people.dev, db=db_session, runtime_session_id=mine.id)
    with pytest.raises(HTTPException) as hidden:
        check(current_user=people.dev, db=db_session, runtime_session_id=theirs.id)
    assert hidden.value.status_code == 404
    people.set_visibility(True)
    check(current_user=people.dev, db=db_session, runtime_session_id=theirs.id)


def test_with_the_switch_off_artifact_search_drops_other_members(
    people: People, db_session: Session
) -> None:
    from types import SimpleNamespace

    mine = people.session_of(people.agent(people.dev, "My agent"))
    theirs = people.session_of(people.agent(people.other_dev, "Their agent"))
    people.set_visibility(False)

    def item(session: models.RuntimeSession, site: str) -> Any:
        return SimpleNamespace(
            runtime_session_id=str(session.id), kind="screenshot", labels={"site": site}
        )

    response = SimpleNamespace(
        items=[item(mine, "example.com"), item(theirs, "example.org")],
        facets=SimpleNamespace(
            kind={"screenshot": 2}, site={"example.com": 1, "example.org": 1}
        ),
        facets_truncated=False,
    )
    member_scope.restrict_artifact_search(db_session, people.dev, response)
    assert [row.runtime_session_id for row in response.items] == [str(mine.id)]
    # Counts over the whole account would disclose the other member's work.
    assert response.facets.kind == {"screenshot": 1}
    assert response.facets.site == {"example.com": 1}
    assert response.facets_truncated is True


def test_with_the_switch_off_search_is_narrowed_in_the_query(
    people: People, db_session: Session
) -> None:
    """Narrowing the query, not the page, keeps total and paging honest."""
    from preloop.schemas.session_search import SessionSearchRequest

    mine = people.agent(people.dev, "My agent")
    theirs = people.agent(people.other_dev, "Their agent")
    people.set_visibility(False)
    own = {
        (mine.session_source_type, mine.session_source_id),
        ("managed_agent", str(mine.id)),
    }

    request = SessionSearchRequest.model_validate({"query": "example"})
    member_scope.scope_search_request(db_session, people.dev, request)
    assert set(request.filters.session_principals or []) == own

    # A principal filter the caller set is intersected, never widened.
    asked = SessionSearchRequest.model_validate(
        {
            "query": "example",
            "filters": {
                "session_principals": [
                    [theirs.session_source_type, theirs.session_source_id],
                    ["managed_agent", str(mine.id)],
                ]
            },
        }
    )
    member_scope.scope_search_request(db_session, people.dev, asked)
    assert asked.filters.session_principals == [("managed_agent", str(mine.id))]

    # Owning no agents searches nothing rather than everything.
    nobody = SessionSearchRequest.model_validate({"query": "example"})
    member_scope.scope_search_request(db_session, people.editor, nobody)
    assert nobody.filters.session_principals == []

    people.set_visibility(True)
    open_request = SessionSearchRequest.model_validate({"query": "example"})
    member_scope.scope_search_request(db_session, people.dev, open_request)
    assert open_request.filters.session_principals is None


def test_the_backstop_keeps_the_search_total(
    people: People, db_session: Session
) -> None:
    from types import SimpleNamespace

    mine = people.session_of(people.agent(people.dev, "My agent"))
    theirs = people.session_of(people.agent(people.other_dev, "Their agent"))
    people.set_visibility(False)
    response = SimpleNamespace(
        results=[
            SimpleNamespace(runtime_session_id=mine.id),
            SimpleNamespace(runtime_session_id=theirs.id),
        ],
        total=40,
    )
    member_scope.restrict_search_results(db_session, people.dev, response)
    assert [row.runtime_session_id for row in response.results] == [mine.id]
    # The narrowed query's total stands: rewriting it to the page length
    # made offset-paging clients stop after the first page.
    assert response.total == 40


def test_search_and_saved_search_runs_narrow_before_searching(
    client: TestClient,
    people: People,
    as_user: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import inspect

    from preloop.api.endpoints import session_saved_searches, session_search

    mine = people.agent(people.dev, "My agent")
    people.set_visibility(False)
    seen: list[Any] = []

    def fake_search(_db: Session, *, request: Any, **_kwargs: Any) -> Any:
        seen.append(request.filters.session_principals)
        raise RuntimeError("stop after capturing the request")

    monkeypatch.setattr(
        session_search.session_search_audit, "audited_search", fake_search
    )
    as_user(people.dev)
    with pytest.raises(RuntimeError):
        client.post(f"{API}/runtime-sessions/search", json={"query": "example"})
    assert ("managed_agent", str(mine.id)) in set(seen[0])

    source = inspect.getsource(session_saved_searches._run)
    assert "visible_principals=own_session_principals(db, user)" in source


def test_with_the_switch_off_a_member_cannot_follow_another_members_run(
    people: People, db_session: Session
) -> None:
    from preloop.api.endpoints.websockets import _execution_hidden

    mine = people.execution_of(people.dev)
    theirs = people.execution_of(people.other_dev)
    people.set_visibility(False)
    assert _execution_hidden(db_session, people.dev, mine.id) is False
    assert _execution_hidden(db_session, people.dev, theirs.id) is True
    assert _execution_hidden(db_session, people.admin, theirs.id) is False
    people.set_visibility(True)
    assert _execution_hidden(db_session, people.dev, theirs.id) is False


def test_with_the_switch_off_a_member_cannot_attach_to_another_members_session(
    people: People, db_session: Session
) -> None:
    from preloop.api.endpoints.websockets import _authorize_session_attach

    mine = people.session_of(people.agent(people.dev, "My agent"))
    theirs = people.session_of(people.agent(people.other_dev, "Their agent"))
    their_run = people.execution_of(people.other_dev)
    people.set_visibility(False)

    allowed = _authorize_session_attach(
        db_session, user=people.dev, runtime_session_id=str(mine.id), execution_id=None
    )
    assert "error" not in allowed, allowed
    refused = _authorize_session_attach(
        db_session,
        user=people.dev,
        runtime_session_id=str(theirs.id),
        execution_id=None,
    )
    assert refused["error"] == 404
    with_their_run = _authorize_session_attach(
        db_session,
        user=people.dev,
        runtime_session_id=str(mine.id),
        execution_id=str(their_run.id),
    )
    assert with_their_run["error"] == 404


def test_session_owners_resolve_in_a_bounded_number_of_queries(
    people: People, db_session: Session
) -> None:
    from sqlalchemy import event

    from preloop.models.crud import crud_runtime_session

    agent = people.agent(people.dev, "My agent")
    sessions = []
    for index in range(12):
        # One agent, many sessions: each source id carries its own suffix.
        row = models.RuntimeSession(
            account_id=agent.account_id,
            session_source_type=agent.session_source_type,
            session_source_id=f"{agent.session_source_id}:{index}",
            started_at=_utcnow() - timedelta(minutes=5),
        )
        db_session.add(row)
        sessions.append(row)
    db_session.flush()
    statements: list[str] = []

    def count(*_args: Any) -> None:
        statements.append("x")

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        owners = crud_runtime_session.owner_user_ids_for(
            db_session,
            account_id=people.dev.account_id,
            session_ids=[row.id for row in sessions],
        )
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert set(owners.values()) == {people.dev.id}
    # One read for the sessions, a couple for their one agent: not per row.
    assert len(statements) <= 4, len(statements)


def test_restricted_delete_preserves_rules(people: People, db_session: Session) -> None:
    """An owner cannot erase attached rules through a cascading delete."""
    from fastapi import HTTPException

    from preloop.models import schemas
    from preloop.models.crud import (
        crud_mcp_server,
        crud_tool_access_rule,
        crud_tool_configuration,
    )

    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": people.dev.account_id,
            "owner_user_id": people.dev.id,
            "name": "Example",
            "url": "https://example.com/mcp",
        },
    )
    member_scope.ensure_rules_preserved(db_session, people.dev, server_id=server.id)
    config = crud_tool_configuration.create(
        db_session,
        config_in=schemas.ToolConfigurationCreate(
            account_id=str(people.dev.account_id),
            tool_name="example",
            tool_source="mcp",
            mcp_server_id=str(server.id),
        ),
    )
    crud_tool_access_rule.create(
        db_session,
        obj_in={
            "account_id": people.dev.account_id,
            "tool_configuration_id": config.id,
            "action": "deny",
            "condition_expression": "true",
            "priority": 0,
        },
    )
    with pytest.raises(HTTPException) as exc:
        member_scope.ensure_rules_preserved(db_session, people.dev, server_id=server.id)
    assert exc.value.status_code == 409
    member_scope.ensure_rules_preserved(db_session, people.admin, server_id=server.id)


def test_onboarding_rollback_preserves_agent_rules(
    client: TestClient, people: People, as_user: Any
) -> None:
    """A rollback cannot remove an agent's rules using a caller-supplied flag."""
    from preloop.models import schemas
    from preloop.models.crud import crud_tool_access_rule, crud_tool_configuration

    agent = people.agent(people.dev, "New agent")
    config = crud_tool_configuration.create(
        people.db,
        config_in=schemas.ToolConfigurationCreate(
            account_id=str(agent.account_id),
            tool_name="Bash",
            tool_source="agent",
            managed_agent_id=str(agent.id),
        ),
    )
    crud_tool_access_rule.create(
        people.db,
        obj_in={
            "account_id": agent.account_id,
            "tool_configuration_id": config.id,
            "action": "deny",
            "condition_expression": "true",
            "priority": 0,
        },
    )
    as_user(people.dev)
    result = client.post(
        f"{API}/agents/{agent.id}/onboarding-rollback",
        json={"created_resources": {"agent_created": True}},
    )
    assert result.status_code == 409, result.text
    assert crud_tool_configuration.has_dependent_rules(
        people.db, account_id=agent.account_id, agent_id=agent.id
    )


def _grant_custom(people: People, *grants: str) -> None:
    """Give both developers the same additional account role."""
    from preloop.models.crud import crud_permission

    role = crud_role.create(
        people.db, obj_in={"account_id": people.dev.account_id, "name": "Custom"}
    )
    for name in grants:
        permission = crud_permission.get_by_name(people.db, name=name)
        assert permission is not None
        crud_role.assign_permission(
            people.db, role_id=role.id, permission_id=permission.id
        )
    for user in (people.dev, people.other_dev):
        crud_user_role.assign_role(people.db, user_id=user.id, role_id=role.id)


def test_fallback_server_actions(
    client: TestClient, people: People, as_user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scoped grants allow editing, scanning and connecting only the creator's server."""
    from unittest.mock import AsyncMock

    from preloop.api.endpoints import mcp_servers
    from preloop.models.crud import crud_mcp_server

    _grant_custom(people, "manage_own_mcp_servers", "create_mcp_servers")
    monkeypatch.setattr(
        mcp_servers, "scan_mcp_server_tools", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(mcp_servers, "mint_authorize_token", lambda *_: {})
    server = crud_mcp_server.create(
        people.db,
        obj_in={
            "account_id": people.dev.account_id,
            "owner_user_id": people.dev.id,
            "name": "Test",
            "url": "https://example.com/mcp",
            "auth_type": "none",
        },
    )
    path = f"{API}/mcp-servers/{server.id}"
    as_user(people.other_dev)
    assert client.put(path, json={"name": "Changed"}).status_code == 403
    for action in ("scan", "oauth/authorize-token", "oauth/disconnect"):
        assert client.post(f"{path}/{action}").status_code == 403
    assert client.delete(path).status_code == 403
    orphan = crud_mcp_server.create(
        people.db,
        obj_in={
            "account_id": people.dev.account_id,
            "name": "Unowned",
            "url": "https://example.com/unowned",
            "auth_type": "none",
        },
    )
    as_user(people.dev)
    orphan_path = f"{API}/mcp-servers/{orphan.id}"
    assert client.put(orphan_path, json={"name": "Claim"}).status_code == 403
    assert client.post(f"{orphan_path}/scan").status_code == 403
    assert client.delete(orphan_path).status_code == 403
    assert (
        client.put(
            path,
            json={
                "connection_mode": "per_member",
                "auth_type": "oauth",
                "agent_key_header": "X-Service",
            },
        ).status_code
        == 403
    )
    assert client.put(path, json={"name": "Changed"}).is_success
    assert client.post(f"{path}/scan").is_success
    assert client.post(f"{path}/oauth/authorize-token").is_success
    assert client.delete(path).is_success


def test_fallback_tool_manager_requires_policy_access(
    client: TestClient, people: People, as_user: Any
) -> None:
    """Tool management alone must never authorize a direct rule change."""
    from preloop.models import schemas
    from preloop.models.crud import crud_tool_configuration

    _grant_custom(people, "manage_tools")
    as_user(people.dev)
    config = crud_tool_configuration.create(
        people.db,
        config_in=schemas.ToolConfigurationCreate(
            account_id=str(people.dev.account_id),
            tool_name="search_audit_log",
        ),
    )
    path = f"{API}/tool-configurations/{config.id}/access-rules"
    result = client.post(path, json={"action": "deny", "condition_expression": "true"})
    assert result.status_code == 403, result.text
    assert "manage_policies" in result.json()["detail"]
