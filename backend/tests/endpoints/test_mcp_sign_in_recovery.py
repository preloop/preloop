"""MCP sign-in against a stub provider, with each step sent to another API process."""

import os
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from preloop.api.auth.jwt import create_access_token, user_auth_generation
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_mcp_server,
    crud_role,
    crud_user,
    crud_user_role,
    upstream_connections,
)
from preloop.models.crud.upstream_mcp_oauth import (
    OAuthContextError,
    crud_upstream_mcp_oauth,
)
from preloop.services.upstream_mcp_oauth import OAuthError, UpstreamMCPOAuthService

BACKEND = Path(__file__).resolve().parents[2]
API = """
import sys, uvicorn
from preloop.api.app import create_app
uvicorn.run(create_app(), host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
"""


def free_port() -> int:
    """Reserve a loopback port for a process started right after."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


class Provider:
    """An OAuth provider that can forget its clients, or answer slowly."""

    def __init__(self) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.clients: set[str] = set()
        self.calls: Counter[str] = Counter()
        self.issued = 0
        self.reuses_ids = False
        app = FastAPI()

        @app.api_route("/mcp", methods=["GET", "POST"])
        async def mcp() -> JSONResponse:
            return JSONResponse({}, 401, {"WWW-Authenticate": "Bearer"})

        # The root location names the exact endpoint, not the origin.
        @app.get("/.well-known/oauth-protected-resource")
        async def resource() -> dict[str, Any]:
            return {
                "resource": self.url + "/mcp",
                "authorization_servers": [self.url],
            }

        @app.get("/.well-known/oauth-authorization-server")
        async def metadata() -> dict[str, Any]:
            return {
                "issuer": self.url,
                "authorization_endpoint": self.url + "/authorize",
                "token_endpoint": self.url + "/token",
                "registration_endpoint": self.url + "/register",
                "token_endpoint_auth_methods_supported": ["none"],
                "code_challenge_methods_supported": ["S256"],
            }

        @app.post("/register")
        async def register(request: Request) -> JSONResponse:
            body = await request.json()
            self.calls["register"] += 1
            if not self.reuses_ids or not self.issued:
                self.issued += 1
            client_id = f"client-{self.issued}"
            self.clients.add(client_id)
            return JSONResponse(
                {
                    "client_id": client_id,
                    "redirect_uris": body["redirect_uris"],
                    "token_endpoint_auth_method": "none",
                },
                201,
            )

        @app.get("/authorize", response_model=None)
        async def authorize(
            client_id: str, redirect_uri: str, state: str
        ) -> HTMLResponse | RedirectResponse:
            if client_id not in self.clients:
                return HTMLResponse("Unknown client", 400)
            return RedirectResponse(
                redirect_uri + "?" + urlencode({"code": "code", "state": state}), 302
            )

        @app.post("/token")
        async def token(request: Request) -> JSONResponse:
            form = await request.form()
            self.calls[str(form["grant_type"])] += 1
            if form["client_id"] not in self.clients:
                return JSONResponse(
                    {
                        "error": "invalid_client",
                        "error_description": "private provider detail",
                    },
                    401,
                )
            return JSONResponse(
                {
                    "access_token": "access-" + uuid4().hex,
                    "refresh_token": "refresh-" + uuid4().hex,
                    "expires_in": 3600,
                }
            )

        self.server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def forget(self) -> None:
        """Drop every registered client, as a provider may do at any time."""
        self.clients.clear()


@dataclass
class Rig:
    """Two API processes on one database, and the provider they sign in to."""

    provider: Provider
    apis: list[str]
    factory: sessionmaker[Session]
    accounts: list[UUID] = field(default_factory=list)


@pytest.fixture(scope="module")
def rig() -> Iterator[Rig]:
    """Start the provider and both API processes once for this module."""
    provider = Provider()
    provider.thread.start()
    ports = [free_port(), free_port()]
    apis = [f"http://127.0.0.1:{port}" for port in ports]
    environment = {
        **os.environ,
        "PYTHONPATH": str(BACKEND),
        "TESTING": "true",
        "DISABLE_PROPRIETARY_PLUGINS": "true",
        "PRELOOP_DISABLE_TELEMETRY": "true",
        "PRELOOP_URL": apis[0],
        "RATE_LIMIT_BACKEND": "memory",
        "MCP_OAUTH_ALLOWED_CIDRS": "127.0.0.0/8",
    }
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", API, str(port)],
            env=environment,
            cwd=BACKEND,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for port in ports
    ]
    engine = create_engine(os.environ["DATABASE_URL"])
    rig = Rig(provider, apis, sessionmaker(engine))
    try:
        deadline = time.monotonic() + 180
        for process, api in zip(processes, apis, strict=True):
            while True:
                assert process.poll() is None, "API process exited"
                assert time.monotonic() < deadline, "API process did not start"
                try:
                    httpx.get(api + "/openapi.json", timeout=5)
                    break
                except httpx.TransportError:
                    time.sleep(0.25)
        yield rig
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            try:
                process.wait(20)
            except subprocess.TimeoutExpired:
                process.kill()
        provider.server.should_exit = True
        provider.thread.join(20)
        engine.dispose()


class Case:
    """One account with an administrator, members and a per-member server."""

    def __init__(self, rig: Rig, auth_config: dict[str, Any]) -> None:
        self.rig, self.provider = rig, rig.provider
        self.tokens: dict[UUID, str] = {}
        with rig.factory() as db:
            account = crud_account.create(
                db, obj_in={"organization_name": "Sample", "is_active": True}
            )
            self.account_id = account.id
            self.owner = self._user(db, "owner")
            self.members = [self._user(db, "viewer") for _ in range(2)]
            account.primary_user_id = self.owner
            self.server_id = crud_mcp_server.create(
                db,
                obj_in={
                    "account_id": account.id,
                    "name": "Sample tracker",
                    "url": rig.provider.url + "/mcp",
                    "transport": "http-streaming",
                    "auth_type": "oauth",
                    "auth_config": auth_config,
                    "status": "active",
                    "connection_mode": "per_member",
                },
            ).id
            db.commit()
        self.member = self.members[0]

    def _user(self, db: Session, role: str) -> UUID:
        name = uuid4().hex
        user = crud_user.create(
            db,
            obj_in={
                "account_id": self.account_id,
                "email": f"{name}@example.com",
                "username": name,
                "full_name": "Jane Doe",
                "is_active": True,
                "email_verified": True,
                "hashed_password": "synthetic",
                "user_source": "local",
            },
        )
        found = crud_role.get_by_name(db, name=role)
        assert found is not None
        crud_user_role.create(db, obj_in={"user_id": user.id, "role_id": found.id})
        self.tokens[user.id] = create_access_token(
            {"sub": str(user.id)}, auth_generation=user_auth_generation(user)
        )
        return user.id

    def headers(self, user_id: UUID) -> dict[str, str]:
        """Authenticate as this person's console session."""
        return {"Authorization": "Bearer " + self.tokens[user_id]}

    def start(self, user_id: UUID, mint: int = 0, authorize: int = 1) -> httpx.Response:
        """Leave for the provider, minting and redirecting on chosen processes."""
        root = (
            f"/api/v1/mcp-servers/{self.server_id}/oauth"
            if user_id == self.owner
            else f"/api/v1/upstream-connections/{self.server_id}"
        )
        ticket = httpx.post(
            self.rig.apis[mint] + root + "/authorize-token",
            headers=self.headers(user_id),
            timeout=60,
        )
        assert ticket.status_code == 200, ticket.text
        return httpx.get(
            self.rig.apis[authorize]
            + f"/api/v1/mcp-servers/{self.server_id}/oauth/authorize",
            params={"code": ticket.json()["authorize_token"]},
            headers={"accept": "text/html"},
            timeout=60,
        )

    def finish(self, started: httpx.Response, callback: int = 0) -> str:
        """Visit the provider and return its answer to the chosen process."""
        location = started.headers["location"]
        assert location.startswith(self.provider.url + "/authorize"), location
        page = httpx.get(location, timeout=60)
        if page.status_code != 302:
            return "provider error page"
        back = page.headers["location"].replace(
            self.rig.apis[0], self.rig.apis[callback]
        )
        cookie = started.headers["set-cookie"].split(";")[0]
        result = httpx.get(back, headers={"cookie": cookie}, timeout=60)
        assert result.status_code == 302, result.text
        return str(result.headers["location"])

    def sign_in(self, user_id: UUID) -> str:
        """Complete one sign-in with the callback on the other process."""
        return self.finish(self.start(user_id), callback=0)

    def status(self, user_id: UUID) -> dict[str, Any]:
        """Read what this member's console shows."""
        rows = httpx.get(
            self.rig.apis[1] + "/api/v1/upstream-connections",
            headers=self.headers(user_id),
            timeout=60,
        ).json()
        return next(row for row in rows if row["server_id"] == str(self.server_id))

    def connection(self, db: Session, user_id: UUID) -> models.UpstreamConnection:
        """Load this member's stored connection."""
        return (
            db.query(models.UpstreamConnection)
            .filter_by(server_id=self.server_id, user_id=user_id)
            .one()
        )

    def expire(self) -> int:
        """Let ten minutes pass for every pending sign-in, then run the pass."""
        with self.rig.factory() as db:
            db.query(models.UpstreamMCPOAuthTransaction).filter_by(
                server_id=self.server_id
            ).update({"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)})
            db.commit()
            expired = crud_upstream_mcp_oauth.cleanup(db)
            db.commit()
            return expired

    def events(self) -> list[tuple[str, UUID | None, dict[str, Any]]]:
        """Read this server's sign-in audit rows in order."""
        with self.rig.factory() as db:
            rows = (
                db.query(models.AuditLog)
                .filter(
                    models.AuditLog.account_id == self.account_id,
                    models.AuditLog.action.like("mcp_%"),
                )
                .order_by(models.AuditLog.timestamp, models.AuditLog.id)
            )
            return [(row.action, row.user_id, row.details) for row in rows]

    async def refresh(self, user_id: UUID) -> Any:
        """Force this member's next call to refresh its token."""
        with self.rig.factory() as db:
            row = self.connection(db, user_id)
            connection_id, version = row.id, row.version
        return await UpstreamMCPOAuthService(
            session_factory=self.rig.factory
        ).credentials(
            self.server_id, force_version=version, connection_id=connection_id
        )

    def remove(self) -> None:
        """Delete everything this case committed."""
        with self.rig.factory() as db:
            db.query(models.AuditLog).filter_by(account_id=self.account_id).delete()
            crud_mcp_server.remove(
                db, id=self.server_id, account_id=str(self.account_id)
            )
            db.query(models.Account).filter_by(id=self.account_id).update(
                {"primary_user_id": None}
            )
            db.query(models.User).filter_by(account_id=self.account_id).delete()
            db.query(models.Account).filter_by(id=self.account_id).delete()
            db.commit()


@pytest.fixture
def case(
    rig: Rig, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Case]:
    """Create one account, optionally with a client ID an administrator entered."""
    monkeypatch.setenv("MCP_OAUTH_ALLOWED_CIDRS", "127.0.0.0/8")
    rig.provider.calls.clear()
    created = Case(rig, getattr(request, "param", {}))
    yield created
    created.remove()


@pytest.mark.parametrize("callback", [0, 1])
def test_callback_on_the_other_process_connects(case: Case, callback: int) -> None:
    started = case.start(case.member, mint=callback, authorize=1 - callback)
    assert "result=connected" in case.finish(started, callback)
    assert case.status(case.member)["state"] == "connected"
    events = case.events()
    assert [name for name, _, _ in events] == [
        "mcp_sign_in_started",
        "mcp_sign_in_returned",
    ]
    assert {user for _, user, _ in events} == {case.member}
    for _, _, details in events:
        assert details["mcp_server_id"] == str(case.server_id)
        assert details["connection"] == "member"
        for private in ("client-", "code", "http", "access-", "refresh-"):
            assert private not in str(details)


@pytest.mark.asyncio
async def test_forgotten_client_is_registered_again_once(case: Case) -> None:
    assert "setup_mcp=discovery" in case.sign_in(case.owner)
    assert "result=connected" in case.sign_in(case.member)
    assert case.provider.calls["register"] == 1

    case.provider.forget()
    with pytest.raises(OAuthError):
        await case.refresh(case.member)
    status = case.status(case.member)
    assert status["state"] == "reconnect_required"
    assert status["sign_in_error"] == "refresh_invalid_client"

    # Two people start at once, on different processes.
    with ThreadPoolExecutor(2) as pool:
        started = list(
            pool.map(
                lambda item: case.start(item[1], mint=item[0], authorize=1 - item[0]),
                enumerate(case.members),
            )
        )
    assert case.provider.calls["register"] == 2
    for response in started:
        assert "result=connected" in case.finish(response, 0)
    assert [case.status(user)["state"] for user in case.members] == ["connected"] * 2
    registered = [e for e in case.events() if e[0] == "mcp_client_registered"]
    assert [details["automatic"] for _, _, details in registered] == [True]

    # The administrator's own sign-in uses the new client too, and saves it.
    assert "setup_mcp=discovery" in case.sign_in(case.owner)
    assert "result=connected" in case.sign_in(case.member)
    assert case.provider.calls["register"] == 2


@pytest.mark.asyncio
async def test_registering_again_may_return_the_same_client_id(case: Case) -> None:
    """A renewed client is usable even if the provider reuses its identifier."""
    case.provider.reuses_ids = True
    assert "setup_mcp=discovery" in case.sign_in(case.owner)
    assert "result=connected" in case.sign_in(case.member)
    case.provider.forget()
    with pytest.raises(OAuthError):
        await case.refresh(case.member)

    assert "result=connected" in case.sign_in(case.member)
    assert case.provider.calls["register"] == 2
    assert "result=connected" in case.sign_in(case.member)
    assert case.provider.calls["register"] == 2


def test_starting_releases_expired_attempts_it_could_not_remove(case: Case) -> None:
    """Holding them while waiting for the server could deadlock two sign-ins."""
    assert "setup_mcp=discovery" in case.sign_in(case.owner)
    case.start(case.member)
    attempts = models.UpstreamMCPOAuthTransaction
    store = crud_upstream_mcp_oauth
    probed: list[int] = []

    def probe(*_: Any) -> None:
        with case.rig.factory() as other:
            rows = other.query(attempts).filter_by(server_id=case.server_id)
            probed.append(len(rows.with_for_update(nowait=True).all()))
        raise OAuthContextError("Stop at the server lock")

    with case.rig.factory() as busy, case.rig.factory() as db:
        db.query(attempts).filter_by(server_id=case.server_id).update(
            {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}
        )
        db.commit()
        row = case.connection(busy, case.member)
        busy.refresh(row, with_for_update=True)
        with patch.object(store, "_server", side_effect=probe):
            with pytest.raises(OAuthContextError, match="Stop at the server lock"):
                store.begin(
                    db,
                    SimpleNamespace(
                        server_id=case.server_id, account_id=case.account_id
                    ),  # type: ignore[arg-type]
                    user_id=case.member,
                    state="state",
                    browser_nonce="nonce",
                    verifier="verifier",
                    config={},
                )
    assert probed == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [{"client_id": "entered-by-hand"}], indirect=True)
async def test_manual_client_is_never_replaced(case: Case) -> None:
    case.provider.clients.add("entered-by-hand")
    assert "result=connected" in case.sign_in(case.member)
    case.provider.forget()
    with pytest.raises(OAuthError):
        await case.refresh(case.member)
    assert case.status(case.member)["sign_in_error"] == "refresh_invalid_client"
    assert case.finish(case.start(case.member)) == "provider error page"
    again = httpx.post(
        f"{case.rig.apis[0]}/api/v1/mcp-servers/{case.server_id}/oauth/register-client",
        headers=case.headers(case.owner),
        timeout=60,
    )
    assert again.status_code == 409
    assert "entered by an administrator" in again.json()["detail"]
    assert case.provider.calls["register"] == 0


def test_error_page_expires_visibly_and_register_again_recovers(case: Case) -> None:
    assert "setup_mcp=discovery" in case.sign_in(case.owner)
    with case.rig.factory() as db:
        # Servers connected before this release have no recorded origin.
        db.query(models.UpstreamMCPOAuthConnection).filter_by(
            server_id=case.server_id
        ).update({"client_origin": None, "client_digest": None})
        db.commit()
    case.provider.forget()
    for _ in range(2):
        assert case.finish(case.start(case.member)) == "provider error page"
        assert case.status(case.member)["state"] == "connecting"
        assert case.expire() == 1
        assert case.expire() == 0
        status = case.status(case.member)
        assert (status["state"], status["sign_in_error"]) == (
            "reconnect_required",
            "expired",
        )
    assert [name for name, _, _ in case.events()].count("mcp_sign_in_expired") == 2

    api = case.rig.apis[1]
    roster = httpx.get(
        f"{api}/api/v1/upstream-connections/{case.server_id}/members",
        headers=case.headers(case.owner),
        timeout=60,
    ).json()
    counts = {row["user_id"]: row["expired_attempts"] for row in roster}
    assert counts[str(case.member)] == 2
    assert counts[str(case.members[1])] == 0

    path = f"{api}/api/v1/mcp-servers/{case.server_id}/oauth/register-client"
    refused = httpx.post(path, headers=case.headers(case.member), timeout=60)
    assert refused.status_code == 403
    assert case.provider.calls["register"] == 1
    again = httpx.post(path, headers=case.headers(case.owner), timeout=60)
    assert again.status_code == 204, again.text
    assert "result=connected" in case.sign_in(case.member)
    assert case.provider.calls["register"] == 2
    with case.rig.factory() as db:
        assert case.connection(db, case.member).expired_attempts == 0


@pytest.mark.asyncio
async def test_abandoned_reconnect_keeps_the_working_grant(case: Case) -> None:
    assert "result=connected" in case.sign_in(case.member)
    before = await case.refresh(case.member)
    abandoned = case.start(case.member)
    assert case.status(case.member)["state"] == "connected"
    # A routine refresh during the sign-in must not end either of them.
    during = await case.refresh(case.member)
    assert during.config["access_token"] != before.config["access_token"]
    assert case.expire() == 1
    assert case.status(case.member)["state"] == "connected"
    after = await case.refresh(case.member)
    assert after.config["access_token"]

    late = httpx.get(abandoned.headers["location"], timeout=60)
    refused = httpx.get(
        late.headers["location"],
        headers={"cookie": abandoned.headers["set-cookie"].split(";")[0]},
        timeout=60,
    )
    assert refused.status_code == 400
    assert case.status(case.member)["state"] == "connected"

    replaced = case.start(case.member)
    await case.refresh(case.member)
    with case.rig.factory() as db:
        old = case.connection(db, case.member)
        authorization, credential = old.authorization_id, old.encrypted_config
    assert "result=connected" in case.finish(replaced, 1)
    with case.rig.factory() as db:
        new = case.connection(db, case.member)
        assert new.state == "connected" and new.attempt_id is None
        assert new.authorization_id != authorization
        assert new.encrypted_config != credential


def test_failed_replacement_keeps_the_grant_and_is_audited(case: Case) -> None:
    assert "result=connected" in case.sign_in(case.member)
    started = case.start(case.member)
    state = httpx.URL(started.headers["location"]).params["state"]
    cookie = started.headers["set-cookie"].split(";")[0]
    path = case.rig.apis[0] + "/api/v1/mcp-servers/oauth/callback"
    params = {
        "state": state,
        "error": "access_denied",
        "error_description": "private provider detail",
    }
    # Another browser cannot finish it, but the return is recorded.
    assert httpx.get(path, params=params, timeout=60).status_code == 400
    denied = httpx.get(path, params=params, headers={"cookie": cookie}, timeout=60)
    assert denied.status_code == 400
    assert case.status(case.member)["state"] == "connected"
    failed = [d for name, _, d in case.events() if name == "mcp_sign_in_failed"]
    assert [(d["stage"], d["reason"]) for d in failed] == [
        ("callback", "context_mismatch"),
        ("authorization", "access_denied"),
    ]
    assert "private" not in str(case.events())


def test_failed_registration_releases_the_claim(case: Case) -> None:
    assert "setup_mcp=discovery" in case.sign_in(case.owner)
    factory = case.rig.factory
    with factory() as db:
        first = crud_upstream_mcp_oauth.claim_client(
            db, case.server_id, case.account_id, forced=True
        )
        assert first is not None
        assert (
            crud_upstream_mcp_oauth.claim_client(
                db, case.server_id, case.account_id, forced=True
            )
            is None
        )
        assert not crud_upstream_mcp_oauth.replace_client(
            db,
            case.server_id,
            case.account_id,
            first,
            None,
            user_id=case.owner,
        )
        assert crud_upstream_mcp_oauth.claim_client(
            db, case.server_id, case.account_id, forced=True
        )
        server = db.get(models.MCPServer, case.server_id)
        assert server is not None
        assert upstream_connections.roster(db, server)[0]["expired_attempts"] == 0
