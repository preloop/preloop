"""Private servers for agents a member onboarded from their own sign-in."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import fastapi
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_managed_agent,
    crud_managed_agent_credential,
    crud_mcp_server,
    crud_mcp_tool,
    server_access,
)
from tests.models.crud.test_runner_share import _runner, _user
from tests.permission_helpers import grant_permission

PERMISSIONS = ("view_managed_agents", "manage_own_agents", "view_mcp_servers")


class World:
    """Two members, their administrator and one private server each way."""

    def __init__(
        self, db: Session, app: fastapi.FastAPI, client: TestClient, owner: models.User
    ) -> None:
        self.db, self.app, self.client, self.owner = db, app, client, owner
        account = crud_account.get(db, id=owner.account_id)
        assert account
        account.member_private_servers = True
        self.other = _user(db, owner.account_id, "Jane Doe")
        for user in (owner, self.other):
            for name in PERMISSIONS:
                grant_permission(db, user, name)
        self.server = self.add_server("Private notes", "private")
        self.sign_in(owner)

    def add_server(self, name: str, prefix: str, **values: Any) -> models.MCPServer:
        """Register a server with one tool that only the owner can use."""
        server = crud_mcp_server.create(
            self.db,
            obj_in=dict(
                name=name,
                url="https://example.com/mcp",
                owner_user_id=self.owner.id,
                account_id=self.owner.account_id,
                only_me=True,
                tool_prefix=prefix,
                transport="http-streaming",
                auth_type="none",
                status="active",
            )
            | values,
        )
        crud_mcp_tool.replace_inventory(
            self.db,
            server_id=server.id,
            tools=[
                dict(
                    name="read",
                    input_schema={"type": "object"},
                    discovered_at="2026-01-01",
                )
            ],
        )
        return server

    def sign_in(self, user: models.User, how: str | None = "cli") -> None:
        """Answer requests as this member, the way authentication marks them."""
        from preloop.api.auth.jwt import get_current_active_user

        def current() -> models.User:
            row = self.db.get(models.User, user.id)
            assert row
            auth = vars(row)
            for name in [item for item in auth if item.startswith("_auth_")]:
                auth.pop(name)
            if how == "key":
                auth["_auth_api_key"] = SimpleNamespace(id=uuid4(), scopes=[])
            elif how:
                auth["_auth_session_digest"] = "synthetic"
                auth["_auth_cli_session"] = how == "cli"
                auth["_auth_impersonated"] = how == "impersonated"
                auth["_auth_bound_channel_action"] = how == "channel"
            return row

        self.app.dependency_overrides[get_current_active_user] = current

    def onboard(self, kind: str = "claude_code", *, source: str | None = None) -> str:
        """Make the two calls of ``preloop agents onboard`` and return the agent."""
        response = self.client.post(
            "/api/v1/auth/runtime-sessions/token",
            json=dict(
                session_source_type=kind,
                session_source_id=source or uuid4().hex,
                runtime_principal_name="Test agent",
            ),
        )
        assert response.status_code == 201, response.text
        session = self.db.get(
            models.RuntimeSession, UUID(response.json()["runtime_session_id"])
        )
        assert session
        agent = crud_managed_agent.get_by_source(
            self.db,
            account_id=str(self.owner.account_id),
            session_source_type=kind,
            session_source_id=session.session_source_id,
        )
        assert agent
        self.issue(str(agent.id))
        return str(agent.id)

    def issue(self, agent_id: str) -> None:
        """Create a durable key the way the CLI does."""
        response = self.client.post(
            f"/api/v1/agents/{agent_id}/credentials",
            json={"name": uuid4().hex, "scopes": ["mcp:read", "mcp:write"]},
        )
        assert response.status_code == 201, response.text

    def key(self, agent_id: str) -> models.ApiKey:
        """The key of the agent's first credential."""
        credential = (
            self.db.query(models.ManagedAgentCredential)
            .filter_by(managed_agent_id=UUID(agent_id))
            .order_by(models.ManagedAgentCredential.created_at)
            .first()
        )
        assert credential
        key = self.db.get(models.ApiKey, credential.api_key_id)
        assert key
        return key

    def agent(self, agent_id: str) -> models.ManagedAgent:
        """The stored agent."""
        agent = self.db.get(models.ManagedAgent, UUID(agent_id))
        assert agent
        return agent

    def page(self, agent_id: str) -> dict[str, Any] | None:
        """What the agent's page says to the member who is signed in."""
        response = self.client.get(
            f"/api/v1/agents/{agent_id}?include=&lightweight=true"
        )
        assert response.status_code == 200, response.text
        found: dict[str, Any] | None = response.json().get("private_servers")
        return found


@pytest.fixture(scope="module")
def shared_app() -> fastapi.FastAPI:
    """Build the app once. A copy per test kept more than a gigabyte alive."""
    from preloop.api.app import create_app

    return create_app()


@pytest.fixture
def app(shared_app: fastapi.FastAPI, db_session: Session) -> Iterator[fastapi.FastAPI]:
    """The shared app on this test's database session. Signing in is per test."""
    from preloop.api.auth.ci import get_current_actor
    from preloop.api.auth.jwt import get_current_active_user
    from preloop.models.db.session import get_db_session

    overrides = shared_app.dependency_overrides
    installed = dict(overrides)
    overrides[get_db_session] = lambda: db_session
    # Signing in replaces the member, so look the member up on every request.
    overrides[get_current_actor] = lambda: overrides[get_current_active_user]()
    yield shared_app
    # Keep what plugins installed when the app was built.
    overrides.clear()
    overrides.update(installed)


@pytest.fixture
def client(app: fastapi.FastAPI) -> TestClient:
    """A client that leaves the shared app's background services stopped."""
    return TestClient(app)


@pytest.fixture
def world(
    db_session: Session,
    app: fastapi.FastAPI,
    client: TestClient,
    test_user: models.User,
) -> Iterator[World]:
    """Onboarding against the real endpoints and database."""
    yield World(db_session, app, client, test_user)


async def reaches(
    world: World,
    agent_id: str,
    monkeypatch: pytest.MonkeyPatch,
    server: models.MCPServer | None = None,
) -> bool:
    """Ask the gateway and both previews, and require one answer."""
    from fastapi import HTTPException

    from preloop.api.auth.jwt import _authenticate_with_api_key
    from preloop.services import dynamic_fastmcp as gateway
    from preloop.services.effective_access import preview_access, preview_samples
    from preloop.services.mcp_http import PreloopBearerAuthBackend

    db, server = world.db, server or world.server
    db.flush()
    db.expire_all()
    exposed = f"{server.tool_prefix}_read"
    listed = called = False
    key = world.key(agent_id)
    try:
        principal = _authenticate_with_api_key(
            db, key, allow_managed_agent=True, allow_tool_set_key=True
        )
    except HTTPException:
        principal = None
    if principal is not None:
        identity = PreloopBearerAuthBackend._build_auth_result(
            uuid4().hex, principal, key
        )
        assert identity
        with monkeypatch.context() as scoped:
            scoped.setattr(gateway, "get_db", lambda: iter([db]))
            scoped.setattr(db, "close", lambda: None)
            context = gateway.create_user_context_from_scope({"user": identity[1]})
            assert context
            mcp = gateway.DynamicFastMCP("test")
            mcp.set_user_context_provider(lambda: context)
            listed = exposed in {tool.name for tool in await mcp.list_tools()}
            snapshot, _ = await gateway._prepare_grant_dispatch(
                context.account_id, exposed, introspect=False, caller=context
            )
            called = snapshot is not None
    subject = dict(
        account_id=world.owner.account_id, subject_kind="agent", subject_id=agent_id
    )
    sampled = server.name in {
        row.server_name for row in preview_samples(db, viewer=world.owner, **subject)
    }
    preview = preview_access(db, tool_id=f"{server.id}/read", arguments={}, **subject)
    allowed = preview.outcome == "allowed"
    assert (listed, called, sampled, allowed) in {(True,) * 4, (False,) * 4}
    return listed


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["claude_code", "codex"])
@pytest.mark.parametrize("how", ["cli", "browser"])
async def test_onboarded_agent_is_its_owner(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str, how: str
) -> None:
    """Signing in and onboarding is enough, for either agent."""
    world.sign_in(world.owner, how)
    agent_id = world.onboard(kind)
    assert await reaches(world, agent_id, monkeypatch)
    assert world.page(agent_id) == {
        "available": True,
        "reason": None,
        "can_confirm": False,
    }


@pytest.mark.asyncio
async def test_runner_server(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A private server on the owner's computer follows the same rule."""
    from preloop.services import runner_mcp

    runner = _runner(world.db, world.owner)
    world.db.flush()
    server = world.add_server(
        "Laptop",
        "laptop",
        url="",
        transport="runner",
        only_me=False,
        runner_id=runner.id,
        runner_shared=False,
        runner_generation=runner_mcp.generation(runner.token_hash),
        runner_local_name="laptop",
        runner_revision=uuid4(),
    )
    agent_id = world.onboard()
    assert await reaches(world, agent_id, monkeypatch, server)

    def target() -> runner_mcp.RunnerTarget:
        caller = SimpleNamespace(
            account_id=str(world.owner.account_id),
            api_key_id=str(world.key(agent_id).id),
            managed_agent_id=agent_id,
            runtime_principal_type="managed_agent",
            runtime_principal_id=agent_id,
            flow_execution_id=None,
            runtime_session_id=None,
            builtin_agent=False,
            credential_type="legacy",
            user_id=None,
        )
        caller.private_member_id = server_access.key_member(world.db, caller)
        return runner_mcp.target(world.db, server, caller)

    assert target().user_id == world.owner.id
    world.agent(agent_id).others_may_start_sessions = "allow"
    world.db.flush()
    with pytest.raises(PermissionError):
        target()
    assert not await reaches(world, agent_id, monkeypatch, server)


def _share(world: World, agent_id: str) -> None:
    account = crud_account.create(
        world.db, obj_in={"organization_name": "Second", "is_active": True}
    )
    world.db.add(
        models.ResourceShare(
            owner_account_id=world.owner.account_id,
            resource_type="managed_agent",
            resource_id=UUID(agent_id),
            target_mode="selected",
            selected_account_ids=[account.id],
        )
    )


def _second_key(world: World, agent_id: str) -> None:
    world.issue(agent_id)


def _give_other_a_role(world: World) -> None:
    """Let the other member open agent pages when role checks are installed."""
    from preloop.models.crud import crud_role, crud_user_role

    role = crud_role.get_by_name(world.db, name="admin")
    if role:
        crud_user_role.create(
            world.db, obj_in={"user_id": world.other.id, "role_id": role.id}
        )


def _other_key(world: World, agent_id: str) -> None:
    """Replace the owner's key with one an administrator made."""
    _give_other_a_role(world)
    for credential in world.db.query(models.ManagedAgentCredential).filter_by(
        managed_agent_id=UUID(agent_id)
    ):
        world.db.delete(credential)
    world.db.flush()
    issued, _ = crud_api_key.create_runtime_key(
        world.db,
        name=uuid4().hex,
        account_id=world.owner.account_id,
        user_id=world.other.id,
        scopes=["mcp:read", "mcp:write"],
        expires_at=None,
        key_value=f"agt_{uuid4().hex}",
        commit=False,
        context_data={
            "managed_agent_id": agent_id,
            "credential_kind": "managed_agent_durable",
            server_access.SIGNED_IN_MEMBER: str(world.other.id),
        },
    )
    crud_managed_agent_credential.create_for_agent(
        world.db,
        account_id=world.owner.account_id,
        agent_id=UUID(agent_id),
        api_key_id=issued.id,
        created_by_user_id=world.other.id,
        name="Administrator",
    )


def _set(**values: Any) -> Callable[[World, str], None]:
    def change(world: World, agent_id: str) -> None:
        for name, value in values.items():
            setattr(world.agent(agent_id), name, value)

    return change


def _context(**values: Any) -> Callable[[World, str], None]:
    def change(world: World, agent_id: str) -> None:
        key = world.key(agent_id)
        key.context_data = {**(key.context_data or {}), **values}

    return change


def _expire(world: World, agent_id: str) -> None:
    world.key(agent_id).expires_at = datetime.now(UTC) - timedelta(minutes=1)


def _peer_sets_up(world: World, agent_id: str) -> None:
    """Another member enrolls the same agent after its owner did."""
    agent = world.agent(agent_id)
    world.sign_in(world.other)
    response = world.client.post(
        "/api/v1/auth/runtime-sessions/token",
        json=dict(
            session_source_type=agent.session_source_type,
            session_source_id=agent.session_source_id,
        ),
    )
    assert response.status_code == 201, response.text
    world.sign_in(world.owner)


REFUSED: dict[str, tuple[Callable[[World, str], None], str]] = {
    "shared": (_share, "shared"),
    "others start sessions": (
        _set(others_may_start_sessions="allow"),
        "others_start",
    ),
    "second key": (_second_key, "many_keys"),
    "administrator's key": (_other_key, "key_by_other"),
    "expired key": (_expire, "no_key"),
    "suspended": (_set(lifecycle_state="suspended"), "inactive"),
    "enrollment token": (_set(enrolled_via="unattended"), "not_onboarded"),
    "device rollout": (_context(unattended_enrollment={}), "not_onboarded"),
    "custom agent": (_set(enrolled_via="operator_registration"), "not_onboarded"),
    "external service": (_set(enrolled_via="external_runtime"), "not_onboarded"),
    "other key kind": (_context(credential_kind="runtime"), "not_onboarded"),
    "set up by a peer": (_peer_sets_up, "set_up_by_other"),
    "no sign-in record": (_context(signed_in_member_id=None), "unconfirmed"),
    "peer's sign-in": (_context(signed_in_member_id=str(uuid4())), "unconfirmed"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", REFUSED)
async def test_refused_agents(
    world: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Every surface refuses, and the owner's page says why in one sentence."""
    change, refusal = REFUSED[case]
    agent_id = world.onboard()
    assert await reaches(world, agent_id, monkeypatch)
    change(world, agent_id)
    assert not await reaches(world, agent_id, monkeypatch)
    assert world.page(agent_id) == {
        "available": False,
        "reason": server_access.AGENT_REFUSALS[refusal],
        "can_confirm": refusal == "unconfirmed",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("consent", ["ask_me", "deny"])
async def test_owner_still_approves_other_sessions(
    world: World, monkeypatch: pytest.MonkeyPatch, consent: str
) -> None:
    """Asking first is the default, and keeps the owner in control."""
    agent_id = world.onboard()
    world.agent(agent_id).others_may_start_sessions = consent
    assert await reaches(world, agent_id, monkeypatch)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["key", "impersonated", "channel", None])
async def test_onboarding_without_a_sign_in(
    world: World, monkeypatch: pytest.MonkeyPatch, how: str | None
) -> None:
    """An API key, an operator or a chat button never stands for the person."""
    world.sign_in(world.owner, how)
    agent_id = world.onboard()
    world.sign_in(world.owner)
    assert not await reaches(world, agent_id, monkeypatch)
    page = world.page(agent_id)
    assert page and page["can_confirm"]


@pytest.mark.asyncio
async def test_other_members_and_accounts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A peer's own agent never reaches the server, and learns nothing of it."""
    _give_other_a_role(world)
    world.sign_in(world.other)
    peer = world.onboard()
    assert world.page(peer) is None
    assert not await reaches(world, peer, monkeypatch)
    # The peer is that agent's only owner all the same.
    found = server_access.agent_member(
        world.db, world.owner.account_id, UUID(peer), None
    )
    assert found.member_id == world.other.id
    world.sign_in(world.owner)
    mine = world.onboard()
    assert server_access.agent_member(
        world.db, uuid4(), UUID(mine), None
    ) == server_access.AgentMember(refusal="unavailable")


@pytest.mark.asyncio
async def test_inactive_owner_and_account_setting(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The member and the account setting are read on every call."""
    agent_id = world.onboard()
    monkeypatch.setattr(server_access, "allowed", lambda *_: False)
    assert world.page(agent_id) == {
        "available": False,
        "reason": "An administrator turned off private servers for members.",
        "can_confirm": False,
    }
    monkeypatch.undo()
    assert await reaches(world, agent_id, monkeypatch)
    world.owner.is_active = False
    world.db.flush()
    found = server_access.agent_member(
        world.db, world.owner.account_id, UUID(agent_id), None
    )
    assert found.refusal == "unavailable"


@pytest.mark.asyncio
async def test_owner_confirms_an_earlier_agent(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the owner's own console session can vouch, and only for that gap."""
    agent_id = world.onboard()
    _context(signed_in_member_id=None)(world, agent_id)
    # A refusal rolls back, so save the setup first.
    world.db.commit()
    path = f"/api/v1/agents/{agent_id}/private-servers"
    for how in ("cli", "key", "impersonated", "channel", None):
        world.sign_in(world.owner, how)
        assert world.client.post(path).status_code in {403, 409}, how
        assert not await reaches(world, agent_id, monkeypatch)
    world.sign_in(world.other, "browser")
    assert world.client.post(path).status_code == 404
    world.sign_in(world.owner, "browser")
    _share(world, agent_id)
    world.db.flush()
    refused = world.client.post(path)
    assert refused.status_code == 409
    assert refused.json()["detail"] == server_access.AGENT_REFUSALS["shared"]
    world.db.query(models.ResourceShare).delete()
    response = world.client.post(path)
    assert response.status_code == 200, response.text
    assert response.json()["available"]
    assert await reaches(world, agent_id, monkeypatch)
    # Confirming covers that key only.
    _second_key(world, agent_id)
    assert not await reaches(world, agent_id, monkeypatch)


def test_page_without_private_servers(world: World) -> None:
    """An owner with nothing private sees no extra line."""
    agent_id = world.onboard()
    world.server.only_me = False
    world.db.flush()
    assert world.page(agent_id) is None


@pytest.mark.asyncio
async def test_preview_for_other_callers(world: World) -> None:
    """A member's own sign-in is allowed. A peer's and an invitee's are not."""
    from preloop.services.effective_access import preview_access

    for kind, subject, outcome in (
        ("member", str(world.owner.id), "allowed"),
        ("member", str(world.other.id), "blocked"),
        ("invitee", "", "blocked"),
    ):
        preview = preview_access(
            world.db,
            account_id=world.owner.account_id,
            subject_kind=kind,
            subject_id=subject,
            tool_id=f"{world.server.id}/read",
            arguments={},
        )
        assert preview.outcome == outcome, (kind, preview.stages)


def test_confirm_while_private_servers_are_off(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer to the button always says why, like the page itself."""
    agent_id = world.onboard()
    _context(signed_in_member_id=None)(world, agent_id)
    world.db.commit()
    world.sign_in(world.owner, "browser")
    monkeypatch.setattr(server_access, "allowed", lambda *_: False)
    response = world.client.post(f"/api/v1/agents/{agent_id}/private-servers")
    assert response.status_code == 200, response.text
    assert response.json() == world.page(agent_id)
    assert response.json()["reason"]
