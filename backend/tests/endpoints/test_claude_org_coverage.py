"""Cross-layer checks for organization delivery with core services only."""

from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.agents import remote_runner
from preloop.models import models
from preloop.models.crud import crud_flow_runner
from preloop.plugins import base
from preloop.services.runner_service import hash_runner_token
from tests.endpoints import test_claude_org_bootstrap as bootstrap
from tests.endpoints import claude_org_device_support as devices
from tests.endpoints import test_claude_org_plugin_reports as reports
from tests.flow_fixtures import flow_run

# Reuse the claim suite's admin setup and device authentication fixtures.
account_admin = devices.account_admin
org = devices.org
real_client = devices.real_client
device_token = bootstrap.device_token


def test_core_plugin_report(
    client: TestClient, org: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=an organization device reports inventory with proprietary plugins off;
    fails_when=the missing authorizer causes a 503 or the skill disappears;
    no_claim=the test client supplies the admin identity for reading inventory.
    """
    monkeypatch.setenv("DISABLE_PROPRIETARY_PLUGINS", "true")
    monkeypatch.setattr(base, "_plugin_manager", None)
    assert base.get_plugin_manager().get_service("discovery_report_authorizer") is None
    claim = devices._claim(client, org["key"], devices._claim_body(org["id"]))
    assert claim.status_code == 200
    response = client.post(
        reports.REPORT,
        headers=bootstrap._auth(claim.json()["token"]),
        json=reports._report([reports._ext("skill", "example")]),
    )
    assert response.status_code == 200
    assert [row["extension_id"] for row in reports._rows(client)] == ["example"]


def test_shared_container_ref_at_capacity(
    client: TestClient, org: dict[str, str]
) -> None:
    """protects=one shared pool and OS user consume one seat slot across claims;
    fails_when=a retry at five devices fails, duplicates a row or lifts the cap
    for an unrelated host; no_claim=the plugin hashes PRELOOP_DEVICE_REF upstream.
    """

    def claim(ref: str) -> Any:
        body = devices._claim_body(
            org["id"], plugin_device_ref=devices._ref(ref), os="linux"
        )
        return devices._claim(client, org["key"], body)

    first = claim("image-pool")
    assert first.status_code == 200
    for host in range(4):
        assert claim(f"container-{host}").status_code == 200
    again = claim("image-pool")
    assert again.status_code == 200
    assert again.json()["device_id"] == first.json()["device_id"]
    assert again.json()["token"] != first.json()["token"]
    assert claim("another-host").status_code == 409
    page = client.get(f"{devices.API}/{org['id']}/devices").json()
    assert page["total"] == 5
    assert sum(row["id"] == first.json()["device_id"] for row in page["items"]) == 1


@pytest.mark.asyncio
async def test_queued_flow_waits_for_user_runner(
    real_client: TestClient,
    device_token: str,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=an inventory runner cannot receive a queued flow even with consent;
    fails_when=dispatch pushes to it or a matching user runner misses the retry;
    no_claim=the outgoing WebSocket push is captured, no agent is launched.
    """
    result = bootstrap._enrolled(real_client, device_token)
    inventory = crud_flow_runner.get(db_session, id=result["runner_id"])
    inventory.flow_execution_consent = "always"
    inventory.capabilities = {"docker_available": True}
    inventory.accept_untagged = True
    bootstrap._online(db_session, inventory)
    flow, execution = flow_run(db_session, test_user.account_id)
    executor = remote_runner.RemoteRunnerExecutor(
        "codex",
        {},
        db=db_session,
        account_id=test_user.account_id,
        pool="auto",
        flow=flow,
        execution=execution,
    )
    push = AsyncMock()
    monkeypatch.setattr(remote_runner, "_push_job", push)
    ref = await executor.start(
        {"execution_id": str(execution.id), "flow_id": str(flow.id)}
    )
    assert ref == f"runner:queued:auto:{execution.id}"
    assert await executor.get_status(ref) == remote_runner.AgentStatus.PENDING
    push.assert_not_awaited()
    assert execution.runner_id is None

    user = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "registered_by_user_id": test_user.id,
            "name": "user-runner",
            "flow_execution_consent": "always",
            "token_hash": hash_runner_token("synthetic-user-runner"),
            "capabilities": {"docker_available": True},
            "accept_untagged": True,
            "labels": [],
        },
    )
    bootstrap._online(db_session, user)
    assert await executor.get_status(ref) == remote_runner.AgentStatus.STARTING
    push.assert_awaited_once()
    assert push.await_args.args[0] == user.id
    assert execution.runner_id == user.id
    assert (
        crud_flow_runner.get_assignment(
            db_session, runner_id=user.id, execution_id=execution.id
        )
        is not None
    )
