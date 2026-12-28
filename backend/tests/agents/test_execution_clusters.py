"""Two execution clusters: routing of new runs and lookup of existing Jobs."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from kubernetes_asyncio.client.rest import ApiException

from preloop.agents import container
from preloop.agents.base import AgentStatus
from preloop.agents.container import ContainerAgentExecutor, _KubernetesClients
from preloop.agents.errors import AgentStartError
from preloop.agents.execution_clusters import ExecutionClusterLookupError
from preloop.services.publication_runtime import remove_owned_publication_runtime
from preloop.services.trusted_publisher import PublicationError

pytestmark = pytest.mark.asyncio

EXECUTION = "00000000-0000-0000-0000-000000000001"
FLOW = "00000000-0000-0000-0000-000000000002"
ACCOUNT = "00000000-0000-0000-0000-00000000000a"
OTHER_ACCOUNT = "00000000-0000-0000-0000-00000000000b"
JOB = f"agent-{EXECUTION}"


class FakeCluster:
    """The part of a cluster's API that the executor uses."""

    def __init__(self, host: str) -> None:
        self.host = host
        self.jobs: dict[str, Any] = {}
        self.pods: list[str] = []
        self.down: Exception | None = None
        self.calls: list[str] = []
        self.create_errors: list[Exception] = []

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if self.down:
            raise self.down

    def add(self, name: str = JOB, **status: Any) -> None:
        self.jobs[name] = SimpleNamespace(
            metadata=SimpleNamespace(
                name=name,
                uid=f"uid-{self.host}",
                labels={
                    "preloop.execution_id": EXECUTION,
                    "preloop.flow_id": FLOW,
                    "preloop.agent_type": "codex",
                },
            ),
            status=SimpleNamespace(
                **{
                    "active": None,
                    "succeeded": None,
                    "failed": None,
                    "completion_time": None,
                    **status,
                }
            ),
        )

    async def read_namespaced_job(self, name: str, *_: Any, **__: Any) -> Any:
        self._call("read")
        if name not in self.jobs:
            raise ApiException(status=404)
        return self.jobs[name]

    async def read_namespaced_job_status(self, name: str, **_: Any) -> Any:
        return await self.read_namespaced_job(name)

    async def delete_namespaced_job(self, name: str, **_: Any) -> None:
        self._call("delete")
        if self.jobs.pop(name, None) is None:
            raise ApiException(status=404)

    async def create_namespaced_job(self, namespace: str, body: Any) -> None:
        self._call("create")
        if self.create_errors:
            raise self.create_errors.pop(0)
        if body.metadata.name in self.jobs:
            raise ApiException(status=409)
        self.add(body.metadata.name, active=1)

    async def list_namespaced_pod(self, label_selector: str, **_: Any) -> Any:
        self._call("pods")
        name = label_selector.removeprefix("job-name=")
        return SimpleNamespace(
            items=[SimpleNamespace(name=pod) for pod in self.pods if pod == name]
        )


@pytest.fixture
def clusters(monkeypatch, tmp_path):
    """Two clusters, the files that name them and the account list."""
    old, new = FakeCluster("https://old"), FakeCluster("https://new")
    files = {"/x/kubeconfig": old, "/x/next": new}
    accounts = tmp_path / "next-accounts"
    monkeypatch.setenv("PRELOOP_EXECUTION_KUBECONFIG", "/x/kubeconfig")
    monkeypatch.setenv("PRELOOP_EXECUTION_NEXT_KUBECONFIG", "/x/next")
    monkeypatch.setenv("PRELOOP_EXECUTION_NEXT_ACCOUNTS_FILE", str(accounts))
    monkeypatch.setattr(container, "_sleep_before_job_create_retry", AsyncMock())
    loads: list[str | None] = []

    async def load(_self: Any, kubeconfig: str | None) -> _KubernetesClients:
        loads.append(kubeconfig)
        fake = files[kubeconfig or ""]
        api = SimpleNamespace(
            configuration=SimpleNamespace(host=fake.host), close=AsyncMock()
        )
        return _KubernetesClients(api=api, batch=fake, core=fake, authorization=None)

    monkeypatch.setattr(ContainerAgentExecutor, "_load_kubernetes_clients", load)
    return SimpleNamespace(
        old=old, new=new, files=files, accounts=accounts, loads=loads
    )


def _executor() -> ContainerAgentExecutor:
    return ContainerAgentExecutor(
        "codex", {}, "example.com/agent:test", use_kubernetes=True
    )


async def _launch(
    executor: ContainerAgentExecutor | None = None,
    account: str = ACCOUNT,
    *,
    first: bool = True,
    **context: Any,
) -> str:
    executor = executor or _executor()
    executor.launch_is_first = first
    return await executor._start_kubernetes_pod(
        {
            "execution_id": EXECUTION,
            "flow_id": FLOW,
            "account_id": account,
            "prompt": "synthetic",
            **context,
        }
    )


@pytest.mark.parametrize(
    ("listed", "account", "on_new"),
    [
        (ACCOUNT, ACCOUNT, True),
        (f"{OTHER_ACCOUNT},\n {ACCOUNT.upper()}\n", ACCOUNT, True),
        (OTHER_ACCOUNT, ACCOUNT, False),
        ("*", OTHER_ACCOUNT, True),
        ("", ACCOUNT, False),
        (None, ACCOUNT, False),
    ],
)
async def test_account_list_decides_where_a_new_run_starts(
    clusters, caplog, listed, account, on_new
):
    if listed is not None:
        clusters.accounts.write_text(listed)
    with caplog.at_level("INFO"):
        await _launch(account=account)
    assert (JOB in clusters.new.jobs, JOB in clusters.old.jobs) == (on_new, not on_new)
    name = "next" if on_new else "primary"
    assert f"of account {account} runs on the {name} execution cluster" in caplog.text


async def test_account_list_is_read_again_for_every_launch(clusters):
    clusters.accounts.write_text(ACCOUNT)
    await _launch()
    clusters.accounts.write_text("")
    await _launch(agent_session_suffix="a2")
    assert list(clusters.new.jobs) == [JOB]
    assert list(clusters.old.jobs) == [f"{JOB}-a2"]


async def test_unreadable_account_list_starts_on_the_primary(clusters):
    clusters.accounts.mkdir()
    await _launch()
    assert JOB in clusters.old.jobs


async def test_unset_makes_no_extra_calls(clusters, monkeypatch, caplog):
    monkeypatch.delenv("PRELOOP_EXECUTION_NEXT_KUBECONFIG")
    clusters.accounts.write_text("*")
    executor = _executor()
    with caplog.at_level("INFO"):
        await _launch(executor)
    assert clusters.old.calls == ["create"]
    assert "execution cluster" not in caplog.text

    clusters.old.calls.clear()
    assert await _executor().get_status("missing") == AgentStatus.FAILED
    assert clusters.old.calls == ["read"]
    clusters.old.calls.clear()
    assert await _executor().is_stopped("missing") is True
    assert clusters.old.calls == ["read", "pods"]
    assert clusters.new.calls == []
    assert set(clusters.loads) == {"/x/kubeconfig"}


@pytest.mark.parametrize("where", ["old", "new"])
async def test_existing_job_is_used_on_its_own_cluster(clusters, where):
    cluster = getattr(clusters, where)
    cluster.add(active=1)
    executor = _executor()
    assert await executor.get_status(JOB) == AgentStatus.RUNNING
    assert await executor.is_stopped(JOB) is False
    assert (
        await _executor().find_launch(
            f"job:{JOB}", execution_id=EXECUTION, flow_id=FLOW
        )
        == JOB
    )
    await _executor().stop(JOB)
    assert JOB not in cluster.jobs
    # The bound cluster's own 404 is enough: the name was only ever there.
    assert await executor.get_status(JOB) == AgentStatus.FAILED
    assert await executor.is_stopped(JOB) is True


async def test_job_missing_on_both_clusters_keeps_todays_meaning(clusters):
    assert await _executor().get_status(JOB) == AgentStatus.FAILED
    assert await _executor().is_stopped(JOB) is True
    await _executor().stop(JOB)
    assert await _executor().get_logs(JOB) == []
    assert (
        await _executor().find_launch(
            f"job:{JOB}", execution_id=EXECUTION, flow_id=FLOW
        )
        is None
    )
    assert "read" in clusters.new.calls and "read" in clusters.old.calls


@pytest.mark.parametrize("where", ["old", "new"])
async def test_pods_that_outlive_their_job_are_not_stopped(clusters, where):
    getattr(clusters, where).pods.append(JOB)
    assert await _executor().is_stopped(JOB) is False


@pytest.mark.parametrize("where", ["old", "new"])
@pytest.mark.parametrize(
    "error", [ApiException(status=503), ApiException(status=403), TimeoutError()]
)
async def test_unreachable_cluster_is_not_evidence(clusters, where, error):
    getattr(clusters, where).down = error
    executor = _executor()
    assert await executor.get_status(JOB) == AgentStatus.RUNNING
    # Not "never started" either: that would be reported as a runner failure.
    assert executor.start_observed is None
    with pytest.raises(ExecutionClusterLookupError):
        await _executor().is_stopped(JOB)
    with pytest.raises(ExecutionClusterLookupError):
        await _executor().stop(JOB)
    with pytest.raises(ExecutionClusterLookupError):
        await _executor().find_launch(
            f"job:{JOB}", execution_id=EXECUTION, flow_id=FLOW
        )
    assert await _executor().get_logs(JOB) == []
    assert [line async for line in _executor()._stream_kubernetes_logs(JOB)] == [
        "[ERROR] Failed to stream logs: Could not determine which execution "
        f"cluster holds Job {JOB}"
    ]


@pytest.mark.parametrize(("where", "down"), [("old", "new"), ("new", "old")])
async def test_reachable_cluster_with_the_job_settles_it(clusters, where, down):
    getattr(clusters, where).add(succeeded=1)
    getattr(clusters, down).down = TimeoutError()
    assert await _executor().get_status(JOB) == AgentStatus.SUCCEEDED
    await _executor().stop(JOB)
    assert JOB not in getattr(clusters, where).jobs


async def test_unanswered_lookup_recovers_on_the_same_executor(clusters):
    clusters.new.add(succeeded=1)
    clusters.new.down = TimeoutError()
    executor = _executor()
    assert await executor.get_status(JOB) == AgentStatus.RUNNING
    clusters.new.down = None
    assert await executor.get_status(JOB) == AgentStatus.SUCCEEDED
    assert executor.start_observed is True


@pytest.mark.parametrize(
    "error",
    [ApiException(status=503), ApiException(status=401), aiohttp.ClientError()],
)
async def test_bound_cluster_that_stops_answering_does_not_fail_the_run(
    clusters, monkeypatch, error
):
    executor = _executor()
    await _launch(executor)
    clusters.old.down = error
    assert await executor.get_status(JOB) == AgentStatus.RUNNING
    assert await executor.get_status(JOB) == AgentStatus.RUNNING
    clusters.old.down = None
    clusters.old.add(succeeded=1)
    assert await executor.get_status(JOB) == AgentStatus.SUCCEEDED
    del clusters.old.jobs[JOB]
    assert await executor.get_status(JOB) == AgentStatus.FAILED

    # With one cluster nothing changes.
    monkeypatch.delenv("PRELOOP_EXECUTION_NEXT_KUBECONFIG")
    clusters.old.down = error
    if isinstance(error, ApiException):
        assert await _executor().get_status(JOB) == AgentStatus.FAILED
    else:
        with pytest.raises(aiohttp.ClientError):
            await _executor().get_status(JOB)


async def test_same_server_twice_is_not_evidence(clusters):
    """A half-applied swap must not make the unlisted cluster's runs fail."""
    clusters.files["/x/next"] = clusters.old
    executor = _executor()
    assert await executor.get_status(JOB) == AgentStatus.RUNNING
    clusters.files["/x/next"] = clusters.new
    clusters.new.add(succeeded=1)
    assert await executor.get_status(JOB) == AgentStatus.SUCCEEDED


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize(("where", "listed"), [("old", "*"), ("new", "")])
async def test_repeated_launch_stays_on_its_cluster(clusters, where, listed, first):
    """The account list changed between the two attempts of one launch."""
    getattr(clusters, where).add(active=1)
    clusters.accounts.write_text(listed)
    assert await _launch(first=first) == JOB
    assert len(clusters.old.jobs) + len(clusters.new.jobs) == 1
    other = clusters.new if where == "old" else clusters.old
    assert "create" not in other.calls


async def test_create_retry_stays_on_one_cluster(clusters):
    clusters.accounts.write_text(ACCOUNT)

    def refuse(_seconds: float) -> None:
        clusters.accounts.write_text("")

    container._sleep_before_job_create_retry.side_effect = refuse
    clusters.new.create_errors = [ApiException(status=503)]
    await _launch()
    assert JOB in clusters.new.jobs
    assert "create" not in clusters.old.calls


async def test_repeated_launch_waits_for_an_unreachable_cluster(clusters):
    clusters.accounts.write_text("*")
    clusters.old.down = TimeoutError()
    with pytest.raises(AgentStartError, match="may be running"):
        await _launch(first=False)
    assert "create" not in clusters.new.calls
    assert clusters.old.calls.count("read") > 1


async def test_first_launch_does_not_depend_on_the_other_cluster(clusters):
    clusters.accounts.write_text("*")
    clusters.old.down = TimeoutError()
    await _launch()
    assert JOB in clusters.new.jobs


async def test_swapped_clusters_finish_old_runs_and_start_new_ones(clusters):
    """primary=new, next=old with an empty list."""
    clusters.files.update({"/x/kubeconfig": clusters.new, "/x/next": clusters.old})
    clusters.accounts.write_text("")
    clusters.old.add(active=1)
    assert await _executor().get_status(JOB) == AgentStatus.RUNNING
    # A later session of an old run follows the current rule.
    await _launch(agent_session_suffix="nudge")
    assert f"{JOB}-nudge" in clusters.new.jobs
    executor = _executor()
    await executor.stop(JOB)
    assert await executor.is_stopped(JOB) is True
    assert "create" not in clusters.old.calls


async def test_setup_secret_goes_to_the_cluster_of_its_job(clusters, monkeypatch):
    clusters.accounts.write_text("*")
    clusters.new.create_namespaced_secret = AsyncMock()
    executor = _executor()
    await _launch(executor)
    await executor._deliver_repository_setup(JOB, "c2V0dXA=", secret_name="setup")
    secret = clusters.new.create_namespaced_secret.await_args.kwargs["body"]
    assert secret.metadata.owner_references[0].uid == "uid-https://new"


async def test_publication_removes_and_verifies_on_the_agents_cluster(clusters):
    clusters.new.add(succeeded=1)
    executor = _executor()
    await remove_owned_publication_runtime(executor, JOB, EXECUTION)
    assert JOB not in clusters.new.jobs
    # The orchestrator closes the clients before the verifier reuses them.
    await executor.aclose()
    await executor._init_kubernetes_clients()
    assert executor._k8s_batch_api is clusters.new


async def test_verifier_stays_with_the_agent_across_a_swap(clusters):
    executor = _executor()
    await _launch(executor)
    clusters.files.update({"/x/kubeconfig": clusters.new, "/x/next": clusters.old})
    await remove_owned_publication_runtime(executor, JOB, EXECUTION)
    await executor.aclose()
    await executor._init_kubernetes_clients()
    assert executor._k8s_batch_api is clusters.old


async def test_unanswered_lookup_blocks_publication(clusters):
    clusters.old.down = TimeoutError()
    with pytest.raises(PublicationError, match="could not be confirmed"):
        await remove_owned_publication_runtime(_executor(), JOB, EXECUTION)


async def test_close_releases_both_clusters(clusters):
    executor = _executor()
    await executor.get_status(JOB)
    opened = [item.api for item in executor._k8s_clusters.values()]
    await executor.aclose()
    assert len(opened) == 2
    for api in opened:
        api.close.assert_awaited_once()
    assert executor._k8s_api_client is None


async def test_monitor_leaves_a_run_alone_when_its_cluster_is_unknown(
    clusters, monkeypatch
):
    from datetime import datetime, timedelta, timezone

    from preloop.services import execution_monitor

    clusters.new.down = TimeoutError()
    now = datetime.now(timezone.utc)
    execution = SimpleNamespace(
        id=EXECUTION,
        flow_id=FLOW,
        status="RUNNING",
        start_time=now - timedelta(hours=2),
        agent_session_reference=JOB,
        trigger_event_details={},
        error_message=None,
        end_time=None,
        monitor_config=None,
        orchestrator_worker_id=None,
        orchestrator_heartbeat_at=None,
        stop_requested_at=None,
    )
    flow = SimpleNamespace(agent_type="codex", agent_config={}, account_id=ACCOUNT)
    monkeypatch.setattr(execution_monitor.crud_flow, "get", Mock(return_value=flow))
    monkeypatch.setattr(
        "preloop.agents.create_executor_for_execution", lambda *_, **__: _executor()
    )
    await execution_monitor.ExecutionMonitor()._check_execution(Mock(), execution)
    assert "read" in clusters.new.calls
    assert execution.status == "RUNNING"
    assert execution.end_time is None
