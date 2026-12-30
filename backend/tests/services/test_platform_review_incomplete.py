"""A review that ended incomplete is posted as a comment that says so.

The agent finished normally and answered ``verdict: error``. What it wrote
and found goes on the pull request, clearly marked. The commit status, the
run's outcome, receipts and every reader of a delivered review are as if
nothing had been posted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from preloop.api.endpoints.flows import _platform_review_with_links
from preloop.models import crud, models
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.execution_outcome import _review_destinations
from preloop.models.crud.reviewer_week import publications
from preloop.services import platform_review
from preloop.services.reviewer_week import _delivery_evidence
from preloop.utils.platform_review_marker import (
    is_incomplete_platform_review,
    review_marker,
)
from tests.services.test_platform_review import (
    HEAD,
    OPT_IN,
    OTHER_HEAD,
    SCHEMA,
    finished,
    github,
    identity,
    instant_readback,
    publish,
    reset_ci_authority,
    world,
)

__all__ = ["github", "instant_readback", "reset_ci_authority", "world"]

INCOMPLETE: dict[str, Any] = {
    "head_sha": HEAD,
    "verdict": "error",
    "success": False,
    "review": "The interface definition was missing, so callers were not checked.",
    "findings": [
        {
            "severity": "high",
            "title": "Unchecked length",
            "body": "Ask @octocat: the length is read before it is validated.",
            "path": "src/parser.py",
            "line": 12,
        }
    ],
}


@pytest.fixture(autouse=True)
def error_verdict(world: SimpleNamespace) -> None:
    """Give the flow an ``error`` verdict, mapped as loudly as possible."""
    schema = {**SCHEMA, "required": ["verdict", "findings"]}
    schema["properties"] = {
        **SCHEMA["properties"],
        "verdict": {"type": "string", "enum": ["pass", "fail", "error"]},
        "review": {"type": "string"},
        "reason": {"type": "string"},
        "success": {"type": "boolean"},
    }
    world.flow.result_schema = schema
    set_posting(world, **posting())
    world.who = identity(world, world.projects[0])
    world.slug = world.projects[0].slug


def posting(**changes: Any) -> dict[str, Any]:
    """The posting block; ``error`` maps to an approval and a green status."""
    return {
        **OPT_IN,
        "verdict_actions": {"error": "approve", "fail": "request_changes"},
        "status": {
            **OPT_IN["status"],
            "verdict_states": {
                "pass": "success",
                "fail": "failure",
                "error": "success",
            },
        },
        **changes,
    }


def set_posting(world: SimpleNamespace, **block: Any) -> None:
    """Store a posting block on the flow."""
    world.flow.git_clone_config = {
        **world.flow.git_clone_config,
        "platform_review": {"enabled_at": "2020-01-01T00:00:00", **block},
    }
    world.db.commit()


def incomplete(world: SimpleNamespace, **changes: Any) -> models.FlowExecution:
    """A finished run whose reviewer reported that it could not finish."""
    values = {"status": "FAILED", "result": INCOMPLETE, **changes}
    category = values.pop("category", "agent_reported_failure")
    execution = finished(world, world.who, **values)
    return CRUDBase(models.FlowExecution).update(
        world.db, db_obj=execution, obj_in={"failure_category": category}
    )


def reviews(world: SimpleNamespace) -> list[dict[str, Any]]:
    """Reviews on the pull request."""
    return world.github.reviews.get((world.slug, 7), [])


def states(world: SimpleNamespace) -> list[str]:
    """Commit statuses on the reviewed commit."""
    return [s["state"] for s in world.github.statuses.get((world.slug, HEAD), [])]


@pytest.mark.asyncio
async def test_incomplete_review_is_a_marked_comment_and_the_status_stays_red(
    world: SimpleNamespace,
) -> None:
    execution = incomplete(world)
    outcome = await publish(world, execution)

    assert outcome is not None
    assert (outcome["status"], outcome["reason"]) == (
        "status_only",
        "run_not_succeeded",
    )
    assert outcome["review"] == "incomplete"
    assert outcome["review_action"] == "comment"
    assert outcome["posted_by"] == "none"
    assert outcome["commit_status"] == "error"
    assert states(world) == ["error"]
    [posted] = reviews(world)
    assert str(posted["id"]) == outcome["review_id"]
    # Never the mapped approval, and nothing a person has to resolve.
    assert posted["state"] == "COMMENTED"
    assert posted["comments"] == []
    assert posted["commit_id"] == HEAD
    world.db.refresh(execution)
    assert execution.status == "FAILED"
    assert execution.failure_category == "agent_reported_failure"


@pytest.mark.asyncio
async def test_body_says_incomplete_first_then_why_then_provisional_findings(
    world: SimpleNamespace,
) -> None:
    result = {**INCOMPLETE, "reason": "A required source was missing."}
    await publish(world, incomplete(world, result=result))
    body = reviews(world)[0]["body"]
    marker, _, visible = body.partition("\n\n")
    assert marker.startswith("<!-- preloop-platform-review v1 execution=")
    first = visible.splitlines()[0]
    assert "Incomplete" in first and "does not count as a review" in first
    order = [
        "Why it is incomplete",
        "A required source was missing",
        "What the reviewer wrote",
        "callers were not checked",
        "Provisional findings (1)",
        "Unchecked length",
    ]
    positions = [visible.index(text) for text in order]
    assert positions == sorted(positions)
    # The same escaping as a completed review: no mention reaches GitHub.
    assert "@octocat" not in body
    assert "Reviewed commit" not in body


@pytest.mark.asyncio
async def test_no_configured_status_still_posts_and_is_never_called_posted(
    world: SimpleNamespace,
) -> None:
    set_posting(world, enabled=True)
    execution = incomplete(world)
    outcome = await publish(world, execution)
    assert outcome is not None
    assert (outcome["status"], outcome["review"]) == ("skipped", "incomplete")
    assert outcome["commit_status"] is None and outcome["posted_at"]
    assert states(world) == []
    # Asking again posts nothing more and does not move the time.
    assert await publish(world, execution, explicit=True) == {
        **outcome,
        "attempts": 2,
    }
    assert len(reviews(world)) == 1


# --- what stays status-only -------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"category": "execution_error"},
        {"category": "budget_exceeded"},
        {"category": "timeout"},
        {"category": "runner_error"},
        {"category": "review_not_inspected"},
        {"category": "review_binding_mismatch"},
        {"category": "review_degenerate"},
        {"status": "TIMEOUT"},
        {"status": "STOPPED"},
        {"valid": False},
        {"valid": None},
        {"inspected": False},
        {"result": None},
        {"result": {**INCOMPLETE, "head_sha": OTHER_HEAD}},
        {"result": {k: v for k, v in INCOMPLETE.items() if k != "head_sha"}},
        {"result": {k: v for k, v in INCOMPLETE.items() if k != "review"}},
        {"result": {**INCOMPLETE, "review": " \n"}},
        {"result": {**INCOMPLETE, "success": True}},
        {"result": {**INCOMPLETE, "verdict": "fail"}},
        {"result": {**INCOMPLETE, "unknown": "not in the schema"}},
    ],
    ids=lambda c: "-".join(f"{k}" for k in c) + ":" + str(list(c.values())[0])[:24],
)
@pytest.mark.asyncio
async def test_other_failures_stay_status_only(
    world: SimpleNamespace, changes: dict[str, Any]
) -> None:
    outcome = await publish(world, incomplete(world, **changes))
    assert outcome is not None
    assert reviews(world) == []
    assert (outcome["status"], outcome["review"]) == ("status_only", "skipped")
    assert states(world) == ["error"]
    assert world.github.mints[0]["permissions"] == {"statuses": "write"}


@pytest.mark.asyncio
async def test_evidence_gate_applies_to_incomplete_reviews(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_posting(world, **posting(evidence="captured"))
    monkeypatch.setattr(platform_review, "evidence_may_still_arrive", lambda _: False)
    monkeypatch.setattr(platform_review, "evidence_satisfied", lambda *_: False)
    outcome = await publish(world, incomplete(world))
    assert outcome is not None and outcome["review"] == "skipped"
    assert reviews(world) == [] and states(world) == ["error"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"head": {"sha": OTHER_HEAD}}, "head_moved"),
        ({"state": "closed"}, "pull_request_closed"),
        ({"base": {"ref": "release"}}, "base_moved"),
    ],
)
@pytest.mark.asyncio
async def test_a_moved_or_closed_pull_request_gets_the_status_only(
    world: SimpleNamespace, change: dict[str, Any], reason: str
) -> None:
    pull = world.github.pulls[(world.slug, 7)]
    for key, value in change.items():
        pull[key] = {**pull[key], **value} if isinstance(value, dict) else value
    outcome = await publish(world, incomplete(world))
    assert outcome is not None
    assert reviews(world) == [] and states(world) == ["error"]
    assert (outcome["status"], outcome["review"]) == ("status_only", "skipped")
    assert outcome["review_reason"] == reason
    # The record still says why there is no verdict.
    assert outcome["reason"] == "run_not_succeeded"


@pytest.mark.asyncio
async def test_posting_off_and_manual_mode_are_respected(
    world: SimpleNamespace,
) -> None:
    set_posting(world, **posting(enabled=False))
    assert await publish(world, incomplete(world)) is None
    set_posting(world, **posting(mode="manual"))
    execution = incomplete(world)
    assert await publish(world, execution) is None
    assert world.github.calls == []
    outcome = await publish(world, execution, explicit=True)
    assert outcome is not None and outcome["review"] == "incomplete"
    assert len(reviews(world)) == 1


@pytest.mark.asyncio
async def test_failed_live_precondition_drops_the_comment_not_the_status(
    world: SimpleNamespace,
) -> None:
    execution = incomplete(world)
    world.github.pulls[(world.slug, 7)]["base"]["sha"] = "d" * 40
    outcome = await platform_review.publish_platform_review(
        world.db,
        account_id=world.account.id,
        execution_id=execution.id,
        explicit=True,
        preconditions=platform_review.ReviewPreconditions(base_sha="b" * 40),
    )
    assert outcome is not None
    assert outcome["review_reason"] == "precondition_failed"
    assert reviews(world) == [] and states(world) == ["error"]


# --- idempotency ------------------------------------------------------------


@pytest.mark.asyncio
async def test_repeat_and_republish_post_once(world: SimpleNamespace) -> None:
    execution = incomplete(world)
    outcome = await publish(world, execution)
    calls = len(world.github.calls)
    assert await publish(world, execution) == outcome
    assert await publish(world, execution, explicit=True) == outcome
    assert len(world.github.calls) == calls
    assert len(reviews(world)) == 1


@pytest.mark.asyncio
async def test_lost_response_is_adopted_and_status_still_set(
    world: SimpleNamespace,
) -> None:
    world.github.lose_response_after_review = True
    execution = incomplete(world)
    first = await publish(world, execution)
    assert first is not None and first["status"] == "failed"
    # A comment GitHub did not confirm never holds back the red status.
    assert states(world) == ["error"]
    row = crud.crud_platform_review_publication.get_for_execution(
        world.db, execution_id=execution.id
    )
    crud.crud_platform_review_publication.record(
        world.db,
        row=row,
        next_attempt_at=datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(seconds=1),
    )
    second = await publish(world, execution)
    assert second is not None
    assert (second["status"], second["review"]) == ("status_only", "incomplete")
    assert len(reviews(world)) == 1 and states(world) == ["error"]


@pytest.mark.asyncio
async def test_unseen_comment_is_read_again_and_not_posted_twice(
    world: SimpleNamespace,
) -> None:
    world.github.review_hidden = True
    execution = incomplete(world)
    first = await publish(world, execution)
    assert first is not None
    assert (first["status"], first["reason"]) == ("failed", "readback_pending")
    world.github.review_hidden = False
    second = await publish(world, execution, explicit=True)
    assert second is not None
    assert (second["status"], second["review"]) == ("status_only", "incomplete")
    assert second["readback_check"] is None
    assert len(reviews(world)) == 1


@pytest.mark.asyncio
async def test_each_run_posts_its_own_like_completed_reviews(
    world: SimpleNamespace,
) -> None:
    await publish(world, incomplete(world))
    await publish(world, incomplete(world))
    completed = await publish(world, finished(world, world.who))
    assert completed is not None and completed["status"] == "posted"
    assert [is_incomplete_platform_review(r) for r in reviews(world)] == [
        True,
        True,
        False,
    ]


# --- readers ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_reader_counts_it_as_a_delivered_review(
    world: SimpleNamespace,
) -> None:
    execution = incomplete(world)
    outcome = await publish(world, execution)
    db, account = world.db, world.account.id
    assert outcome is not None and outcome["review"] == "incomplete"
    receipts = crud.crud_review_publication_receipt
    assert (
        receipts.list_for_execution(db, account_id=account, execution_id=execution.id)
        == []
    )
    assert (
        receipts.find_for_target(
            db,
            account_id=account,
            repository=world.slug,
            pull_request=7,
            head_sha=HEAD,
        )
        is None
    )
    target = {execution.id: (world.slug, "7", HEAD, "github")}
    assert _review_destinations(db, account, target) == {}
    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    assert len(publications(db, account, [execution.id], world.slug, end)) == 1
    proofs, publishing = _delivery_evidence(
        db, account, [execution.id], world.slug, end
    )
    assert dict(proofs) == {} and publishing == set()
    # Automatic recovery sees the same settled failure as without the comment.
    assert platform_review._failed_status_settled(outcome) is True


@pytest.mark.asyncio
async def test_execution_detail_links_to_the_comment(world: SimpleNamespace) -> None:
    execution = incomplete(world)
    outcome = await publish(world, execution)
    record = _platform_review_with_links(world.db, execution)
    assert outcome is not None and record is not None
    assert record["review_url"] == (
        f"https://github.com/{world.slug}/pull/7"
        f"#pullrequestreview-{outcome['review_id']}"
    )


@pytest.mark.asyncio
async def test_attempt_is_audited_as_incomplete_not_as_posted(
    world: SimpleNamespace,
) -> None:
    execution = incomplete(world)
    await publish(world, execution)
    entry = (
        world.db.query(models.AuditLog)
        .filter(
            models.AuditLog.action == "platform_review_publish",
            models.AuditLog.resource_id == str(execution.id),
        )
        .one()
    )
    assert entry.details["review"] == "incomplete"
    assert entry.details["posted_by"] == "none"


def test_only_a_bot_review_starting_with_the_marker_is_incomplete() -> None:
    marker = review_marker("e1", HEAD, "f" * 32, incomplete=True)
    bot = {"type": "Bot"}
    assert is_incomplete_platform_review({"user": bot, "body": marker + "\n\ntext"})
    for user, body in (
        ({"type": "User"}, marker),
        (bot, "> " + marker),
        (bot, review_marker("e1", HEAD, "f" * 32)),
        (bot, None),
        (None, marker),
    ):
        assert not is_incomplete_platform_review({"user": user, "body": body})
    assert not is_incomplete_platform_review(None)
