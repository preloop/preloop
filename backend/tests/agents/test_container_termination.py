"""Authoritative runtime termination evidence beats historical agent logs."""

from dataclasses import asdict
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from preloop.agents.base import AgentExecutionResult, AgentStatus
from preloop.agents.container import ContainerAgentExecutor
from preloop.services.flow_failure_category import derive_failure_category
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator


FINISHED = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
LOGS = [
    "Attempt 1 failed with status 504. Retrying...",
    "I have completed the first change and will now run tests.",
]


def pod(
    name: str,
    reason: str,
    exit_code: int,
    created: int = 1,
    memory: str | None = "4Gi",
) -> SimpleNamespace:
    """Build a pod with a sidecar first and an explicitly named agent."""

    def container(name: str, reason: str, exit_code: int) -> SimpleNamespace:
        return SimpleNamespace(
            name=name,
            container_id=f"containerd://{name}",
            state=SimpleNamespace(
                terminated=SimpleNamespace(
                    reason=reason,
                    message="",
                    exit_code=exit_code,
                    signal=9,
                    started_at=FINISHED,
                    finished_at=FINISHED,
                )
            ),
        )

    return SimpleNamespace(
        metadata=SimpleNamespace(
            name=name, creation_timestamp=FINISHED.replace(day=created)
        ),
        spec=SimpleNamespace(
            containers=[
                SimpleNamespace(
                    name=container_name,
                    resources=SimpleNamespace(limits=limits),
                )
                for container_name, limits in (
                    ("sidecar", {"memory": "128Mi"}),
                    ("agent", {"memory": memory} if memory else None),
                )
            ]
        ),
        status=SimpleNamespace(
            container_statuses=[
                container("sidecar", "OOMKilled", 137),
                container("agent", reason, exit_code),
            ]
        ),
    )


def kubernetes_executor(pods: list[SimpleNamespace]) -> ContainerAgentExecutor:
    """Never initialize live Kubernetes clients or access the default context."""
    executor = ContainerAgentExecutor("test", {}, "test-image", use_kubernetes=True)
    executor._init_kubernetes_clients = AsyncMock()
    executor._k8s_core_api = AsyncMock()
    executor._k8s_core_api.list_namespaced_pod.return_value = SimpleNamespace(
        items=pods
    )
    executor.get_status = AsyncMock(return_value=AgentStatus.FAILED)
    executor._get_kubernetes_terminal_logs = AsyncMock(return_value=LOGS)
    return executor


def assert_oom(result: AgentExecutionResult) -> None:
    assert result.status == AgentStatus.FAILED
    assert result.exit_code == 137
    assert "OOMKilled" in result.error_message
    assert "memory" in result.error_message.lower()
    assert result.failure_analysis.transient is False
    assert (
        derive_failure_category(
            status="FAILED",
            error_message=result.error_message,
            failure_analysis=asdict(result.failure_analysis),
        )
        == "runner_error"
    )
    orchestrator = FlowExecutionOrchestrator(MagicMock(), "flow", {}, AsyncMock())
    orchestrator.execution_logger = MagicMock()
    orchestrator.execution_logger.get_actions_taken.return_value = []
    orchestrator.execution_logger.get_agent_output_lines.return_value = LOGS
    assert (
        orchestrator._retry_decision(
            {
                "status": "FAILED",
                "exit_code": 137,
                "error_message": result.error_message,
                "failure_analysis": asdict(result.failure_analysis),
            }
        )
        is not None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [AgentStatus.FAILED, AgentStatus.SUCCEEDED])
@pytest.mark.parametrize("logs", [LOGS, []])
async def test_kubernetes_oom_overrides_old_provider_error_and_progress(
    status: AgentStatus, logs: list[str]
) -> None:
    executor = kubernetes_executor([pod("test-pod", "OOMKilled", 137)])
    executor.get_status.return_value = status
    executor._get_kubernetes_terminal_logs.return_value = logs
    result = await executor.get_result("test-job")
    assert_oom(result)
    assert result.termination.container_name == "agent"
    assert result.termination.container_id == "containerd://agent"
    assert result.termination.pod_name == "test-pod"
    assert result.termination.reason == "OOMKilled"
    assert result.termination.signal == 9
    assert result.termination.finished_at == FINISHED.isoformat()


@pytest.mark.asyncio
async def test_bare_exit_137_does_not_prove_oom() -> None:
    executor = kubernetes_executor([pod("test-pod", "Error", 137)])
    result = await executor.get_result("test-job")
    assert result.termination.oom_killed is False
    assert "OOMKilled" not in result.error_message


@pytest.mark.asyncio
async def test_successful_agent_ignores_sidecar_oom_and_previous_pod() -> None:
    executor = kubernetes_executor(
        [
            pod("old-pod", "OOMKilled", 137),
            pod("new-pod", "Completed", 0, created=2),
        ]
    )
    executor.get_status.return_value = AgentStatus.SUCCEEDED
    executor._get_kubernetes_terminal_logs.return_value = ["Work completed"]
    result = await executor.get_result("test-job")
    assert result.status == AgentStatus.SUCCEEDED
    assert result.exit_code == 0
    assert result.termination.pod_name == "new-pod"
    assert result.termination.oom_killed is False
    assert result.error_message is None


@pytest.mark.asyncio
async def test_missing_agent_status_does_not_use_sidecar() -> None:
    sidecar_only = pod("test-pod", "Completed", 0)
    sidecar_only.status.container_statuses.pop()
    result = await kubernetes_executor([sidecar_only]).get_result("test-job")
    assert result.exit_code is None
    assert result.termination is None
    assert "OOMKilled" not in result.error_message


@pytest.mark.asyncio
@pytest.mark.parametrize("oom_killed", [True, False])
async def test_docker_uses_oom_flag_not_exit_code(oom_killed: bool) -> None:
    executor = ContainerAgentExecutor("test", {}, "test-image", use_kubernetes=False)
    docker = AsyncMock()
    executor._get_docker_client = AsyncMock(return_value=docker)
    container = docker.containers.get.return_value
    container.show.return_value = {
        "Id": "container-id",
        "Name": "/agent-test",
        "State": {
            "ExitCode": 137,
            "OOMKilled": oom_killed,
            "FinishedAt": FINISHED.isoformat(),
            "Error": "misleading error",
        },
    }
    executor.get_status = AsyncMock(return_value=AgentStatus.FAILED)
    executor.get_logs = AsyncMock(return_value=LOGS)
    result = await executor.get_result("container-id")
    assert result.termination.oom_killed is oom_killed
    assert result.termination.container_name == "agent-test"
    assert result.termination.finished_at == FINISHED.isoformat()
    if oom_killed:
        assert_oom(result)
    else:
        assert "OOMKilled" not in result.error_message


HOSTED_WITH_POOL = (
    "The agent ran out of memory and the run was stopped. The limit is 4 GB.\n\n"
    "The agent program and every command it starts share this memory. Preloop did "
    "not record which of them used it.\n\n"
    "If this flow runs tests, builds, large installs or language servers, change "
    "its prompt, setup commands or checks so that fewer test or build workers run "
    "at once, or split the work into smaller runs. If it runs nothing like that, "
    "run it again: the agent program's own memory use differs from run to run. "
    "If this flow can use a private runner, you can also move it to one on a "
    "machine with more memory.\n\n"
    "Technical detail: OOMKilled, exit code 137."
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hosted", "agent_type", "advice", "absent"),
    [
        ("1", "opencode", "private runner", "AGENT_MEMORY_LIMIT"),
        # No private runner starts this harness, so the way out is not offered.
        ("1", "gemini", "smaller runs", "private runner"),
        ("", "opencode", "AGENT_MEMORY_LIMIT", "private runner"),
    ],
)
async def test_memory_kill_offers_only_what_the_reader_can_do(
    monkeypatch: pytest.MonkeyPatch,
    hosted: str,
    agent_type: str,
    advice: str,
    absent: str,
) -> None:
    """A hosted user cannot raise the limit; an installation's operator can."""
    monkeypatch.setenv("PRELOOP_HOSTED", hosted)
    executor = kubernetes_executor([pod("test-pod", "OOMKilled", 137)])
    executor.agent_type = agent_type
    message = (await executor.get_result("test-job")).error_message
    assert message.splitlines()[0] == (
        "The agent ran out of memory and the run was stopped. The limit is 4 GB."
    )
    assert advice in message
    assert absent not in message
    if agent_type == "opencode" and hosted:
        assert message == HOSTED_WITH_POOL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("memory", "shown"),
    [
        ("4Gi", " The limit is 4 GB."),
        ("1536Mi", " The limit is 1.5 GB."),
        ("512Mi", " The limit is 512 MB."),
        (None, ""),
        ("many", ""),
    ],
)
async def test_memory_kill_states_the_limit_the_pod_had(
    monkeypatch: pytest.MonkeyPatch, memory: str | None, shown: str
) -> None:
    """The applied limit is read from the pod, not from today's setting."""
    monkeypatch.setenv("AGENT_MEMORY_LIMIT", "64Gi")
    executor = kubernetes_executor([pod("test-pod", "OOMKilled", 137, memory=memory)])
    message = (await executor.get_result("test-job")).error_message
    assert message.splitlines()[0] == (
        f"The agent ran out of memory and the run was stopped.{shown}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host_config", "shown"),
    [
        ({"Memory": 2 * 1024**3}, " The limit is 2 GB."),
        ({"Memory": 0}, ""),
        (None, ""),
    ],
)
async def test_docker_memory_kill_states_the_container_limit(
    host_config: dict[str, int] | None, shown: str
) -> None:
    executor = ContainerAgentExecutor("test", {}, "test-image", use_kubernetes=False)
    docker = AsyncMock()
    executor._get_docker_client = AsyncMock(return_value=docker)
    docker.containers.get.return_value.show.return_value = {
        "Id": "container-id",
        "State": {"ExitCode": 137, "OOMKilled": True},
        **({"HostConfig": host_config} if host_config is not None else {}),
    }
    executor.get_status = AsyncMock(return_value=AgentStatus.FAILED)
    executor.get_logs = AsyncMock(return_value=LOGS)
    message = (await executor.get_result("container-id")).error_message
    assert message.splitlines()[0] == (
        f"The agent ran out of memory and the run was stopped.{shown}"
    )
