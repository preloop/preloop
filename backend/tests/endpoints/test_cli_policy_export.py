"""Exercise the Go CLI against the mounted policy endpoints."""

import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn
import yaml
from fastapi import FastAPI
from sqlalchemy.orm import Session

from preloop.models import models


def test_cli_policy_export_diff_and_prune(
    app: FastAPI, tmp_path: Path, db_session: Session, test_user: models.User
) -> None:
    """Round-trip a policy and verify additive apply, pruning and retained history."""
    go = shutil.which("go")
    if go is None:
        pytest.skip("Go is needed to exercise the CLI")
    config = models.ToolConfiguration(
        account_id=test_user.account_id, tool_name="get_issue", tool_source="builtin"
    )
    workflow = models.ApprovalWorkflow(
        account_id=test_user.account_id, name="Review", workflow_type="simple"
    )
    db_session.add_all([config, workflow])
    db_session.flush()
    rule = models.ToolAccessRule(
        account_id=test_user.account_id,
        tool_configuration_id=config.id,
        condition_type="simple",
        condition_expression="true",
        action="deny",
    )
    history = models.ApprovalRequest(
        account_id=test_user.account_id,
        tool_configuration_id=config.id,
        approval_workflow_id=workflow.id,
        tool_name=config.tool_name,
        tool_args={},
        status="declined",
    )
    db_session.add_all([rule, history])
    db_session.commit()
    tool_id, rule_id, history_id = config.id, rule.id, history.id
    cli = Path(__file__).resolve().parents[3] / "cli"
    binary = tmp_path / "preloop"
    env = {
        **os.environ,
        "PRELOOP_DISABLE_TELEMETRY": "true",
        "PRELOOP_CONFIG_DIR": str(tmp_path),
    }
    subprocess.run(
        [go, "build", "-o", str(binary), "./cmd/preloop"],
        cwd=cli,
        env=env,
        check=True,
        timeout=120,
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        thread.start()

        def policy(*args: str) -> str:
            return subprocess.run(
                [
                    str(binary),
                    "--url",
                    f"http://127.0.0.1:{port}",
                    "--token",
                    "synthetic-token",
                    "policy",
                    *args,
                ],
                env=env,
                check=True,
                timeout=30,
                text=True,
                stdout=subprocess.PIPE,
            ).stdout

        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            output = tmp_path / "policy.yaml"
            policy("export", "-o", str(output))
            document = yaml.safe_load(output.read_text())
            assert document["metadata"]["name"] == "Exported Policy"
            assert any(row["name"] == "get_issue" for row in document["tools"])
            output.write_text(
                yaml.safe_dump(
                    {
                        "metadata": document["metadata"],
                        "version": document["version"],
                        "tools": [],
                    }
                )
            )
            assert "$.tools[name=get_issue,source=builtin]" in policy(
                "diff", str(output)
            )
            policy("apply", str(output), "--yes")
            db_session.expire_all()
            assert db_session.get(models.ToolConfiguration, tool_id) is not None
            assert "1 removed" in policy("apply", str(output), "--yes", "--prune")
            db_session.expire_all()
            assert db_session.get(models.ToolConfiguration, tool_id) is None
            assert db_session.get(models.ToolAccessRule, rule_id) is None
            retained = db_session.get(models.ApprovalRequest, history_id)
            assert retained is not None and retained.tool_configuration_id is None
        finally:
            server.should_exit = True
            thread.join(10)
