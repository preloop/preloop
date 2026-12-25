"""A line of a running container has one time and one identity.

The live feed, the logs read of a running run and the stored rows all show the
same lines. The page tells them apart by id, never by text: an agent may print
the same words twice.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.agents.container import ContainerAgentExecutor
from preloop.agents.docker_lifecycle import _store_terminal_logs
from preloop.agents.log_lines import StampedLines, log_line_id
from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution_log
from preloop.services import flow_execution_stop, flow_orchestrator
from preloop.services.execution_realtime import persistence_entry
from tests.endpoints.test_flow_execution_gateway_events_bound import _execution

START = datetime(2026, 9, 1, 12, tzinfo=UTC)
#: One nanosecond stamp for two lines happens when a program flushes at once.
RAW = [
    "2026-09-01T12:00:05.000000001Z Reading the task",
    "2026-09-01T12:00:06.123456789Z Retrying",
    "2026-09-01T12:00:06.123456789Z Retrying",
    "2026-09-01T12:00:07.000000000Z ",
    "2026-09-01T12:00:08.500000000Z Retrying",
    "2026-09-01T12:00:09.000000000Z 2026-09-01 12:00:09 INFO done",
]
TEXT = [
    "Reading the task",
    "Retrying",
    "Retrying",
    "Retrying",
    "2026-09-01 12:00:09 INFO done",
]


class DockerContainer:
    """Answer log reads as the Docker API does."""

    id = "a" * 64

    def log(self, *, follow: bool = False, **options: Any) -> Any:
        frames = [
            (line if options.get("timestamps") else line.split(" ", 1)[1]) + "\n"
            for line in RAW[-options.get("tail", len(RAW)) :]
        ]

        async def stream() -> AsyncIterator[str]:
            for frame in frames:
                yield frame

        async def read() -> list[str]:
            return frames

        return stream() if follow else read()


class KubernetesApi:
    """Answer pod and log reads as the Kubernetes API does."""

    async def list_namespaced_pod(self, **_: Any) -> Any:
        return MagicMock(items=[await self.read_namespaced_pod()])

    async def read_namespaced_pod(self, **_: Any) -> Any:
        return MagicMock(status=MagicMock(phase="Running"))

    async def read_namespaced_pod_log(
        self, *, follow: bool = False, **options: Any
    ) -> Any:
        frames = [
            (line if options.get("timestamps") else line.split(" ", 1)[1]) + "\n"
            for line in RAW[-options.get("tail_lines", len(RAW)) :]
        ]

        async def content() -> AsyncIterator[bytes]:
            for frame in frames:
                yield frame.encode()

        return MagicMock(
            content=content(), read=AsyncMock(return_value="".join(frames).encode())
        )


@pytest.fixture(params=["docker", "kubernetes"])
def runtime(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> ContainerAgentExecutor:
    agent = ContainerAgentExecutor(agent_type="codex", config={}, image="example")
    agent.use_kubernetes = request.param == "kubernetes"
    docker = MagicMock()
    docker.containers.get = AsyncMock(return_value=DockerContainer())
    monkeypatch.setattr(agent, "_get_docker_client", AsyncMock(return_value=docker))
    monkeypatch.setattr(agent, "_init_kubernetes_clients", AsyncMock())
    monkeypatch.setattr(agent, "cleanup", AsyncMock())
    agent._k8s_core_api = KubernetesApi()
    monkeypatch.setattr("preloop.agents.create_agent_executor", lambda *_: agent)
    return agent


@pytest.fixture
def running(db_session: Session, test_user: models.User) -> models.FlowExecution:
    execution = _execution(db_session, test_user)
    execution.status = "RUNNING"
    execution.start_time = START
    execution.agent_session_reference = DockerContainer.id
    db_session.commit()
    return execution


@pytest.fixture
def live(
    db_session: Session,
    running: models.FlowExecution,
    runtime: ContainerAgentExecutor,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Stream the container once and return the frames the page would get."""

    async def stamp(event: dict[str, Any], **_: Any) -> dict[str, Any]:
        return event

    monkeypatch.setattr(
        "preloop.services.execution_realtime.stamp_execution_event_async", stamp
    )
    monkeypatch.setattr(
        "preloop.services.realtime_visibility.event_visible",
        AsyncMock(return_value=True),
    )

    async def stream() -> list[dict[str, Any]]:
        nats = MagicMock(is_connected=True, publish=AsyncMock())
        run = flow_orchestrator.FlowExecutionOrchestrator(
            db=db_session,
            flow_id=running.flow_id,
            trigger_event_data={},
            nats_client=nats,
        )
        run.flow = crud_flow.get(db_session, id=running.flow_id)
        run.execution_log = running
        await run._stream_logs_to_nats(runtime, DockerContainer.id)
        frames = [json.loads(call.args[1]) for call in nats.publish.await_args_list]
        return [frame for frame in frames if frame["type"] == "agent_log_line"]

    return stream


def store(db: Session, frames: list[dict[str, Any]]) -> None:
    """Persist live frames as the log worker does."""
    crud_flow_execution_log.append_logs(
        db, [persistence_entry(frame["execution_id"], frame) for frame in frames]
    )


def stored(db: Session, execution: models.FlowExecution) -> list[str]:
    log = models.FlowExecutionLog
    return [
        str(row)
        for row in db.scalars(select(log.id).where(log.execution_id == execution.id))
    ]


def read(client: TestClient, execution: models.FlowExecution, **params: Any) -> Any:
    response = client.get(
        f"/api/v1/flows/executions/{execution.id}/logs", params=params
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_a_read_returns_the_lines_the_live_feed_sent(
    client: TestClient, running: models.FlowExecution, live: Any
) -> None:
    """Same ids, same times. Identical lines stay apart."""
    frames = await live()
    page = read(client, running)
    assert page["source"] == "container"
    logs = page["logs"]
    assert [log["payload"]["line"] for log in logs] == TEXT
    assert [frame["payload"]["line"] for frame in frames] == TEXT
    assert len({log["log_id"] for log in logs}) == len(TEXT)
    for key in ("log_id", "timestamp"):
        assert [log[key] for log in logs] == [frame[key] for frame in frames]
    times = [datetime.fromisoformat(log["timestamp"]) for log in logs]
    assert times[0] == START + timedelta(seconds=5, microseconds=0)
    assert times == sorted(times)


@pytest.mark.asyncio
async def test_a_short_read_keeps_the_identity_of_its_lines(
    client: TestClient, running: models.FlowExecution, live: Any
) -> None:
    ids = [frame["log_id"] for frame in await live()]
    logs = read(client, running, tail=2)["logs"]
    assert [log["log_id"] for log in logs] == ids[-2:]


@pytest.mark.asyncio
@pytest.mark.parametrize("tail", [1, 7, 12, 13, 14])
async def test_a_short_read_that_starts_inside_a_burst(
    client: TestClient,
    running: models.FlowExecution,
    live: Any,
    monkeypatch: pytest.MonkeyPatch,
    tail: int,
) -> None:
    """Twelve lines share one stamp. Where a read starts does not renumber them."""
    stamps = ["2026-09-01T12:00:05.000000001Z"]
    stamps += ["2026-09-01T12:00:06.123456789Z"] * 12
    text = [f"line {n}" for n in range(len(stamps))]
    raw = [f"{stamp} {line}" for stamp, line in zip(stamps, text, strict=False)]
    monkeypatch.setattr(f"{__name__}.RAW", raw)
    ids = [frame["log_id"] for frame in await live()]
    logs = read(client, running, tail=tail)["logs"]
    assert [log["payload"]["line"] for log in logs] == text[-tail:]
    assert [log["log_id"] for log in logs] == ids[-tail:]


@pytest.mark.asyncio
async def test_a_finished_run_shows_the_same_lines(
    client: TestClient,
    db_session: Session,
    running: models.FlowExecution,
    live: Any,
) -> None:
    """A second stream, after a restart, and the stored rows add no copies."""
    frames = await live()
    store(db_session, frames)
    store(db_session, await live())
    running.status = "SUCCEEDED"
    db_session.commit()
    page = read(client, running)
    assert page["source"] == "database"
    logs = page["logs"]
    assert {log["log_id"] for log in logs} == {frame["log_id"] for frame in frames}
    assert len(logs) == len(TEXT)
    # In the order of the container, though they were stored as one batch.
    assert [log["payload"]["message"] for log in logs] == TEXT


@pytest.mark.asyncio
async def test_lines_of_one_microsecond_keep_their_order(
    client: TestClient,
    db_session: Session,
    running: models.FlowExecution,
    live: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runtime counts nanoseconds and storage does not. Bursts share both."""
    second = "2026-09-01T12:00:05"
    # 12 lines a nanosecond apart, then 12 with one and the same stamp.
    stamps = [f"{second}.0000010{n:02}Z" for n in range(12)]
    stamps += [f"{second}.000001050Z"] * 12
    # A runtime leaves out trailing zeros.
    stamps += [f"{second}.0000011Z", f"{second}.00000111Z"]
    text = [f"line {n}" for n in range(len(stamps))]
    raw = [f"{stamp} {line}" for stamp, line in zip(stamps, text, strict=False)]
    monkeypatch.setattr(f"{__name__}.RAW", raw)
    frames = await live()
    assert [frame["payload"]["line"] for frame in frames] == text
    assert len({frame["log_id"] for frame in frames}) == len(text)
    store(db_session, frames)
    running.status = "SUCCEEDED"
    db_session.commit()
    logs = read(client, running)["logs"]
    assert [log["payload"]["message"] for log in logs] == text


@pytest.mark.asyncio
async def test_final_reads_of_the_container_add_only_missing_lines(
    db_session: Session,
    running: models.FlowExecution,
    runtime: ContainerAgentExecutor,
    live: Any,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stop and the removal of the container both store its log once more."""
    frames = await live()
    store(db_session, frames[:3])
    await _store_terminal_logs(DockerContainer(), db_session, str(running.id))
    assert sorted(stored(db_session, running)) == sorted(f["log_id"] for f in frames)

    monkeypatch.setattr(runtime, "stop", AsyncMock())
    monkeypatch.setattr("preloop.agents.codex.CodexAgent", lambda **_: runtime)
    await flow_execution_stop._tear_down_runtime(
        db_session, running, account_id=test_user.account_id
    )
    lines = [
        row.id
        for row in db_session.scalars(
            select(models.FlowExecutionLog).where(
                models.FlowExecutionLog.execution_id == running.id,
                models.FlowExecutionLog.log_type == "agent_log_line",
            )
        )
    ]
    assert len(lines) == len(TEXT)


def test_a_run_stored_by_number_is_completed_by_number(
    db_session: Session, running: models.FlowExecution
) -> None:
    """Runs that were active during the upgrade get no second copy."""
    import asyncio

    line = {
        "type": "agent_log_line",
        "payload": {
            "line": TEXT[0],
            "docker_container_id": DockerContainer.id,
            "docker_log_ordinal": 1,
        },
    }
    crud_flow_execution_log.append_logs(
        db_session, [persistence_entry(str(running.id), line)]
    )
    asyncio.run(_store_terminal_logs(DockerContainer(), db_session, str(running.id)))
    assert len(stored(db_session, running)) == len(TEXT)


def test_a_line_without_a_stamp_is_left_alone() -> None:
    execution_id = UUID(int=1)
    line = StampedLines().read("12:00 no runtime stamp")
    assert line == "12:00 no runtime stamp"
    assert line.at is None
    assert log_line_id(execution_id, line) is None
    assert log_line_id(execution_id, "plain text") is None
