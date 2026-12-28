"""Pinned sources come from administrator grants, never repository URLs."""

import os
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from preloop.services.review_context import ContextPin, pins_for_primary
from preloop.services.review_context_sources import verify_pin


def git(root: Path, *args: str, data: bytes = b"") -> str:
    """Create synthetic objects without using any ambient Git configuration."""
    return (
        subprocess.check_output(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=Jane Doe",
                "-c",
                "user.email=jane@example.com",
                *args,
            ],
            input=data,
            env={
                "PATH": os.defpath,
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
            },
        )
        .decode()
        .strip()
    )


def commit_tree(root: Path) -> str:
    return git(root, "commit-tree", git(root, "write-tree"), "-m", "Synthetic pins")


@pytest.mark.asyncio
async def test_gitlink_and_three_locks_at_admitted_head(tmp_path: Path) -> None:
    """Index edits cannot supply pins or change the admitted repository list."""
    git(tmp_path, "init", "--quiet")
    primary, sibling = uuid4(), uuid4()
    grants = []
    for index, char in enumerate("abcd"):
        path = f"vendor/lib{index}"
        commit = char * 40
        mode, oid, kind = "160000", commit, "gitlink"
        if index:
            path += ".lock"
            mode, kind = "100644", "sha1_file"
            oid = git(
                tmp_path, "hash-object", "-w", "--stdin", data=f"{commit}\n".encode()
            )
        git(tmp_path, "update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
        grants.append(
            {"project_id": str(uuid4()), "commit": commit, "path": path, "kind": kind}
        )
    head = commit_tree(tmp_path)
    git(tmp_path, "update-index", "--cacheinfo", f"160000,{'e' * 40},vendor/lib0")
    repositories: list[dict[str, Any]] = [
        {"project_id": str(sibling)},
        {"project_id": str(primary), "context_repositories": grants[::-1]},
    ]
    assert pins_for_primary(repositories, sibling) == ()
    pins = pins_for_primary(repositories, primary)
    assert [pin.path for pin in pins] == [grant["path"] for grant in grants]
    for pin in pins:
        await verify_pin(tmp_path, head, pin)
        with pytest.raises(ValueError, match="mismatch"):
            await verify_pin(
                tmp_path, head, pin.model_copy(update={"commit": "f" * 40})
            )
    with pytest.raises(ValueError, match="missing"):
        await verify_pin(tmp_path, head, pins[0].model_copy(update={"path": "missing"}))
    with pytest.raises(ValueError, match="primary head"):
        await verify_pin(tmp_path, "HEAD", pins[0])


@pytest.mark.parametrize(
    "mode,data",
    [
        ("120000", b"a" * 40 + b"\n"),
        ("100755", b"a" * 40 + b"\n"),
        ("100644", b"a" * 40 + b"\nextra\n"),
        ("100644", b"https://example.com/other.git\n"),
    ],
)
@pytest.mark.asyncio
async def test_lock_requires_exact_regular_blob(
    tmp_path: Path, mode: str, data: bytes
) -> None:
    git(tmp_path, "init", "--quiet")
    oid = git(tmp_path, "hash-object", "-w", "--stdin", data=data)
    git(tmp_path, "update-index", "--add", "--cacheinfo", f"{mode},{oid},lib.lock")
    pin = ContextPin(
        project_id=uuid4(), commit="a" * 40, kind="sha1_file", path="lib.lock"
    )
    with pytest.raises(ValueError, match="lock"):
        await verify_pin(tmp_path, commit_tree(tmp_path), pin)


@pytest.mark.parametrize(
    "extra",
    [
        {"commit": "main"},
        {"commit": "0" * 40},
        {"commit": "abc"},
        {"path": "../vendor"},
        {"path": "/vendor"},
        {"path": ".git/config"},
        {"path": ":(glob)**"},
        {"kind": "manifest"},
        {"repository_url": "https://example.com/lib.git"},
    ],
)
def test_pin_rejects_unknown_sources_and_unsupported_requirements(
    extra: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        ContextPin.model_validate(
            {
                "project_id": uuid4(),
                "commit": "a" * 40,
                "kind": "gitlink",
                "path": "lib",
                **extra,
            }
        )


def test_primary_and_duplicate_sources_are_refused() -> None:
    primary = uuid4()
    pin = {"project_id": uuid4(), "commit": "a" * 40, "kind": "gitlink", "path": "lib"}
    for other in (
        {"project_id": primary, "path": "other"},
        {"path": "other"},
        {"project_id": uuid4()},
    ):
        with pytest.raises(ValueError, match="Duplicate"):
            pins_for_primary(
                [
                    {
                        "project_id": str(primary),
                        "context_repositories": [pin, {**pin, **other}],
                    }
                ],
                primary,
            )


def source_commit(root: Path, blobs: dict[str, tuple[str, bytes]]) -> str:
    git(root, "init", "--quiet")
    for path, (mode, content) in blobs.items():
        oid = (
            content.decode("ascii")
            if mode == "160000"
            else git(root, "hash-object", "-w", "--stdin", data=content)
        )
        git(root, "update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
    return commit_tree(root)


def test_archive_requirement_reports_unsupported_verification() -> None:
    with pytest.raises(ValueError, match="Archive verification unavailable"):
        ContextPin.model_validate(
            {
                "project_id": uuid4(),
                "commit": "a" * 40,
                "kind": "gitlink",
                "path": "lib",
                "archive_sha256": "e" * 64,
            }
        )


@pytest.mark.asyncio
async def test_no_borrowed_objects_even_when_the_commit_matches(tmp_path: Path) -> None:
    from preloop.services.review_context_sources import _check_commit

    original = tmp_path / "original"
    store = tmp_path / "store"
    original.mkdir()
    store.mkdir()
    commit = source_commit(original, {"lib/api": ("100644", b"fixture")})
    git(store, "init", "--bare", "--quiet")
    (store / "objects" / "info" / "alternates").write_text(
        f"{original / '.git' / 'objects'}\n"
    )
    assert git(store, "cat-file", "-t", commit) == "commit"
    with pytest.raises(ValueError, match="Isolated Git object storage required"):
        await _check_commit(store, commit)
