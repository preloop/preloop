"""Give a non-root agent image a workspace it can write to on plain Docker.

Docker creates a missing working directory, and the root of a fresh volume,
as root. An image that runs as another user then cannot write there. The
owner is set through Docker's archive API on the created container, before it
starts, so no process runs as root and nothing becomes world-writable.
Kubernetes does not need this: its workspace volume belongs to the pod's group.
"""

from __future__ import annotations

import io
import tarfile
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Any

WORKSPACE = PurePosixPath("/workspace")


async def _records(container: Any, path: str) -> list[list[str]]:
    """Read a colon-separated account file from a container that has not started."""
    archive = await container.get_archive(path)
    member = archive.extractfile(archive.getmembers()[0])
    if member is None:
        raise ValueError(f"{path} is not a regular file")
    return [line.split(":") for line in member.read().decode().splitlines()]


async def container_owner(container: Any) -> tuple[int, int] | None:
    """Resolve the container's user the way Docker does.

    Args:
        container: A created container. It does not have to be running.

    Returns:
        The numeric user and group, or None when the container runs as root.

    Raises:
        ValueError: The user or group is not in the image.
    """
    info = await container.show()
    user = str((info["Config"]).get("User") or "")
    name, _, group = user.partition(":")
    if name in {"", "0", "root"}:
        return None
    if name.isdigit() and group.isdigit():
        return int(name), int(group)
    column = 2 if name.isdigit() else 0
    account = next(
        (
            row
            for row in await _records(container, "/etc/passwd")
            if len(row) > 3 and row[column] == name
        ),
        None,
    )
    if account is None and not name.isdigit():
        raise ValueError("The image's user is not in its passwd file")
    uid = int(name) if account is None else int(account[2])
    if group.isdigit():
        gid = int(group)
    elif group:
        found = next(
            (
                row
                for row in await _records(container, "/etc/group")
                if len(row) > 2 and row[0] == group
            ),
            None,
        )
        if found is None:
            raise ValueError("The image's group is not in its group file")
        gid = int(found[2])
    else:
        gid = int(account[3]) if account else 0
    return (uid, gid) if uid else None


def _below(root: PurePosixPath, target: PurePosixPath) -> list[PurePosixPath]:
    """List the folders from below root down to target, outermost first."""
    return [*(p for p in reversed(target.parents) if root in p.parents), target]


def workspace_directories(
    working_dir: str, checkouts: Iterable[str] = ()
) -> list[PurePosixPath]:
    """List the workspace folders the agent's user has to own.

    Args:
        working_dir: The container's working directory, which Docker creates.
        checkouts: Absolute repository paths. Only those in a sibling such as
            /workspace-2 are listed, because the agent cannot create it in the
            root folder. It creates folders inside the workspace itself.

    Returns:
        The folders, parents first. Any other path belongs to the image.
    """
    root = PurePosixPath("/")
    found = [WORKSPACE]
    target = PurePosixPath(working_dir)
    if ".." not in target.parts and WORKSPACE in target.parents:
        found += _below(WORKSPACE, target)
    for checkout in (target, *map(PurePosixPath, checkouts)):
        parts = checkout.parts
        if (
            ".." not in parts
            and len(parts) > 1
            and parts[1].startswith(f"{WORKSPACE.name}-")
        ):
            found += _below(root, checkout)
    return list(dict.fromkeys(found))


async def own_workspace(
    container: Any, working_dir: str, checkouts: Iterable[str] = ()
) -> bool:
    """Make the workspace belong to the user the container runs as.

    Only the directories themselves are set. Files already in a reused volume
    keep their owner and mode.

    Args:
        container: A created container that has not started.
        working_dir: Its configured working directory.
        checkouts: Absolute paths of the repositories it will clone.

    Returns:
        Whether an owner was set. A root container is left alone.
    """
    owner = await container_owner(container)
    if owner is None:
        return False
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for path in workspace_directories(working_dir, checkouts):
            entry = tarfile.TarInfo(str(path.relative_to("/")))
            entry.type = tarfile.DIRTYPE
            entry.mode = 0o755
            entry.uid, entry.gid = owner
            archive.addfile(entry)
    await container.put_archive("/", buffer.getvalue())
    return True
