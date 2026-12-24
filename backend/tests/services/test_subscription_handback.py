"""Subscription custody integration tests with a loopback rotating-token issuer."""

import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from collections.abc import Iterator
from datetime import datetime, timedelta, tzinfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Barrier, Event, Lock, Thread
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.services import secret_service

KIND = secret_service.ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
STUB = (
    Path(__file__).resolve().parents[3]
    / "cli/internal/cmd/testdata/subscription/claude"
)


class Issuer:
    """Record every issue and use, including reuse that invalidates descendants."""

    def __init__(self) -> None:
        self.families: dict[str, int] = {}
        self.uses: Counter[str] = Counter()
        self.invalid: set[int] = set()
        self.material: set[str] = set()
        self.lock = Lock()
        self.url = ""
        self.arrivals: Barrier | None = None

    def issue(self, family: int) -> dict:
        """Mint one pair in a synthetic family."""
        suffix = uuid4().hex
        refresh = "test-refresh-" + suffix
        access = "sk-ant-oat01-test-" + suffix
        self.families[refresh] = family
        self.material.update([access, refresh])
        return {"refresh_token": refresh, "access_token": access, "expires_in": 3600}

    def redeem(self, refresh: str) -> tuple[int, dict]:
        """Rotate once, invalidating the family on any subsequent use."""
        if self.arrivals is not None:
            self.arrivals.wait(timeout=10)
        with self.lock:
            self.uses[refresh] += 1
            family = self.families.get(refresh)
            if family is not None and self.uses[refresh] > 1:
                self.invalid.add(family)
            if family is None or family in self.invalid:
                return 400, {"error": "invalid_grant"}
            return 200, self.issue(family)


@pytest.fixture
def issuer(monkeypatch: pytest.MonkeyPatch) -> Iterator[Issuer]:
    """Bind the real service transport and the CLI stub to one fake issuer."""
    state = Issuer()

    class TokenEndpoint(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler protocol)
            """Serve only synthetic refresh grants."""
            assert self.path == "/token"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert body["grant_type"] == "refresh_token"
            status, payload = state.redeem(body["refresh_token"])
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, format: str, *args: object) -> None:
            """Keep HTTP request data out of test output."""

    with ThreadingHTTPServer(("127.0.0.1", 0), TokenEndpoint) as server:
        state.url = f"http://127.0.0.1:{server.server_port}/token"
        monkeypatch.setattr(
            secret_service,
            "_secret_service",
            secret_service.SecretService(claude_token_url=state.url),
        )
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield state
        finally:
            server.shutdown()
            worker.join()


def run_claude(store: Path, issuer: Issuer, now: int) -> dict:
    """Run the actual stub process with an explicitly isolated store and clock."""
    subprocess.run(
        [sys.executable, str(STUB)],
        check=True,
        env={
            **os.environ,
            "PRELOOP_DISABLE_TELEMETRY": "true",
            "TEST_SUBSCRIPTION_TOKEN_URL": issuer.url,
            "TEST_CLAUDE_STARTS": str(store.with_suffix(".starts")),
            "TEST_CLAUDE_STORE": str(store),
            "TEST_CLAUDE_TIME_MS": str(now),
        },
    )
    return json.loads(store.read_bytes())["claudeAiOauth"]


def test_reuse_clears_client_and_invalidates_descendants(
    issuer: Issuer, tmp_path: Path
) -> None:
    """Two independent holders using the same refresh token lose the family."""
    pair = issuer.issue(1)
    original = {
        "accessToken": pair["access_token"],
        "refreshToken": pair["refresh_token"],
        "expiresAt": 1,
    }
    store = tmp_path / "store"
    store.write_text(json.dumps({"claudeAiOauth": original}))
    descendant = run_claude(store, issuer, 2)
    store.write_text(json.dumps({"claudeAiOauth": original}))
    assert not run_claude(store, issuer, 3)
    assert issuer.redeem(descendant["refreshToken"])[0] == 400
    assert issuer.uses[pair["refresh_token"]] == 2


def test_server_rotation_handback_and_local_rotation(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    issuer: Issuer,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """All aliases relinquish the grant before the restored client renews it."""
    pair = issuer.issue(1)
    fields = dict(
        provider_name="anthropic",
        model_identifier="claude-sonnet-4-5",
        name="Subscription",
    )
    model = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            **fields,
            "credential_type": KIND,
            "credential_payload": {
                "type": KIND,
                "access": pair["access_token"],
                "refresh": pair["refresh_token"],
                "refresh_owner": "gateway",
                "expires": int(time.time() * 1000) - 1,
            },
        },
    )
    secret_id = model.credentials_secret_id
    sibling = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            **fields,
            "name": "Family alias",
            "model_identifier": "claude-haiku-4-5",
            "credentials_secret_id": secret_id,
        },
    )
    service = secret_service.get_secret_service()
    service.resolve_ai_model_credentials(sibling, db=db_session, allow_refresh=True)
    assert sum(issuer.uses.values()) == 1
    base = f"/api/v1/ai-models/{model.id}/credentials"
    assert client.get(base + "/marker").json()["gateway_owned"] is True
    renew = client.post(
        base + "/export?purpose=renew",
        json={"access": pair["access_token"], "expires": int(time.time() * 1000)},
    )
    assert renew.status_code == 409
    delivery = AESGCM.generate_key(256)
    preview = client.post(
        base + "/prepare-hand-back", json={"delivery_key": delivery.hex()}
    )
    malformed_delivery = client.post(
        base + "/prepare-hand-back", json={"delivery_key": pair["access_token"]}
    )
    assert malformed_delivery.status_code == 422
    assert not any(token in malformed_delivery.text for token in issuer.material)
    assert preview.status_code == 200
    # Generic console edits cannot discard the immutable delivery either.
    assert client.delete(base).status_code == 409
    assert client.delete(f"/api/v1/ai-models/{sibling.id}").status_code == 409
    envelope = preview.json()
    retry = client.post(
        base + "/prepare-hand-back",
        json={"delivery_key": AESGCM.generate_key(256).hex()},
    )
    assert retry.json() == envelope
    sealed = base64.b64decode(envelope["sealed"])
    bundle = json.loads(
        AESGCM(delivery).decrypt(sealed[:12], sealed[12:], str(secret_id).encode())
    )
    store = tmp_path / "store"
    store.write_text(
        json.dumps(
            {
                "claudeAiOauth": {
                    "accessToken": bundle["access"],
                    "refreshToken": bundle["refresh"],
                    "expiresAt": bundle["expires"],
                }
            }
        )
    )
    # Even a surviving alias cannot redeem or export the staged login.
    alias_export = f"/api/v1/ai-models/{sibling.id}/credentials/export"
    denied = client.post(alias_export)
    assert (
        service.resolve_ai_model_credentials(sibling, db=db_session, allow_refresh=True)
        is None
    )
    assert denied.status_code == 409
    finished = client.post(base + "/hand-back", json={"secret_id": str(secret_id)})
    assert finished.status_code == 200
    assert len(finished.json()["removed_models"]) == 2
    assert crud.crud_secret_reference.get(db_session, id=secret_id) is None
    local = run_claude(store, issuer, bundle["expires"] + 1)
    assert local and local["refreshToken"] != bundle["refresh"]
    assert list(issuer.uses.values()) == [1, 1]
    reattach = client.post(
        "/api/v1/ai-models",
        json={**fields, "name": "Re-enrolled", "credentials_secret_id": str(secret_id)},
    )
    assert reattach.status_code == 400
    malformed = client.post(
        "/api/v1/ai-models",
        json={
            **fields,
            "credential_type": KIND,
            "credential_payload": {
                "access": {"unexpected": pair["access_token"]},
                "refresh": pair["refresh_token"],
            },
        },
    )
    assert malformed.status_code == 422
    assert not any(
        token in caplog.text + denied.text + malformed.text for token in issuer.material
    )
    fresh = client.post(
        "/api/v1/ai-models",
        json={
            **fields,
            "credential_type": KIND,
            "credential_payload": {
                "access": local["accessToken"],
                "refresh": local["refreshToken"],
                "expires": local["expiresAt"],
            },
        },
    )
    assert fresh.status_code == 201
    assert fresh.json()["credentials_secret_id"] != str(secret_id)
    for action in ("refreshed", "handed_back", "deleted"):
        rows = crud.crud_audit_log.get_by_account(
            db_session, account_id=test_user.account_id, action=f"subscription.{action}"
        )
        assert len(rows) == 1
        assert not any(token in str(rows[0].details) for token in issuer.material)


@pytest.mark.parametrize("legacy_refresh", [False, True])
def test_claude_sync_keeps_native_refresh_grant_off_the_server(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    issuer: Issuer,
    caplog: pytest.LogCaptureFixture,
    legacy_refresh: bool,
) -> None:
    """Old sync clients can upload a login, but only its access is stored."""
    from preloop.utils.encryption import encrypt_value

    pair = issuer.issue(1)
    expires = int(time.time() * 1000) + 60_000
    copied = {"access": pair["access_token"], "expires": expires}
    model = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Subscription model",
            "provider_name": "anthropic",
            "model_identifier": "claude-sonnet-4-5",
            "credential_type": KIND,
            "credential_payload": copied,
        },
    )
    old_client_payload = {**copied, "refresh": pair["refresh_token"]}
    if legacy_refresh:
        crud.crud_secret_reference.update(
            db_session,
            db_obj=model.credentials_secret,
            obj_in={
                "encrypted_value": encrypt_value(
                    json.dumps({"type": KIND, **old_client_payload})
                ),
            },
        )
    base = f"/api/v1/ai-models/{model.id}"
    assert (
        client.get(base + "/credentials/marker").json()["has_refresh_token"]
        is legacy_refresh
    )

    response = client.post(
        base + "/credentials/export?purpose=renew", json=old_client_payload
    )
    assert response.status_code == 200 and response.json()["expires"] == expires
    marker = client.get(base + "/credentials/marker").json()
    assert marker["has_refresh_token"] is legacy_refresh
    assert not issuer.uses

    mismatched = client.post(
        base + "/credentials/export?purpose=renew",
        json={**old_client_payload, "expires": expires + 1},
    )
    assert mismatched.status_code == 503
    assert "being renewed" in mismatched.json()["detail"]

    for payload in [
        {"access": issuer.issue(1)["access_token"], "expires": expires},
        {"access": issuer.issue(1)["access_token"], "expires": expires - 1},
        old_client_payload,
    ]:
        response = client.put(
            base, json={"credential_type": KIND, "credential_payload": payload}
        )
        assert response.status_code == 200
        marker = client.get(base + "/credentials/marker").json()
        assert marker["has_refresh_token"] is False
        assert marker["expires"] == expires
    synced = client.post(base + "/credentials/export?purpose=sync")
    assert synced.status_code == 200
    if synced.json()["access"] != pair["access_token"]:
        pytest.fail(
            "the server replaced the stored access token with an equal or older snapshot"
        )
    assert synced.json()["refresh"] is None
    assert not issuer.uses
    assert not any(token in caplog.text for token in issuer.material)


def test_agent_removal_requires_handback(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The CLI and console DELETE must preserve the only recoverable login."""
    from tests.services.test_subscription_owner_flow_use import (
        _agent,
        _subscription_model,
    )

    agent = _agent(db_session, test_user.account_id, test_user.id, "example")
    model = _subscription_model(db_session, test_user.account_id, agent)
    response = client.delete(f"/api/v1/agents/{agent.id}")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "offboard <agent> --remove-model yes" in detail
    assert "--flow-action disable" in detail and "--flow-action retarget" in detail
    assert "detach_subscriptions=true" in detail
    assert crud.crud_managed_agent.get(db_session, id=agent.id)
    assert model.credentials_secret_id


@pytest.mark.parametrize("operation", ["delete", "detach", "replace", "repoint"])
def test_console_model_changes_preserve_subscription(
    client: TestClient, db_session: Session, test_user: models.User, operation: str
) -> None:
    """Ordinary model changes cannot discard a recoverable subscription login."""
    from tests.services.test_subscription_owner_flow_use import (
        _agent,
        _subscription_model,
    )

    agent = _agent(db_session, test_user.account_id, test_user.id, "example")
    model = _subscription_model(db_session, test_user.account_id, agent)
    secret_id = model.credentials_secret_id
    path = f"/api/v1/ai-models/{model.id}"
    if operation == "delete":
        response = client.delete(path + "?force=true")
    elif operation == "detach":
        response = client.delete(path + "/credentials")
    elif operation == "replace":
        response = client.put(path, json={"api_key": "synthetic"})
    else:
        replacement = crud.crud_ai_model.create_with_account(
            db_session,
            account_id=test_user.account_id,
            obj_in={
                "name": "Other",
                "model_identifier": "other",
                "provider_name": "openai",
                "api_key": "synthetic",
            },
        )
        response = client.put(
            path, json={"credentials_secret_id": str(replacement.credentials_secret_id)}
        )
    assert response.status_code == 409
    assert "hand back" in response.text.lower()
    assert model.credentials_secret_id == secret_id
    assert model.credentials_secret.status == "active"


def test_handback_requires_association_with_target_model(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An unbound alias cannot claim the exemption of a sibling's agent."""
    from tests.services.test_subscription_owner_flow_use import (
        _agent,
        _subscription_model,
    )

    agent = _agent(db_session, test_user.account_id, test_user.id, "first")
    other = _agent(db_session, test_user.account_id, test_user.id, "second")
    model = _subscription_model(db_session, test_user.account_id, agent)
    alias = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Sibling",
            "model_identifier": "other",
            "provider_name": "openai-codex",
            "credentials_secret_id": model.credentials_secret_id,
        },
    )

    def check(target: models.AIModel, agent_id: str) -> int:
        return client.post(
            f"/api/v1/ai-models/{target.id}/credentials/hand-back?agent_id={agent_id}",
            json={"secret_id": str(model.credentials_secret_id), "mode": "check"},
        ).status_code

    assert check(alias, str(agent.id)) == 409
    assert check(model, str(other.id)) == 409
    assert check(model, str(agent.id)) == 200
    from tests.services.test_subscription_owner_flow_use import _second_user

    different_user = _second_user(db_session, test_user, "another-owner")
    agent.owner_user_id = different_user.id
    db_session.commit()
    assert check(model, str(agent.id)) == 403
    agent.owner_user_id = test_user.id
    db_session.commit()
    crud.crud_managed_agent_ai_model_binding.replace_for_agent(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=str(other.id),
        bindings=[
            {"config_key": "primary", "gateway_alias": "other", "ai_model_id": alias.id}
        ],
    )
    assert check(model, str(agent.id)) == 409
    assert check(alias, str(other.id)) == 409


def test_flow_blocks_entire_subscription_handback(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A flow on a sibling blocks the operation before any credential change."""
    from tests.services.test_subscription_owner_flow_use import (
        _agent,
        _subscription_model,
        _flow,
    )

    agent = _agent(db_session, test_user.account_id, test_user.id, "example")
    model = _subscription_model(db_session, test_user.account_id, agent)
    sibling = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Family",
            "provider_name": "openai-codex",
            "model_identifier": "another",
            "credentials_secret_id": model.credentials_secret_id,
        },
    )
    flow = _flow(db_session, test_user.account_id, test_user.id, sibling)
    response = client.post(
        f"/api/v1/ai-models/{model.id}/credentials/prepare-hand-back",
        json={"delivery_key": AESGCM.generate_key(256).hex()},
    )
    assert response.status_code == 409 and flow.name in response.text
    assert model.credentials_secret.status == "active"


@pytest.mark.parametrize("shared", [False, True], ids=["separate-grants", "same-grant"])
def test_client_and_gateway_renew_simultaneously(
    issuer: Issuer,
    tmp_path: Path,
    db_session: Session,
    test_user: models.User,
    shared: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The gateway rotates its own grant and leaves a native grant to Claude."""
    gateway = issuer.issue(1)
    local = gateway if shared else issuer.issue(2)
    model = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Gateway",
            "provider_name": "anthropic",
            "model_identifier": "claude-sonnet-4-5",
            "credential_type": KIND,
            "credential_payload": {
                "access": gateway["access_token"],
                "refresh": gateway["refresh_token"],
                **({} if shared else {"refresh_owner": "gateway"}),
                "expires": 1,
            },
        },
    )
    store = tmp_path / "store"
    store.write_text(
        json.dumps(
            {
                "claudeAiOauth": {
                    "accessToken": local["access_token"],
                    "refreshToken": local["refresh_token"],
                    "expiresAt": 1,
                }
            }
        )
    )
    if not shared:
        issuer.arrivals = Barrier(2)
    with ThreadPoolExecutor(max_workers=1) as pool:
        renewing_client = pool.submit(run_claude, store, issuer, 2)
        try:
            resolved = secret_service.get_secret_service().resolve_ai_model_credentials(
                model, db=db_session, allow_refresh=True
            )
        except secret_service.CredentialRefreshError as exc:
            assert shared and exc.code == "missing_refresh_token"
            resolved = None
        client_login = renewing_client.result(timeout=15)
    if shared:
        assert resolved is None and client_login
        assert list(issuer.uses.values()) == [1]
        assert not issuer.invalid
    else:
        assert resolved and client_login
        assert list(issuer.uses.values()) == [1, 1]
        assert not issuer.invalid
    assert not any(token in caplog.text for token in issuer.material)


def build_cli_once(go: str, shared: Path, timeout: float = 180) -> str:
    """Build the CLI under a lock, so every caller of one directory shares it.

    A build that ran out of time is recorded: the other test workers then fail
    at once instead of each waiting out the limit again. A build that failed
    quickly is not, so a test retry can still recover from it.
    """
    import fcntl

    built = shared / "subscription-cli"
    timed_out = shared / "subscription-cli.timed-out"
    with (shared / "subscription-cli.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if timed_out.exists():
            pytest.fail("The shared CLI build already ran out of time")
        if not built.exists():
            partial = built.with_suffix(".partial")
            try:
                subprocess.run(
                    [go, "build", "-o", str(partial), "./cmd/preloop"],
                    cwd=STUB.parents[4],
                    check=True,
                    env={**os.environ, "PRELOOP_DISABLE_TELEMETRY": "true"},
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired:
                timed_out.touch()
                raise
            partial.rename(built)
    return str(built)


@pytest.fixture(scope="session")
def preloop_cli(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Build the release-gating binary once, shared by every xdist worker.

    A cold build uses every core and about 750 MB, so four at once starve a
    small CI runner.
    """
    binary = os.environ.get("PRELOOP_TEST_CLI")
    if binary:
        return str(Path(binary).resolve(strict=True))
    go = shutil.which("go")
    if go is None:
        pytest.fail(
            "Install Go or set PRELOOP_TEST_CLI to run the subscription safety suite"
        )
    shared = tmp_path_factory.getbasetemp()
    if "PYTEST_XDIST_WORKER" in os.environ:
        shared = shared.parent  # each worker has its own directory below this one
    return build_cli_once(go, shared)


@pytest.mark.parametrize(
    ("outcome", "builds"), [("success", 1), ("timeout", 1), ("failure", 2)]
)
def test_shared_cli_build_repeats_only_after_a_quick_failure(
    tmp_path: Path, outcome: str, builds: int
) -> None:
    """Workers reuse a good build and do not wait out a stuck one twice."""
    calls = tmp_path / "calls"
    go = tmp_path / "go"
    action = {"success": 'touch "$3"', "timeout": "exec sleep 30", "failure": "exit 1"}
    go.write_text(f'#!/bin/sh\necho build >> "{calls}"\n{action[outcome]}\n')
    go.chmod(0o700)
    limit = 2 if outcome == "timeout" else 30
    if outcome == "success":
        assert build_cli_once(str(go), tmp_path, limit) == build_cli_once(
            str(go), tmp_path, limit
        )
    else:
        with pytest.raises(subprocess.SubprocessError):
            build_cli_once(str(go), tmp_path, limit)
        again = pytest.fail.Exception if outcome == "timeout" else Exception
        with pytest.raises(again):
            build_cli_once(str(go), tmp_path, limit)
    assert calls.read_text().count("build") == builds


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse", "PostToolUseFailure"])
def test_claude_long_turn_crosses_expiry_with_slow_native_renewal(
    preloop_cli: str,
    tmp_path: Path,
    issuer: Issuer,
    event: str,
) -> None:
    """The watcher publishes a renewal that arrives after the tool hook exits."""
    claude = tmp_path / ".claude"
    claude.mkdir()
    settings = claude / "settings.json"
    store = claude / ".credentials.json"
    uploaded = Event()
    requests: list[int] = []
    calls: list[str] = []
    principal = "fixture-principal"
    model_id = "fixture-model"
    pair = issuer.issue(1)

    class Gateway(BaseHTTPRequestHandler):
        def reply(self, body: dict, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            calls.append(f"GET {path}")
            if path.endswith("/credentials/marker"):
                self.reply(
                    {
                        "credential_type": KIND,
                        "expires": expires,
                        "has_refresh_token": False,
                    }
                )
            elif path.endswith("/agents"):
                self.reply(
                    {
                        "items": [
                            {
                                "id": "fixture-agent",
                                "display_name": "Claude Code",
                                "session_source_type": "claude_code",
                                "session_source_id": principal,
                                "lifecycle_state": "active",
                            }
                        ]
                    }
                )
            elif path.endswith("/ai-models"):
                self.reply(
                    [
                        {
                            "id": model_id,
                            "name": "Claude Code",
                            "credential_type": KIND,
                            "credentials_secret_id": "fixture-secret",
                            "meta_data": {"managed_agent_id": "fixture-agent"},
                        }
                    ]
                )
            elif path == "/model":
                status = (
                    200 if uploaded.is_set() or time.time() * 1000 < expires else 503
                )
                requests.append(status)
                self.reply({}, status)
            else:
                self.reply({}, 404)

        def do_PUT(self) -> None:  # noqa: N802
            calls.append(f"PUT {self.path}")
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            payload = body.get("credential_payload", {})
            if (
                self.path != f"/api/v1/ai-models/{model_id}"
                or self.headers.get("Authorization") != "Bearer synthetic-operator"
                or payload.get("refresh") is not None
                or payload.get("expires", 0) <= expires
            ):
                self.reply({}, 400)
                return
            uploaded.set()
            self.reply({"id": model_id})

        def log_message(self, format: str, *args: object) -> None:
            """Keep requests out of test output."""

    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
        import httpx

        url = f"http://127.0.0.1:{server.server_port}"
        route = {"env": {"ANTHROPIC_BASE_URL": url + "/anthropic"}}
        settings.write_text(json.dumps(route))
        state_dir = tmp_path / ".preloop/agents/state"
        state_dir.mkdir(parents=True)
        name = hashlib.sha1(f"claude code\0{settings}".encode()).hexdigest()[:16]
        after_tool = event != "PreToolUse"
        expires = int(time.time() * 1000) + (250 if after_tool else 3_000)
        store.write_text(
            json.dumps(
                {
                    "claudeAiOauth": {
                        "accessToken": pair["access_token"],
                        "refreshToken": pair["refresh_token"],
                        "expiresAt": expires,
                    }
                }
            )
        )
        (state_dir / f"{name}.json").write_text(
            json.dumps(
                {
                    "agent_name": "Claude Code",
                    "config_path": str(settings),
                    "runtime_principal_id": principal,
                    "managed_server_url": url + "/mcp/v1",
                    "managed_config": route,
                    "claude_oauth_credential_source": "file",
                    "claude_oauth_synced_local_expires_ms": expires,
                    "claude_oauth_synced_server_expires_ms": expires,
                    "claude_oauth_sync_model_ids": [model_id],
                }
            )
        )
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            assert httpx.get(url + "/model", trust_env=False).status_code == 200
            if after_tool:
                # The only tool in this turn took the local login past expiry.
                time.sleep(max(0, expires / 1000 - time.time() + 0.05))
            result = subprocess.run(
                [preloop_cli, "agents", "subscription-sync"]
                + (["--after-tool"] if after_tool else []),
                input=json.dumps({"hook_event_name": event, "session_id": "same-turn"}),
                env={
                    "HOME": str(tmp_path),
                    "PATH": os.defpath,
                    "CLAUDE_CONFIG_DIR": str(claude),
                    "PRELOOP_DISABLE_TELEMETRY": "true",
                    "PRELOOP_URL": url,
                    "PRELOOP_TOKEN": "synthetic-operator",
                },
                text=True,
                capture_output=True,
                timeout=9,
            )
            assert result.returncode == 0 and not result.stdout
            assert not uploaded.is_set()
            time.sleep(max(0, expires / 1000 - time.time() + 0.05))
            assert httpx.get(url + "/model", trust_env=False).status_code == 503
            run_claude(store, issuer, expires + 100)
            assert uploaded.wait(timeout=6), (
                f"the watcher did not publish the renewed login: {calls}"
            )
            assert httpx.get(url + "/model", trust_env=False).status_code == 200
            assert requests == [200, 503, 200]
            assert list(issuer.uses.values()) == [1]
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize(
    "source", ["stored-login", "environment", "dedicated-gateway-grant"]
)
def test_cli_subscription_lifecycle(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    issuer: Issuer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    preloop_cli: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Drive the built CLI through the authenticated app and the gateway resolver."""
    from preloop.services.model_gateway_auth import ModelGatewayAuthContext
    from preloop.services.openai_gateway import OpenAIGatewayService

    pty = pytest.importorskip("pty")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "claude"
    stub.write_text(STUB.read_text().replace("/usr/bin/env python3", sys.executable))
    stub.chmod(0o700)
    # macOS Keychain ignores HOME. A hermetic PATH contains only the stub.
    security = bin_dir / "security"
    security.write_text("#!/bin/sh\nexit 44\n")
    security.chmod(0o700)
    root = tmp_path / ".claude"
    root.mkdir()
    (root / "settings.json").write_text('{"model":"claude-sonnet-4-5"}')
    pair = issuer.issue(1)
    now = int(time.time() * 1000)
    store = root / ".credentials.json"
    store.write_text(
        json.dumps(
            {
                "claudeAiOauth": {
                    "accessToken": pair["access_token"],
                    "refreshToken": pair["refresh_token"],
                    "expiresAt": now + 60000,
                }
            }
        )
    )
    starts = tmp_path / "starts"
    terminal = []
    errors = []
    drop_delivery_reply = Event()

    class Bridge(BaseHTTPRequestHandler):
        def forward(self) -> None:
            """Send each CLI request through FastAPI and its test transaction."""
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            result = client.request(
                self.command,
                self.path,
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": self.headers.get("Authorization", ""),
                },
            )
            if (
                drop_delivery_reply.is_set()
                and result.is_success
                and self.path.split("?", 1)[0].endswith("/prepare-hand-back")
            ):
                drop_delivery_reply.clear()
                self.close_connection = True
                return
            if result.is_error:
                errors.append(result.text)
            self.send_response(result.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(result.content)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = forward  # noqa: N815

        def log_message(self, format: str, *args: object) -> None:
            """Suppress access logging in the test bridge."""

    with ThreadingHTTPServer(("127.0.0.1", 0), Bridge) as bridge:
        worker = Thread(target=bridge.serve_forever)
        worker.start()
        env = {
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "PATH": str(bin_dir),
            "PRELOOP_TOKEN": "synthetic-session",
            "PRELOOP_URL": f"http://127.0.0.1:{bridge.server_port}",
            "PRELOOP_DISABLE_TELEMETRY": "true",
            "PRELOOP_DISCOVERY_REPORT": "0",
            "HTTP_PROXY": "http://127.0.0.1:9",
            "HTTPS_PROXY": "http://127.0.0.1:9",
            "NO_PROXY": "127.0.0.1,localhost",
            "TERM": "dumb",
            "TEST_SUBSCRIPTION_TOKEN_URL": issuer.url,
            "TEST_CLAUDE_STORE": str(store),
            "TEST_CLAUDE_TIME_MS": str(now),
            "TEST_CLAUDE_STARTS": str(starts),
        }

        if source == "environment":
            env["CLAUDE_CODE_OAUTH_TOKEN"] = issuer.issue(2)["access_token"]

        def cli(*args: str, success: bool = True) -> str:
            """Answer the review at a local pseudo-terminal."""
            master, slave = pty.openpty()
            try:
                os.write(master, b"\n" * 24)
                result = subprocess.run(
                    [preloop_cli, "agents", *args],
                    stdin=slave,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env=env,
                    cwd=tmp_path,
                    timeout=35,
                )
            finally:
                os.close(master)
                os.close(slave)
            output = result.stdout.decode(errors="replace")
            terminal.append(output)
            assert not any(token in output for token in issuer.material)
            assert (result.returncode == 0) == success, output
            return output

        onboard = (
            "onboard",
            "Claude Code",
            "--level",
            "full",
            "--model",
            "anthropic/claude-sonnet-4-5",
            "--skip-live-validate",
            "--no-report-extensions",
            "--no-agent-control",
            "--no-runner",
            "--plain",
        )
        try:
            if source == "stored-login":
                valid = store.read_bytes()
                expired = json.loads(valid)
                expired["claudeAiOauth"]["expiresAt"] = 1
                store.write_text(json.dumps(expired))
                assert "Open Claude Code once" in " ".join(
                    cli(*onboard, success=False).split()
                )
                assert not starts.exists() and not issuer.uses
                store.write_bytes(valid)
            if source == "dedicated-gateway-grant":
                store.unlink()
                crud.crud_ai_model.create_with_account(
                    db_session,
                    account_id=test_user.account_id,
                    obj_in={
                        "name": "Dedicated subscription",
                        "provider_name": "anthropic",
                        "model_identifier": "claude-sonnet-4-5",
                        "meta_data": {
                            "gateway": {
                                "enabled": True,
                                "model_alias": "anthropic/dedicated",
                            }
                        },
                        "credential_type": KIND,
                        "credential_payload": {
                            "access": pair["access_token"],
                            "refresh": pair["refresh_token"],
                            "expires": now + 60000,
                            "refresh_owner": "gateway",
                        },
                    },
                )
                onboard = tuple(
                    "anthropic/dedicated"
                    if part == "anthropic/claude-sonnet-4-5"
                    else part
                    for part in onboard
                )
            review = cli(*onboard)
            if source == "environment":
                assert (
                    "Preloop will store the access token from CLAUDE_CODE_OAUTH_TOKEN."
                    in review
                )
            elif source == "stored-login":
                assert "Claude Code keeps its refresh token." in review
            rows = crud.crud_ai_model.get_by_account(
                db_session, account_id=test_user.account_id
            )
            family = [row for row in rows if row.credential_type == KIND]
            assert len(family) >= (1 if source == "dedicated-gateway-grant" else 2)
            secret_id = family[0].credentials_secret_id
            assert all(row.credentials_secret_id == secret_id for row in family)
            crud.crud_ai_model.create_with_account(
                db_session,
                account_id=test_user.account_id,
                obj_in={
                    "name": "Additional account model",
                    "provider_name": "anthropic",
                    "model_identifier": "additional-account-model",
                    "credentials_secret_id": secret_id,
                },
            )
            agent_list = client.get("/api/v1/agents")
            assert agent_list.status_code == 200
            (enrolled,) = agent_list.json()["items"]
            host = socket.gethostname().strip().split(".", 1)[0].lower()
            assert enrolled["display_name"] == f"Claude Code on {host}"
            assert "offboard" in cli(
                "remove", enrolled["display_name"], "--force", success=False
            )
            gateway = OpenAIGatewayService(
                db_session, ModelGatewayAuthContext(token="synthetic", user=test_user)
            )
            assert not starts.exists()

            class AfterExpiry(datetime):
                @classmethod
                def now(cls, tz: tzinfo | None = None) -> datetime:
                    """Move only the gateway's credential clock beyond the stored expiry."""
                    return datetime.now(tz) + timedelta(minutes=2)

            monkeypatch.setattr(secret_service, "datetime", AfterExpiry)
            if source == "environment":
                with ThreadPoolExecutor(max_workers=1) as pool:
                    renewing = pool.submit(run_claude, store, issuer, now + 60001)
                    assert (
                        gateway._anthropic_oauth_passthrough_token(family[0])
                        == env["CLAUDE_CODE_OAUTH_TOKEN"]
                    )
                    assert renewing.result(timeout=10)
                before = store.read_bytes()
                cli("sync-credentials", "Claude Code")
                cli("offboard", "Claude Code", "--yes", "--remove-model", "yes")
                assert store.read_bytes() == before
                assert list(issuer.uses.values()) == [1]
            elif source == "dedicated-gateway-grant":
                assert (
                    gateway._anthropic_oauth_passthrough_token(family[0])
                    != pair["access_token"]
                )
                assert sum(issuer.uses.values()) == 1
                drop_delivery_reply.set()
                cli(
                    "offboard",
                    "Claude Code",
                    "--yes",
                    "--remove-model",
                    "yes",
                    success=False,
                )
                assert not drop_delivery_reply.is_set()
                assert not store.exists()
                for row in family:
                    assert (
                        secret_service.get_secret_service().resolve_ai_model_credentials(
                            row, db=db_session, allow_refresh=True
                        )
                        is None
                    )
                cli("offboard", "Claude Code", "--yes", "--remove-model", "yes")
                installed = json.loads(store.read_bytes())["claudeAiOauth"]
                assert run_claude(store, issuer, installed["expiresAt"] + 1)
                assert list(issuer.uses.values()) == [1, 1]
                onboard = tuple(
                    "anthropic/claude-sonnet-4-5"
                    if part == "anthropic/dedicated"
                    else part
                    for part in onboard
                )
            else:
                from preloop.services.openai_gateway import ModelGatewayAPIError

                with ThreadPoolExecutor(max_workers=1) as pool:
                    renewing = pool.submit(run_claude, store, issuer, now + 60001)
                    with pytest.raises(ModelGatewayAPIError):
                        gateway._anthropic_oauth_passthrough_token(family[0])
                    assert renewing.result(timeout=10)
                # Model traffic returns to service on the native lifecycle
                # events alone. No permission hook or sync command is needed.
                for event in ("SessionStart", "UserPromptSubmit"):
                    hook = subprocess.run(
                        [
                            preloop_cli,
                            "agents",
                            "permission-hook",
                            "session",
                            "--source",
                            "claude_code",
                        ],
                        input=json.dumps(
                            {"hook_event_name": event, "session_id": "example-session"}
                        ),
                        cwd=tmp_path,
                        env=env,
                        text=True,
                        capture_output=True,
                        timeout=10,
                        check=True,
                    )
                    assert not any(
                        token in hook.stdout + hook.stderr for token in issuer.material
                    )
                assert gateway._anthropic_oauth_passthrough_token(family[0])
                before = store.read_bytes()
                cli("offboard", "Claude Code", "--yes", "--remove-model", "yes")
                assert store.read_bytes() == before
                active = json.loads(before)["claudeAiOauth"]
                renewed = run_claude(store, issuer, active["expiresAt"] + 1)
                assert renewed and list(issuer.uses.values()) == [1, 1]
            assert crud.crud_secret_reference.get(db_session, id=secret_id) is None
            cli(*onboard)
            fresh = [
                row
                for row in crud.crud_ai_model.get_by_account(
                    db_session, account_id=test_user.account_id
                )
                if row.credential_type == KIND
            ]
            assert fresh and all(
                row.credentials_secret_id != secret_id for row in fresh
            )
        finally:
            bridge.shutdown()
            worker.join()
    assert not any(
        token in caplog.text + "".join(errors + terminal) for token in issuer.material
    )


def test_detach_subscription_on_agent_removal(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Detachment prunes enrollments and preserves a flow's model."""
    from tests.services.test_subscription_owner_flow_use import (
        _agent,
        _flow,
        _subscription_model,
    )

    agent = _agent(db_session, test_user.account_id, test_user.id, "example")
    model = _subscription_model(db_session, test_user.account_id, agent)
    agent.lifecycle_state = "decommissioned"
    model.meta_data = {
        **model.meta_data,
        "onboarding_subscription_owner": str(agent.id),
    }
    flow = _flow(db_session, test_user.account_id, test_user.id, model)
    enrollment_ids = [
        crud.crud_managed_agent_enrollment.create_for_agent(
            db_session,
            account_id=test_user.account_id,
            agent_id=agent.id,
            created_by_user_id=test_user.id,
            enrollment_type="cli_managed_config",
            status=state,
        ).id
        for state in ("restored", "expired")
    ]
    agent_id, model_id, flow_id, secret_id = (
        agent.id,
        model.id,
        flow.id,
        model.credentials_secret_id,
    )
    path = f"/api/v1/agents/{agent_id}"
    assert client.delete(path).status_code == 409
    assert all(
        db_session.get(models.ManagedAgentEnrollment, key) for key in enrollment_ids
    )
    response = client.delete(path, params={"detach_subscriptions": True})
    assert response.status_code == 200
    assert "model" in response.json()["message"].lower()
    assert db_session.get(models.ManagedAgent, agent_id) is None
    assert not any(
        db_session.get(models.ManagedAgentEnrollment, key) for key in enrollment_ids
    )
    assert not crud.crud_managed_agent_ai_model_binding.list_for_agent(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=str(agent_id),
        include_inactive=True,
    )
    db_session.refresh(model)
    assert "onboarding_subscription_owner" not in model.meta_data
    assert model.credentials_secret_id == secret_id
    assert db_session.get(models.Flow, flow_id).ai_model_id == model_id


def test_pending_handback_preserves_recovery_agent(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A pending transfer must finish before the CLI loses its recovery path."""
    from tests.services.test_subscription_owner_flow_use import (
        _agent,
        _subscription_model,
    )

    agent = _agent(db_session, test_user.account_id, test_user.id, "example")
    model = _subscription_model(db_session, test_user.account_id, agent)
    crud.crud_secret_reference.freeze_for_handback(
        db_session,
        secret=model.credentials_secret,
        user_id=test_user.id,
        sealed="fixture",
    )
    response = client.delete(f"/api/v1/agents/{agent.id}?detach_subscriptions=true")
    assert response.status_code == 409 and "pending" in response.text
    assert crud.crud_ai_model.agent_subscription_models(
        db_session, account_id=agent.account_id, agent_id=agent.id
    ) == [model]
