"""Synthetic controller runs. No live model or repository traffic."""

import asyncio
import base64
import hashlib
from typing import Any
from uuid import uuid4

import httpx
import pytest

from preloop.models import models
from preloop.services.repository_context import Proposal, Source
from preloop.services.repository_context.authority import (
    REQUIRED_CONTROLS,
    Authority,
    Binding,
)
from preloop.services.repository_context.github import Tree
from preloop.services.repository_context.results import check_result
from preloop.services.repository_context.runtime import ToolCall, open_session, verify
from preloop.services.review_context_sources import PreparedSource

NAMES = ("core", "mcuboot", "zephyr", "nxp-hal")
KEY = bytes(range(32))
MARKER = b"synthetic-private-marker"


def binding(manual: bool = False) -> Binding:
    """Bind the same connected projects to either of two distinct recipients."""
    repos = [
        dict(
            project_id=uuid4(),
            tracker_id=uuid4(),
            installation_id="1",
            repository_id=str(i),
            slug="example/" + name,
        )
        for i, name in enumerate(("controller", *NAMES), start=1)
    ]
    primary, *others = repos
    owner, account, flow = uuid4(), uuid4(), uuid4()
    sources = [
        dict(
            alias=name,
            project_id=repo["project_id"],
            kind="gitlink",
            path=name,
            commit=str(i) * 40,
            roots=["include"],
            required=[{"path": "include/api.h"}],
        )
        for i, (repo, name) in enumerate(zip(others, NAMES, strict=True), start=1)
    ]
    selection = dict(
        proposal=dict(
            primary_id=primary["project_id"],
            mode="manual" if manual else "event",
            primary_commit="a" * 40 if manual else None,
            sources=sources,
        ),
        primary=primary,
        repositories=others,
    )
    event = dict(
        version=2,
        source="tracker_event",
        account_id=account,
        flow_id=flow,
        tracker_id=primary["tracker_id"],
        installation_id="1",
        project_id=primary["project_id"],
        repository_identifier="1",
        repository_slug=primary["slug"],
        tracker_type="github",
        provider_pr_id="1",
        pr_number=1,
        head_sha="a" * 40,
        base_sha="b" * 40,
        base_branch="main",
        event_type="pull_request_opened",
        action="opened",
        delivery_id="delivery",
        draft=False,
    )
    return Binding.model_validate(
        dict(
            execution_id=uuid4(),
            event=None if manual else event,
            author_id=None if manual else "10",
            head_repository_id=None if manual else "1",
            initiator_id=owner if manual else None,
            policy=dict(
                version="repository-context/v1",
                id=uuid4(),
                revision=1,
                owner_id=owner,
                account_id=account,
                flow_id=flow,
                flow_revision=1,
                selection=selection,
                route=dict(
                    account_id=account,
                    model_id=uuid4(),
                    credential_id=uuid4(),
                    runtime="a" * 64,
                    destination="b" * 64,
                ),
                audience=dict(
                    account_readers="c" * 64,
                    primary_readers=None if manual else "d" * 64,
                    retention_days=1,
                    quotes_approved=True,
                ),
                trusted_authors=[] if manual else ["10"],
                base_branches=[] if manual else ["main"],
            ),
        )
    )


class Fixture:
    """One synthetic dependency alone defines the mismatch."""

    async def prepare(self, authority: Authority) -> tuple[PreparedSource, ...]:
        return tuple(
            PreparedSource(
                s.commit,
                "d" * 40,
                {
                    "include/api.h": MARKER
                    + b"\n"
                    + (b"max_count = 8\n" if s.alias == "core" else b"enabled = true\n")
                },
            )
            for s in authority.binding.policy.selection.proposal.sources
        )


def acknowledge(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


@pytest.mark.parametrize("manual", [True, False])
@pytest.mark.asyncio
async def test_only_complete_delivery_earns_evidence(manual: bool) -> None:
    run = binding(manual)
    current: Binding | None = run
    authority = Authority(run, REQUIRED_CONTROLS, lambda _: current)
    delivered = []

    def deliver(data: bytes) -> bytes:
        delivered.append(data)
        return acknowledge(data)

    async with open_session(authority, Fixture()) as session:
        assert [s["alias"] for s in session.discovery()] == list(NAMES)
        session.call(ToolCall(tool="list", alias="core"), deliver)
        session.call(ToolCall(tool="search", alias="core", query="max_count"), deliver)
        read = ToolCall(tool="read_range", alias="core", path="include/api.h")
        with pytest.raises(ValueError, match="Incomplete delivery"):
            session.call(read, lambda data: acknowledge(data[:1]))
        assert not session.reads
        for name in NAMES[1:]:
            session.call(read.model_copy(update={"alias": name}), deliver)
        assert not any(b"max_count" in data for data in delivered)
        session.call(read.model_copy(update={"end": 1}), deliver)
        with pytest.raises(ValueError, match="2-2"):
            session.finish(KEY)
        session.call(read.model_copy(update={"start": 2}), deliver)
        assert delivered[-1] == b"max_count = 8\n"
        receipt, seal = session.finish(KEY)
    assert not session.files and MARKER.decode() not in receipt.model_dump_json()
    assert len(receipt.manifests) == 4 and len(receipt.reads) == 5
    verify(authority, receipt, seal, KEY)
    flow = models.Flow(
        id=run.policy.flow_id,
        account_id=run.policy.account_id,
        config_revision=run.policy.flow_revision,
        ai_model_id=run.policy.route.model_id,
        result_schema={
            "type": "object",
            "properties": {"head_sha": {"type": "string"}},
        },
        validate_result=True,
    )
    if manual:
        assert (
            check_result(
                authority, receipt, seal, KEY, flow=flow, document={"answer": "done"}
            )
            is None
        )
    else:
        with pytest.raises(ValueError, match="primary change"):
            check_result(
                authority,
                receipt,
                seal,
                KEY,
                flow=flow,
                document={"head_sha": run.head},
            )
        with pytest.raises(ValueError, match="primary change"):
            check_result(
                authority,
                receipt,
                seal,
                KEY,
                flow=flow,
                document={"head_sha": "c" * 40},
                diff={"merge_base_sha": "b" * 40},
                inspection={"diff_commands": 1},
            )
    verify(authority, receipt, seal, KEY)
    with pytest.raises(PermissionError):
        verify(authority, receipt.model_copy(update={"reads": ()}), seal, KEY)
    retry = run.model_copy(update={"execution_id": uuid4()})
    with pytest.raises(PermissionError):
        verify(Authority(retry, REQUIRED_CONTROLS, lambda _: retry), receipt, seal, KEY)
    current = None
    with pytest.raises(PermissionError):
        verify(authority, receipt, seal, KEY)


@pytest.mark.asyncio
async def test_revocation_cancellation_and_limits() -> None:
    run = binding()
    current: Binding | None = run
    authority = Authority(run, REQUIRED_CONTROLS, lambda _: current)
    with pytest.raises(asyncio.CancelledError):
        async with open_session(authority, Fixture()) as session:
            with pytest.raises(ValueError):
                session.call(ToolCall(tool="list", alias="primary"), acknowledge)
            session.remaining = 1
            with pytest.raises(ValueError):
                session.call(ToolCall(tool="list", alias="core"), acknowledge)
            current = None
            session.remaining = 100
            with pytest.raises(PermissionError):
                session.call(ToolCall(tool="list", alias="core"), acknowledge)
            raise asyncio.CancelledError
    assert not session.files and authority.revoked


@pytest.mark.parametrize(
    "path",
    [
        "../api",
        ".git/hooks/a",
        "a//b",
        "a/../b",
        "/src",
        "a\\b",
        "https://example.com",
        "*",
    ],
)
def test_invalid_paths(path: str) -> None:
    with pytest.raises(ValueError):
        ToolCall(tool="read_range", alias="core", path=path)


def test_no_implicit_grants() -> None:
    run = binding()
    with pytest.raises(PermissionError):
        Authority(run, frozenset(), lambda _: run)
    proposal = run.policy.selection.proposal
    assert not Proposal(primary_id=uuid4(), mode="manual", sources=()).sources
    for changes in ({"author_id": "11"}, {"head_repository_id": "2"}):
        with pytest.raises(ValueError):
            Binding.model_validate({**run.model_dump(), **changes})
    for invalid in (
        {"roots": ["include", "include/a"]},
        {"commit": "main"},
        {"url": "https://example.com"},
        {"kind": "archive"},
    ):
        with pytest.raises(ValueError):
            Source.model_validate({**proposal.sources[0].model_dump(), **invalid})
    with pytest.raises(ValueError):
        Proposal.model_validate(
            {**proposal.model_dump(), "sources": [proposal.sources[0]] * 2}
        )


@pytest.mark.asyncio
async def test_immutable_tree_and_changed_pin() -> None:
    source = binding().policy.selection.proposal.sources[0]
    body = b"max_count = 8\n"
    blob = hashlib.sha1(
        f"blob {len(body)}\0".encode() + body, usedforsecurity=False
    ).hexdigest()
    leaf = dict(path="api.h", type="blob", mode="100644", sha=blob)
    link = dict(path="core", type="commit", mode="160000", sha=source.commit)
    objects: dict[str, Any] = {
        source.commit: dict(tree=dict(sha="b" * 40)),
        "b" * 40: dict(
            truncated=False,
            tree=[dict(path="include", type="tree", mode="040000", sha="c" * 40), link],
        ),
        "c" * 40: dict(truncated=False, tree=[leaf]),
        blob: dict(
            encoding="base64", size=len(body), content=base64.b64encode(body).decode()
        ),
    }

    def provider(request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith("/repositories/2/git/")
        sha = request.url.path.split("/")[-1]
        if sha not in objects:
            return httpx.Response(404)
        return httpx.Response(200, json=dict(sha=sha, **objects[sha]))

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:

        def tree() -> Tree:
            return Tree(client, "2", "synthetic")

        assert (await tree().select(source)).files == {"include/api.h": body}
        await tree().verify_pin("b" * 40, source)
        link["sha"] = "e" * 40
        with pytest.raises(ValueError, match="gitlink changed"):
            await tree().verify_pin("b" * 40, source)
        for mode in ("120000", "160000"):
            leaf["mode"] = mode
            with pytest.raises(ValueError):
                await tree().select(source)
        leaf["mode"] = "100644"
        del objects[blob]
        with pytest.raises(ValueError, match="unavailable"):
            await tree().select(source)


@pytest.mark.asyncio
async def test_manual_availability_and_audience_revocation() -> None:
    """Availability alone suffices when an owner selects no read obligations."""
    data = binding(True).model_dump(mode="json")
    for source in data["policy"]["selection"]["proposal"]["sources"]:
        source["required"] = []
    run = Binding.model_validate(data)
    snapshot = run
    authority = Authority(run, REQUIRED_CONTROLS, lambda _: snapshot)
    async with open_session(authority, Fixture()) as session:
        receipt, seal = session.finish(KEY)
    assert not receipt.reads
    verify(authority, receipt, seal, KEY)
    data["policy"]["audience"]["account_readers"] = "e" * 64
    snapshot = Binding.model_validate(data)
    with pytest.raises(PermissionError):
        verify(authority, receipt, seal, KEY)
    data["policy"]["audience"]["quotes_approved"] = False
    with pytest.raises(ValueError):
        Binding.model_validate(data)


@pytest.mark.asyncio
async def test_lease_cleanup_after_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from preloop.services.repository_context import github

    run = binding()
    authority = Authority(run, REQUIRED_CONTROLS, lambda _: run)
    selection = run.policy.selection
    repo = selection.repositories[0]
    mint = AsyncMock(
        return_value=MagicMock(
            repository_url=f"https://github.com/{repo.slug}.git", token="synthetic"
        )
    )
    revoke = AsyncMock()
    monkeypatch.setattr(github, "resolve_projects", lambda *_: selection)
    monkeypatch.setattr(github.crud.crud_tracker, "get_by_id_and_account", MagicMock())
    monkeypatch.setattr(github, "mint_repository_lease", mint)
    monkeypatch.setattr(github, "revoke_repository_lease", revoke)
    adapter = github.GitHubAdapter(MagicMock(), MagicMock())
    with pytest.raises(asyncio.CancelledError):
        async with adapter.lease(authority, repo) as tree:
            raise asyncio.CancelledError
    assert mint.await_args is not None
    assert mint.await_args.kwargs["write"] is False
    assert mint.await_args.kwargs["repository_id"] == int(repo.repository_id)
    revoke.assert_awaited_once()
    with pytest.raises(ValueError, match="Invalid source request"):
        await tree.root(run.head)


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [b"\n", b"", b"\nextra\n"])
async def test_exact_sha_file(suffix: bytes) -> None:
    source = (
        binding()
        .policy.selection.proposal.sources[0]
        .model_copy(update={"kind": "sha1_file"})
    )
    body = source.commit.encode() + suffix
    blob = hashlib.sha1(
        f"blob {len(body)}\0".encode() + body, usedforsecurity=False
    ).hexdigest()

    def provider(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(blob):
            return httpx.Response(
                200,
                json={
                    "sha": blob,
                    "encoding": "base64",
                    "size": len(body),
                    "content": base64.b64encode(body).decode(),
                },
            )
        return httpx.Response(
            200,
            json={
                "sha": "a" * 40,
                "truncated": False,
                "tree": [
                    {"mode": "100644", "type": "blob", "path": "core", "sha": blob}
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        tree = Tree(client, "1", "synthetic")
        if suffix == b"\n":
            await tree.verify_pin("a" * 40, source)
        else:
            with pytest.raises(ValueError, match="one newline"):
                await tree.verify_pin("a" * 40, source)
