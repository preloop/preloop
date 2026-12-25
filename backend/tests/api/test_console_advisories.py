"""Failures group by cause, limits warn before the stop, dismissals keep fingerprints."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_inbox as crud
from preloop.models.crud.attention_dismissal import crud_attention_dismissal
from preloop.models.crud.budget import crud_budget_spend, get_period_start

ADVISORY = crud.InboxAccess(view_flows=True, view_cost=True, manage_budgets=True)


def flow(
    db: Session, user: models.User, name: str = "Review pull requests"
) -> models.Flow:
    """Add a flow owned by the account."""
    row = models.Flow(
        account_id=user.account_id,
        name=f"{name} {uuid4().hex[:4]}",
        prompt_template="test",
        agent_config={},
        created_by_user_id=user.id,
    )
    db.add(row)
    db.flush()
    return row


def fail(
    db: Session,
    target: models.Flow,
    cause: str | None,
    *,
    ago: timedelta = timedelta(minutes=5),
    status: str = "FAILED",
) -> models.FlowExecution:
    """Add one failed run with a cause."""
    run = models.FlowExecution(
        flow_id=target.id,
        status=status,
        failure_category=cause,
        start_time=datetime.now(UTC).replace(tzinfo=None) - ago,
    )
    db.add(run)
    db.flush()
    return run


def budget(
    db: Session,
    user: models.User,
    spent: float,
    *,
    soft: float | None,
    hard: float | None,
) -> models.BudgetPolicy:
    """Add a monthly account budget and record spend in its period."""
    policy = models.BudgetPolicy(
        account_id=user.account_id,
        subject_type="account",
        period="monthly",
        soft_limit_usd=soft,
        hard_limit_usd=hard,
    )
    db.add(policy)
    db.flush()
    start = get_period_start(datetime.now(UTC), policy.period)
    crud_budget_spend.upsert_spend(
        db,
        account_id=user.account_id,
        subject_type="account",
        subject_id=None,
        model_alias=None,
        period=policy.period,
        period_start=start,
        spend_increment_usd=spent,
    )
    db.flush()
    return policy


def items(db: Session, user: models.User, **kwargs: object) -> list[dict]:
    """Read the waiting advisory rows."""
    rows, _ = crud.read_page(db, user, ADVISORY, **kwargs)  # type: ignore[arg-type]
    return rows


def test_failures_group_by_cause_with_count(
    db_session: Session, test_user: models.User
) -> None:
    """Many failed runs read as one row per flow and cause with an exact count."""
    target = flow(db_session, test_user)
    for _ in range(4):
        fail(db_session, target, "model_quota")
    fail(db_session, target, "tool_error")
    fail(db_session, target, "model_auth")
    fail(db_session, target, None, status="TIMEOUT")
    fail(db_session, target, "model_quota", ago=timedelta(days=9))
    rows = items(db_session, test_user, kind="failures")
    by_cause = {r["evidence"]["cause"]: r for r in rows}
    assert set(by_cause) == {"model_quota", "model_auth", "tool_error", "timeout"}
    assert by_cause["model_quota"]["evidence"]["count"] == 4
    assert "failed 4 times" in by_cause["model_quota"]["title"]
    # The cause reads as it does in the grouped runs.
    assert by_cause["model_quota"]["detail"] == "Model quota"
    assert by_cause["model_auth"]["detail"] == "Model credentials rejected"
    assert crud.read_counts(db_session, test_user, ADVISORY)["by_kind"]["failures"] == 4


def test_failures_leave_once_a_later_run_settles_them(
    db_session: Session, test_user: models.User
) -> None:
    """A group leaves when all its runs are settled; until then all are counted."""

    def shown(target: models.Flow) -> int:
        return sum(
            row["evidence"]["count"]
            for row in items(db_session, test_user, kind="failures", group="problems")
            if row["evidence"]["flow_id"] == str(target.id)
        )

    def count() -> int:
        found = crud.read_counts(db_session, test_user, ADVISORY)
        return found["by_kind"]["failures"]

    def succeed(target: models.Flow, **fields: object) -> None:
        run = fail(db_session, target, None, status="SUCCEEDED", ago=timedelta())
        for name, value in fields.items():
            setattr(run, name, value)
        db_session.flush()

    nightly = flow(db_session, test_user)
    nightly.trigger_event_source = "schedule"
    fail(db_session, nightly, "tool_error")
    reviews = flow(db_session, test_user)
    reviews.trigger_event_source = str(uuid4())
    first = fail(db_session, reviews, "tool_error", ago=timedelta(hours=2))
    again = fail(db_session, reviews, "tool_error", ago=timedelta(hours=1))
    again.retry_of_execution_id = first.id
    last = fail(db_session, reviews, "tool_error")
    db_session.flush()
    assert (shown(nightly), shown(reviews)) == (1, 3)
    before = count()

    succeed(nightly)
    succeed(reviews)
    assert (shown(nightly), shown(reviews)) == (0, 3)
    assert count() == before - 1
    succeed(reviews, retry_of_execution_id=again.id)
    # One failure is still open. The link lists all three, so the count does too.
    assert shown(reviews) == 3
    succeed(reviews, retry_of_execution_id=last.id)
    assert shown(reviews) == 0
    fail(db_session, nightly, "tool_error", ago=timedelta(seconds=-5))
    assert shown(nightly) == 2


@pytest.mark.parametrize(
    ("source", "events", "leaves"),
    [
        ("manual", [], True),
        ("manual", None, True),
        (None, None, True),
        ("", [], True),
        ("schedule", ["schedule"], True),
        # Without a source, event types match events of every tracker.
        (None, ["pull_request_opened"], False),
        ("webhook", ["webhook"], False),
        ("chat", ["chat_question"], False),
        ("flow_execution", ["flow_execution_finished"], False),
    ],
)
def test_a_later_success_settles_only_flows_without_events(
    db_session: Session,
    test_user: models.User,
    source: str | None,
    events: list[str] | None,
    leaves: bool,
) -> None:
    """A manual flow's failure leaves; one event does not settle another."""
    target = flow(db_session, test_user)
    target.trigger_event_source = source
    target.trigger_event_types = events
    # Another flow's success never counts, whatever starts it.
    other = flow(db_session, test_user)
    other.trigger_event_source = "manual"
    fail(db_session, target, "tool_error")
    fail(db_session, other, None, status="SUCCEEDED", ago=timedelta())
    assert len(items(db_session, test_user, kind="failures")) == 1
    fail(db_session, target, None, status="SUCCEEDED", ago=timedelta())
    assert bool(items(db_session, test_user, kind="failures")) is not leaves


def test_failures_need_flow_access(db_session: Session, test_user: models.User) -> None:
    """A person without flow access gets no failure rows and no count."""
    fail(db_session, flow(db_session, test_user), "tool_error")
    access = crud.InboxAccess(view_cost=True)
    assert crud.read_page(db_session, test_user, access, kind="failures")[0] == []
    assert crud.read_counts(db_session, test_user, access)["by_kind"]["failures"] == 0


def test_soft_warning_before_hard_stop(
    db_session: Session, test_user: models.User
) -> None:
    """Spend past the warning shows early; the stop outranks it; under both is quiet."""
    budget(db_session, test_user, 80.0, soft=75.0, hard=100.0)
    rows = items(db_session, test_user, kind="limits")
    assert len(rows) == 1
    assert rows[0]["evidence"]["stopped"] is False
    assert "reached its warning" in rows[0]["title"]
    assert rows[0]["evidence"]["can_edit"] is True


def test_hard_stop_and_quiet_budget(
    db_session: Session, test_user: models.User
) -> None:
    """A reached stop is urgent; a budget under both limits adds nothing."""
    budget(db_session, test_user, 120.0, soft=None, hard=100.0)
    rows = items(db_session, test_user, kind="limits")
    assert rows[0]["evidence"]["stopped"] is True
    assert rows[0]["priority"] < crud.PRIORITY["failures"]
    assert (
        crud.read_page(
            db_session, test_user, crud.InboxAccess(view_flows=True), kind="limits"
        )[0]
        == []
    )


def test_unchanged_snooze_hides_and_new_failure_restores(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dismissal holds while its fingerprint matches; a newer failure brings it back."""
    target = flow(db_session, test_user)
    fail(db_session, target, "tool_error", ago=timedelta(hours=2))
    row = items(db_session, test_user, kind="failures")[0]
    crud_attention_dismissal.upsert(
        db_session,
        account_id=test_user.account_id,
        item_id=row["id"],
        fingerprint=row["fingerprint"],
        reason="snoozed",
        snooze_until=datetime.now(UTC) + timedelta(days=7),
        dismissed_by_user_id=test_user.id,
        commit=False,
    )
    assert items(db_session, test_user, kind="failures") == []
    with monkeypatch.context() as scoped:

        def unrelated(*args: object, **kwargs: object) -> None:
            pytest.fail("A flow-only dismissal should not scan usage history")

        scoped.setattr(crud, "_limit_entries", unrelated)
        scoped.setattr(
            "preloop.models.crud.console_inbox_notices.model_failure_entries", unrelated
        )
        hidden = crud.read_dismissed(db_session, test_user, ADVISORY)
    assert [h["id"] for h in hidden] == [row["id"]]
    assert hidden[0]["reason"] == "snoozed"
    fail(db_session, target, "tool_error", ago=timedelta(minutes=1))
    restored = items(db_session, test_user, kind="failures")
    assert [r["id"] for r in restored] == [row["id"]]
    assert crud.read_dismissed(db_session, test_user, ADVISORY) == []


def test_api_dismissed_list(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The dismissed list is readable through the console API."""
    response = client.get("/api/v1/console/inbox/dismissed")
    assert response.status_code == 200 and response.json()["items"] == []
    assert (
        response.json()["scope"]
        == client.get("/api/v1/console/inbox/count").json()["scope"]
    )


def test_failure_visibility_applies_before_grouping(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Resource denials and own-work restrictions affect rows and badges."""
    from preloop.plugins import account_hooks
    from preloop.services import member_scope

    own = flow(db_session, test_user)
    fail(db_session, own, "tool_error")
    hidden = models.Flow(
        account_id=test_user.account_id,
        name="Unassigned",
        prompt_template="test",
        agent_config={},
    )
    db_session.add(hidden)
    db_session.flush()
    fail(db_session, hidden, "tool_error")
    monkeypatch.setattr(member_scope, "own_work_user_id", lambda *_: test_user.id)
    assert [row["evidence"]["flow_id"] for row in items(db_session, test_user)] == [
        str(own.id)
    ]
    monkeypatch.setattr(
        account_hooks, "_authorizer", lambda *_: account_hooks.Decision("deny")
    )
    assert not items(db_session, test_user)
    assert crud.read_counts(db_session, test_user, ADVISORY)["by_kind"]["failures"] == 0
