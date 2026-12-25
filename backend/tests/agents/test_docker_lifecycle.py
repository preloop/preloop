"""Cross-worker cold pulls, handoff and labelled-container retention."""

from collections.abc import AsyncIterator
import asyncio
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import aiodocker
import pytest
from aiodocker.exceptions import DockerError
from aiohttp import web
from aiohttp.test_utils import TestServer
from sqlalchemy.orm import Session

from preloop.agents import docker_lifecycle as lifecycle
from preloop.agents.container import ContainerAgentExecutor
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_flow_execution


@pytest.mark.asyncio
async def test_two_executions_share_a_cold_pull() -> None:
    docker = AsyncMock()
    docker.system.info.return_value = {"ID": "fixture"}
    in_pull, finish = asyncio.Event(), asyncio.Event()
    available = False

    async def inspect_image(image: str) -> dict:
        if not available:
            raise DockerError(404, "missing")
        return {"Id": image}

    async def pull(image: str, *, stream: bool) -> AsyncIterator[dict]:
        assert stream
        yield {"status": "pulling"}
        nonlocal available
        in_pull.set()
        await finish.wait()
        available = True

    docker.images.inspect.side_effect = inspect_image
    docker.images.pull = MagicMock(side_effect=pull)
    progress: list[int] = []
    report = AsyncMock(side_effect=progress.append)
    first = asyncio.create_task(lifecycle.ensure_agent_image(docker, "image", report))
    await asyncio.wait_for(in_pull.wait(), 3)
    second = asyncio.create_task(lifecycle.ensure_agent_image(docker, "image", report))
    await asyncio.sleep(0)
    finish.set()
    await asyncio.gather(first, second)
    docker.images.pull.assert_called_once()
    assert progress == [0, 0]


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [True, False])
async def test_pull_failure_is_reported(
    timeout: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = AsyncMock()
    docker.system.info.return_value = {"ID": "fixture"}
    docker.images.inspect.side_effect = DockerError(404, "missing")

    async def pull(image: str, *, stream: bool) -> AsyncIterator[dict]:
        assert stream
        yield {"status": "pulling"}
        if timeout:
            await asyncio.sleep(5)
        raise DockerError(403, "registry denied")

    docker.images.pull = MagicMock(side_effect=pull)
    monkeypatch.setenv("AGENT_IMAGE_PULL_TIMEOUT_SECONDS", "1")
    reason = "exceeded 1s" if timeout else "registry denied"
    with pytest.raises(RuntimeError, match=reason):
        await lifecycle.ensure_agent_image(docker, "image", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["created", "running", "exited"])
async def test_reclaim_finds_runtime_after_worker_exit(state: str) -> None:
    executor = ContainerAgentExecutor("fixture", {}, "image")
    docker = AsyncMock()
    executor._docker_client = docker
    container = docker.containers.get.return_value
    container.id = "id"
    container.show.return_value = {
        "Config": {
            "Labels": {
                lifecycle.EXECUTION_LABEL: "run",
                lifecycle.FLOW_LABEL: "flow",
                lifecycle.AGENT_LABEL: "fixture",
            }
        },
        "State": {"Status": state},
    }
    result = await executor.find_launch(
        "docker:agent-run", execution_id="run", flow_id="flow"
    )
    if state == "created":
        assert result is None
        container.delete.assert_awaited_once()
    else:
        assert result == "id"
        container.delete.assert_not_awaited()
    container.start.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,age,instance,artifact_failure,expect_removal",
    [
        ("RUNNING", 48, "fixture", False, False),
        ("FAILED", 23, "fixture", False, False),
        ("FAILED", 24, "fixture", False, True),
        ("FAILED", 24, "fixture", True, True),
        ("SUCCEEDED", 0, "fixture", False, True),
        ("SUCCEEDED", 48, "fixture", True, False),
        (None, 48, "fixture", False, True),
        (None, 48, "other", False, False),
        (None, 48, None, False, False),
    ],
)
async def test_sweep_respects_ownership_and_failed_retention(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    status: str | None,
    age: int,
    instance: str | None,
    artifact_failure: bool,
    expect_removal: bool,
) -> None:
    docker, container, foreign = AsyncMock(), AsyncMock(), AsyncMock()
    owner, flow = uuid4(), uuid4()
    labels = {
        lifecycle.EXECUTION_LABEL: str(owner),
        lifecycle.FLOW_LABEL: str(flow),
        lifecycle.AGENT_LABEL: "fixture",
    }
    if instance:
        labels[lifecycle.INSTANCE_LABEL] = instance
    container.show.return_value = {
        "Config": {"Labels": labels},
        "State": {"Status": "exited"},
    }
    foreign.show.return_value = {
        "Config": {"Labels": {}},
        "State": {"Status": "exited"},
    }
    container.log = MagicMock(return_value=AsyncMock())
    docker.containers.list.return_value = [container, foreign]
    monkeypatch.setattr(lifecycle, "instance_id", lambda: "fixture")
    # FlowExecution.end_time is stored as a UTC timestamp without time zone.
    ended = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=age)
    monkeypatch.setattr(
        crud_flow_execution,
        "container_lifetime",
        lambda *args, **kwargs: (
            (flow, status, ended, artifact_failure) if status else None
        ),
    )
    await lifecycle.remove_finished_containers(docker, db=db_session)
    assert container.delete.await_count == int(expect_removal)
    foreign.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_is_observed_from_the_agent_container_not_the_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pulled image with the container still waiting has not started."""
    from types import SimpleNamespace as Record

    from kubernetes_asyncio.client.rest import ApiException

    agent = ContainerAgentExecutor("fixture", {}, "image", use_kubernetes=True)
    agent._k8s_core_api = AsyncMock()
    status = AsyncMock(return_value="STARTING")
    monkeypatch.setattr(agent, "_read_status", status)
    assert agent.start_observed is None

    def pod(**state: object) -> Record:
        fields = {"running": None, "terminated": None, "waiting": None, **state}
        return Record(
            items=[
                Record(
                    status=Record(
                        container_statuses=[
                            Record(name="agent", state=Record(**fields))
                        ]
                    )
                )
            ]
        )

    await agent.get_status("fixture")
    assert agent.start_observed is False

    # Image ready, so the Job reads as RUNNING, but the container is waiting.
    status.return_value = "RUNNING"
    agent._k8s_core_api.list_namespaced_pod.return_value = pod(
        waiting=Record(reason="ContainerCreating")
    )
    await agent.get_status("fixture")
    assert agent.start_observed is False

    agent._k8s_core_api.list_namespaced_pod.side_effect = ApiException(status=500)
    await agent.get_status("fixture")
    assert agent.start_observed is None

    agent._k8s_core_api.list_namespaced_pod.side_effect = None
    agent._k8s_core_api.list_namespaced_pod.return_value = pod(running=Record())
    await agent.get_status("fixture")
    assert agent.start_observed is True

    # Settled: later reads do not ask the API server again.
    calls = agent._k8s_core_api.list_namespaced_pod.await_count
    await agent.get_status("fixture")
    assert agent._k8s_core_api.list_namespaced_pod.await_count == calls


@pytest.mark.asyncio
async def test_kubelet_pull_timeout_reports_reason_and_stops_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kubelet's pull clock survives monitor adoption."""
    from types import SimpleNamespace as Record

    agent = ContainerAgentExecutor("fixture", {}, "image", use_kubernetes=True)
    agent.pull_progress = AsyncMock()
    agent._k8s_core_api = AsyncMock()
    start = datetime.now(timezone.utc) - timedelta(seconds=12)
    waiting = Record(reason="ImagePullBackOff", message="registry unavailable")
    pod = Record(
        metadata=Record(uid="pod"),
        status=Record(
            start_time=start,
            container_statuses=[
                Record(
                    name="agent",
                    state=Record(running=None, terminated=None, waiting=waiting),
                )
            ],
        ),
    )
    agent._k8s_core_api.list_namespaced_pod.return_value = Record(items=[pod])
    event = Record(
        reason="Pulling",
        first_timestamp=start,
        involved_object=Record(field_path="spec.containers{agent}"),
    )
    agent._k8s_core_api.list_namespaced_event.return_value = Record(items=[event])
    stop = AsyncMock()
    monkeypatch.setattr(agent, "_stop_kubernetes_pod", stop)
    monkeypatch.setenv("AGENT_IMAGE_PULL_TIMEOUT_SECONDS", "5")
    assert await agent._kubernetes_pull_status("fixture") == "FAILED"
    result = await agent.get_result("fixture")
    assert (
        result.error_message == "Pulling agent image exceeded 5s: registry unavailable"
    )
    stop.assert_awaited_once_with("fixture")
    assert agent.pull_progress.await_args.args[0] >= 12


@pytest.mark.asyncio
async def test_failed_pull_is_shared_but_later_execution_can_retry() -> None:
    docker = AsyncMock()
    docker.system.info.return_value = {"ID": "fixture"}
    docker.images.inspect.side_effect = DockerError(404, "missing")
    image = f"example.com/fixture:{uuid4()}"
    pulling, finish = asyncio.Event(), asyncio.Event()

    async def pull(name: str, *, stream: bool) -> AsyncIterator[dict]:
        pulling.set()
        await finish.wait()
        yield {"error": "registry unavailable"}

    docker.images.pull = MagicMock(side_effect=pull)
    first = asyncio.create_task(lifecycle.ensure_agent_image(docker, image, None))
    await asyncio.wait_for(pulling.wait(), 3)
    second = asyncio.create_task(lifecycle.ensure_agent_image(docker, image, None))
    await asyncio.sleep(0.1)
    finish.set()
    outcomes = await asyncio.gather(first, second, return_exceptions=True)
    assert all(
        isinstance(exc, RuntimeError) and "registry unavailable" in str(exc)
        for exc in outcomes
    )
    docker.images.pull.assert_called_once()
    with pytest.raises(RuntimeError, match="registry unavailable"):
        await lifecycle.ensure_agent_image(docker, image, None)
    assert docker.images.pull.call_count == 2


def test_nested_cold_pull_uses_one_pinned_connection(db_session: Session) -> None:
    """Leave the worker pool available for heartbeats at full concurrency."""
    from sqlalchemy.engine import Engine

    engine = db_session.get_bind()
    engine = engine if isinstance(engine, Engine) else engine.engine
    with crud_flow_execution.runtime_lease(
        db_session, key=f"flow-run:{uuid4()}"
    ) as run:
        assert run
        checked_out = engine.pool.checkedout()
        with crud_flow_execution.runtime_lease(
            db_session, key=f"agent-image:{uuid4()}"
        ) as pull:
            assert pull
            assert engine.pool.checkedout() == checked_out


@pytest.fixture
def no_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Compose install's worker: no Docker host and no socket."""
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr("aiodocker.docker._sock_search_paths", [])
    monkeypatch.setattr(
        "aiodocker.Docker._get_docker_context_endpoint", lambda *_args: None
    )


@pytest.mark.asyncio
async def test_a_launch_without_docker_says_to_connect_a_runner(
    no_docker: None,
) -> None:
    """The failed run names the way out instead of a bare AssertionError."""
    executor = ContainerAgentExecutor("codex", {}, "agent:latest")
    with pytest.raises(lifecycle.DockerUnavailableError, match="private runner"):
        await executor._get_docker_client()


@pytest.mark.asyncio
async def test_a_sweep_without_docker_has_nothing_to_do(no_docker: None) -> None:
    """A server that starts no containers does not log a failure every pass."""
    await lifecycle.sweep_docker_agents(MagicMock())


class _VolumeDaemon:
    """The volume routes of a Docker daemon, spoken to by the real client."""

    def __init__(self, volumes: list[dict[str, str]], in_use: set[str]) -> None:
        self.volumes = {volume["Name"]: volume for volume in volumes}
        self.in_use = in_use
        self.lists = 0

    async def version(self, _request: web.Request) -> web.Response:
        return web.json_response({"ApiVersion": "1.48"})

    async def list(self, _request: web.Request) -> web.Response:
        self.lists += 1
        return web.json_response({"Volumes": list(self.volumes.values())})

    async def show(self, request: web.Request) -> web.Response:
        return web.json_response(self.volumes[request.match_info["name"]])

    async def delete(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        if name in self.in_use:
            return web.json_response({"message": "volume is in use"}, status=409)
        del self.volumes[name]
        return web.Response(status=204)

    async def containers(self, _request: web.Request) -> web.Response:
        return web.json_response([])

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/version", self.version)
        for prefix in ("", "/{version:v[0-9.]+}"):
            app.router.add_get(prefix + "/volumes", self.list)
            app.router.add_get(prefix + "/volumes/{name}", self.show)
            app.router.add_delete(prefix + "/volumes/{name}", self.delete)
            app.router.add_get(prefix + "/containers/json", self.containers)
        return app


@pytest.mark.asyncio
async def test_the_sweep_removes_only_workspaces_of_runs_that_are_over(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker with the socket removes expired volumes, once an hour."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    old = now - timedelta(hours=48)
    flow = models.Flow(
        name="Volume sweep",
        prompt_template="test",
        agent_type="codex",
        agent_config={},
        account_id=test_user.account_id,
    )
    db_session.add(flow)
    db_session.flush()

    def run(status: str, ended: datetime | None) -> str:
        row = models.FlowExecution(
            flow_id=flow.id, status=status, start_time=old, end_time=ended
        )
        db_session.add(row)
        db_session.flush()
        return f"agent-workspace-{row.id}"

    done, failed = run("SUCCEEDED", old), run("FAILED", old)
    kept = {
        "still mounted": run("FAILED", old),
        "waiting for a person": run("WAITING_FOR_HUMAN", None),
        "ended an hour ago": run("SUCCEEDED", now - timedelta(hours=1)),
        "another installation": f"agent-workspace-{uuid4()}",
        "not a run": "agent-workspace-notes",
        "not ours": "postgres-data",
    }
    db_session.commit()
    created = old.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
    daemon = _VolumeDaemon(
        [{"Name": name, "CreatedAt": created} for name in (done, failed)]
        + [{"Name": name, "CreatedAt": created} for name in kept.values()],
        in_use={kept["still mounted"]},
    )
    monkeypatch.setattr(lifecycle, "_volumes_swept_at", None)
    monkeypatch.setattr(
        "preloop.agents.kubernetes.detect_kubernetes_environment", lambda: False
    )
    monkeypatch.setattr(settings, "workspace_snapshot_ttl_hours", 24, raising=False)
    async with TestServer(daemon.app()) as server:
        # An explicit URL: aiodocker prefers the machine's Docker context to
        # DOCKER_HOST, and this must never reach a real daemon.
        url = f"http://{server.host}:{server.port}"
        monkeypatch.setattr(
            lifecycle, "open_docker_client", lambda: aiodocker.Docker(url=url)
        )
        await lifecycle.sweep_docker_agents(db_session)
        assert set(daemon.volumes) == set(kept.values())
        # The next 30 second pass does not list the volumes again.
        await lifecycle.sweep_docker_agents(db_session)
        assert daemon.lists == 1
        monkeypatch.setattr(
            lifecycle,
            "_volumes_swept_at",
            time.monotonic() - lifecycle.VOLUME_SWEEP_INTERVAL_SECONDS,
        )
        await lifecycle.sweep_docker_agents(db_session)
        assert daemon.lists == 2
