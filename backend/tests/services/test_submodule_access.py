"""Which repositories a run may read as submodules is decided before launch."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from preloop.models import crud, models
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.publication_credentials import PublicationError
from preloop.services.read_only_review import prepare_read_only_review
from preloop.services.submodule_access import (
    ACCESS_ENV,
    CONTEXT_KEY,
    MAX_ACCESS_BYTES,
    MAX_CONNECTED_PROJECTS,
    access_env,
    checkout_shell,
    is_fork_change,
    parse_gitmodules,
)
from preloop.services.trusted_publisher import PublicationLease
from preloop.utils.execution_credentials import credential_values
from preloop.utils.git_credentials import GitCredential

BASE, HEAD, LIB = "c" * 40, "a" * 40, "d" * 40
MODULES = "preloop.services.submodule_access"


def lease(slug: str) -> PublicationLease:
    return PublicationLease(
        f"token-{slug}",
        f"https://github.com/{slug}.git",
        datetime.now(timezone.utc) + timedelta(hours=1),
    )


class Review:
    """A shared read-only flow that lists ``team/app``, ``lib``, ``deep``, ``new``."""

    def __init__(self) -> None:
        self.binding = SimpleNamespace(
            flow_id=uuid4(),
            account_id=uuid4(),
            project_id=uuid4(),
            tracker_id=uuid4(),
            head_sha=HEAD,
            base_sha=BASE,
            base_branch="main",
            tracker_type="github",
            repository_slug="team/app",
        )
        self.projects = {
            str(uuid4()): (
                SimpleNamespace(slug=f"team/{name}", identifier=str(index)),
                SimpleNamespace(tracker_type="github"),
            )
            for index, name in enumerate(("lib", "deep", "new"), start=1)
        }
        tracker = str(self.binding.tracker_id)
        self.flow = SimpleNamespace(
            id=self.binding.flow_id,
            account_id=self.binding.account_id,
            runner_pool="server",
            agent_type="codex",
            agent_config={},
            allowed_mcp_tools=[],
            allowed_mcp_servers=[],
            git_clone_config={
                "enabled": True,
                "publication_mode": "read_only",
                "ci_project_selection": True,
                "repositories": [
                    {"project_id": project, "tracker_id": tracker}
                    for project in (str(self.binding.project_id), *self.projects)
                ],
            },
        )
        self.gitlink = True
        #: ``(slug, path, ref)`` the contents API was asked for.
        self.reads: list[tuple[str, str, str]] = []
        self.files = {
            ("team/app", BASE): (
                '[submodule "lib"]\n\tpath = libs/lib\n\turl = git@github.com:Team/Lib\n'
                '[submodule "x"]\n\tpath = x\n\turl = https://github.com/other/x\n'
            ),
            # The change under review adds this one. It must not matter.
            ("team/app", HEAD): '[submodule "n"]\n\tpath = n\n\turl = ../new.git\n',
            ("team/lib", LIB): '[submodule "d"]\n\tpath = deep\n\turl = ../deep.git\n',
        }
        self.refused: set[str] = set()

    def api(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/")
        slug, path = "/".join(parts[2:4]), "/".join(parts[5:])
        ref = request.url.params["ref"]
        self.reads.append((slug, path, ref))
        assert request.headers["Authorization"] == f"Bearer token-{slug}"
        if path == ".gitmodules":
            text = self.files.get((slug, ref))
            return httpx.Response(200, text=text) if text else httpx.Response(404)
        links = {("team/app", "libs/lib", BASE): LIB, ("team/lib", "deep", LIB): HEAD}
        if not self.gitlink:
            return httpx.Response(200, json=[{"type": "file", "path": path}])
        return httpx.Response(
            200, json={"type": "submodule", "sha": links[(slug, path, ref)]}
        )

    async def prepare(self) -> tuple[dict[str, Any], list[str]]:
        minted: list[str] = []

        async def mint(tracker: Any, url: str, **kwargs: Any) -> PublicationLease:
            assert kwargs["write"] is False
            slug = url.removeprefix("https://github.com/").removesuffix(".git")
            if slug in self.refused:
                raise PublicationError("refused")
            minted.append(slug)
            return lease(slug)

        real = httpx.AsyncClient
        context: dict[str, Any] = {}
        with (
            patch.object(
                crud.crud_ci_execution, "authorize_dispatch", return_value=self.binding
            ),
            patch.object(
                crud.crud_tracker, "get_by_id_and_account", return_value=MagicMock()
            ),
            patch.object(
                crud.crud_ci_administration,
                "active_account_projects",
                return_value=self.projects,
            ),
            patch("preloop.services.read_only_review.mint_repository_lease", mint),
            patch(f"{MODULES}.mint_repository_lease", mint),
            patch(
                "preloop.services.read_only_review.httpx.AsyncClient",
                lambda: real(transport=httpx.MockTransport(self.api)),
            ),
        ):
            await prepare_read_only_review(MagicMock(), self.flow, MagicMock(), context)
        return context, minted


@pytest.mark.asyncio
async def test_review_leases_only_listed_submodules_of_the_base_commit() -> None:
    """``new`` is listed but only the change uses it; ``x`` is not listed."""
    review = Review()
    context, minted = await review.prepare()
    assert minted == ["team/app", "team/lib", "team/deep"]
    assert {ref for slug, _, ref in review.reads if slug == "team/app"} == {BASE}
    access = context[CONTEXT_KEY]
    assert access["advice"] == "read_only"
    assert [(r["url"], r["token"]) for r in access["repositories"]] == [
        ("https://github.com/team/lib.git", "token-team/lib"),
        ("https://github.com/team/deep.git", "token-team/deep"),
    ]
    # The checkout itself still has one repository and one credential.
    assert len(context["git_clone_config"]["repositories"]) == 1
    assert list(context["git_credentials_map"]) == ["https://github.com/team/app.git"]
    assert [item.repository_url for item in context["_submodule_leases"]] == [
        r["url"] for r in access["repositories"]
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["fork", "dedicated", "no_base", "private", "refused", "stale"]
)
async def test_review_runs_without_submodules_when_none_may_be_leased(
    case: str,
) -> None:
    review = Review()
    if case == "fork":
        review.binding.fork_label_event_id = "1"
    elif case == "dedicated":
        config = review.flow.git_clone_config
        config["ci_project_selection"] = False
        config["repositories"] = config["repositories"][:1]
    elif case == "no_base":
        review.binding.base_sha = None
    elif case == "private":
        review.flow.runner_pool = "office"
        review.flow.agent_config = {"host_exec_profile": "codex"}
    elif case == "stale":  # .gitmodules names a path that is no submodule.
        review.gitlink = False
    else:
        review.refused = {"team/lib"}
    context, minted = await review.prepare()
    assert minted == ["team/app"]
    assert context[CONTEXT_KEY]["repositories"] == []
    assert context[CONTEXT_KEY]["advice"] == ("fork" if case == "fork" else "read_only")
    assert (review.reads == []) == (case not in {"refused", "stale"})


@pytest.mark.asyncio
async def test_every_review_lease_is_kept_for_revocation() -> None:
    review = Review()
    orch = FlowExecutionOrchestrator(MagicMock(), str(uuid4()), {}, AsyncMock())
    orch.flow, orch.execution_log = review.flow, MagicMock()

    async def prepare(*args: Any, **kwargs: Any) -> PublicationLease:
        args[3]["_submodule_leases"] = [lease("team/lib")]
        args[3]["git_clone_config"] = {"repositories": [{"commit": HEAD}]}
        return lease("team/app")

    context: dict[str, Any] = {}
    with patch("preloop.services.read_only_review.prepare_read_only_review", prepare):
        await orch._attach_git_credentials(context)
    assert [item.repository_url for item in orch._read_only_review_leases] == [
        "https://github.com/team/app.git",
        "https://github.com/team/lib.git",
    ]
    assert "_submodule_leases" not in context


def pull(source: str | None, target: str = "team/app") -> dict[str, Any]:
    repo = {"full_name": source} if source else None
    return {
        "payload": {
            "pull_request": {
                "head": {"repo": repo},
                "base": {"repo": {"full_name": target}},
            }
        }
    }


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (pull("team/app"), False),
        (pull("someone/app"), True),
        (pull(None), True),
        ({"payload": {"issue": {"number": 1, "pull_request": {"url": "x"}}}}, True),
        ({"payload": {"issue": {"number": 1}}}, False),
        ({"payload": {"ref": "refs/heads/main"}}, False),
        ({}, False),
        (None, False),
        (
            {
                "payload": {
                    "object_attributes": {
                        "source_branch": "x",
                        "source_project_id": 1,
                        "target_project_id": 1,
                    }
                }
            },
            False,
        ),
        (
            {
                "payload": {
                    "merge_request": {"source_project_id": 1, "target_project_id": 2}
                }
            },
            True,
        ),
        (
            {
                "payload": {
                    "pullrequest": {
                        "source": {"repository": {"full_name": "a/b"}},
                        "destination": {"repository": {"full_name": "a/b"}},
                    }
                }
            },
            False,
        ),
        ({"payload": {"resource": {"pullRequestId": 1}}}, False),
        ({"payload": {"resource": {"pullRequestId": 1, "forkSource": {"x": 1}}}}, True),
    ],
)
def test_is_fork_change(trigger: Any, expected: bool) -> None:
    assert is_fork_change(trigger) is expected


def orchestrator(config: dict[str, Any], trigger: dict[str, Any]) -> Any:
    orch = FlowExecutionOrchestrator(MagicMock(), str(uuid4()), trigger, AsyncMock())
    orch.flow = SimpleNamespace(account_id=uuid4(), git_clone_config=config)
    orch._get_tracker_credentials_by_id = AsyncMock(
        side_effect=lambda key: {"token": f"token-{key}", "tracker_type": "gitlab"}
    )
    return orch


def project(slug: str, tracker: str = "t1") -> Any:
    return SimpleNamespace(
        slug=slug,
        organization=SimpleNamespace(
            tracker=SimpleNamespace(
                id=tracker, tracker_type="gitlab", url="https://git.example.com"
            )
        ),
    )


@pytest.mark.asyncio
async def test_a_listing_flow_allows_its_whole_list_and_no_other_project() -> None:
    orch = orchestrator(
        {
            "repositories": [
                {"tracker_id": "t1", "project_id": "p"},
                {
                    "tracker_id": "t2",
                    "repository_url": "https://u:pw@git.example.com/x/y.git",
                },
            ]
        },
        pull("team/app"),
    )
    context = {"trigger_tracker_id": "t1"}
    with patch("preloop.models.crud.crud_project") as projects:
        projects.get.return_value = project("team/lib")
        await orch._attach_submodule_access(context)
    projects.list_active_for_tracker.assert_not_called()
    assert [
        (item["url"], item["token"]) for item in context[CONTEXT_KEY]["repositories"]
    ] == [
        ("https://git.example.com/team/lib.git", "token-t1"),
        ("https://git.example.com/x/y.git", "token-t2"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["same", "fork", "many", "error"])
async def test_an_event_flow_allows_connected_projects_except_for_forks(
    case: str,
) -> None:
    orch = orchestrator(
        {"repositories": [{"tracker_id": "t1"}]},
        pull("someone/app" if case == "fork" else "team/app"),
    )
    context = {"trigger_tracker_id": "t1"}
    with patch("preloop.models.crud.crud_project") as projects:
        listing = projects.list_active_for_tracker
        listing.return_value = [project("team/lib")] * (
            MAX_CONNECTED_PROJECTS + 1 if case == "many" else 1
        )
        if case == "error":
            listing.side_effect = RuntimeError("database")
        await orch._attach_submodule_access(context)
    access = context[CONTEXT_KEY]
    assert len(access["repositories"]) == (1 if case == "same" else 0)
    assert access["advice"] == {"fork": "fork", "many": "many"}.get(case, "list")
    if case == "fork":
        listing.assert_not_called()


def test_connected_projects_are_active_and_of_one_account(
    db_session: Any, test_user: Any
) -> None:
    def tracker(account_id: Any) -> Any:
        row = models.Tracker(
            name=f"t-{uuid4()}",
            tracker_type="gitlab",
            url="https://git.example.com",
            api_key="synthetic",
            account_id=account_id,
            is_active=True,
        )
        db_session.add(row)
        db_session.flush()
        organization = models.Organization(
            name="team", identifier=f"o-{uuid4()}", tracker_id=row.id
        )
        db_session.add(organization)
        db_session.flush()
        for slug, active in (("team/b", True), ("team/a", True), ("team/off", False)):
            db_session.add(
                models.Project(
                    name=slug,
                    slug=slug,
                    identifier=f"p-{uuid4()}",
                    organization_id=organization.id,
                    is_active=active,
                )
            )
        db_session.flush()
        return row

    own = tracker(test_user.account_id)
    found = crud.crud_project.list_active_for_tracker(
        db_session,
        tracker_id=str(own.id),
        account_id=str(test_user.account_id),
        limit=9,
    )
    assert [item.slug for item in found] == ["team/a", "team/b"]
    assert found[0].organization.tracker.id == own.id
    assert (
        crud.crud_project.list_active_for_tracker(
            db_session, tracker_id=str(own.id), account_id=str(uuid4()), limit=9
        )
        == []
    )


def test_environment_masks_the_token_and_stays_below_the_string_limit() -> None:
    url = "https://github.com/team/app.git"
    context = {
        CONTEXT_KEY: {
            "repositories": [
                {
                    "url": f"https://github.com/team/{'n' * 200}{index}.git",
                    "username": "x-access-token",
                    "token": "shared-secret",
                }
                for index in range(2000)
            ]
        }
    }
    env = access_env([(url, None), (url, GitCredential(url, "bot", "own"))], context)
    assert credential_values(env) == {"own", "shared-secret"}
    assert len(env[ACCESS_ENV]) < 126_976
    document = json.loads(env[ACCESS_ENV])
    assert document["repositories"][0] == {"url": url, "credential": 0}
    assert access_env([(url, None)], {}) == {}
    assert len(document["credentials"]) == 2


def test_environment_lists_a_repository_once_and_counts_every_token() -> None:
    def url(index: int) -> str:
        return f"https://github.com/team/{index}.git"

    cloned = [(url(n), GitCredential(url(n), "bot", f"own-{n}")) for n in range(3)]
    extra = [
        {"url": url(n), "username": "bot", "token": f"{n}-" + "t" * 900}
        for n in range(300)
    ]
    env = access_env(cloned, {CONTEXT_KEY: {"repositories": extra}})
    document = json.loads(env[ACCESS_ENV])
    urls = [item["url"] for item in document["repositories"]]
    assert len(urls) == len(set(urls)) > 3
    assert MAX_ACCESS_BYTES - 1100 < len(env[ACCESS_ENV]) <= MAX_ACCESS_BYTES
    tokens = [
        document["credentials"][item["credential"]]["token"]
        for item in document["repositories"]
    ]
    assert tokens[:3] == ["own-0", "own-1", "own-2"] and tokens[3].startswith("3-")


def test_checkout_shell_is_small_and_isolated() -> None:
    shell = checkout_shell([{"path": "/workspace", "url": "https://x/y"}], {})
    assert "python3 -I -c" in shell
    assert len(shell) < 16_000


def test_parse_gitmodules_reads_only_the_plain_form() -> None:
    text = (
        '[submodule "a"]\n\tpath = libs/a\n\turl = "../a.git"\n'
        "[include]\n\tpath = /etc/passwd\n\turl = x\n"
        '[submodule "b"]\n\tpath = b\n'
    )
    assert parse_gitmodules(text) == [("libs/a", "../a.git")]
