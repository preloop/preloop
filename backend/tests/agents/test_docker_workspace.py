"""The agent image's own user must be able to write /workspace on plain Docker."""

import io
import os
import tarfile
import uuid
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiodocker
import pytest
import pytest_asyncio

from preloop.agents.container import ContainerAgentExecutor
from preloop.agents.docker_workspace import own_workspace, workspace_directories

IMAGE = os.environ.get("PRELOOP_TEST_WORKSPACE_IMAGE", "")
PASSWD = "root:x:0:0:root:/root:/bin/sh\nagent:x:1000:1001::/home/agent:/bin/sh\n"
GROUP = "root:x:0:\nstaff:x:50:agent\n"


def created(user: str | None, *, passwd: str = PASSWD) -> MagicMock:
    """Build a created container whose image has the given user."""

    async def get_archive(path: str) -> tarfile.TarFile:
        """Serve one account file as Docker does."""
        data = {"/etc/passwd": passwd, "/etc/group": GROUP}[path].encode()
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            entry = tarfile.TarInfo(path.rsplit("/", 1)[-1])
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
        buffer.seek(0)
        return tarfile.open(fileobj=buffer)

    container = MagicMock(id="container-example")
    container.show = AsyncMock(return_value={"Config": {"User": user}})
    container.get_archive = get_archive
    container.put_archive = AsyncMock()
    container.start = AsyncMock()
    return container


def entries(container: MagicMock) -> list[tuple[str, int, int, int]]:
    """List name, mode and owner of what was put into the container."""
    root, data = container.put_archive.await_args.args
    assert root == "/"
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        assert all(member.isdir() for member in archive.getmembers())
        return [(m.name, m.mode, m.uid, m.gid) for m in archive.getmembers()]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user", "uid", "gid"),
    [
        ("agent", 1000, 1001),
        ("agent:staff", 1000, 50),
        ("agent:7", 1000, 7),
        ("1000", 1000, 1001),
        ("10000", 10000, 0),
        ("10000:10000", 10000, 10000),
    ],
)
async def test_the_workspace_belongs_to_the_image_user(
    user: str, uid: int, gid: int
) -> None:
    """Names and ids resolve as Docker resolves them, without write for others."""
    container = created(user)
    assert await own_workspace(container, "/workspace/team/repo")
    assert entries(container) == [
        ("workspace", 0o755, uid, gid),
        ("workspace/team", 0o755, uid, gid),
        ("workspace/team/repo", 0o755, uid, gid),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [None, "", "root", "0", "0:0", "root:staff"])
async def test_a_root_image_is_left_alone(user: str | None) -> None:
    """Root can write already, and its launcher sets its own owner."""
    container = created(user)
    assert not await own_workspace(container, "/workspace")
    container.put_archive.assert_not_awaited()


@pytest.mark.parametrize(
    "path", ["/workspace", "/app", "/", "/workspace/../etc", "/workspaces/x"]
)
def test_nothing_outside_the_workspace_changes_owner(path: str) -> None:
    """A working directory elsewhere belongs to the image."""
    assert [str(item) for item in workspace_directories(path)] == ["/workspace"]


def test_a_second_checkout_next_to_the_workspace_is_included() -> None:
    """Further repositories default to /workspace-2, which only root can create."""
    paths = workspace_directories(
        "/workspace",
        ["/workspace", "/workspace-2", "/workspace-3/src", "/workspace/lib", "/etc"],
    )
    assert [str(path) for path in paths] == [
        "/workspace",
        "/workspace-2",
        "/workspace-3",
        "/workspace-3/src",
    ]


@pytest.mark.parametrize("path", ["/workspace-2/../etc", "/workspaces", "/", "/srv/a"])
def test_other_checkout_folders_keep_their_owner(path: str) -> None:
    """Only the workspace and its numbered siblings are ours to hand over."""
    assert [str(item) for item in workspace_directories("/workspace", [path])] == [
        "/workspace"
    ]


def launch_config(image: str, user: str | None = None) -> dict[str, Any]:
    """Build the start options the OpenCode and Gemini executors use."""
    return {
        "Image": image,
        **({"User": user} if user else {}),
        "WorkingDir": "/workspace/repo",
        "Labels": {},
        "HostConfig": {"NetworkMode": "none"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("passwd", [PASSWD, "root:x:0:0::/root:/bin/sh\n"])
async def test_the_owner_is_set_before_the_container_starts(
    monkeypatch: pytest.MonkeyPatch, passwd: str
) -> None:
    """An unknown user is logged, and a self-made image still starts."""
    container = created("agent", passwd=passwd)
    order = MagicMock()
    order.attach_mock(container.put_archive, "put_archive")
    order.attach_mock(container.start, "start")
    docker = MagicMock()
    docker.containers.create = AsyncMock(return_value=container)
    executor = ContainerAgentExecutor("opencode", {}, image="example:local")
    monkeypatch.setattr(executor, "_get_docker_client", AsyncMock(return_value=docker))
    monkeypatch.setattr(
        "preloop.agents.container.ensure_agent_image", AsyncMock(return_value=None)
    )
    await executor._launch_docker_container(
        launch_config("example:local"),
        {
            "execution_id": "x",
            "flow_id": "y",
            "git_clone_config": {
                "repositories": [{"clone_path": "repo"}, {"clone_path": "/workspace-2"}]
            },
        },
    )
    names = [call[0] for call in order.mock_calls]
    known = "agent:" in passwd
    assert names == (["put_archive", "start"] if known else ["start"])
    if known:
        assert [entry[0] for entry in entries(container)] == [
            "workspace",
            "workspace/repo",
            "workspace-2",
        ]


@pytest_asyncio.fixture
async def docker() -> AsyncIterator[aiodocker.Docker]:
    """Connect to the local daemon for the opt-in checks."""
    client = aiodocker.Docker()
    yield client
    await client.close()


@pytest.mark.asyncio
@pytest.mark.skipif(not IMAGE, reason="Set PRELOOP_TEST_WORKSPACE_IMAGE to an image")
@pytest.mark.parametrize("reused_volume", [None, False, True])
async def test_the_stock_image_writes_its_workspace(
    docker: aiodocker.Docker, reused_volume: bool | None
) -> None:
    """A real container without root writes, on a fresh and on a reused volume."""
    name = f"preloop-workspace-test-{uuid.uuid4().hex[:12]}"
    config = launch_config(IMAGE)
    if reused_volume is not None:
        config["HostConfig"]["Binds"] = [f"{name}:/workspace:rw"]
    check = (
        "set -e; test $(id -u) != 0; test $(stat -c %u /workspace) = $(id -u); "
        "test $(stat -c %a /workspace) = 755; echo one >> /workspace/a; "
        "echo one >> /workspace/repo/b; echo one >> /workspace-2/c; "
        "cat /workspace/a"
    )
    config["Entrypoint"], config["Cmd"] = ["sh", "-c"], [check]
    try:
        for run in range(1, 3 if reused_volume else 2):
            container = await docker.containers.create(config=config)
            try:
                await own_workspace(container, config["WorkingDir"], ["/workspace-2"])
                await container.start()
                result = await container.wait(timeout=60)
                lines = await container.log(stdout=True, stderr=True)
                assert result["StatusCode"] == 0, lines
                assert "".join(lines).count("one") == run
            finally:
                await container.delete(force=True)
    finally:
        if reused_volume is not None:
            await (await docker.volumes.get(name)).delete()
