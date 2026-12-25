"""A run that parks keeps something to continue from, however early it parks."""

import os
import signal
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from preloop.agents.container import (
    K8S_ARTIFACT_WRAPPER_SCRIPT,
    K8S_INNER_SCRIPT_ENV_PREFIX,
    KUBERNETES_STOP_GRACE_SECONDS,
    ContainerAgentExecutor,
    chunked_env,
)
from preloop.config import settings
from preloop.models.crud import flow_artifact
from preloop.services import flow_orchestrator
from preloop.services.checkpoint_runtime import checkpoint_context
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

NOW = datetime(2026, 12, 25, 12, 0)


def test_the_kubernetes_wrapper_outlives_a_stop_until_the_agent_saved(
    tmp_path: Path,
) -> None:
    """Deleting the Job must not end the pod before the final checkpoint."""
    inner = f"""
trap 'sleep 0.5; echo saved > {tmp_path}/checkpoint' EXIT
echo started > {tmp_path}/started
sleep 60
"""
    process = subprocess.Popen(
        ["bash", "-c", K8S_ARTIFACT_WRAPPER_SCRIPT],
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            **chunked_env(K8S_INNER_SCRIPT_ENV_PREFIX, inner),
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not (tmp_path / "started").exists():
            assert time.monotonic() < deadline, "the agent script never started"
            time.sleep(0.05)
        # The credential bootstrap forwards the kubelet's signal to the group.
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=30)
        assert (tmp_path / "checkpoint").exists()
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)


@pytest.mark.parametrize(
    ("direct", "kubernetes", "expected"),
    [
        (False, True, None),
        (True, False, 0.0),
        (True, True, KUBERNETES_STOP_GRACE_SECONDS),
    ],
)
def test_only_a_runtime_that_saves_itself_is_waited_for(
    direct: bool, kubernetes: bool, expected: float | None
) -> None:
    executor = object.__new__(ContainerAgentExecutor)
    executor._direct_checkpoints = direct
    executor.use_kubernetes = kubernetes
    assert executor.park_checkpoint_grace_seconds == expected


def _parking(monkeypatch: pytest.MonkeyPatch) -> FlowExecutionOrchestrator:
    """An orchestrator whose execution has an unconfirmed park request."""
    orch = FlowExecutionOrchestrator(
        db=MagicMock(),
        flow_id=str(uuid4()),
        trigger_event_data={},
        nats_client=AsyncMock(),
    )
    orch.flow = MagicMock(account_id=uuid4())
    orch.execution_log = MagicMock(id=uuid4())
    orch.execution_logger = MagicMock()
    monkeypatch.setattr(
        orch, "_read_pending_park_request", lambda: {"request_id": uuid4()}
    )
    monkeypatch.setattr(orch, "_capture_result_artifact", AsyncMock(return_value=None))
    monkeypatch.setattr(orch, "_publish_update", AsyncMock())
    monkeypatch.setattr(orch, "_chain_consumed_seconds", lambda: 0)
    monkeypatch.setattr(flow_orchestrator, "PARK_CHECKPOINT_POLL_SECONDS", 0.01)
    return orch


@pytest.mark.asyncio
async def test_a_park_waits_for_the_last_checkpoint_of_the_stopped_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A periodic capture still uploading at the stop is not the final one."""
    orch = _parking(monkeypatch)
    artifact_id = uuid4()
    events: list[str] = []
    stored: list[Any] = [None]
    # One poll sees nothing, one the periodic capture, one the final capture,
    # and only then is the runtime gone.
    polls = iter(
        [
            None,
            (artifact_id, NOW),
            (artifact_id, NOW + timedelta(seconds=2)),
        ]
    )

    async def is_stopped(_: str) -> bool:
        upload = next(polls, "gone")
        if upload == "gone":
            events.append("gone")
            return True
        stored[0] = upload
        return False

    monkeypatch.setattr(flow_artifact, "checkpoint_stamp", lambda *_, **__: stored[0])
    executor = SimpleNamespace(
        park_checkpoint_grace_seconds=30.0,
        stop=AsyncMock(side_effect=lambda _: events.append("stop")),
        is_stopped=is_stopped,
    )

    result = await orch._park_if_requested(executor, "job", 12.0)

    assert result is not None and result["status"] == "WAITING_FOR_HUMAN"
    assert events == ["stop", "gone"]
    assert stored[0] == (artifact_id, NOW + timedelta(seconds=2))


@pytest.mark.asyncio
async def test_a_park_ends_with_a_runtime_that_saved_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Snapshots turned off or too large do not cost the whole grace period."""
    orch = _parking(monkeypatch)
    old = (uuid4(), NOW)
    monkeypatch.setattr(flow_artifact, "checkpoint_stamp", lambda *_, **__: old)
    executor = SimpleNamespace(is_stopped=AsyncMock(return_value=True))

    started = time.monotonic()
    saved = await orch._await_park_checkpoint(executor, "job", old, 30.0)

    assert saved is False
    assert time.monotonic() - started < 5


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [False, RuntimeError("api unavailable")])
async def test_a_park_does_not_wait_forever_for_a_runtime(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    """A runtime that never confirms its exit still parks."""
    orch = _parking(monkeypatch)
    monkeypatch.setattr(flow_artifact, "checkpoint_stamp", lambda *_, **__: None)
    executor = SimpleNamespace(
        park_checkpoint_grace_seconds=0.05,
        stop=AsyncMock(),
        is_stopped=AsyncMock(side_effect=lambda _: _raise_or(answer)),
    )

    result = await orch._park_if_requested(executor, "job", 12.0)

    assert result is not None and result["status"] == "WAITING_FOR_HUMAN"
    assert executor.is_stopped.await_count > 1


def _raise_or(answer: Any) -> Any:
    """Return an answer, or raise it when it is an error."""
    if isinstance(answer, Exception):
        raise answer
    return answer


def _artifact(**values: Any) -> SimpleNamespace:
    """A stored checkpoint row with only what a resume reads."""
    fields: dict[str, Any] = {
        "ciphertext": b"sealed",
        "manifest": {},
        "availability": "available",
        "legal_hold": False,
        "expires_at": datetime.now(UTC) + timedelta(hours=1),
        **values,
    }
    return SimpleNamespace(**fields)


def _resume_context(**values: Any) -> dict[str, Any]:
    return {
        "account_id": str(uuid4()),
        "flow_id": str(uuid4()),
        "execution_id": str(uuid4()),
        "checkpoint_resume_authorized": True,
        "trigger_event_data": {"_resume": {"execution_id": str(uuid4())}},
        **values,
    }


@pytest.mark.parametrize(
    "stored",
    [
        None,
        _artifact(ciphertext=None, availability="expired"),
        _artifact(expires_at=datetime(2026, 1, 1, tzinfo=UTC)),
    ],
    ids=["never-saved", "released", "expired"],
)
def test_an_approved_run_without_a_checkpoint_starts_from_a_fresh_checkout(
    monkeypatch: pytest.MonkeyPatch, stored: Any
) -> None:
    """A decision never ends the run that asked for it."""
    monkeypatch.setattr(settings, "flow_artifact_direct_upload", True)
    monkeypatch.setattr(flow_artifact, "latest", lambda *_, **__: stored)
    context = _resume_context(platform_park_resume=True)

    env = checkpoint_context(MagicMock(), context)

    assert "PRELOOP_CHECKPOINT_GET_TOKEN" not in env
    assert "PRELOOP_CHECKPOINT_PUT_TOKEN" in env
    assert context["park_checkpoint_missing"] is True


def test_other_resumes_still_need_their_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a recorded decision authorizes continuing without saved work."""
    monkeypatch.setattr(settings, "flow_artifact_direct_upload", True)
    monkeypatch.setattr(flow_artifact, "latest", lambda *_, **__: None)
    with pytest.raises(ValueError, match="workspace_checkpoint_missing"):
        checkpoint_context(MagicMock(), _resume_context())


def test_the_agent_is_told_its_workspace_is_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orch = _parking(monkeypatch)
    context = {"prompt": "Review the change."}

    orch._state_missing_park_checkpoint(context)

    assert context["prompt"].startswith("Review the change.\n\nNOTE:")
    assert "fresh checkout" in context["prompt"]
    orch.execution_logger.log_milestone.assert_called_once_with(
        "resumed_without_checkpoint", {}
    )
