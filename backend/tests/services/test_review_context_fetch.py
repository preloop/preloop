"""Exercise the actual Git wire format without credentials or network access."""

import hashlib
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from preloop.services.trusted_publisher import PublicationLease
from tests.services.test_review_context import git, source_commit


def local_upload(
    request: httpx.Request, root: Path, *, wants: int = 1
) -> httpx.Response:
    """Answer one stateless shallow fetch using the installed Git server."""
    assert request.method == "POST"
    assert request.headers["Git-Protocol"] == "version=2"
    assert request.headers["Authorization"].startswith("Basic ")
    assert request.content.count(b"want ") == wants
    assert b"deepen 1\n" in request.content
    payload = subprocess.check_output(
        ["git", "upload-pack", "--stateless-rpc", str(root)],
        input=request.content,
        env={
            "PATH": os.defpath,
            "GIT_PROTOCOL": "version=2",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    )
    return httpx.Response(
        200,
        headers={"Content-Type": "application/x-git-upload-pack-result"},
        content=payload,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        None,
        "redirect",
        "wrong_commit",
        "truncated",
        "oversize",
        "bad_pack",
        "expired",
        "invalid_origin",
    ],
)
async def test_exact_shallow_fetch(
    tmp_path: Path, failure: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preloop.services import review_context_fetch as fetch
    from preloop.services.review_context_sources import _check_commit

    root, scratch = tmp_path / "source", tmp_path / "stage"
    root.mkdir()
    scratch.mkdir()
    parent = source_commit(root, {"lib.txt": ("100644", b"fixture")})
    commit = git(
        root, "commit-tree", git(root, "write-tree"), "-p", parent, "-m", "New"
    )
    git(root, "update-ref", "refs/heads/main", commit)
    expected_url = "https://github.com/example/project.git"
    lease = PublicationLease(
        token="synthetic",
        repository_url=expected_url
        if failure != "invalid_origin"
        else "https://example.com/example/project.git",
        expires_at=datetime.now(timezone.utc)
        + timedelta(seconds=-1 if failure == "expired" else 600),
    )
    calls = []

    def provider(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        assert str(request.url) == expected_url + "/git-upload-pack"
        if failure == "redirect":
            return httpx.Response(
                307, headers={"Location": "https://example.com/other"}
            )
        if failure == "wrong_commit":
            request = httpx.Request(
                "POST",
                request.url,
                headers=request.headers,
                content=request.content.replace(commit.encode(), parent.encode()),
            )
        response = local_upload(request, root)
        if failure in {"truncated", "bad_pack"}:
            body = (
                response.content[:-1]
                if failure == "truncated"
                else response.content.replace(b"PACK", b"VOID")
            )
            return httpx.Response(200, headers=response.headers, content=body)
        return response

    if failure == "oversize":
        monkeypatch.setattr(fetch, "MAX_WIRE_BYTES", 100)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(provider), follow_redirects=True
    ) as client:

        async def transfer() -> None:
            body = await fetch.fetch_github_pack(lease, commit, client=client)
            await fetch.import_pack(body, commit, scratch)

        attempt = transfer()
        if failure:
            with pytest.raises(ValueError) as error:
                await attempt
            assert lease.token not in str(error.value)
        else:
            await attempt
            await _check_commit(scratch, commit)
            assert not (scratch / "lib.txt").exists()
            assert lease.token not in (scratch / "config").read_text()
            with pytest.raises(ValueError):
                await _check_commit(scratch, parent)
    assert len(calls) == (0 if failure in {"expired", "invalid_origin"} else 1)


@pytest.mark.asyncio
async def test_two_roots_match_startup_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preloop.services import review_context_fetch as fetch
    from preloop.services import review_context_sources as sources
    from preloop.services.review_diff import compute_diff

    root, scratch = tmp_path / "source", tmp_path / "stage"
    root.mkdir()
    scratch.mkdir()
    ancestor = source_commit(root, {"a": ("100644", b"before")})

    def child(parent: str, label: str) -> str:
        return git(
            root, "commit-tree", git(root, "write-tree"), "-p", parent, "-m", label
        )

    fork = child(ancestor, "fork")
    base = child(fork, "base")
    content = b"after\n" * 1000
    for name, data in [("a", content), ("lib/b", b"\x00binary"), ("lib/c", b"example")]:
        oid = git(root, "hash-object", "-w", "--stdin", data=data)
        git(root, "update-index", "--add", "--cacheinfo", f"100644,{oid},{name}")
    head = child(fork, "head")
    git(root, "update-ref", "HEAD", head)
    diff = compute_diff(str(root), base, head)["diff"]
    assert diff["merge_base_sha"] == fork

    lease = PublicationLease(
        token="synthetic",
        repository_url="https://github.com/example/project.git",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    def provider(request: httpx.Request) -> httpx.Response:
        assert fork.encode() in request.content and head.encode() in request.content
        return local_upload(request, root, wants=2)

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        with pytest.raises(ValueError):
            await fetch.fetch_github_pack(lease, head, client=client, merge_base="main")
        body = await fetch.fetch_github_pack(
            lease, head, client=client, merge_base=fork
        )
    with pytest.raises(ValueError):
        list(fetch._pack_chunks(body, (head, base)))
    await fetch.import_pack(body, head, scratch, merge_base=fork)
    patch = await sources.primary_patch(scratch, fork, head)
    assert len(patch) == diff["bytes"]
    assert hashlib.sha256(patch).hexdigest() == diff["sha256"]
    with pytest.raises(ValueError):
        await sources.primary_patch(scratch, ancestor, head)
    monkeypatch.setattr(sources, "MAX_PATCH_BYTES", len(patch) - 1)
    with pytest.raises(ValueError, match="exceeds limit"):
        await sources.primary_patch(scratch, fork, head)
