"""The Overview pulse: activity buckets, distinct outputs and policy counts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Optional
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import overview_pulse as pulse

NOW = datetime(2026, 11, 20, 12, 30, tzinfo=UTC)
SINCE = datetime(2026, 11, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 1, tzinfo=UTC)


def _account(db: Session) -> Any:
    return crud.crud_account.create(
        db, obj_in={"organization_name": f"Example {uuid4().hex[:6]}"}
    )


def _session(db: Session, account_id: Any, name: str) -> models.RuntimeSession:
    source = f"agent-{uuid4().hex[:8]}"
    session = models.RuntimeSession(
        account_id=account_id,
        session_source_type="claude_code",
        session_source_id=source,
        runtime_principal_type="claude_code",
        runtime_principal_id=source,
        runtime_principal_name=name,
        started_at=NOW.replace(tzinfo=None) - timedelta(days=1),
    )
    db.add(session)
    db.flush()
    return session


def _call(
    db: Session,
    session: models.RuntimeSession,
    work_ref: dict[str, Any],
    at: datetime,
    status: str = "succeeded",
) -> None:
    db.add(
        models.RuntimeSessionActivity(
            account_id=session.account_id,
            runtime_session_id=session.id,
            activity_type="tool_call",
            tool_name="example_tool",
            status=status,
            metadata_={"work_ref": work_ref},
            timestamp=at,
        )
    )


def _audit(
    db: Session,
    account_id: Any,
    action: str,
    status: str,
    at: datetime,
    details: Optional[dict[str, Any]] = None,
    tool: Optional[str] = None,
) -> None:
    db.add(
        models.AuditLog(
            account_id=account_id,
            action=action,
            resource_type="tool",
            resource_id=tool,
            status=status,
            details=details or {},
            timestamp=at.replace(tzinfo=None),
        )
    )


def _pr(repo: str, number: int, action: str, **extra: Any) -> dict[str, Any]:
    return {
        "kind": "pull_request",
        "repo": repo,
        "ref": f"#{number}",
        "host": "github.example.com",
        "action": action,
        **extra,
    }


def test_window_buckets_follow_the_usage_granularity() -> None:
    window = pulse.resolve_window(SINCE, UNTIL, "day")
    assert len(window.starts) == 30
    assert window.index(NOW) == 19
    assert window.index(UNTIL) is None
    months = pulse.resolve_window(
        datetime(2026, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC), "month"
    )
    assert len(months.starts) == 12
    hours = pulse.resolve_window(NOW - timedelta(hours=3), NOW, "hour")
    # The window starts mid-hour: that hour is the first bucket.
    assert len(hours.starts) == 4
    assert hours.index(NOW - timedelta(hours=3)) == 0


def test_a_mid_bucket_start_keeps_the_first_bucket_rows(
    db_session: Session,
) -> None:
    # A local month starts at 23:00 UTC the day before: date_trunc puts
    # its first hour of rows in a bucket that starts before ``since``.
    account = _account(db_session)
    since = datetime(2026, 10, 31, 23, tzinfo=UTC)
    until = datetime(2026, 11, 30, 23, tzinfo=UTC)
    for at in (since, since + timedelta(minutes=30), until - timedelta(hours=1)):
        _audit(db_session, account.id, "tool_call", "executed", at, tool="read")
    _audit(db_session, account.id, "tool_call", "executed", since - timedelta(1))
    db_session.flush()

    window = pulse.resolve_window(since, until, "day")
    counts = pulse.activity_buckets(db_session, account_id=account.id, window=window)

    assert window.index(datetime(2026, 10, 31)) == 0
    assert counts.activity[0] == 2
    assert sum(counts.activity) == 3


def test_a_held_call_counts_by_what_its_approval_chain_says(
    db_session: Session,
) -> None:
    """A pending_approval call is counted by its chain, as Audit lists it."""
    account = _account(db_session)
    at = NOW - timedelta(minutes=30)
    later = at + timedelta(minutes=5)

    def held(cid: str, tool: str) -> None:
        _audit(
            db_session,
            account.id,
            "tool_call",
            "pending_approval",
            at,
            details={"correlation_id": cid},
            tool=tool,
        )

    held("c-ran", "create_issue")  # ran after approval: work
    _audit(
        db_session,
        account.id,
        "approval_tool_executed",
        "executed",
        later,
        details={"correlation_id": "c-ran", "approval_id": "a-1"},
    )
    held("c-failed", "read")  # ran and failed: error
    _audit(
        db_session,
        account.id,
        "approval_created",
        "success",
        at,
        details={"correlation_id": "c-failed", "approval_id": "a-2"},
    )
    _audit(
        db_session,
        account.id,
        "approval_tool_executed",
        "failed",
        later,
        details={"approval_id": "a-2"},
    )
    held("c-denied", "read")  # an approver said no: error
    _audit(
        db_session,
        account.id,
        "approval_denied",
        "success",
        later,
        details={"correlation_id": "c-denied"},
    )
    held("c-waiting", "create_issue")  # still waiting: other
    db_session.flush()

    window = pulse.resolve_window(SINCE, UNTIL, "day")
    counts = pulse.activity_buckets(db_session, account_id=account.id, window=window)

    assert (sum(counts.activity), sum(counts.errors), sum(counts.work)) == (1, 2, 1)


def test_window_rejects_empty_and_oversized_windows() -> None:
    with pytest.raises(ValueError):
        pulse.resolve_window(NOW, NOW, "day")
    with pytest.raises(ValueError):
        pulse.resolve_window(NOW - timedelta(days=30), NOW, "hour")


def test_activity_counts_tool_calls_split_into_errors_work_and_the_rest(
    db_session: Session,
) -> None:
    account = _account(db_session)
    other = _account(db_session)
    at = NOW - timedelta(minutes=20)
    for _ in range(3):
        _audit(db_session, account.id, "tool_call", "executed", at, tool="read")
    _audit(db_session, account.id, "tool_call", "pending_approval", at, tool="x")
    # Errors: what the audit writes for a failed or refused call.
    for status in ("failed", "upstream_error", "declined"):
        _audit(db_session, account.id, "tool_call", status, at, tool="read")
    # Work: a work tool that ran. A work tool that failed is an error.
    _audit(db_session, account.id, "tool_call", "executed", at, tool="create_issue")
    _audit(
        db_session,
        account.id,
        "tool_call",
        "executed",
        at,
        tool="create_pull_request",
    )
    _audit(db_session, account.id, "tool_call", "failed", at, tool="create_issue")
    # Not Fleet activity: gateway calls (Usage), policy rows (the tool call
    # is the Audit row), people using the console, another account, and a
    # call outside the window.
    _audit(db_session, account.id, "model_gateway_request", "upstream_error", at)
    _audit(db_session, account.id, "model_gateway_request", "success", at)
    _audit(db_session, account.id, "policy_deny", "deny", at)
    _audit(db_session, account.id, "authentication", "success", at)
    _audit(db_session, account.id, "configuration_change", "success", at)
    _audit(db_session, other.id, "tool_call", "failed", at)
    _audit(db_session, account.id, "tool_call", "executed", UNTIL + timedelta(1))
    db_session.flush()

    window = pulse.resolve_window(SINCE, UNTIL, "day")
    counts = pulse.activity_buckets(db_session, account_id=account.id, window=window)

    assert sum(counts.activity) == 4
    assert sum(counts.errors) == 4
    assert sum(counts.work) == 2
    assert (counts.activity[19], counts.errors[19], counts.work[19]) == (4, 4, 2)


def test_policy_blocks_and_redactions_are_counted_in_the_window(
    db_session: Session,
) -> None:
    account = _account(db_session)
    _audit(db_session, account.id, "policy_deny", "deny", NOW)
    _audit(db_session, account.id, "policy_deny", "deny", NOW)
    # The action stored-row redaction really writes, one row per batch.
    _audit(db_session, account.id, "redaction_applied", "success", NOW, {"changed": 3})
    _audit(db_session, account.id, "redaction_applied", "success", NOW, {})
    _audit(
        db_session,
        account.id,
        "redaction_applied",
        "success",
        SINCE - timedelta(1),
        {"changed": 9},
    )
    db_session.flush()

    window = pulse.resolve_window(SINCE, UNTIL, "day")
    counts = pulse.governance_counts(db_session, account_id=account.id, window=window)

    assert (counts.policy_blocks, counts.redactions) == (2, 3)


def test_each_object_counts_once_across_actions_and_sources(
    db_session: Session,
) -> None:
    account = _account(db_session)
    other = _account(db_session)
    reviewer = _session(db_session, account.id, "Code reviewer")
    stranger = _session(db_session, other.id, "Elsewhere")
    t = NOW - timedelta(hours=5)
    # Opened then merged: one PR.
    _call(db_session, reviewer, _pr("acme/api", 7, "opened"), t)
    _call(db_session, reviewer, _pr("acme/api", 7, "merged"), t + timedelta(hours=1))
    # A comment is not an output, and a refused call did not happen.
    _call(db_session, reviewer, _pr("acme/api", 8, "commented"), t)
    _call(db_session, reviewer, _pr("acme/api", 9, "opened"), t, status="denied")
    # A GitLab object is a merge request.
    _call(
        db_session,
        reviewer,
        {
            "kind": "pull_request",
            "repo": "acme/web",
            "ref": "!3",
            "host": "gitlab.example.com",
            "action": "opened",
        },
        t,
    )
    # Created and updated: one issue.
    issue = {"kind": "issue", "repo": "acme/api", "ref": "#40"}
    _call(db_session, reviewer, {**issue, "action": "issue_opened"}, t)
    _call(db_session, reviewer, {**issue, "action": "issue_updated"}, t)
    # Another account's work never shows.
    _call(db_session, stranger, _pr("acme/api", 11, "opened"), t)
    db_session.add(
        models.RuntimeSessionArtifact(
            account_id=account.id,
            runtime_session_id=reviewer.id,
            kind="document",
            name="Release notes",
            source="agent",
            content_type="text/plain",
            size_bytes=1,
            sha256="a" * 64,
            manifest={},
            availability="available",
            created_at=t,
        )
    )
    # A screenshot is an observation record, not output.
    db_session.add(
        models.RuntimeSessionArtifact(
            account_id=account.id,
            runtime_session_id=reviewer.id,
            kind="screenshot",
            source="agent",
            content_type="image/png",
            size_bytes=1,
            sha256="b" * 64,
            manifest={},
            availability="available",
            created_at=t,
        )
    )
    db_session.flush()

    window = pulse.resolve_window(SINCE, UNTIL, "day")
    result = pulse.delivery(db_session, account_id=account.id, window=window)

    assert dict(result.counts) == {
        "pull_request": 1,
        "merge_request": 1,
        "issue": 1,
        "artifact": 1,
    }
    assert sum(result.buckets) == 4
    # The artifact is not a tool call, so it is not in the call series.
    assert sum(result.call_buckets) == 3
    pr = next(o for o in result.outputs if o.kind == "pull_request")
    assert pr.subject == "acme/api#7"
    assert pr.action == "opened+merged"
    assert pr.agent == "Code reviewer"
    assert pr.url == "https://github.example.com/acme/api/pull/7"
    assert not result.truncated


def test_an_updated_pull_request_is_an_output(db_session: Session) -> None:
    account = _account(db_session)
    agent = _session(db_session, account.id, "Code reviewer")
    t = NOW - timedelta(hours=3)
    _call(db_session, agent, _pr("acme/api", 21, "pull_request_updated"), t)
    db_session.flush()

    window = pulse.resolve_window(SINCE, UNTIL, "day")
    result = pulse.delivery(db_session, account_id=account.id, window=window)

    assert dict(result.counts) == {"pull_request": 1}
    assert result.outputs[0].subject == "acme/api#21"


def test_a_capped_source_keeps_the_newest_rows(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pulse, "SOURCE_ROW_LIMIT", 2)
    account = _account(db_session)
    agent = _session(db_session, account.id, "Release bot")
    t = NOW - timedelta(hours=6)
    for n in range(1, 4):
        _call(db_session, agent, _pr("acme/api", n, "opened"), t + timedelta(hours=n))
    db_session.flush()

    window = pulse.resolve_window(SINCE, UNTIL, "day")
    result = pulse.delivery(db_session, account_id=account.id, window=window)

    assert result.truncated
    assert sorted(o.subject for o in result.outputs) == ["acme/api#2", "acme/api#3"]


def test_a_create_call_without_a_number_joins_its_follow_up(
    db_session: Session,
) -> None:
    account = _account(db_session)
    agent = _session(db_session, account.id, "Release bot")
    t = NOW - timedelta(hours=2)
    create = _pr("acme/api", 0, "opened")
    create.pop("ref")
    _call(db_session, agent, create, t)
    _call(db_session, agent, _pr("acme/api", 12, "merged"), t + timedelta(minutes=5))
    db_session.flush()

    window = pulse.resolve_window(SINCE, UNTIL, "day")
    result = pulse.delivery(db_session, account_id=account.id, window=window)

    assert [(o.subject, o.action) for o in result.outputs] == [
        ("acme/api#12", "opened+merged")
    ]


def test_merge_keeps_one_row_per_key_newest_first() -> None:
    older = pulse.Output(
        kind="pull_request",
        key="pull_request:acme/api#1",
        subject="acme/api#1",
        action="opened",
        at=NOW - timedelta(hours=2),
        agent="Docs writer",
        sources=["tool_call"],
    )
    flow = pulse.Output(
        kind="pull_request",
        key="pull_request:acme/api#1",
        subject="acme/api#1",
        action="opened",
        at=NOW - timedelta(hours=1),
        agent="Docs flow",
        url="https://github.example.com/acme/api/pull/1",
        sources=["flow_run"],
    )
    newer = pulse.Output(
        kind="issue",
        key="issue:acme/api#2",
        subject="acme/api#2",
        action="issue_opened",
        at=NOW,
        sources=["tool_call"],
    )
    merged = pulse.merge_outputs([flow, newer, older])
    assert [o.key for o in merged] == ["issue:acme/api#2", "pull_request:acme/api#1"]
    pr = merged[1]
    assert pr.agent == "Docs writer"
    assert pr.url == "https://github.example.com/acme/api/pull/1"
    assert pr.sources == ["tool_call", "flow_run"]
    assert pr.action == "opened"


# ---------------------------------------------------------------------------
# Account-defined outcomes and cost per output


def _definition(db: Session, account_id: Any, **values: Any) -> Any:
    from tests import outcomes_support

    return outcomes_support.definition(db, account_id, **values)


def _event(db: Session, definition: Any, key: str, at: datetime, **values: Any) -> None:
    crud.crud_outcome_event.record(
        db,
        definition=definition,
        source_ref=values.pop("source_ref", f"activity:{uuid4()}"),
        object_key=key,
        occurred_at=at,
        subject=key,
        **values,
    )


def _spend(
    db: Session, account_id: Any, cost: Optional[float], at: datetime, **keys: Any
) -> None:
    db.add(
        models.ApiUsage(
            account_id=account_id,
            endpoint="/v1/messages",
            method="POST",
            status_code=200,
            duration=0.1,
            action_type="model_gateway",
            estimated_cost=cost,
            currency=keys.pop("currency", "USD"),
            timestamp=at.replace(tzinfo=None),
            **keys,
        )
    )
    db.flush()


def test_one_object_key_counts_once_per_window(db_session: Session) -> None:
    """AC 14 and 15: two events of one definition with one object key in a
    window count 1; in two disjoint windows they count once in each.
    Rejects counting events instead of distinct objects."""
    account = _account(db_session)
    row = _definition(db_session, account.id)
    early, late = NOW - timedelta(days=3), NOW - timedelta(hours=1)
    _event(db_session, row, "TCK-1", early)
    _event(db_session, row, "TCK-1", late)
    _event(db_session, row, "TCK-2", late)
    whole = pulse.delivery(
        db_session,
        account_id=account.id,
        window=pulse.resolve_window(SINCE, UNTIL, "day"),
    )
    assert whole.outcome_counts[str(row.id)] == 2
    for since, until in ((early, early + timedelta(days=1)), (late, NOW)):
        part = pulse.delivery(
            db_session,
            account_id=account.id,
            window=pulse.resolve_window(since, until, "hour"),
        )
        assert part.outcome_counts[str(row.id)] == (1 if since == early else 2)


def test_disabled_definitions_add_nothing_and_total_sums_kinds(
    db_session: Session,
) -> None:
    """AC 16: a disabled definition contributes no output, and the total is
    built-in plus defined outputs (rejects counting switched-off outcomes)."""
    account = _account(db_session)
    on = _definition(db_session, account.id)
    off = _definition(db_session, account.id, is_enabled=False)
    session = _session(db_session, account.id, "Support agent")
    _call(db_session, session, _pr("example-org/api", 1, "opened"), NOW)
    db_session.flush()
    _event(db_session, on, "A", NOW)
    _event(db_session, off, "B", NOW)
    found = pulse.delivery(
        db_session,
        account_id=account.id,
        window=pulse.resolve_window(SINCE, UNTIL, "day"),
    )
    assert found.counts == {"pull_request": 1, "outcome": 1}
    assert len(found.outputs) == 2
    assert str(off.id) not in found.outcome_counts
    assert [d.id for d in found.definitions] == [on.id]


def test_call_buckets_hold_tool_call_and_reported_outcomes_only(
    db_session: Session,
) -> None:
    """AC 17: tool-call and reported outcomes are audit tool calls, flow
    outcomes are not (rejects a work series above the activity series)."""
    from tests import outcomes_support

    account = _account(db_session)
    flow = outcomes_support.flow(db_session, account.id)
    tool = _definition(db_session, account.id)
    reported = _definition(
        db_session,
        account.id,
        matcher_type="reported",
        tool_name=None,
        reported_type="ticket_resolved",
        dedupe_key="reference",
    )
    flow_def = _definition(
        db_session,
        account.id,
        matcher_type="flow_result",
        tool_name=None,
        flow_id=flow.id,
        dedupe_key="execution",
    )
    for row in (tool, reported, flow_def):
        _event(db_session, row, f"k-{row.id}", NOW)
    found = pulse.delivery(
        db_session,
        account_id=account.id,
        window=pulse.resolve_window(SINCE, UNTIL, "day"),
    )
    assert sum(found.buckets) == 3
    assert sum(found.call_buckets) == 2


def test_a_sessions_spend_splits_evenly_over_its_outputs(
    db_session: Session,
) -> None:
    """AC 18: $1.00 of priced spend over 4 outputs is $0.25 each, and the
    definition holding 2 reports 0.25 with 2 attributed. Rejects charging
    the whole session to each output."""
    account = _account(db_session)
    row = _definition(db_session, account.id)
    session = _session(db_session, account.id, "Support agent")
    _call(db_session, session, _pr("example-org/api", 1, "opened"), NOW)
    _call(db_session, session, _pr("example-org/api", 2, "opened"), NOW)
    db_session.flush()
    for key in ("A", "B"):
        _event(db_session, row, key, NOW, runtime_session_id=session.id)
    for cost in (0.4, 0.6):
        _spend(db_session, account.id, cost, NOW, runtime_session_id=session.id)
    window = pulse.resolve_window(SINCE, UNTIL, "day")
    found = pulse.delivery(db_session, account_id=account.id, window=window)
    spend = pulse.attributed_spend(
        db_session, account_id=account.id, window=window, outputs=found.outputs
    )
    assert sorted(spend.shares.values()) == pytest.approx([0.25] * 4)
    ours = [o for o in found.outputs if o.definition_id == str(row.id)]
    assert spend.cost(ours) == pulse.Cost(per_outcome_usd=0.25, attributed=2, total=2)


def test_unpriced_or_missing_spend_is_unknown(db_session: Session) -> None:
    """AC 19: no gateway rows, or one unpriced row, leaves the output in the
    total but not attributed; with none attributed the figure is null.
    Rejects reading "no spend" as "$0 per output"."""
    account = _account(db_session)
    row = _definition(db_session, account.id)
    silent = _session(db_session, account.id, "Silent agent")
    partly = _session(db_session, account.id, "Partly priced agent")
    _event(db_session, row, "A", NOW, runtime_session_id=silent.id)
    _event(db_session, row, "B", NOW, runtime_session_id=partly.id)
    _event(db_session, row, "C", NOW)
    _spend(db_session, account.id, 1.0, NOW, runtime_session_id=partly.id)
    _spend(db_session, account.id, None, NOW, runtime_session_id=partly.id)
    window = pulse.resolve_window(SINCE, UNTIL, "day")
    found = pulse.delivery(db_session, account_id=account.id, window=window)
    spend = pulse.attributed_spend(
        db_session, account_id=account.id, window=window, outputs=found.outputs
    )
    assert spend.cost(found.outputs) == pulse.Cost(
        per_outcome_usd=None, attributed=0, total=3
    )


def test_spend_in_other_currencies_and_outside_the_window_stays_out(
    db_session: Session,
) -> None:
    """Protects the USD-only, in-window figure (rejects adding EUR to USD or
    last month's spend to this month's outputs)."""
    account = _account(db_session)
    row = _definition(db_session, account.id)
    session = _session(db_session, account.id, "Support agent")
    _event(db_session, row, "A", NOW, runtime_session_id=session.id)
    _spend(db_session, account.id, 0.5, NOW, runtime_session_id=session.id)
    _spend(
        db_session,
        account.id,
        9.0,
        NOW,
        runtime_session_id=session.id,
        currency="EUR",
    )
    _spend(
        db_session,
        account.id,
        7.0,
        SINCE - timedelta(days=1),
        runtime_session_id=session.id,
    )
    window = pulse.resolve_window(SINCE, UNTIL, "day")
    found = pulse.delivery(db_session, account_id=account.id, window=window)
    spend = pulse.attributed_spend(
        db_session, account_id=account.id, window=window, outputs=found.outputs
    )
    assert spend.cost(found.outputs).per_outcome_usd == 0.5


def test_flow_outputs_carry_their_execution_and_use_its_spend(
    db_session: Session,
) -> None:
    """Protects the execution spend key: a flow run's PR is charged the
    run's spend, not a session's (rejects "cost unknown" for every flow PR)."""
    from tests import outcomes_support

    account = _account(db_session)
    flow = outcomes_support.flow(db_session, account.id)
    run = outcomes_support.execution(
        db_session,
        flow,
        result={"pr_url": "https://github.com/example-org/api/pull/9"},
        end_time=NOW,
    )
    _spend(db_session, account.id, 0.3, NOW, flow_execution_id=run.id)
    window = pulse.resolve_window(SINCE, UNTIL, "day")
    found = pulse.delivery(db_session, account_id=account.id, window=window)
    [output] = found.outputs
    assert output.execution_id == str(run.id)
    spend = pulse.attributed_spend(
        db_session, account_id=account.id, window=window, outputs=found.outputs
    )
    assert spend.cost(found.outputs).per_outcome_usd == 0.3


def test_a_tool_call_inside_a_flow_run_is_charged_the_runs_spend(
    db_session: Session,
) -> None:
    """Protects the execution spend key on built-in tool-call outputs: an
    issue opened inside a flow run gets the run's gateway spend (rejects
    "cost unknown" because the run's rows carry a flow_execution_id)."""
    from tests import outcomes_support

    account = _account(db_session)
    flow = outcomes_support.flow(db_session, account.id)
    run = outcomes_support.execution(db_session, flow, end_time=NOW)
    session = _session(db_session, account.id, "Flow agent")
    db_session.add(
        models.RuntimeSessionActivity(
            account_id=account.id,
            runtime_session_id=session.id,
            flow_execution_id=run.id,
            activity_type="tool_call",
            tool_name="create_issue",
            status="succeeded",
            metadata_={
                "work_ref": {
                    "kind": "issue",
                    "repo": "example-org/api",
                    "ref": "#5",
                    "action": "issue_opened",
                }
            },
            timestamp=NOW,
        )
    )
    _spend(db_session, account.id, 0.2, NOW, flow_execution_id=run.id)
    window = pulse.resolve_window(SINCE, UNTIL, "day")
    found = pulse.delivery(db_session, account_id=account.id, window=window)
    [output] = found.outputs
    assert output.execution_id == str(run.id)
    spend = pulse.attributed_spend(
        db_session, account_id=account.id, window=window, outputs=found.outputs
    )
    assert spend.cost(found.outputs).per_outcome_usd == 0.2
