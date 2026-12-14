"""GitHub lifecycle authority and pagination with a mocked transport."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, call

import pytest
from preloop.services import issue_lifecycle_provider as lifecycle
from preloop.services.issue_lifecycle_provider import GitHubLifecycleProvider, MergeLink

REPO = "example/project"
ROOT = f"/repos/{REPO}"
SHA = "a" * 40
PR_URL = f"https://github.com/{REPO}/pull/7"
CLOSED_AT = "2026-01-02T03:04:06Z"
MERGED_AT = "2026-01-02T03:04:05Z"
CHECKS_PATH = f"{ROOT}/commits/{SHA}/check-runs"


@pytest.fixture
def closer_responses() -> dict[str, Any]:
    """Build matching REST and GraphQL responses for a merge without commit_id."""
    return {
        f"{ROOT}/issues/1": {
            "title": "Save settings",
            "state": "closed",
            "html_url": f"https://github.com/{REPO}/issues/1",
        },
        f"{ROOT}/issues/1/timeline": [
            {
                "event": "cross-referenced",
                "source": {
                    "issue": {
                        "number": 8,
                        "pull_request": {
                            "url": f"https://api.github.com{ROOT}/pulls/8"
                        },
                        "repository": {"full_name": REPO},
                    }
                },
            },
            {
                "event": "closed",
                "commit_id": None,
                "created_at": CLOSED_AT,
                "node_id": "close-1",
            },
        ],
        "/graphql": {
            "data": {
                "repository": {
                    "nameWithOwner": REPO,
                    "issue": {
                        "number": 1,
                        "state": "CLOSED",
                        "closedAt": CLOSED_AT,
                        "timelineItems": {
                            "nodes": [
                                {
                                    "__typename": "ClosedEvent",
                                    "id": "close-1",
                                    "createdAt": CLOSED_AT,
                                    "closer": {
                                        "__typename": "PullRequest",
                                        "number": 7,
                                        "merged": True,
                                        "mergedAt": MERGED_AT,
                                        "mergeCommit": {"oid": SHA},
                                        "repository": {"nameWithOwner": REPO},
                                    },
                                }
                            ]
                        },
                    },
                }
            }
        },
        f"{ROOT}/pulls/7": {
            "number": 7,
            "merged": True,
            "merged_at": MERGED_AT,
            "merge_commit_sha": SHA,
            "html_url": PR_URL,
            "base": {"repo": {"full_name": REPO}},
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("reclosed", [False, True])
async def test_null_rest_close_uses_the_verified_graphql_closer(
    closer_responses: dict[str, Any], reclosed: bool
) -> None:
    if reclosed:
        older = "2026-01-02T03:04:04Z"
        timeline = closer_responses[f"{ROOT}/issues/1/timeline"]
        timeline.insert(-1, {"event": "reopened", "created_at": older})
        issue = closer_responses["/graphql"]["data"]["repository"]["issue"]
        issue["timelineItems"]["nodes"].insert(
            0, {"__typename": "ReopenedEvent", "createdAt": older}
        )
    transport = AsyncMock()
    transport._request.side_effect = lambda method, endpoint, **_: closer_responses[
        endpoint
    ]
    provider = GitHubLifecycleProvider(transport, REPO)

    assert await provider.merged_links(1) == [MergeLink(7, SHA, PR_URL)]

    issue, timeline, graphql, pull = transport._request.await_args_list
    assert [issue.args, timeline.args, graphql.args, pull.args] == [
        ("GET", f"{ROOT}/issues/1"),
        ("GET", f"{ROOT}/issues/1/timeline"),
        ("POST", "/graphql"),
        ("GET", f"{ROOT}/pulls/7"),
    ]
    assert "CLOSED_EVENT" in graphql.kwargs["data"]["query"]
    assert "REOPENED_EVENT" in graphql.kwargs["data"]["query"]
    assert graphql.kwargs["data"]["variables"] == {
        "owner": "example",
        "repository": "project",
        "number": 1,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "field", "value"),
    [
        ("rest_close", "created_at", None),
        ("rest_close", "created_at", MERGED_AT),
        ("graphql", "errors", [{"message": "partial result"}]),
        ("repository", "nameWithOwner", "example/other"),
        ("issue", "number", 2),
        ("issue", "state", "OPEN"),
        ("issue", "closedAt", MERGED_AT),
        ("issue", "timelineItems", {"nodes": []}),
        ("event", "__typename", "ReopenedEvent"),
        ("event", "createdAt", MERGED_AT),
        ("event", "id", "close-2"),
        ("event", "closer", None),
        ("closer", "__typename", "Commit"),
        ("closer", "repository", {"nameWithOwner": "example/other"}),
        ("closer", "merged", False),
        ("closer", "mergeCommit", None),
        ("closer", "mergeCommit", {"oid": "invalid"}),
        ("pull", "number", 8),
        ("pull", "base", {"repo": {"full_name": "example/other"}}),
        ("pull", "merged", False),
        ("pull", "merged_at", CLOSED_AT),
        ("pull", "merge_commit_sha", "b" * 40),
    ],
)
async def test_conflicting_or_missing_closer_evidence(
    closer_responses: dict[str, Any], target: str, field: str, value: Any
) -> None:
    graphql = closer_responses["/graphql"]
    repository = graphql["data"]["repository"]
    issue = repository["issue"]
    event = issue["timelineItems"]["nodes"][0]
    targets = {
        "rest_close": closer_responses[f"{ROOT}/issues/1/timeline"][-1],
        "graphql": graphql,
        "repository": repository,
        "issue": issue,
        "event": event,
        "closer": event["closer"],
        "pull": closer_responses[f"{ROOT}/pulls/7"],
    }
    targets[target][field] = value
    transport = AsyncMock()
    transport._request.side_effect = lambda method, endpoint, **_: closer_responses[
        endpoint
    ]

    assert await GitHubLifecycleProvider(transport, REPO).merged_links(1) == []
    if target != "pull":
        assert all(
            "/pulls/" not in args.args[1] for args in transport._request.await_args_list
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["rest_reopened", "rest_tie", "graphql_tie"])
async def test_null_close_rejects_reopen_and_ambiguous_events(
    closer_responses: dict[str, Any], event: str
) -> None:
    timeline = closer_responses[f"{ROOT}/issues/1/timeline"]
    issue = closer_responses["/graphql"]["data"]["repository"]["issue"]
    if event == "rest_reopened":
        timeline.append({"event": "reopened", "created_at": "2026-01-02T03:04:07Z"})
    elif event == "rest_tie":
        timeline.insert(-1, {"event": "reopened", "created_at": CLOSED_AT})
    else:
        issue["timelineItems"]["nodes"].insert(
            0, {"__typename": "ReopenedEvent", "createdAt": CLOSED_AT}
        )
    transport = AsyncMock()
    transport._request.side_effect = lambda method, endpoint, **_: closer_responses[
        endpoint
    ]

    assert await GitHubLifecycleProvider(transport, REPO).merged_links(1) == []
    assert all(
        "/pulls/" not in args.args[1] for args in transport._request.await_args_list
    )


@pytest.mark.asyncio
async def test_non_null_rest_close_keeps_existing_path(
    closer_responses: dict[str, Any],
) -> None:
    closer_responses[f"{ROOT}/issues/1/timeline"] = [
        {"event": "closed", "commit_id": SHA}
    ]
    closer_responses[f"{ROOT}/commits/{SHA}/pulls"] = [
        closer_responses[f"{ROOT}/pulls/7"]
    ]
    transport = AsyncMock()
    transport._request.side_effect = lambda method, endpoint, **_: closer_responses[
        endpoint
    ]

    assert await GitHubLifecycleProvider(transport, REPO).merged_links(1) == [
        MergeLink(7, SHA, PR_URL)
    ]
    assert all(
        args.args[1] != "/graphql" for args in transport._request.await_args_list
    )


def check_run_page(page: int, total: int = 505) -> dict[str, Any]:
    """Return one page of synthetic exact-commit check runs."""
    start = (page - 1) * 100
    return {
        "total_count": total,
        "check_runs": [
            {
                "id": run_id,
                "name": "Build",
                "status": "in_progress" if run_id == 505 else "completed",
            }
            for run_id in range(start + 1, min(start + 100, total) + 1)
        ],
    }


@pytest.mark.asyncio
async def test_checks_include_the_sixth_page() -> None:
    transport = AsyncMock()
    transport._request.side_effect = [check_run_page(page) for page in range(1, 7)]

    evidence = await GitHubLifecycleProvider(transport, REPO).check_evidence(SHA)

    assert evidence["unavailable"] == []
    assert len(evidence["checks"]) == 505
    assert evidence["checks"][-1]["id"] == "check:505"
    assert evidence["checks"][-1]["status"] == "in_progress"
    assert transport._request.await_args_list == [
        call("GET", CHECKS_PATH, data=None, params={"per_page": 100, "page": page})
        for page in range(1, 7)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pages", "expected_requests"),
    [
        ([check_run_page(1, 1001)], 1),
        ([check_run_page(1), {"total_count": 505, "check_runs": []}], 2),
        ([check_run_page(1), check_run_page(1)], 2),
        ([check_run_page(1), check_run_page(2, 504)], 2),
        ([check_run_page(1), {"check_runs": []}], 2),
        ([check_run_page(1), PermissionError("missing checks permission")], 2),
    ],
)
async def test_incomplete_check_pages_are_unavailable(
    pages: list[Any], expected_requests: int
) -> None:
    transport = AsyncMock()
    transport._request.side_effect = pages

    evidence = await GitHubLifecycleProvider(transport, REPO).check_evidence(SHA)

    assert evidence["checks"] == []
    assert [item["source"] for item in evidence["unavailable"]] == ["checks"]
    assert transport._request.await_count == expected_requests


@pytest.mark.asyncio
async def test_check_pagination_uses_the_publication_request_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lifecycle, "PUBLICATION_MAX_REQUESTS", 1)
    transport = AsyncMock()
    transport._request.return_value = check_run_page(1)
    async with lifecycle.publication_budget():
        evidence = await GitHubLifecycleProvider(transport, REPO).check_evidence(SHA)

    assert evidence["checks"] == []
    assert "request_budget_exhausted" in evidence["unavailable"][0]["reason"]
    assert transport._request.await_count == 1


@pytest.mark.asyncio
async def test_check_pagination_uses_the_evidence_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def request(
        method: str, endpoint: str, *, data: Any, params: dict[str, Any]
    ) -> dict[str, Any]:
        if params["page"] == 2:
            await asyncio.sleep(1)
        return check_run_page(params["page"])

    monkeypatch.setattr(lifecycle, "EVIDENCE_TIMEOUT_SECONDS", 0.01)
    transport = AsyncMock()
    transport._request.side_effect = request

    evidence = await GitHubLifecycleProvider(transport, REPO).check_evidence(SHA)

    assert evidence["checks"] == []
    assert evidence["unavailable"] == [{"source": "checks", "reason": "TimeoutError()"}]
    assert transport._request.await_count == 2
