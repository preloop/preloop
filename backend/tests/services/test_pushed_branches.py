"""Linking an interactive session to the pull request of its pushed branch."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_runtime_session_activity, pushed_branch
from preloop.schemas.pull_request_cost import Window
from preloop.services import pull_request_cost, pushed_branches, work_item_cost
from preloop.services import pull_request_refresh as refresh
from preloop.services.fleet_work_refs import (
    PushedRef,
    classify_push,
    classify_tool_call,
    work_key,
    work_url,
)
from preloop.sync.exceptions import TrackerRateLimitError
from preloop.sync.trackers.utils import ConditionalResponse

REMOTE = "bitbucket.org/Example-Team/storefront"
NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.mark.parametrize(
    ("command", "current", "branch"),
    [
        ("git push -u origin feature/APP-12-cart", None, "feature/APP-12-cart"),
        ("git push", "feature/APP-12-cart", "feature/APP-12-cart"),
        ("git push origin HEAD 2>&1 | tail -5", "fix/total", "fix/total"),
        ("git push origin HEAD:refs/heads/fix/total", "tmp", "fix/total"),
        ("git push --force-with-lease origin +fix/total", None, "fix/total"),
        ('git add -A && git commit -m "push it" && git push', "fix/total", "fix/total"),
        ("git checkout -b fix/total && git push -u origin HEAD", "main", "fix/total"),
        ("GIT_TRACE=1 git -c push.default=current push", "fix/total", "fix/total"),
        ("git push origin $(git branch --show-current)", "fix/total", "fix/total"),
        # The hook's own work tree, named by path.
        ("cd /work/storefront && git push", "fix/total", "fix/total"),
        ("cd /work/storefront/web/ && git push", "fix/total", "fix/total"),
        ("git -C /work/storefront push", "fix/total", "fix/total"),
        ("(cd ../other && git pull); git -C . push", "fix/total", None),
        # Another directory may be another repository, whatever the branch.
        ("git -C ../other push origin fix/total", "fix/total", None),
        ("cd ../other && git push origin fix/total", "fix/total", None),
        ("pushd ../other && git push origin fix/total", "fix/total", None),
        ("git --git-dir=../other/.git push origin fix/total", None, None),
        ("GIT_DIR=../other/.git git push origin fix/total", None, None),
        # git obeys the override whatever -C says, and an export lasts.
        ("GIT_DIR=../o/.git git -C /work/storefront push origin fix/a", None, None),
        ("git --git-dir=../o/.git -C /work/storefront push origin fix/a", None, None),
        ("export GIT_DIR=../o/.git && git push origin fix/a", None, None),
        ("export GIT_WORK_TREE=../o; git push origin fix/a", None, None),
        ("git -C ../other -C . push origin fix/a", None, None),
        ("git -C ../other push; git push origin fix/total", None, "fix/total"),
        (
            "cd ../other && git checkout -b x && cd /work/storefront && git push",
            "fix/total",
            "fix/total",
        ),
        ("git push origin main", None, None),
        ("git push", None, None),
        ("git push upstream fix/total", None, None),
        ("git push origin --delete fix/total", None, None),
        ("git push origin :fix/total", None, None),
        ("git push --tags", "fix/total", None),
        ("git push --dry-run", "fix/total", None),
        ("git push origin refs/tags/v1.2.0", None, None),
        ("git stash push", "fix/total", None),
        ("npm run push-git", "fix/total", None),
    ],
)
def test_classify_push(command: str, current: str | None, branch: str | None) -> None:
    """Only a real branch push to the work tree's own remote is read."""
    found = classify_push(
        command,
        remote=REMOTE,
        current_branch=current,
        directories=("/work/storefront", "/work/storefront/web"),
    )
    expected = PushedRef("bitbucket.org", "example-team/storefront", branch or "")
    assert found == (expected if branch else None)


@pytest.mark.parametrize(
    ("server", "tool", "arguments", "action", "key"),
    [
        (
            "atlassian",
            "mergeBitbucketRepoPullRequest",
            {
                "workspace": "example-team",
                "repoSlug": "storefront",
                "pullRequestId": 41,
            },
            "merged",
            ("pull_request", "example-team/storefront#41"),
        ),
        (
            "bitbucket",
            "approvePullRequest",
            {"workspace": "example-team", "repo_slug": "storefront", "pr_id": "41"},
            "reviewed",
            ("pull_request", "example-team/storefront#41"),
        ),
        (
            "bitbucket-cloud",
            "create_pull_request",
            {"workspace": "example-team", "repo_slug": "storefront", "title": "Cart"},
            "opened",
            None,
        ),
        (
            "bitbucket-datacenter",
            "merge_pull_request",
            {"project": "WEB", "repository": "storefront", "prId": 41},
            "merged",
            None,
        ),
        (
            "atlassian",
            "editJiraIssue",
            {"cloudId": "example", "issueIdOrKey": "APP-12"},
            "issue_updated",
            ("issue", "APP-12"),
        ),
        (
            "mcp-atlassian",
            "jira_add_comment",
            {"issue_key": "app-12", "comment": "Done"},
            "commented",
            ("issue", "APP-12"),
        ),
    ],
)
def test_atlassian_tool_names(
    server: str,
    tool: str,
    arguments: dict[str, Any],
    action: str,
    key: tuple[str, str] | None,
) -> None:
    """Official and community tool names classify to one reference."""
    ref = classify_tool_call(server, tool, arguments)
    assert ref is not None and ref["action"] == action
    assert work_key(ref) == key
    if key and key[0] == "pull_request":
        assert work_url(ref) == (
            "https://bitbucket.org/example-team/storefront/pull-requests/41"
        )


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("getBitbucketRepoPullRequest", {"workspace": "a", "repoSlug": "b"}),
        ("getJiraIssue", {"issueIdOrKey": "APP-12"}),
        ("confluence_add_comment", {"page_id": "9", "comment": "Hi"}),
        ("editJiraIssue", {"issueIdOrKey": "10042"}),
    ],
)
def test_atlassian_reads_and_unnamed_targets(
    tool: str, arguments: dict[str, Any]
) -> None:
    """Reads, Confluence and an opaque numeric id name no work item."""
    assert classify_tool_call("atlassian", tool, arguments) is None


def bitbucket_pull(number: int, branch: str, **fields: Any) -> dict[str, Any]:
    """One entry of Bitbucket Cloud's pull request listing."""
    path = f"example-team/storefront/pull-requests/{number}"
    return {
        "type": "pullrequest",
        "id": number,
        "title": "APP-12 Keep the cart total on refresh",
        "state": "OPEN",
        "created_on": NOW.isoformat(),
        "updated_on": NOW.isoformat(),
        "links": {"html": {"href": f"https://bitbucket.org/{path}"}},
        "source": {
            "branch": {"name": branch},
            "commit": {"hash": "4f2a9c1d7e30"},
            "repository": {"full_name": "example-team/storefront"},
        },
        **fields,
    }


class Forge:
    """A Bitbucket client answering the branch listing from ``pulls``."""

    def __init__(self) -> None:
        self.pulls: list[dict[str, Any]] = []
        self.reads: list[str] = []
        self.error: Exception | None = None
        #: GitHub and GitLab answer with a bare list, Bitbucket with a page.
        self.paged = True

    async def conditional_get(self, path: str, etag: str | None) -> Any:
        self.reads.append(path)
        if self.error:
            raise self.error
        body = {"values": self.pulls} if self.paged else self.pulls
        return ConditionalResponse(200, body, None)


@pytest.fixture
def forge(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Forge:
    """One active tracker, Bitbucket by default, backed by a fake forge."""
    client = Forge()
    provider = getattr(request, "param", "bitbucket")
    client.paged = provider == "bitbucket"
    tracker = SimpleNamespace(
        id=uuid.uuid4(),
        tracker_type=provider,
        is_active=True,
        connection_details={},
        url=None,
    )
    monkeypatch.setattr(
        refresh.crud_tracker, "get_for_account", lambda db, **kwargs: [tracker]
    )
    monkeypatch.setattr(
        refresh, "feedback_tracker_client", AsyncMock(return_value=client)
    )
    return client


def push_from_session(
    db: Session,
    user: models.User,
    branch: str,
    *,
    at: datetime = NOW,
    host: str = "bitbucket.org",
    repo: str = "example-team/storefront",
    work_ref: dict[str, Any] | None = None,
) -> models.RuntimeSession:
    """Record a gateway-routed Claude Code session that pushed ``branch``."""
    session = models.RuntimeSession(
        account_id=user.account_id,
        session_source_type="claude_code",
        session_source_id=str(uuid.uuid4()),
        started_at=at.replace(tzinfo=None),
        last_activity_at=at.replace(tzinfo=None),
    )
    db.add(session)
    db.flush()
    for model, tokens, cost in (("sonnet", 48_200, 0.31), ("haiku", 9_100, 0.02)):
        db.add(
            models.ApiUsage(
                account_id=user.account_id,
                user_id=user.id,
                runtime_session_id=session.id,
                endpoint="/anthropic/v1/messages",
                method="POST",
                status_code=200,
                duration=1.0,
                action_type="model_gateway",
                model_alias=model,
                prompt_tokens=tokens,
                completion_tokens=900,
                total_tokens=tokens + 900,
                estimated_cost=cost,
                currency="USD",
                cost_source="catalog",
                timestamp=at.replace(tzinfo=None),
            )
        )
    activity = crud_runtime_session_activity.log_tool_call(
        db,
        account_id=user.account_id,
        runtime_session_id=session.id,
        server_name="claude_code",
        tool_name="Bash",
        status="allowed",
        metadata={
            "origin": "native_hook",
            "command_name": "git",
            **({"work_ref": work_ref} if work_ref else {}),
        },
        timestamp=at,
    )
    pushed_branch.record(
        db,
        account_id=user.account_id,
        runtime_session_id=session.id,
        activity_id=activity.id,
        host=host,
        repo=repo,
        branch=branch,
        now=at,
    )
    return session


def spend(db: Session, user: models.User) -> dict[str, Any]:
    """Spend grouped by pull request over the last day."""
    window = Window(NOW - timedelta(days=1), NOW + timedelta(hours=1))
    return pull_request_cost.rows(db, user.account_id, window, period_total=0.33)


@pytest.mark.asyncio
async def test_session_reaches_the_pull_request_opened_in_the_web_ui(
    db_session: Session, test_user: models.User, forge: Forge
) -> None:
    """One cycle after the pull request opens, the session is under it."""
    branch = "feature/APP-12-cart"
    session = push_from_session(db_session, test_user, branch)
    first = await pushed_branches.match_pushed_branches(db_session, now=NOW)
    assert first["waiting"] == 1
    assert spend(db_session, test_user)["rows"] == []

    # The engineer opens it in the web UI; its webhook makes the push due.
    forge.pulls = [bitbucket_pull(41, branch)]
    event_data = {
        "type": "pull_request_opened",
        "account_id": str(test_user.account_id),
        "payload": {"pullrequest": bitbucket_pull(41, branch)},
    }
    refresh.accelerate(db_session, event_data)
    done = await pushed_branches.match_pushed_branches(
        db_session, now=datetime.now(UTC) + timedelta(seconds=30)
    )
    assert done["linked"] == 1

    page = spend(db_session, test_user)
    assert [row["url"] for row in page["rows"]] == [
        "https://bitbucket.org/example-team/storefront/pull-requests/41"
    ]
    assert page["rows"][0]["title"] == "APP-12 Keep the cart total on refresh"
    assert page["rows"][0]["amount"] == pytest.approx(0.33)
    detail = pull_request_cost.one(
        db_session,
        test_user.account_id,
        key=page["rows"][0]["key"],
        as_of=NOW + timedelta(hours=1),
    )
    assert detail is not None
    assert [c["id"] for c in detail["contributors"]] == [str(session.id)]
    assert db_session.query(models.PushedBranch).count() == 0
    query = parse_qs(urlsplit(forge.reads[0]).query)
    assert query["q"] == [f'source.branch.name = "{branch}"']
    assert query["state"] == ["OPEN", "MERGED", "DECLINED"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pulls",
    [
        [bitbucket_pull(7, "feature/other")],
        # A fork may use the same branch name.
        [
            bitbucket_pull(
                8,
                "fix/total",
                source={
                    "branch": {"name": "fix/total"},
                    "repository": {"full_name": "someone/storefront"},
                },
            )
        ],
        # An earlier use of the branch name. A late comment moves updated_on.
        *(
            [
                bitbucket_pull(
                    9,
                    "fix/total",
                    state=state,
                    created_on=(NOW - timedelta(days=30)).isoformat(),
                )
            ]
            for state in ("MERGED", "DECLINED")
        ),
    ],
)
async def test_unconfirmed_branch_is_not_linked(
    db_session: Session,
    test_user: models.User,
    forge: Forge,
    pulls: list[dict[str, Any]],
) -> None:
    """The forge's answer decides, not the branch name alone."""
    forge.pulls = pulls
    push_from_session(db_session, test_user, "fix/total")
    result = await pushed_branches.match_pushed_branches(db_session, now=NOW)
    assert (result["linked"], result["waiting"]) == (0, 1)
    assert spend(db_session, test_user)["rows"] == []


@pytest.mark.asyncio
async def test_pull_request_merged_before_the_lookup_is_linked(
    db_session: Session, test_user: models.User, forge: Forge
) -> None:
    """Opened after the push and already merged: still this push's change."""
    opened = (NOW + timedelta(minutes=2)).isoformat()
    forge.pulls = [bitbucket_pull(41, "fix/total", state="MERGED", created_on=opened)]
    push_from_session(db_session, test_user, "fix/total")
    result = await pushed_branches.match_pushed_branches(db_session, now=NOW)
    assert result["linked"] == 1


@pytest.mark.asyncio
async def test_tick_is_bounded_and_shares_reads(
    db_session: Session, test_user: models.User, forge: Forge
) -> None:
    """Many sessions cost at most one batch, one read for a shared branch."""
    for _ in range(4):
        push_from_session(db_session, test_user, "fix/shared")
    for number in range(30):
        push_from_session(
            db_session, test_user, f"fix/{number}", at=NOW + timedelta(seconds=1)
        )
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        first = await pushed_branches.match_pushed_branches(
            db_session, now=NOW + timedelta(seconds=2)
        )
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert first["claimed"] == pushed_branches.PUSH_BATCH
    assert first["read"] == 7  # the shared branch and six others
    assert not any("runtime_session_activity" in text for text in statements)
    assert not any("FROM api_usage" in text for text in statements)


@pytest.mark.asyncio
async def test_throttled_forge_defers_and_old_push_expires(
    db_session: Session, test_user: models.User, forge: Forge
) -> None:
    """A 429 stops reads of that host; a branch without a PR is given up."""
    push_from_session(db_session, test_user, "fix/a")
    push_from_session(db_session, test_user, "fix/b")
    forge.error = TrackerRateLimitError("Slow down", retry_after=120)
    result = await pushed_branches.match_pushed_branches(db_session, now=NOW)
    assert (result["read"], result["waiting"]) == (1, 2)
    due = {row.due_at for row in db_session.query(models.PushedBranch)}
    assert due == {NOW + timedelta(seconds=120)}

    forge.error = None
    later = NOW + pushed_branches.PUSH_EXPIRY
    assert (await pushed_branches.match_pushed_branches(db_session, now=later))[
        "expired"
    ] == 2
    assert db_session.query(models.PushedBranch).count() == 0


def forge_pull(provider: str, branch: str) -> tuple[str, dict[str, Any]]:
    """URL and listing entry of one open pull request on GitHub or GitLab."""
    common = {"title": "Cart", "created_at": NOW.isoformat()}
    if provider == "github":
        url = "https://github.com/example/api/pull/5"
        head = {"ref": branch, "repo": {"full_name": "example/api"}}
        return url, {**common, "html_url": url, "state": "open", "head": head}
    url = "https://gitlab.com/example/api/-/merge_requests/5"
    return url, {
        **common,
        "web_url": url,
        "state": "opened",
        "source_branch": branch,
        "source_project_id": 3,
        "target_project_id": 3,
    }


@pytest.mark.asyncio
async def test_two_sessions_on_one_branch_are_both_attributed(
    db_session: Session, test_user: models.User, forge: Forge
) -> None:
    """Each session that pushed the branch contributes its whole cost."""
    sessions = [
        push_from_session(db_session, test_user, "fix/shared") for _ in range(2)
    ]
    forge.pulls = [bitbucket_pull(41, "fix/shared")]
    done = await pushed_branches.match_pushed_branches(db_session, now=NOW)
    assert (done["linked"], done["read"]) == (2, 1)

    (row,) = spend(db_session, test_user)["rows"]
    assert row["amount"] == pytest.approx(0.66)
    detail = pull_request_cost.one(
        db_session,
        test_user.account_id,
        key=row["key"],
        as_of=NOW + timedelta(hours=1),
    )
    assert detail is not None
    assert {c["id"]: c["amount"] for c in detail["contributors"]} == {
        str(session.id): pytest.approx(0.33) for session in sessions
    }

    # Classic reads the same links through its work item report.
    report = work_item_cost.build_report(
        db_session,
        account_id=test_user.account_id,
        user=test_user,
        start=NOW - timedelta(days=1),
        end=NOW + timedelta(hours=1),
    )
    (group,) = report.groups
    assert group.url == row["url"]
    assert group.estimated_cost == pytest.approx(0.66)
    assert group.session_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("forge", "host"),
    [("github", "github.com"), ("gitlab", "gitlab.com")],
    indirect=["forge"],
)
async def test_github_and_gitlab_keep_the_classified_call(
    db_session: Session, test_user: models.User, forge: Forge, host: str
) -> None:
    """A push joins the calls ``gh`` and ``glab`` already record.

    One session only pushed, one opened the pull request in the same command,
    and one named another object, which its call keeps.
    """
    provider = host.removesuffix(".com")
    url, entry = forge_pull(provider, "fix/a")
    forge.pulls = [entry]
    cli = "gh" if provider == "github" else "glab"
    opened = {
        "via": "cli",
        "tool": cli,
        "kind": "pull_request",
        "action": "opened",
        "ref": None,
        "repo": "example/api",
        "closes": ["example/api#3"],
    }
    named = {
        "via": "cli",
        "tool": cli,
        "kind": "issue",
        "action": "commented",
        "ref": "#12",
        "repo": "example/api",
        "host": host,
    }
    plain, create, other = (
        push_from_session(
            db_session,
            test_user,
            "fix/a",
            host=host,
            repo="example/api",
            work_ref=work_ref,
        )
        for work_ref in (None, opened, named)
    )
    done = await pushed_branches.match_pushed_branches(db_session, now=NOW)
    assert done["read"] == 1

    refs = {
        row.runtime_session_id: (row.metadata_ or {})["work_ref"]
        for row in db_session.query(models.RuntimeSessionActivity).filter_by(
            account_id=test_user.account_id
        )
    }
    assert work_url(refs[plain.id]) == url
    assert refs[create.id] == {
        **opened,
        "ref": "#5" if provider == "github" else "!5",
        "host": host,
    }
    assert refs[other.id] == named
    (row,) = spend(db_session, test_user)["rows"]
    assert row["url"] == url
    assert row["amount"] == pytest.approx(0.66)


@pytest.mark.parametrize("provider", ["github", "gitlab"])
def test_other_forges_share_the_rule(provider: str) -> None:
    """GitHub and GitLab listings reduce to the same confirmed reference."""
    if provider == "github":
        url = "https://github.com/example/api/pull/5"
        row = {
            "html_url": url,
            "state": "open",
            "head": {"ref": "fix/a", "repo": {"full_name": "Example/api"}},
        }
        fork = {**row, "head": {"ref": "fix/a", "repo": {"full_name": "else/api"}}}
    else:
        url = "https://gitlab.example.com:8929/example/api/-/merge_requests/5"
        row = {
            "web_url": url,
            "state": "opened",
            "source_branch": "fix/a",
            "source_project_id": 3,
            "target_project_id": 3,
        }
        fork = {**row, "source_project_id": 4}
    listed = pushed_branches._listed(provider, [fork, row], "example/api", "fix/a")
    assert [item["url"] for item in listed] == [url]
    ref = pushed_branches._reference(url)
    assert work_url(ref) == url
    path = pushed_branches.branch_query(provider, "example/api", "fix/a")
    assert "fix%2Fa" in path
