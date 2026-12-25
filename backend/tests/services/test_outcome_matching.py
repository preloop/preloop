"""Matching tool calls and flow runs to outcome definitions, and backfill."""

from __future__ import annotations

import inspect
import uuid
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services import outcome_matching as matching
from tests import outcomes_support as support


@pytest.fixture(autouse=True)
def _fresh_cache() -> Any:
    """Each test reads definitions from its own transaction."""
    matching.invalidate_definitions()
    yield
    matching.invalidate_definitions()


class _NoClose:
    """The test session, minus ``close`` (callers close what they open)."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)

    def close(self) -> None:
        return None


def _match(db: Session, call: Any, arguments: Any, **kwargs: Any) -> int:
    return matching.match_tool_call(
        db,
        user_context=support.context(call.runtime_session),
        activity=call,
        arguments=arguments,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Tool calls


def test_filters_compare_by_type() -> None:
    """Protects "compared by type": a string filter never matches an int or
    bool argument (rejects Python's ``True == 1`` and JSON loose equality)."""
    assert matching.filters_match({"n": 1}, {"n": 1})
    assert not matching.filters_match({"n": 1}, {"n": True})
    assert not matching.filters_match({"n": "1"}, {"n": 1})
    assert not matching.filters_match({"n": True}, {"n": 1})
    assert not matching.filters_match({"n": 1}, {})
    assert matching.filters_match(None, None)


def test_a_matching_call_writes_one_event_and_a_differing_one_none(
    db_session: Session,
) -> None:
    """AC 4: tool, server and every filter must hold. Rejects a match on
    tool name alone and a second event for the same call."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    row = support.definition(
        db_session,
        acct.id,
        tool_server_name="mail",
        argument_filters={"template": "invoice", "urgent": True},
    )
    hit = support.activity(db_session, rt)
    assert _match(db_session, hit, {"template": "invoice", "urgent": True}) == 1
    assert _match(db_session, hit, {"template": "invoice", "urgent": True}) == 0
    miss = support.activity(db_session, rt)
    assert _match(db_session, miss, {"template": "invoice", "urgent": False}) == 0
    other_server = support.activity(db_session, rt, server_name="other")
    assert (
        _match(db_session, other_server, {"template": "invoice", "urgent": True}) == 0
    )
    [event] = support.events(db_session, row.id)
    assert event.source_ref == f"activity:{hit.id}"
    assert event.object_key == f"call:{hit.id}"
    assert event.agent_name == "Example agent"
    assert event.runtime_session_id == rt.id


def test_a_null_server_matches_any_server(db_session: Session) -> None:
    """Protects ``tool_server_name`` null = any server (rejects treating
    null as "only the built-in server")."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    support.definition(db_session, acct.id, tool_server_name=None)
    assert (
        _match(db_session, support.activity(db_session, rt, server_name="a"), {}) == 1
    )
    assert (
        _match(db_session, support.activity(db_session, rt, server_name="b"), {}) == 1
    )


def test_a_call_with_a_work_ref_writes_nothing(db_session: Session) -> None:
    """AC 5: built-in kinds already count a classified call. Rejects
    counting one pull request twice (once built-in, once defined)."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    support.definition(db_session, acct.id)
    call = support.activity(
        db_session,
        rt,
        metadata={"work_ref": {"kind": "issue", "action": "issue_opened"}},
    )
    assert _match(db_session, call, {}) == 0


def test_project_scope_needs_a_run_of_that_project(db_session: Session) -> None:
    """AC 7: a project-scoped definition skips calls outside a flow run and
    runs of other projects. Rejects counting every call account-wide."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    project = uuid.uuid4()
    row = support.definition(db_session, acct.id)
    # A real project needs a tracker and an organization; the scope rule
    # only compares ids, so the definition's snapshot carries the id.
    flow_row = support.flow(db_session, acct.id)
    run = support.execution(db_session, flow_row, project_id=project)
    other_run = support.execution(db_session, flow_row, project_id=uuid.uuid4())
    snapshot = matching.DefinitionSnapshot.of(row)
    scoped = matching.DefinitionSnapshot(**{**snapshot.__dict__, "project_id": project})
    with patch.object(matching, "enabled_definitions", return_value=(scoped,)):
        outside = support.activity(db_session, rt)
        assert _match(db_session, outside, {}) == 0
        elsewhere = support.activity(db_session, rt, flow_execution_id=other_run.id)
        assert _match(db_session, elsewhere, {}) == 0
        inside = support.activity(db_session, rt, flow_execution_id=run.id)
        assert _match(db_session, inside, {}) == 1


def test_argument_dedupe_keys_hash_the_value_and_fall_back_per_call(
    db_session: Session,
) -> None:
    """Protects ``arg:<name>``: two calls on one ticket share a key whose
    value is hashed, not stored; a missing argument or a reference-only rule
    falls back to the call (rejects storing the raw value in the key)."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    row = support.definition(db_session, acct.id, dedupe_key="arg:ticket")
    first, second = support.activity(db_session, rt), support.activity(db_session, rt)
    _match(db_session, first, {"ticket": "TCK-42"})
    _match(db_session, second, {"ticket": "TCK-42"})
    missing = support.activity(db_session, rt)
    _match(db_session, missing, {})
    hidden = support.activity(db_session, rt)
    _match(db_session, hidden, {"ticket": "TCK-42"}, reference_only=True)
    keys = {e.activity_id: e for e in support.events(db_session, row.id)}
    assert keys[first.id].object_key == keys[second.id].object_key
    assert keys[first.id].object_key.startswith("h:")
    assert "TCK-42" not in keys[first.id].object_key
    assert keys[first.id].subject == "send_email · TCK-42"
    assert keys[missing.id].object_key == f"call:{missing.id}"
    assert keys[hidden.id].object_key == f"call:{hidden.id}"
    assert keys[hidden.id].subject == "send_email"


def test_a_secret_in_the_subject_value_is_scrubbed(db_session: Session) -> None:
    """Protects the redaction rule on stored argument values (rejects a
    credential copied verbatim into an event subject)."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    row = support.definition(db_session, acct.id, dedupe_key="arg:to")
    secret = "ghp_" + "a" * 36
    _match(db_session, support.activity(db_session, rt), {"to": secret})
    [event] = support.events(db_session, row.id)
    assert secret not in event.subject


def test_a_failing_match_leaves_the_activity_row_and_returns(
    db_session: Session,
) -> None:
    """AC 6: an exception inside matching is swallowed after the activity
    row is committed. Rejects a matcher bug failing or erasing a tool call."""
    from preloop.services.dynamic_fastmcp import DynamicFastMCP

    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    support.definition(db_session, acct.id)
    context = support.context(
        rt,
        api_key_id=None,
        api_key_name=None,
        runtime_principal_type="claude_code",
        runtime_principal_id=rt.runtime_principal_id,
    )
    mcp = DynamicFastMCP("test-mcp")
    mcp._proxied_tool_server_names["send_email"] = "mail"
    with (
        patch(
            "preloop.services.dynamic_fastmcp.get_db",
            side_effect=lambda: iter([_NoClose(db_session)]),
        ),
        patch("preloop.services.account_realtime.emit_account_event"),
        patch.object(matching, "_match_tool_call", side_effect=RuntimeError("boom")),
    ):
        result = mcp._persist_tool_call_activity(
            context,
            tool_name="send_email",
            client_tool_name="send_email",
            status="succeeded",
            summary="sent",
            arguments={"to": "jane@example.com"},
            correlation_id="corr-ac6",
        )
    assert result is None
    rows = (
        db_session.query(models.RuntimeSessionActivity)
        .filter_by(runtime_session_id=rt.id)
        .all()
    )
    assert [r.metadata_["correlation_id"] for r in rows] == ["corr-ac6"]
    assert (
        db_session.query(models.OutcomeEvent).filter_by(account_id=acct.id).all() == []
    )


@pytest.mark.parametrize("status", ["refused", "failed"])
def test_refused_and_failed_calls_are_never_matched(
    db_session: Session, status: str
) -> None:
    """AC 4: only a succeeded call counts. Rejects counting a refused or
    failed send as delivered work."""
    from preloop.services.dynamic_fastmcp import DynamicFastMCP

    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    row = support.definition(db_session, acct.id)
    mcp = DynamicFastMCP("test-mcp")
    mcp._proxied_tool_server_names["send_email"] = "mail"
    context = support.context(
        rt,
        api_key_id=None,
        api_key_name=None,
        runtime_principal_type="claude_code",
        runtime_principal_id=rt.runtime_principal_id,
    )
    with (
        patch(
            "preloop.services.dynamic_fastmcp.get_db",
            side_effect=lambda: iter([_NoClose(db_session)]),
        ),
        patch("preloop.services.account_realtime.emit_account_event"),
    ):
        for outcome in (status, "succeeded"):
            mcp._persist_tool_call_activity(
                context,
                tool_name="send_email",
                client_tool_name="send_email",
                status=outcome,
                summary=None,
                arguments={},
                correlation_id=f"corr-{outcome}",
            )
    [event] = support.events(db_session, row.id)
    call = db_session.get(models.RuntimeSessionActivity, event.activity_id)
    assert call.status == "succeeded"


# ---------------------------------------------------------------------------
# Flow runs


def _flow_definition(db: Session, acct: Any, flow_row: Any, **values: Any) -> Any:
    return support.definition(
        db,
        acct.id,
        matcher_type="flow_result",
        tool_name=None,
        flow_id=flow_row.id,
        dedupe_key=values.pop("dedupe_key", "execution"),
        **values,
    )


def test_flow_statuses_and_result_filters_decide_a_match(db_session: Session) -> None:
    """AC 8: a run with a listed status and matching result keys writes one
    event, twice-called still one. Rejects unlisted statuses and result
    mismatches."""
    acct = support.account(db_session)
    flow_row = support.flow(db_session, acct.id)
    row = _flow_definition(
        db_session,
        acct,
        flow_row,
        flow_statuses=["SUCCEEDED", "STOPPED"],
        result_filters={"resolved": True},
    )
    hit = support.execution(db_session, flow_row, result={"resolved": True})
    stopped = support.execution(
        db_session, flow_row, status="STOPPED", result={"resolved": True}
    )
    failed = support.execution(
        db_session, flow_row, status="FAILED", result={"resolved": True}
    )
    unresolved = support.execution(db_session, flow_row, result={"resolved": False})
    for run in (hit, hit, stopped, failed, unresolved):
        matching.match_execution_finished_safely(db_session, run.id)
    found = support.events(db_session, row.id)
    assert sorted(str(e.flow_execution_id) for e in found) == sorted(
        [str(hit.id), str(stopped.id)]
    )
    by_run = {e.flow_execution_id: e for e in found}
    assert by_run[hit.id].subject.endswith(" · SUCCEEDED")
    assert by_run[hit.id].agent_name == flow_row.name


def test_a_run_that_published_a_pull_request_is_left_to_the_built_ins(
    db_session: Session,
) -> None:
    """AC 9: the built-in kinds count a run's PR. Rejects counting it twice."""
    acct = support.account(db_session)
    flow_row = support.flow(db_session, acct.id)
    row = _flow_definition(db_session, acct, flow_row)
    run = support.execution(
        db_session,
        flow_row,
        result={"pr_url": "https://github.com/example-org/example-repo/pull/7"},
    )
    assert matching.match_execution_finished_safely(db_session, run.id) == 0
    assert support.events(db_session, row.id) == []


def test_result_dedupe_counts_one_object_across_runs(db_session: Session) -> None:
    """Protects ``result:<key>``: two runs on one ticket share a key
    (rejects one output per run when the definition says per ticket)."""
    acct = support.account(db_session)
    flow_row = support.flow(db_session, acct.id)
    row = _flow_definition(db_session, acct, flow_row, dedupe_key="result:ticket")
    for _ in range(2):
        run = support.execution(db_session, flow_row, result={"ticket": "TCK-9"})
        matching.match_execution_finished_safely(db_session, run.id)
    keys = {e.object_key for e in support.events(db_session, row.id)}
    assert len(keys) == 1 and next(iter(keys)).startswith("h:")


def test_the_monitor_and_dispatch_failure_sites_match_finished_runs(
    db_session: Session,
) -> None:
    """AC 8, call sites: the stale-run monitor and the local dispatch
    failure both run the hook (rejects a finish path that skips outcomes)."""
    from preloop.services.execution_monitor import ExecutionMonitor
    from preloop.services.flow_trigger_service import _record_local_run_failure

    acct = support.account(db_session)
    flow_row = support.flow(db_session, acct.id)
    row = _flow_definition(db_session, acct, flow_row, flow_statuses=["FAILED"])
    stale = support.execution(db_session, flow_row, status="FAILED")
    ExecutionMonitor._record_issue_costs(db_session, [stale.id])
    lost = support.execution(db_session, flow_row, status="RUNNING")
    assert _record_local_run_failure(
        lambda: _NoClose(db_session), lost.id, RuntimeError("lost")
    )
    assert {e.flow_execution_id for e in support.events(db_session, row.id)} == {
        stale.id,
        lost.id,
    }


def test_the_orchestrator_runs_the_hook_after_the_cost_rollup() -> None:
    """AC 8, orchestrator site: the terminal path calls the outcome hook
    right after ``record_execution_finished_safely`` (rejects dropping or
    reordering it; the full orchestrator run is too heavy for a unit test)."""
    from preloop.services import flow_orchestrator

    source = inspect.getsource(flow_orchestrator)
    hook = source.index("match_execution_finished_safely(self.db")
    # The nearest one before the hook: a parked run records its cost as well.
    rollup = source.rindex("record_execution_finished_safely(self.db", 0, hook)
    assert 0 < hook - rollup < 400


# ---------------------------------------------------------------------------
# Backfill


def test_backfill_counts_the_last_thirty_days_only(db_session: Session) -> None:
    """AC 10: one event per matching succeeded call in 30 days, none older,
    status complete with the exact count. Rejects work_ref calls, failed
    calls, other tools and calls older than the window."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    row = support.definition(db_session, acct.id, tool_server_name="mail")
    recent = [
        support.activity(db_session, rt, at=support.NOW - timedelta(days=d, hours=1))
        for d in (0, 10, 29)
    ]
    support.activity(db_session, rt, at=support.NOW - timedelta(days=30, minutes=1))
    support.activity(db_session, rt, status="failed")
    support.activity(db_session, rt, tool_name="other_tool")
    support.activity(db_session, rt, metadata={"work_ref": {"kind": "issue"}})
    support.activity(db_session, rt, server_name="other")
    assert matching.backfill_definition(db_session, row.id, now=support.NOW) == (
        "complete"
    )
    db_session.refresh(row)
    assert row.backfill_count == 3
    found = support.events(db_session, row.id)
    assert {e.activity_id for e in found} == {r.id for r in recent}
    assert all(e.via_backfill for e in found)
    # Running it again counts the same calls once.
    matching.backfill_definition(db_session, row.id, now=support.NOW)
    assert len(support.events(db_session, row.id)) == 3


def test_backfill_stops_at_the_row_limit(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 10: at the limit the state is truncated and the count is the
    limit (rejects claiming a complete count it did not read)."""
    monkeypatch.setattr(matching, "BACKFILL_ROW_LIMIT", 2)
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    row = support.definition(db_session, acct.id)
    for hours in (1, 2, 3):
        support.activity(db_session, rt, at=support.NOW - timedelta(hours=hours))
    assert matching.backfill_definition(db_session, row.id, now=support.NOW) == (
        "truncated"
    )
    db_session.refresh(row)
    assert row.backfill_count == 2
    assert len(support.events(db_session, row.id)) == 2


@pytest.mark.parametrize(
    "values",
    [{"argument_filters": {"template": "invoice"}}, {"dedupe_key": "arg:ticket"}],
)
def test_backfill_is_not_available_without_stored_argument_values(
    db_session: Session, values: dict[str, Any]
) -> None:
    """AC 11: argument values are not stored, so history cannot be
    filtered by them. Rejects counting every past call of the tool."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    support.activity(db_session, rt, at=support.NOW - timedelta(hours=1))
    row = support.definition(db_session, acct.id, **values)
    assert matching.backfill_definition(db_session, row.id, now=support.NOW) == (
        "not_available"
    )
    assert support.events(db_session, row.id) == []


def test_backfill_records_a_failure(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Protects the ``failed`` state (rejects a definition stuck at
    "Counting…" after the job raised)."""
    acct = support.account(db_session)
    row = support.definition(db_session, acct.id)

    def boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("read failed")

    monkeypatch.setattr(matching.outcome_crud, "backfill_tool_call_rows", boom)
    assert matching.backfill_definition(db_session, row.id, now=support.NOW) == (
        "failed"
    )
    db_session.refresh(row)
    assert row.backfill_status == "failed"


def test_backfill_of_a_flow_result_and_a_reported_definition(
    db_session: Session,
) -> None:
    """Protects the other two matchers' backfill: flow runs of the window
    are matched; a reported definition has no history (rejects reading
    runs of another flow or inventing reports)."""
    acct = support.account(db_session)
    flow_row, other_flow = (
        support.flow(db_session, acct.id),
        support.flow(db_session, acct.id),
    )
    row = _flow_definition(db_session, acct, flow_row)
    run = support.execution(db_session, flow_row)
    support.execution(db_session, other_flow)
    db_session.query(models.FlowExecution).filter_by(id=run.id).update(
        {"created_at": support.NOW.replace(tzinfo=None) - timedelta(days=2)}
    )
    assert matching.backfill_definition(db_session, row.id, now=support.NOW) == (
        "complete"
    )
    assert [e.flow_execution_id for e in support.events(db_session, row.id)] == [run.id]
    reported = support.definition(
        db_session,
        acct.id,
        matcher_type="reported",
        tool_name=None,
        reported_type="ticket_resolved",
        dedupe_key="reference",
    )
    assert matching.backfill_definition(db_session, reported.id, now=support.NOW) == (
        "complete"
    )
    db_session.refresh(reported)
    assert reported.backfill_count == 0


def test_a_comment_with_a_work_ref_can_be_an_outcome(db_session: Session) -> None:
    """Protects the action-aware skip: a classified comment is not a
    built-in output, so it may be an outcome (rejects skipping every call
    with a work_ref, which made comment and review work uncountable)."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    support.definition(db_session, acct.id, tool_name="add_comment")
    call = support.activity(
        db_session,
        rt,
        tool_name="add_comment",
        metadata={"work_ref": {"kind": "issue", "action": "commented"}},
    )
    assert _match(db_session, call, {}) == 1


def test_a_deposit_counts_unless_it_publishes_a_file(db_session: Session) -> None:
    """Protects the kind-aware deposit rule: a screenshot deposit can be an
    outcome, a document deposit is left to the built-in artifact kind
    (rejects both a double count and an uncountable screenshot)."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    support.definition(
        db_session, acct.id, tool_name="deposit_artifact", tool_server_name=None
    )

    def deposit(arguments: dict[str, Any]) -> int:
        call = support.activity(
            db_session, rt, tool_name="deposit_artifact", server_name="preloop-mcp"
        )
        return _match(db_session, call, arguments)

    assert deposit({"content": {"type": "image", "mimeType": "image/png"}}) == 1
    assert (
        deposit(
            {
                "kind": "recording",
                "content": {"type": "resource", "resource": {"blob": "AA=="}},
            }
        )
        == 1
    )
    assert deposit({"content": {"type": "text", "text": "report"}}) == 0
    assert (
        deposit(
            {
                "kind": "generated_file",
                "content": {"type": "resource", "resource": {"blob": "AA=="}},
            }
        )
        == 0
    )
    assert deposit({"content": {"type": "resource_link"}}) == 0


def test_a_review_through_update_pull_request_can_be_an_outcome(
    db_session: Session,
) -> None:
    """Protects the action rule for a mixed tool: a reviewed call matches,
    an updated one is left to the built-in kinds (rejects refusing review
    work by tool name)."""
    acct = support.account(db_session)
    rt = support.session(db_session, acct.id)
    support.definition(db_session, acct.id, tool_name="update_pull_request")

    def call(action: str) -> int:
        row = support.activity(
            db_session,
            rt,
            tool_name="update_pull_request",
            server_name="preloop-mcp",
            metadata={"work_ref": {"kind": "pull_request", "action": action}},
        )
        return _match(db_session, row, {})

    assert call("reviewed") == 1
    assert call("pull_request_updated") == 0


def test_a_deposit_definition_has_no_history(db_session: Session) -> None:
    """Protects backfill honesty: past deposits have no stored kind, so the
    backfill is not_available rather than guessing (rejects counting
    published documents twice)."""
    acct = support.account(db_session)
    row = support.definition(db_session, acct.id, tool_name="deposit_artifact")
    assert matching.backfill_definition(db_session, row.id, now=support.NOW) == (
        "not_available"
    )


def test_the_cache_drops_expired_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Protects the cache bound: an expired entry of an account that went
    quiet is evicted on the next write (rejects unbounded growth)."""
    clock = [100.0]
    monkeypatch.setattr(matching.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        matching.crud_outcome_definition, "enabled_for_account", lambda db, a: []
    )
    matching.enabled_definitions(None, "quiet")  # type: ignore[arg-type]
    clock[0] += matching.CACHE_TTL_SECONDS + 1
    matching.enabled_definitions(None, "busy")  # type: ignore[arg-type]
    assert set(matching._cache) == {"busy"}


@pytest.mark.parametrize(
    ("arguments", "published"),
    [
        # _meta kind wins over inference, in both directions.
        (
            {
                "content": {
                    "type": "image",
                    "mimeType": "image/png",
                    "data": "AA==",
                    "_meta": {"preloop.dev/artifact": {"kind": "generated_file"}},
                }
            },
            True,
        ),
        (
            {
                "content": {
                    "type": "resource",
                    "resource": {"blob": "AA==", "mimeType": "application/zip"},
                    "_meta": {"preloop.dev/artifact": {"kind": "trace"}},
                }
            },
            False,
        ),
        # A text block's own mimeType is ignored, as the deposit ignores it.
        ({"content": {"type": "text", "text": "x", "mimeType": "image/png"}}, True),
        # A link copy with a declared kind is decided by that kind.
        (
            {"kind": "screenshot", "content": {"type": "resource_link", "uri": "u"}},
            False,
        ),
        # A link copy ignores _meta.kind, as the link deposit does.
        (
            {
                "content": {
                    "type": "resource_link",
                    "uri": "u",
                    "_meta": {"preloop.dev/artifact": {"kind": "trace"}},
                }
            },
            True,
        ),
    ],
)
def test_deposit_kind_follows_the_storage_rule(
    arguments: dict[str, Any], published: bool
) -> None:
    """Protects agreement between matching and storage on a deposit's kind
    (rejects a published file also counted as an outcome, and a trace
    counted nowhere)."""
    from preloop.services.artifact_shapes import from_mcp_content_block

    assert (
        matching.counted_builtin(
            server_name="preloop-mcp",
            tool_name="deposit_artifact",
            metadata={},
            arguments=arguments,
        )
        is published
    )
    if arguments["content"]["type"] != "resource_link":
        stored = from_mcp_content_block(
            arguments["content"], kind=arguments.get("kind")
        ).kind
        assert (stored in ("document", "generated_file")) is published


def test_a_prefixed_forge_tool_is_refused_like_the_classifier_reads_it() -> None:
    """Protects the refusal against the classifier's prefix rule: a
    prefixed ``gh_create_issue`` on a GitHub server is always a built-in
    output (rejects accepting a definition that can never fire)."""
    assert matching.refused_tool("github", "gh_create_issue") is True
    assert matching.refused_tool("github", "gh_add_issue_comment") is False
