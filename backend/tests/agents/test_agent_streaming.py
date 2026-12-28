"""Tests for agent log streaming functionality."""

from unittest.mock import AsyncMock, patch, MagicMock
import pytest
from aiohttp import ClientPayloadError
from kubernetes_asyncio.client.rest import ApiException

from preloop.agents.container import ContainerAgentExecutor


@pytest.fixture
def mock_docker():
    """Mock aiodocker Docker client."""
    with patch("preloop.agents.container.aiodocker.Docker") as mock:
        docker_instance = AsyncMock()
        mock.return_value = docker_instance

        # Mock containers API
        mock_containers = AsyncMock()
        docker_instance.containers = mock_containers

        # Mock images API
        mock_images = AsyncMock()
        docker_instance.images = mock_images

        yield docker_instance


@pytest.fixture
def container_executor():
    """Create a ContainerAgentExecutor instance."""
    config = {
        "max_iterations": 10,
        "timeout": 3600,
    }
    return ContainerAgentExecutor(
        agent_type="test-agent",
        config=config,
        image="test-image:latest",
        use_kubernetes=False,
    )


@pytest.fixture
def k8s_executor():
    """Create a Kubernetes ContainerAgentExecutor instance."""
    config = {
        "max_iterations": 10,
        "timeout": 3600,
    }
    return ContainerAgentExecutor(
        agent_type="test-agent",
        config=config,
        image="test-image:latest",
        use_kubernetes=True,
    )


class TestDockerLogStreaming:
    """Test Docker log streaming functionality."""

    @pytest.mark.asyncio
    async def test_stream_docker_logs_success(self, container_executor, mock_docker):
        """Test streaming logs from a Docker container."""
        mock_container = AsyncMock()

        # Mock streaming logs
        async def mock_log_stream(*args, **kwargs):
            # Simulate streaming log lines
            for line in [b"Line 1\n", b"Line 2\n", b"Line 3\n"]:
                yield line

        mock_container.log = mock_log_stream
        mock_docker.containers.get = AsyncMock(return_value=mock_container)

        # Collect streamed lines
        lines = []
        async for line in container_executor.stream_logs("container-123"):
            lines.append(line)

        assert len(lines) == 3
        assert lines[0] == "Line 1"
        assert lines[1] == "Line 2"
        assert lines[2] == "Line 3"
        mock_docker.containers.get.assert_called_once_with("container-123")

    @pytest.mark.asyncio
    async def test_the_server_log_never_holds_the_text_of_a_run(
        self, container_executor, mock_docker, caplog
    ):
        """Lines are masked on their way out, so none may be logged before."""
        container = AsyncMock()

        async def stream(*args, **kwargs):
            yield b"password is hunter2-example\n"

        container.log = stream
        mock_docker.containers.get = AsyncMock(return_value=container)
        # The adapter's logger has its own level, so set it on that one.
        with caplog.at_level("DEBUG", logger=container_executor.logger.name):
            lines = [line async for line in container_executor.stream_logs("c" * 12)]

        assert len(lines) == 1
        assert "total lines: 1" in caplog.text
        assert "hunter2-example" not in caplog.text

    @pytest.mark.asyncio
    async def test_stream_docker_logs_empty_lines_filtered(
        self, container_executor, mock_docker
    ):
        """Test that empty lines are filtered out."""
        mock_container = AsyncMock()

        async def mock_log_stream(*args, **kwargs):
            for line in [b"Line 1\n", b"\n", b"Line 2\n", b"", b"Line 3\n"]:
                yield line

        mock_container.log = mock_log_stream
        mock_docker.containers.get = AsyncMock(return_value=mock_container)

        lines = []
        async for line in container_executor.stream_logs("container-123"):
            lines.append(line)

        # Empty lines should be filtered
        assert len(lines) == 3
        assert lines == ["Line 1", "Line 2", "Line 3"]

    @pytest.mark.asyncio
    async def test_stream_docker_logs_string_format(
        self, container_executor, mock_docker
    ):
        """Test that string logs (not bytes) are handled correctly."""
        mock_container = AsyncMock()

        async def mock_log_stream(*args, **kwargs):
            # Some aiodocker versions return strings instead of bytes
            for line in ["String line 1\n", "String line 2\n", "String line 3\n"]:
                yield line

        mock_container.log = mock_log_stream
        mock_docker.containers.get = AsyncMock(return_value=mock_container)

        lines = []
        async for line in container_executor.stream_logs("container-123"):
            lines.append(line)

        assert len(lines) == 3
        assert lines[0] == "String line 1"
        assert lines[1] == "String line 2"
        assert lines[2] == "String line 3"

    @pytest.mark.asyncio
    async def test_stream_docker_logs_unicode(self, container_executor, mock_docker):
        """Test streaming logs with unicode characters."""
        mock_container = AsyncMock()

        async def mock_log_stream(*args, **kwargs):
            for line in [b"Hello \xf0\x9f\x91\x8b\n", b"Testing \xe2\x9c\x93\n"]:
                yield line

        mock_container.log = mock_log_stream
        mock_docker.containers.get = AsyncMock(return_value=mock_container)

        lines = []
        async for line in container_executor.stream_logs("container-123"):
            lines.append(line)

        assert len(lines) == 2
        assert "👋" in lines[0]
        assert "✓" in lines[1]

    @pytest.mark.asyncio
    async def test_stream_docker_logs_handles_docker_error(
        self, container_executor, mock_docker
    ):
        """Test that streaming handles Docker errors gracefully."""
        from aiodocker.exceptions import DockerError

        mock_docker.containers.get = AsyncMock(
            side_effect=DockerError(500, {"message": "Container not found"})
        )

        # Should yield error message instead of crashing
        lines = []
        async for line in container_executor.stream_logs("container-123"):
            lines.append(line)

        assert len(lines) > 0
        assert "[ERROR]" in lines[0]
        assert "Failed to stream logs" in lines[0]

    @pytest.mark.asyncio
    async def test_stream_docker_logs_handles_unexpected_error(
        self, container_executor, mock_docker
    ):
        """Test that streaming handles unexpected errors gracefully."""
        mock_container = AsyncMock()

        async def mock_log_stream(*args, **kwargs):
            yield b"Line 1\n"
            raise ValueError("Unexpected error")

        mock_container.log = mock_log_stream
        mock_docker.containers.get = AsyncMock(return_value=mock_container)

        lines = []
        async for line in container_executor.stream_logs("container-123"):
            lines.append(line)

        # Should get first line and then error
        assert len(lines) >= 1
        assert lines[0] == "Line 1"
        # The error should be caught and logged


class TestKubernetesLogStreaming:
    """Test Kubernetes log streaming functionality."""

    @pytest.mark.asyncio
    async def test_stream_kubernetes_logs_success(self, k8s_executor):
        """Test streaming logs from a Kubernetes pod."""
        with patch("preloop.agents.container.KUBERNETES_AVAILABLE", True):
            with patch("preloop.agents.container.config") as mock_config:
                with patch("preloop.agents.container.client") as mock_client:
                    # Mock K8s API initialization
                    mock_config.load_incluster_config = MagicMock()
                    mock_batch_api = AsyncMock()
                    mock_core_api = AsyncMock()
                    mock_client.BatchV1Api.return_value = mock_batch_api
                    mock_client.CoreV1Api.return_value = mock_core_api

                    # Mock pod listing
                    mock_pod = MagicMock()
                    mock_pod.metadata.name = "test-pod-123"
                    mock_pods_list = MagicMock()
                    mock_pods_list.items = [mock_pod]
                    mock_core_api.list_namespaced_pod = AsyncMock(
                        return_value=mock_pods_list
                    )

                    # Mock log streaming response
                    mock_response = AsyncMock()

                    async def mock_content():
                        for line in [b"K8s Line 1\n", b"K8s Line 2\n", b"K8s Line 3\n"]:
                            yield line

                    mock_response.content = mock_content()
                    mock_core_api.read_namespaced_pod_log = AsyncMock(
                        return_value=mock_response
                    )

                    # Collect streamed lines
                    lines = []
                    async for line in k8s_executor.stream_logs("job-name"):
                        lines.append(line)

                    assert len(lines) == 3
                    assert lines[0] == "K8s Line 1"
                    assert lines[1] == "K8s Line 2"
                    assert lines[2] == "K8s Line 3"

    @pytest.mark.asyncio
    async def test_stream_kubernetes_logs_no_pods(self, k8s_executor, monkeypatch):
        """Test streaming when no pods are found."""
        # Exercise every retry without spending a minute on real wall-clock waits.
        sleep = AsyncMock()
        monkeypatch.setattr("preloop.agents.container.asyncio.sleep", sleep)
        with patch("preloop.agents.container.KUBERNETES_AVAILABLE", True):
            with patch("preloop.agents.container.config") as mock_config:
                with patch("preloop.agents.container.client") as mock_client:
                    mock_config.load_incluster_config = MagicMock()
                    mock_batch_api = AsyncMock()
                    mock_core_api = AsyncMock()
                    mock_client.BatchV1Api.return_value = mock_batch_api
                    mock_client.CoreV1Api.return_value = mock_core_api

                    # Mock empty pod list
                    mock_pods_list = MagicMock()
                    mock_pods_list.items = []
                    mock_core_api.list_namespaced_pod = AsyncMock(
                        return_value=mock_pods_list
                    )

                    lines = []
                    async for line in k8s_executor.stream_logs("job-name"):
                        lines.append(line)

                    assert len(lines) == 1
                    assert "[WARN]" in lines[0]
                    assert "No pods found" in lines[0]
                    assert mock_core_api.list_namespaced_pod.await_count == 60
                    assert sleep.await_count == 59
                    assert all(call.args == (1,) for call in sleep.await_args_list)

    @pytest.mark.asyncio
    async def test_stream_kubernetes_logs_handles_api_exception(self, k8s_executor):
        """Test that streaming handles Kubernetes API exceptions."""
        from kubernetes_asyncio.client.rest import ApiException

        with patch("preloop.agents.container.KUBERNETES_AVAILABLE", True):
            with patch("preloop.agents.container.config") as mock_config:
                with patch("preloop.agents.container.client") as mock_client:
                    mock_config.load_incluster_config = MagicMock()
                    mock_batch_api = AsyncMock()
                    mock_core_api = AsyncMock()
                    mock_client.BatchV1Api.return_value = mock_batch_api
                    mock_client.CoreV1Api.return_value = mock_core_api

                    # Mock API exception with proper ApiException class
                    api_error = ApiException(status=404, reason="Not Found")
                    mock_core_api.list_namespaced_pod = AsyncMock(side_effect=api_error)

                    lines = []
                    async for line in k8s_executor.stream_logs("job-name"):
                        lines.append(line)

                    assert len(lines) > 0
                    assert "[WARN]" in lines[0] or "[ERROR]" in lines[0]


class _Log:
    """One answer of the log API: lines, then an ordinary end or an error."""

    def __init__(self, *lines, error=None):
        self.lines, self.error, self.closed = lines, error, False
        self.content = self._read()

    async def _read(self):
        for line in self.lines:
            yield line
        if self.error:
            raise self.error

    def close(self):
        self.closed = True


def _stamp(second, text, nanos="000000001"):
    return f"2026-12-28T11:59:{second:02d}.{nanos}Z {text}\n".encode()


def _pod(finished):
    pod = MagicMock()
    pod.metadata.name = "agent-pod"
    state = pod.status.container_statuses.__getitem__.return_value.state
    state.running, state.terminated = not finished, finished
    return pod


async def _follow(executor, monkeypatch, logs, pods):
    """Stream one job whose log API and pod status answer in the given order."""
    sleep = AsyncMock()
    monkeypatch.setattr("preloop.agents.container.asyncio.sleep", sleep)
    core = AsyncMock()
    core.list_namespaced_pod.return_value = MagicMock(items=[_pod(False)])
    core.read_namespaced_pod.side_effect = pods
    core.read_namespaced_pod_log.side_effect = logs
    executor._k8s_core_api = core
    monkeypatch.setattr(executor, "_init_kubernetes_clients", AsyncMock())
    lines = [line async for line in executor.stream_logs("job")]
    return [str(line) for line in lines], core, sleep


class TestKubernetesLogReopening:
    """A followed log that ends early is opened again while the agent runs."""

    @pytest.mark.asyncio
    async def test_log_that_ends_early_is_opened_again(self, k8s_executor, monkeypatch):
        """The 2026-12-28 loss: the stream ended after the banner, without an error."""
        logs = [
            _Log(_stamp(0, "banner")),
            _Log(_stamp(0, "banner"), _stamp(3, "git diff"), _stamp(4, "review")),
            _Log(_stamp(4, "review"), _stamp(5, "done")),
            _Log(_stamp(5, "done")),
        ]
        pods = [_pod(False), _pod(False), _pod(True), _pod(True)]
        lines, core, _ = await _follow(k8s_executor, monkeypatch, logs, pods)
        assert lines == ["banner", "git diff", "review", "done"]
        calls = core.read_namespaced_pod_log.await_args_list
        assert "since_seconds" not in calls[0].kwargs
        assert all(call.kwargs["since_seconds"] >= 30 for call in calls[1:])
        assert all(log.closed for log in logs)

    @pytest.mark.asyncio
    async def test_equal_lines_and_equal_stamps_are_kept_apart(
        self, k8s_executor, monkeypatch
    ):
        same = [_stamp(1, "tick"), _stamp(1, "tick")]
        logs = [
            _Log(*same),
            _Log(*same, _stamp(1, "tick"), _stamp(1, "tock", nanos="000000002")),
            _Log(),
        ]
        lines, _, _ = await _follow(
            k8s_executor, monkeypatch, logs, [_pod(False), _pod(True), _pod(True)]
        )
        assert lines == ["tick", "tick", "tick", "tock"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error", [TimeoutError(), ClientPayloadError("cut"), ApiException(status=500)]
    )
    async def test_broken_connection_is_not_the_end(
        self, k8s_executor, monkeypatch, error
    ):
        logs = [
            _Log(_stamp(0, "a"), error=error),
            _Log(_stamp(0, "a"), _stamp(1, "b")),
            _Log(),
        ]
        lines, _, _ = await _follow(
            k8s_executor, monkeypatch, logs, [_pod(False), _pod(True), _pod(True)]
        )
        assert lines == ["a", "b"]

    @pytest.mark.asyncio
    async def test_finished_log_ends_when_a_read_brings_nothing_new(
        self, k8s_executor, monkeypatch
    ):
        """One clean end is no proof: the read of a finished log can be cut too."""
        logs = [
            _Log(_stamp(0, "a")),
            _Log(_stamp(0, "a"), _stamp(1, "b")),
            _Log(_stamp(1, "b"), _stamp(2, "c")),
            _Log(_stamp(2, "c")),
        ]
        lines, core, sleep = await _follow(
            k8s_executor, monkeypatch, logs, [_pod(True)] * 4
        )
        assert lines == ["a", "b", "c"]
        assert core.read_namespaced_pod_log.await_count == 4
        sleep.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("finished", [False, True])
    async def test_line_cut_in_the_middle_is_completed(
        self, k8s_executor, monkeypatch, finished
    ):
        logs = [
            _Log(_stamp(0, "a"), _stamp(1, "whole line")[:-6]),
            _Log(_stamp(0, "a"), _stamp(1, "whole line")),
            _Log(),
        ]
        lines, _, _ = await _follow(
            k8s_executor, monkeypatch, logs, [_pod(finished), _pod(True), _pod(True)]
        )
        assert lines == ["a", "whole line"]

    @pytest.mark.asyncio
    async def test_last_line_without_newline_is_kept(self, k8s_executor, monkeypatch):
        end = _stamp(1, "no newline").rstrip()
        logs = [_Log(_stamp(0, "a"), end), _Log(end), _Log(end)]
        lines, _, _ = await _follow(
            k8s_executor, monkeypatch, logs, [_pod(True), _pod(True)]
        )
        assert lines == ["a", "no newline"]

    @pytest.mark.asyncio
    async def test_empty_read_of_a_finished_log_is_repeated(
        self, k8s_executor, monkeypatch
    ):
        logs = [_Log(), _Log(_stamp(0, "a")), _Log()]
        lines, _, _ = await _follow(k8s_executor, monkeypatch, logs, [_pod(True)] * 3)
        assert lines == ["a"]

    @pytest.mark.asyncio
    async def test_last_line_that_is_cut_differently_each_time_ends(
        self, k8s_executor, monkeypatch
    ):
        end = _stamp(1, "no newline").rstrip()
        logs = [_Log(_stamp(0, "a"), *([end] if i % 2 else [])) for i in range(30)]
        lines, core, _ = await _follow(
            k8s_executor, monkeypatch, logs, [_pod(True)] * 30
        )
        assert lines == ["a", "no newline"]
        assert core.read_namespaced_pod_log.await_count == 4

    @pytest.mark.asyncio
    async def test_cut_copy_of_a_sent_line_is_not_sent_again(
        self, k8s_executor, monkeypatch
    ):
        cut = _stamp(0, "whole line")[:-6]
        logs = [_Log(_stamp(0, "whole line")), _Log(cut), _Log(cut)]
        lines, _, _ = await _follow(k8s_executor, monkeypatch, logs, [_pod(True)] * 3)
        assert lines == ["whole line"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("log_error", [None, TimeoutError()])
    async def test_unreadable_pod_status_is_reported(
        self, k8s_executor, monkeypatch, log_error
    ):
        """An empty or silent log must not hide that the status never answers."""
        lines, core, _ = await _follow(
            k8s_executor,
            monkeypatch,
            [_Log(error=log_error) for _ in range(20)],
            [_pod(False)] + [ApiException(status=500)] * 20,
        )
        assert len(lines) == 1 and lines[0].startswith("[ERROR] Failed to stream logs")
        assert core.read_namespaced_pod.await_count == 11

    @pytest.mark.asyncio
    async def test_quiet_agent_is_followed_for_as_long_as_it_runs(
        self, k8s_executor, monkeypatch
    ):
        logs = [_Log(error=TimeoutError()) for _ in range(30)]
        logs += [_Log(_stamp(0, "at last")), _Log(), _Log()]
        lines, _, _ = await _follow(
            k8s_executor, monkeypatch, logs, [_pod(False)] * 31 + [_pod(True)] * 2
        )
        assert lines == ["at last"]

    @pytest.mark.asyncio
    async def test_removed_pod_ends_the_log_quietly(self, k8s_executor, monkeypatch):
        lines, _, _ = await _follow(
            k8s_executor,
            monkeypatch,
            [_Log(_stamp(0, "a"))],
            [_pod(False), ApiException(status=404)],
        )
        assert lines == ["a"]

    @pytest.mark.asyncio
    async def test_log_api_that_stays_down_is_reported(self, k8s_executor, monkeypatch):
        lines, core, sleep = await _follow(
            k8s_executor,
            monkeypatch,
            [ApiException(status=500)] * 20,
            [_pod(False)] * 21,
        )
        assert len(lines) == 1 and lines[0].startswith("[ERROR] Failed to stream logs")
        assert core.read_namespaced_pod_log.await_count == 10
        assert max(call.args[0] for call in sleep.await_args_list) == 15.0


class TestStreamLogsUnified:
    """Test the unified stream_logs interface."""

    @pytest.mark.asyncio
    async def test_stream_logs_routes_to_docker(self, container_executor, mock_docker):
        """Test that stream_logs routes to Docker implementation."""
        mock_container = AsyncMock()

        async def mock_log_stream(*args, **kwargs):
            yield b"Docker log\n"

        mock_container.log = mock_log_stream
        mock_docker.containers.get = AsyncMock(return_value=mock_container)

        lines = []
        async for line in container_executor.stream_logs("container-123"):
            lines.append(line)

        assert len(lines) == 1
        assert lines[0] == "Docker log"

    @pytest.mark.asyncio
    async def test_stream_logs_routes_to_kubernetes(self, k8s_executor):
        """Test that stream_logs routes to Kubernetes implementation."""
        with patch("preloop.agents.container.KUBERNETES_AVAILABLE", True):
            with patch("preloop.agents.container.config") as mock_config:
                with patch("preloop.agents.container.client") as mock_client:
                    mock_config.load_incluster_config = MagicMock()
                    mock_batch_api = AsyncMock()
                    mock_core_api = AsyncMock()
                    mock_client.BatchV1Api.return_value = mock_batch_api
                    mock_client.CoreV1Api.return_value = mock_core_api

                    mock_pod = MagicMock()
                    mock_pod.metadata.name = "test-pod"
                    mock_pods_list = MagicMock()
                    mock_pods_list.items = [mock_pod]
                    mock_core_api.list_namespaced_pod = AsyncMock(
                        return_value=mock_pods_list
                    )

                    mock_response = AsyncMock()

                    async def mock_content():
                        yield b"K8s log\n"

                    mock_response.content = mock_content()
                    mock_core_api.read_namespaced_pod_log = AsyncMock(
                        return_value=mock_response
                    )

                    lines = []
                    async for line in k8s_executor.stream_logs("job-name"):
                        lines.append(line)

                    assert len(lines) == 1
                    assert lines[0] == "K8s log"
