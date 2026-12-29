"""Authenticated MCP delivery through independent, stateless HTTP processes."""

from __future__ import annotations

import base64
import hashlib
import multiprocessing
import secrets
import socket
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from preloop.api.auth.jwt import get_password_hash
from preloop.models import models
from preloop.models.crud import crud_account, crud_role, crud_user, crud_user_role
from preloop.models.crud.oauth_mcp_client import crud_oauth_mcp_client
from preloop.models.db.session import get_session_factory
from preloop.services.sensitive_data import placeholders
from tests.services.test_sensitive_data_live_redaction_flow import (
    ACCEPT,
    PROTOCOL,
    _rpc,
    _serve,
    client,
    configure_delivery,
    owner,
    source,
)

__all__ = ["client", "owner", "source"]
CALLBACK = "http://127.0.0.1:8123/callback"


@contextmanager
def _replica() -> Iterator[httpx.Client]:
    """Start a fresh interpreter, including its own DB pool and key derivation."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        # Let Uvicorn listen once startup completes. An early listen here
        # queues the first probe while the child is still importing the app.
        port = listener.getsockname()[1]
        process = multiprocessing.get_context("spawn").Process(
            target=_serve, args=(listener,)
        )
        process.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", timeout=60, trust_env=False
            ) as api:
                deadline = time.monotonic() + 180
                while time.monotonic() < deadline:
                    assert process.is_alive()
                    try:
                        api.get("/.well-known/oauth-authorization-server")
                        break
                    except (httpx.ConnectError, httpx.TimeoutException):
                        time.sleep(0.1)
                else:
                    raise TimeoutError("MCP process did not start")
                yield api
        finally:
            process.terminate()
            process.join(10)
            if process.is_alive():
                process.kill()
                process.join()


def _sign_in(
    api: TestClient, client_id: str, username: str, password: str
) -> dict[str, str]:
    """Use consent, PKCE and the opaque token exchange."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    form = {"client_id": client_id, "redirect_uri": CALLBACK}
    login = api.post(
        "/mcp/authorize/consent",
        data={
            **form,
            "username": username,
            "password": password,
            "code_challenge": challenge.decode().rstrip("="),
        },
        follow_redirects=False,
    )
    assert login.status_code == 302
    code = parse_qs(urlsplit(login.headers["location"]).query)["code"][0]
    response = api.post(
        "/oauth/token",
        data={
            **form,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
        },
    )
    assert response.is_success
    pair: dict[str, str] = response.json()
    return pair


def _call(
    api: httpx.Client | TestClient, bearer: str, name: str, **args: str
) -> dict[str, Any]:
    """Exercise stateless bearer authentication on every request."""
    response = api.post(
        "/mcp/v1",
        headers={
            "Authorization": f"Bearer {bearer}",
            "Accept": ACCEPT,
            "MCP-Protocol-Version": PROTOCOL,
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        },
    )
    if response.status_code == 401:
        return {"unauthorized": True}
    result: dict[str, Any] = _rpc(response)["result"]
    return result


def test_sign_in_across_replicas(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    owner: models.User,
    source: tuple[list[dict[str, str]], str],
) -> None:
    """Refresh and restart preserve a grant. New grants and revocation isolate it."""
    calls, url = source
    configure_delivery(client, url, ttl=600)
    password = secrets.token_urlsafe()
    with get_session_factory()() as db:
        other = crud_account.create(
            db, obj_in={"organization_name": "Another", "is_active": True}
        )
        clients = []
        try:
            members = []
            for account in (owner.account_id, owner.account_id, other.id):
                name = "member-" + uuid4().hex[:12]
                user = crud_user.create(
                    db,
                    obj_in={
                        "account_id": account,
                        "username": name,
                        "email": name + "@example.com",
                        "is_active": True,
                        "email_verified": True,
                        "user_source": "local",
                        "hashed_password": get_password_hash(password),
                    },
                )
                role = crud_role.get_by_name(db, name="owner")
                assert role
                crud_user_role.create(
                    db, obj_in={"user_id": user.id, "role_id": role.id}
                )
                members.append(name)
            for _ in range(2):
                registration = client.post(
                    "/oauth/register",
                    json={
                        "client_name": "Example",
                        "redirect_uris": [CALLBACK],
                        "token_endpoint_auth_method": "none",
                    },
                )
                assert registration.is_success
                clients.append(registration.json()["client_id"])
            pair = _sign_in(client, clients[0], members[0], password)
            access = pair["access_token"]
            with _replica() as first, _replica() as second:
                with ThreadPoolExecutor(2) as pool:
                    results = list(
                        pool.map(
                            lambda api: _call(api, access, "lookup"), (first, second)
                        )
                    )
                handle = results[0]["structuredContent"]["email"]
                assert handle.startswith("[email_")
                assert results[1]["structuredContent"]["email"] == handle
                send = {"email": handle, "body": "Hello"}
                assert not _call(second, access, "send", **send)["isError"]
                assert calls[-1] == {"email": "jane@example.com", "body": "Hello"}
                assert not _call(first, access, "save_note", note=handle, link="link")[
                    "isError"
                ]
                assert calls[-1]["note"] == handle
                for application, member in ((0, 0), (1, 0), (0, 1), (0, 2)):
                    foreign = _sign_in(
                        client, clients[application], members[member], password
                    )
                    assert _call(second, foreign["access_token"], "send", **send)[
                        "isError"
                    ]
                assert len(calls) == 2
                refreshed = client.post(
                    "/oauth/token",
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": pair["refresh_token"],
                        "client_id": clients[0],
                    },
                )
                assert refreshed.is_success
                access = refreshed.json()["access_token"]
                assert not _call(second, access, "send", **send)["isError"]
            with _replica() as restarted:
                assert not _call(restarted, access, "send", **send)["isError"]
                assert calls[-1]["email"] == "jane@example.com"
                now = time.time()
                with monkeypatch.context() as patch:
                    patch.setattr(placeholders, "time", lambda: now + 601)
                    expired = _call(client, access, "send", **send)
                    assert expired["isError"] and "expired" in str(expired)
                assert client.post("/oauth/revoke", data={"token": access}).is_success
                assert _call(restarted, access, "send", **send) == {
                    "unauthorized": True
                }
                assert _call(restarted, pair["access_token"], "send", **send) == {
                    "unauthorized": True
                }
                another = _sign_in(client, clients[0], members[0], password)
                delivered = _call(restarted, another["access_token"], "lookup")
                new_handle = delivered["structuredContent"]["email"]
                assert new_handle.startswith("[email_") and new_handle != handle
                assert client.post(
                    "/oauth/revoke", data={"token": another["refresh_token"]}
                ).is_success
                assert _call(
                    restarted,
                    another["access_token"],
                    "send",
                    email=new_handle,
                    body="test",
                ) == {"unauthorized": True}
                assert len(calls) == 4
        finally:
            db.rollback()
            for app in clients:
                crud_oauth_mcp_client.delete_by_client_id(db, client_id=app)
            crud_account.delete(db, id=other.id)
            db.commit()
