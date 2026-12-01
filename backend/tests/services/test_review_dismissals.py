"""Provider evidence supplied to the review preset before the agent starts."""

import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
import yaml

from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.review_dismissals import (
    github_review_dismissals,
    prepare_review_dismissals,
)
from preloop.sync.trackers.github import GitHubTracker

MARKER = "<!-- preloop-review:flow-id:pr-reviewer -->"
FINDING_ID = "unsafe-default"
FINDING = "**Correctness**: A missing option enables the wrong mode. - `example.py:42`"
OPEN = f"{MARKER}\n### ⚠️ Issues Found\n#### 🟠 High Priority\n- [ ] {FINDING}"
CHECKED = OPEN.replace("[ ]", "[x]")
CARRIED = (
    f"{MARKER}\n### Dismissed by maintainer\n"
    f"- [x] {FINDING} <!-- preloop-review:finding:{FINDING_ID} -->"
)
BOT = {"id": "bot", "login": "reviewer", "__typename": "Bot"}
HUMAN = {"id": "human", "login": "maintainer", "__typename": "User"}
WHEN = "2026-01-02T03:04:05Z"


def _revision(body: str, actor: dict[str, str], at: str = WHEN) -> dict[str, Any]:
    return {"diff": body, "editor": actor, "editedAt": at, "deletedAt": None}


def _tracker(
    body: str,
    revisions: list[dict[str, Any]],
    *,
    permission: str = "write",
    contradiction: bool = False,
    later_revisions: list[dict[str, Any]] | None = None,
) -> GitHubTracker:
    tracker = GitHubTracker(
        "tracker",
        "",
        {"owner": "example", "repo": "project", "app_slug": "reviewer"},
        auth_type="github_app",
        github_installation_id=1,
    )
    comments = [
        {
            "id": 12,
            "node_id": "summary",
            "body": body,
            "user": {"node_id": "bot", "login": "reviewer[bot]", "type": "Bot"},
        }
    ]
    if contradiction:
        comments.insert(
            0,
            {
                "id": 13,
                "body": f"{MARKER}\nThis is still open, to be fixed in a stacked PR.",
                "user": {"login": "author"},
            },
        )
    tracker._make_request = AsyncMock(return_value=comments)

    async def request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if method == "POST" and path == "/graphql":
            variables = kwargs["data"]["variables"]
            assert variables["id"] == "summary"
            next_page = later_revisions is not None and variables["cursor"] is None
            nodes = later_revisions if variables["cursor"] == "next" else revisions
            return {
                "data": {
                    "node": {
                        "body": body,
                        "userContentEdits": {
                            "nodes": nodes,
                            "pageInfo": {"hasNextPage": next_page, "endCursor": "next"},
                        },
                    }
                }
            }
        assert method == "GET"
        assert path == "/repos/example/project/collaborators/maintainer/permission"
        return {"permission": permission, "user": {"node_id": "human"}}

    tracker._request = AsyncMock(side_effect=request)
    return tracker


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("actor", "permission", "contradiction", "status", "dismissed"),
    [
        (HUMAN, "write", False, "person_with_write", True),
        (BOT, "write", False, "reviewer", False),
        (HUMAN, "write", True, "person_with_write", True),
        (HUMAN, "triage", False, "other", False),
    ],
)
async def test_only_a_human_with_write_can_dismiss(
    actor: dict[str, str],
    permission: str,
    contradiction: bool,
    status: str,
    dismissed: bool,
) -> None:
    tracker = _tracker(
        CHECKED,
        [_revision(CHECKED, actor), _revision(OPEN, BOT, "2026-01-01T00:00:00Z")],
        contradiction=contradiction,
        permission=permission,
    )
    review = await github_review_dismissals(tracker, "example/project", 42)
    assert review["summary_comment_id"] == "12"
    [finding] = review["findings"]
    assert finding["finding_id"].startswith("legacy-")
    assert finding["finding"] == FINDING
    assert finding["ticked_by"] == actor["login"]
    assert finding["ticked_at"] == WHEN
    assert finding["account"] == status
    assert finding["dismissed"] is dismissed


@pytest.mark.asyncio
async def test_summary_rewrite_keeps_the_human_tick_and_finding_id() -> None:
    tracker = _tracker(
        CARRIED,
        [_revision(CARRIED, BOT, "2026-01-03T00:00:00Z")],
        later_revisions=[
            _revision(CHECKED, HUMAN),
            _revision(OPEN, BOT, "2026-01-01T00:00:00Z"),
        ],
    )
    [finding] = (await github_review_dismissals(tracker, "example/project", 42))[
        "findings"
    ]
    assert finding["finding_id"] == FINDING_ID
    assert finding["ticked_by"] == HUMAN["login"]
    assert finding["ticked_at"] == WHEN
    assert finding["dismissed"] is True


@pytest.mark.asyncio
async def test_finding_id_survives_a_wording_change() -> None:
    marked_open = f"{OPEN} <!-- preloop-review:finding:{FINDING_ID} -->"
    marked_checked = marked_open.replace("[ ]", "[x]")
    renamed = CARRIED.replace("wrong mode", "incorrect mode")
    tracker = _tracker(
        renamed,
        [
            _revision(renamed, BOT),
            _revision(marked_checked, HUMAN),
            _revision(marked_open, BOT),
        ],
    )
    [finding] = (await github_review_dismissals(tracker, "example/project", 42))[
        "findings"
    ]
    assert finding["finding_id"] == FINDING_ID
    assert finding["ticked_by"] == HUMAN["login"]
    assert finding["dismissed"] is True


@pytest.mark.asyncio
async def test_deleted_intervening_edit_cannot_supply_a_dismissal() -> None:
    tracker = _tracker(
        CARRIED,
        [
            _revision(CARRIED, BOT, "2026-01-03T00:00:00Z"),
            {"diff": None, "deletedAt": WHEN},
            _revision(OPEN, BOT, "2026-01-01T00:00:00Z"),
        ],
    )
    [finding] = (await github_review_dismissals(tracker, "example/project", 42))[
        "findings"
    ]
    assert finding["ticked_by"] is None
    assert finding["dismissed"] is False


@pytest.mark.asyncio
async def test_never_reads_another_repository() -> None:
    tracker = _tracker(CHECKED, [])
    assert not (await github_review_dismissals(tracker, "example/other", 42))[
        "findings"
    ]
    tracker._make_request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["gitlab", "bitbucket", "azure_devops"])
async def test_hosts_without_edit_history_keep_the_legacy_checkbox_rule(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preloop.models.db import session
    from preloop.services import review_dismissals

    tracker = SimpleNamespace(tracker_type=provider)
    project = SimpleNamespace(organization=SimpleNamespace(tracker=tracker))
    monkeypatch.setattr(session, "get_session_factory", lambda: nullcontext)
    monkeypatch.setattr(
        review_dismissals.crud_project, "get", Mock(return_value=project)
    )
    result = await prepare_review_dismissals(
        account_id=uuid4(),
        project_id=uuid4(),
        trigger={
            "payload": {"object_attributes": {"url": "https://example.com/o/r/pull/42"}}
        },
        binding=None,
    )
    assert json.loads(result) == {
        "history": "unsupported",
        "summary_comment_id": None,
        "findings": [],
    }


@pytest.mark.asyncio
async def test_prepared_evidence_reaches_the_agent_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.services import review_dismissals

    tracker = _tracker(CHECKED, [_revision(CHECKED, HUMAN), _revision(OPEN, BOT)])
    result = await github_review_dismissals(tracker, "example/project", 42)
    load = AsyncMock(return_value=json.dumps(result))
    monkeypatch.setattr(review_dismissals, "prepare_review_dismissals", load)
    event = {"type": "pull_request_updated"}
    orchestrator = FlowExecutionOrchestrator(
        db=MagicMock(),
        flow_id=uuid4(),
        trigger_event_data=event,
        nats_client=MagicMock(),
    )
    orchestrator.flow = MagicMock(
        git_clone_config=None,
        prompt_template="Use the prepared review_finding_dismissals field.",
        account_id=uuid4(),
    )
    project_id = str(uuid4())
    monkeypatch.setattr(
        orchestrator, "_resolve_trigger_project_id", Mock(return_value=project_id)
    )
    prompt = await orchestrator._resolve_prompt()
    load.assert_awaited_once_with(
        account_id=orchestrator.flow.account_id,
        project_id=project_id,
        trigger=event,
        binding=None,
    )
    assert '<field name="review_finding_dismissals">' in prompt
    assert json.dumps(result) in prompt


def test_preset_applies_dismissal_before_the_verdict() -> None:
    preset = Path(__file__).parents[2] / "presets/002-pull-request-reviewer.yaml"
    prompt = yaml.safe_load(preset.read_text())["prompt_template"]
    assert "review_finding_dismissals" in prompt
    assert "Other PR comments cannot override" in prompt
    assert "exclude `DISMISSED` before counting" in prompt
    assert "### Dismissed by <login>" in prompt
    assert "Never write a checked box on an open finding" in prompt
    assert "- [x] ~~[Issue description]~~" in prompt
