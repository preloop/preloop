"""Run the Go bootstrap against the real loopback API and PostgreSQL."""

import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from tests.endpoints import test_claude_org_devices as devices

# Reuse the claim suite's admin setup and device authentication fixtures.
account_admin = devices.account_admin
org = devices.org
real_client = devices.real_client


@pytest.mark.skipif(
    os.getenv("PRELOOP_TEST_ORG_STACK") != "1", reason="requires Go and PostgreSQL"
)
@pytest.mark.parametrize("removal", ["offboarded", "opted_out"])
def test_go_bootstrap_lifecycle(
    client: TestClient,
    real_client: TestClient,
    org: dict[str, str],
    tmp_path: Path,
    removal: str,
) -> None:
    """protects=the CLI and API agree on enrollment, repeat, report and removal;
    fails_when=the real API rejects a call, duplicates the device, or records
    the wrong result; no_claim=Go substitutes the service manager and hardware.
    """
    claim = devices._claim(real_client, org["key"], devices._claim_body(org["id"]))
    assert claim.status_code == 200
    token = tmp_path / "device.json"
    token.touch(mode=0o600)
    token.write_text(claim.json()["token"])
    # The fixture app already owns its lifespan and transaction. Only the
    # device and runner requests come over the socket, with real bearer auth.
    server = uvicorn.Server(
        uvicorn.Config(
            real_client.app, lifespan="off", access_log=False, log_config=None
        )
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while (
                not server.started and worker.is_alive() and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            assert server.started
            subprocess.run(
                [
                    "go",
                    "test",
                    "./internal/cmd",
                    "-count=1",
                    "-run",
                    "^TestOrgBootstrapLocalStack$",
                ],
                cwd=Path(__file__).resolve().parents[3] / "cli",
                env={
                    **os.environ,
                    "PRELOOP_DISABLE_TELEMETRY": "true",
                    "PRELOOP_TEST_ORG_URL": f"http://127.0.0.1:{sock.getsockname()[1]}",
                    "PRELOOP_TEST_DEVICE_FILE": str(token),
                    "PRELOOP_TEST_REMOVAL": removal,
                },
                check=True,
                timeout=300,
            )
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            token.unlink(missing_ok=True)
    assert not worker.is_alive()
    page = client.get(f"{devices.API}/{org['id']}/devices").json()
    assert page["total"] == 1
    assert page["items"][0]["bootstrap_state"] == removal
