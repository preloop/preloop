"""Policy, spend, model and report notices in the routed Inbox."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_inbox as crud
from preloop.models.crud import console_inbox_notices as notices
from preloop.models.crud.attention_dismissal import crud_attention_dismissal

EVERYTHING = crud.InboxAccess(
    view_flows=True,
    view_cost=True,
    manage_budgets=True,
    view_policies=True,
    view_mcp_findings=True,
)


def rows(
    db: Session,
    user: models.User,
    access: crud.InboxAccess = EVERYTHING,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """Read the whole waiting tab of one kind."""
    page, _ = crud.read_page(db, user, access, kind=kind, limit=50)
    return page


def hit(db: Session, user: models.User, rule: str = "notify-secrets") -> None:
    """Record one notify hit of a policy rule."""
    db.add(
        models.PolicyNoticeHit(
            account_id=user.account_id,
            user_id=user.id,
            target="tool_args",
            rule_id=rule,
            rule_description="Secrets in tool arguments",
            text_sha256="0" * 64,
            excerpt="token=…",
            action="notify",
            created_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1),
        )
    )
    db.flush()


def failed_request(
    db: Session, user: models.User, model: str = "example-model", status: int = 502
) -> None:
    """Record one gateway request with the given status."""
    db.add(
        models.ApiUsage(
            account_id=user.account_id,
            user_id=user.id,
            endpoint="/v1/chat/completions",
            method="POST",
            status_code=status,
            duration=0.2,
            model_alias=model,
            provider_name="example-provider",
            error_class="upstream_error" if status >= 400 else None,
            timestamp=datetime.now(UTC).replace(tzinfo=None),
        )
    )
    db.flush()


def outlier(db: Session, user: models.User, fingerprint: str) -> None:
    """Record one open daily spend outlier for the user."""
    db.add(
        models.SpendOutlierFinding(
            account_id=user.account_id,
            rule="daily_spend",
            user_id=user.id,
            day=datetime.now(UTC).date(),
            item_id=f"spend:daily_spend:{user.id}",
            fingerprint=fingerprint,
            details={"spend_usd": 90.0, "median_usd": 10.0, "multiple": 9.0},
            detected_at=datetime.now(UTC).replace(tzinfo=None),
        )
    )
    db.flush()


def test_truncated_notice_count_is_a_lower_bound(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full final page is exact. A further authorized rule makes it partial."""
    monkeypatch.setattr(notices, "SOURCE_LIMIT", 1)
    hit(db_session, test_user, "one")
    assert not crud.read_counts(db_session, test_user, EVERYTHING)["partial"]
    hit(db_session, test_user, "two")
    counts = crud.read_counts(db_session, test_user, EVERYTHING)
    assert counts["partial"] and counts["waiting"] == 1
    assert not crud.read_counts(db_session, test_user, crud.InboxAccess())["partial"]


def test_policy_notice_uses_classic_id_and_fingerprint(
    db_session: Session, test_user: models.User
) -> None:
    """One row per rule, keyed like the classic page so dismissals carry over."""
    hit(db_session, test_user)
    hit(db_session, test_user)
    found = [r for r in rows(db_session, test_user) if r["id"].startswith("policy:")]
    assert len(found) == 1
    row = found[0]
    assert row["id"] == "policy:notify-secrets"
    assert row["kind"] == "failures"
    assert row["evidence"]["source"] == "policy"
    assert row["evidence"]["count"] == 2
    assert row["fingerprint"].startswith("notify-secrets|")


def test_policy_notice_needs_policy_access(
    db_session: Session, test_user: models.User
) -> None:
    """Without view_policies the rule is neither listed nor counted."""
    hit(db_session, test_user)
    access = crud.InboxAccess(view_flows=True, view_cost=True)
    assert not any(
        r["id"].startswith("policy:") for r in rows(db_session, test_user, access)
    )
    counts = crud.read_counts(db_session, test_user, access)
    assert counts["by_kind"]["failures"] == 0


def test_model_failures_group_per_model_with_samples(
    db_session: Session, test_user: models.User
) -> None:
    """Failed gateway calls group per model; successes stay out."""
    for _ in range(3):
        failed_request(db_session, test_user)
    failed_request(db_session, test_user, status=200)
    failed_request(db_session, test_user, model="other-model", status=200)
    found = [
        r
        for r in rows(db_session, test_user, kind="failures")
        if r["id"].startswith("model:")
    ]
    assert [r["id"] for r in found] == ["model:example-model"]
    evidence = found[0]["evidence"]
    assert evidence["count"] == 3
    # Three identical errors are one group with a count.
    assert [(f["status_code"], f["count"]) for f in evidence["failures"]] == [(502, 3)]
    assert found[0]["fingerprint"].startswith("last:")
    counts = crud.read_counts(db_session, test_user, EVERYTHING)
    assert counts["by_kind"]["failures"] == 1


def test_model_failure_samples_are_bounded_per_model(
    db_session: Session, test_user: models.User
) -> None:
    """Each model has its own five newest examples and complete count."""
    for status in range(500, 507):
        failed_request(db_session, test_user, status=status)
        failed_request(db_session, test_user, model="other", status=status - 100)
    entries = notices.model_failure_entries(
        db_session, test_user, EVERYTHING, datetime.now(UTC)
    )
    assert len(entries) == 2
    for entry in entries:
        assert entry.evidence["count"] == 7
        latest = 406 if entry.id == "model:other" else 506
        assert [row["status_code"] for row in entry.evidence["failures"]] == list(
            range(latest, latest - 5, -1)
        )


def test_model_failures_need_cost_access(
    db_session: Session, test_user: models.User
) -> None:
    """Model failures are cost data: hidden without view_cost."""
    failed_request(db_session, test_user)
    access = crud.InboxAccess(view_flows=True, view_policies=True)
    assert rows(db_session, test_user, access, kind="failures") == []


def test_spend_outlier_is_a_limit_and_snooze_hides_later_findings(
    db_session: Session, test_user: models.User
) -> None:
    """A snoozed outlier stays hidden when a newer finding replaces it."""
    outlier(db_session, test_user, "daily_spend|a|1")
    found = rows(db_session, test_user, kind="limits")
    assert [r["evidence"]["source"] for r in found] == ["spend_outlier"]
    crud_attention_dismissal.upsert(
        db_session,
        account_id=test_user.account_id,
        item_id=found[0]["id"],
        fingerprint=found[0]["fingerprint"],
        reason="snoozed",
        snooze_until=datetime.now(UTC) + timedelta(days=7),
        dismissed_by_user_id=test_user.id,
        commit=False,
    )
    assert rows(db_session, test_user, kind="limits") == []
    outlier(db_session, test_user, "daily_spend|a|2")
    assert rows(db_session, test_user, kind="limits") == []
    hidden = crud.read_dismissed(db_session, test_user, EVERYTHING)
    assert [h["id"] for h in hidden] == [found[0]["id"]]


def test_expected_outlier_returns_on_new_fingerprint(
    db_session: Session, test_user: models.User
) -> None:
    """Marked expected hides only that finding, not the next one."""
    outlier(db_session, test_user, "daily_spend|a|1")
    found = rows(db_session, test_user, kind="limits")
    crud_attention_dismissal.upsert(
        db_session,
        account_id=test_user.account_id,
        item_id=found[0]["id"],
        fingerprint=found[0]["fingerprint"],
        reason="expected",
        snooze_until=None,
        dismissed_by_user_id=test_user.id,
        commit=False,
    )
    assert rows(db_session, test_user, kind="limits") == []
    outlier(db_session, test_user, "daily_spend|a|2")
    assert len(rows(db_session, test_user, kind="limits")) == 1


def test_registered_source_is_listed_counted_and_removable(
    db_session: Session, test_user: models.User
) -> None:
    """A plugin source (for example server findings) joins the same queue."""

    def findings(
        db: Session, user: models.User, access: crud.InboxAccess, now: datetime
    ) -> list[crud.InboxEntry]:
        return [
            crud.InboxEntry(
                id=f"mcp:{uuid4()}",
                kind="failures",
                priority=4,
                deadline=None,
                requested=now,
                revision="1",
                eligible=True,
                title="Server exposes a write tool",
                detail="Configuration only",
                evidence={"source": "mcp", "server": "example"},
                fingerprint="1",
            )
        ]

    notices.register_inbox_source("test-mcp", findings)
    try:
        assert rows(db_session, test_user, crud.InboxAccess(), "failures") == []
        found = rows(db_session, test_user, kind="failures")
        assert [r["evidence"]["source"] for r in found] == ["mcp"]
        counts = crud.read_counts(db_session, test_user, EVERYTHING)
        assert counts["by_kind"]["failures"] == 1
    finally:
        notices.unregister_inbox_source("test-mcp")
    assert rows(db_session, test_user, kind="failures") == []


def test_registered_findings_respect_access_and_coverage(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a permitted reader sees one routed item and its lower-bound count."""
    from preloop.api.endpoints import console_inbox as api

    enabled = False
    permissions: list[str] = []
    calls = 0

    def findings(
        db: Session, user: models.User, access: crud.InboxAccess, now: datetime
    ) -> notices.InboxSourcePage:
        """Simulate a bounded plugin page with an overlapping finding."""
        nonlocal calls
        calls += 1
        entry = crud.InboxEntry(
            id="mcp:example",
            kind="failures",
            priority=4,
            deadline=None,
            requested=now,
            revision="1",
            eligible=True,
            title="Review a server",
            detail="Configuration only",
            evidence={"source": "mcp", "finding": {"id": "example", "state": "open"}},
        )
        return notices.InboxSourcePage([entry, entry], possibly_truncated=True)

    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: permissions)
    monkeypatch.setattr(
        api.get_plugin_manager(),
        "get_enabled_features",
        lambda: {"features": {"mcp_findings": enabled}},
    )
    inbox = "/api/v1/console/inbox"
    notices.register_inbox_source("mcp_findings", findings)
    try:
        permissions = ["view_mcp_findings"]
        assert client.get(inbox).json()["items"] == []
        assert client.get(inbox + "/count").json()["waiting"] == 0
        enabled = True
        permissions = ["approve_mcp_servers", "ignore_mcp_findings"]
        assert client.get(inbox).json()["items"] == []
        counts = client.get(inbox + "/count").json()
        assert counts["waiting"] == 0 and not counts["partial"]
        assert calls == 0
        permissions = ["view_mcp_findings"]
        found = client.get(inbox, params={"kind": "failures"}).json()
        assert [row["id"] for row in found["items"]] == ["mcp:example"]
        counts = client.get(inbox + "/count").json()
        assert counts["waiting"] == counts["by_kind"]["failures"] == 1
        assert counts["partial"]
        filtered = client.get(inbox + "/count", params={"q": "absent"}).json()
        assert filtered["waiting"] == 0 and filtered["partial"]
    finally:
        notices.unregister_inbox_source("mcp_findings")


def scheduled_report(db: Session, user: models.User, name: str) -> models.Flow:
    """A weekly Delivery Report flow of the user's account."""
    flow = models.Flow(
        name=name,
        account_id=user.account_id,
        agent_type="codex",
        agent_config={"report_kind": "delivery_report"},
        prompt_template="Report",
        trigger_event_source="schedule",
        trigger_event_types=["schedule"],
        is_enabled=True,
    )
    db.add(flow)
    db.flush()
    return flow


def report_run(
    db: Session,
    flow: models.Flow,
    weeks_ago: int,
    status: str = "FAILED",
    category: str | None = "runner_error",
    scheduled: bool = True,
) -> models.FlowExecution:
    """One run of the flow, started by its schedule unless stated otherwise."""
    started = datetime.now(UTC).replace(tzinfo=None) - timedelta(weeks=weeks_ago)
    payload = {"scheduled_at": started.isoformat()} if scheduled else {}
    run = models.FlowExecution(
        flow_id=flow.id,
        status=status,
        start_time=started,
        failure_category=category if status != "SUCCEEDED" else None,
        error_message=(
            "Could not deliver repository setup for 4 repositories (example/app): "
            "file setup.json.gz was not stored as Secret s in namespace agents: "
            "HTTP 403 Forbidden: secrets is forbidden"
            if category == "runner_error"
            else None
        ),
        trigger_event_details={"source": "schedule", "payload": payload},
    )
    db.add(run)
    db.flush()
    return run


def test_weekly_report_failures_are_one_row_until_a_run_succeeds(
    db_session: Session, test_user: models.User
) -> None:
    """Eight failed weeks with changing causes raise one row, then none."""
    flow = scheduled_report(db_session, test_user, "Weekly Delivery Report")
    for week in range(8, 0, -1):
        report_run(
            db_session, flow, week, category="timeout" if week == 5 else "runner_error"
        )

    found = rows(db_session, test_user)
    assert [r["id"] for r in found] == [f"failure:{flow.id}:scheduled_report"]
    row = found[0]
    assert row["title"] == "Weekly Delivery Report failed 8 scheduled runs in a row"
    assert row["detail"] == (
        "This Delivery Report could not finish because the runner could not store "
        "the setup file for 4 repositories (HTTP 403)."
    )
    assert row["evidence"]["scheduled_streak"] == 8
    counts = crud.read_counts(db_session, test_user, EVERYTHING)
    assert counts["by_kind"]["failures"] == 1

    report_run(db_session, flow, 0, status="SUCCEEDED")
    assert rows(db_session, test_user) == []


def test_first_failed_report_is_raised_and_a_dismissal_lasts_until_the_next(
    db_session: Session, test_user: models.User
) -> None:
    """One failure is enough; dismissing it does not silence the next one."""
    flow = scheduled_report(db_session, test_user, "Weekly Delivery Report")
    report_run(db_session, flow, 2, status="SUCCEEDED")
    report_run(db_session, flow, 1)
    (row,) = rows(db_session, test_user)
    assert row["title"] == "Weekly Delivery Report failed its scheduled run"
    crud_attention_dismissal.upsert(
        db_session,
        account_id=test_user.account_id,
        item_id=row["id"],
        fingerprint=row["fingerprint"],
        reason="fixed",
        snooze_until=None,
        dismissed_by_user_id=test_user.id,
        commit=False,
    )
    assert rows(db_session, test_user) == []
    hidden = crud.read_dismissed(db_session, test_user, EVERYTHING)
    assert [r["id"] for r in hidden] == [row["id"]]

    report_run(db_session, flow, 0, status="TIMEOUT", category="timeout")
    (again,) = rows(db_session, test_user)
    assert again["id"] == row["id"]
    assert again["evidence"]["scheduled_streak"] == 2


def test_manual_and_disabled_report_runs_keep_their_own_rules(
    db_session: Session, test_user: models.User
) -> None:
    """A manual failure is an ordinary row; a disabled report raises none."""
    flow = scheduled_report(db_session, test_user, "Weekly Delivery Report")
    report_run(db_session, flow, 1, category="agent_error")
    report_run(db_session, flow, 0, category="model_auth", scheduled=False)
    off = scheduled_report(db_session, test_user, "Old report")
    off.is_enabled = False
    report_run(db_session, off, 5)
    db_session.flush()
    assert {r["id"] for r in rows(db_session, test_user)} == {
        f"failure:{flow.id}:scheduled_report",
        f"failure:{flow.id}:model_auth",
    }
    assert not rows(db_session, test_user, crud.InboxAccess(view_cost=True))


@pytest.mark.parametrize("ended_by", ["success", "disabled"])
def test_ended_report_streak_leaves_no_ordinary_row(
    db_session: Session, test_user: models.User, ended_by: str
) -> None:
    """A streak that ended this week does not return as a seven-day row."""
    flow = scheduled_report(db_session, test_user, "Weekly Delivery Report")
    run = report_run(db_session, flow, 0)
    run.start_time -= timedelta(days=2)
    db_session.flush()
    assert len(rows(db_session, test_user)) == 1
    if ended_by == "success":
        report_run(db_session, flow, 0, status="SUCCEEDED")
    else:
        flow.is_enabled = False
        db_session.flush()
    assert rows(db_session, test_user) == []


@pytest.mark.parametrize("status", ["ERROR", "ABORTED"])
def test_every_failure_status_raises_the_report_row(
    db_session: Session, test_user: models.User, status: str
) -> None:
    """No failed scheduled run may be left out of both kinds of row."""
    flow = scheduled_report(db_session, test_user, "Weekly Delivery Report")
    report_run(db_session, flow, 0, status=status)
    assert [r["id"] for r in rows(db_session, test_user)] == [
        f"failure:{flow.id}:scheduled_report"
    ]
