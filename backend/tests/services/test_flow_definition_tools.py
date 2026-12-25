"""Dispatch current-flow reads and proposals through the registered MCP server."""

import json
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
import yaml
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from preloop.models import models, schemas
from preloop.models.crud import (
    crud_api_key,
    crud_api_usage,
    crud_flow_execution,
    flow_change_proposal,
)
from preloop.schemas.flow_change import FLOW_DEFINITION_TOOLS
from preloop.services import flow_definition_tools as definitions
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.initialize_mcp import initialize_mcp_with_tools

pytestmark = pytest.mark.asyncio
NAMES = [tool["name"] for tool in FLOW_DEFINITION_TOOLS]


@dataclass
class Scenario:
    client: Client
    actor: UserContext
    flow: models.Flow
    foreign: models.Flow
    project: str
    policy: AsyncMock

    @property
    def target(self) -> dict[str, str]:
        return {"project_id": self.project, "flow_id": str(self.flow.id)}

    @property
    def proposal(self) -> dict[str, Any]:
        return {
            **self.target,
            "base_revision": 1,
            "changes": {"max_budget": 5.0, "interval_every": 2},
            "reason": "excessive_cost",
            "evidence": {"metric": "cost_usd"},
            "expected_outcome": "lower_run_cost",
            "evaluation_window_days": 7,
        }

    async def call(self, name: str, request: dict[str, Any]) -> dict[str, Any]:
        """Send a tools/call request and decode the server's structured result."""
        result = await self.client.call_tool(name, {"request": request})
        return result.structured_content


@pytest_asyncio.fixture
async def scope(
    db_session: Session,
    test_user: models.User,
    test_tracker: models.Tracker,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Use the real project, policy scope, flow revision and proposal storage."""
    policy_engine = create_async_engine(
        db_session.get_bind().engine.url.set(drivername="postgresql+asyncpg"),
        poolclass=NullPool,
    )
    monkeypatch.setattr(
        "preloop.models.db.session.get_async_session_factory",
        lambda: async_sessionmaker(policy_engine),
    )
    org = models.Organization(
        name="Example", identifier="example", tracker_id=test_tracker.id
    )
    db_session.add(org)
    db_session.flush()
    project = models.Project(
        name="Project", identifier="project", organization_id=org.id
    )
    db_session.add_all(
        [
            project,
            models.TrackerScopeRule(
                tracker_id=test_tracker.id,
                scope_type="ORGANIZATION",
                rule_type="INCLUDE",
                identifier="example",
            ),
        ]
    )
    db_session.flush()

    def flow(name: str, projects: list[str]) -> models.Flow:
        return models.Flow(
            name=name,
            account_id=test_user.account_id,
            trigger_project_ids=projects,
            trigger_event_source="schedule",
            schedule_config={
                "type": "interval",
                "every": 1,
                "unit": "hours",
                "payload": {"internal": "private-schedule-value"},
            },
            prompt_template="Report usage",
            agent_type="openhands",
            agent_config={
                "limits": {"max_usd": 10},
                "opaque_setting": "private-setting",
            },
            allowed_mcp_tools=[{"name": n} for n in NAMES],
        )

    caller = flow("Review", [str(project.id)])
    target = flow("Report", [str(project.id)])
    foreign = flow("Other", [str(uuid4())])
    shared = flow("Shared", [str(project.id), str(uuid4())])
    db_session.add_all([caller, target, foreign, shared])
    db_session.flush()
    db_session.add(
        models.FlowExecution(
            flow_id=target.id,
            status="SUCCEEDED",
            estimated_cost=8.5,
            start_time=datetime.now(UTC) - timedelta(hours=2),
            end_time=datetime.now(UTC) - timedelta(hours=1),
        )
    )
    run = models.FlowExecution(flow_id=caller.id, status="RUNNING")
    db_session.add(run)
    db_session.flush()
    key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="Flow review",
        account_id=test_user.account_id,
        user_id=test_user.id,
        scopes=["mcp:read", "mcp:write"],
        commit=False,
        context_data={
            "flow_execution_id": str(run.id),
            "flow_id": str(caller.id),
            "allowed_mcp_tools": caller.allowed_mcp_tools,
        },
    )
    actor = UserContext(
        api_key_id=str(key.id),
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        username=test_user.username,
        has_tracker=True,
        flow_id=str(caller.id),
        flow_execution_id=str(run.id),
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(run.id),
        allowed_flow_tools=list(NAMES),
    )
    server = initialize_mcp_with_tools()
    server.set_user_context_provider(lambda: actor)
    monkeypatch.setattr(definitions, "get_current_user_context", lambda: actor)
    monkeypatch.setattr(
        definitions, "get_session_factory", lambda: lambda: nullcontext(db_session)
    )
    policy = AsyncMock(return_value=(True, None))
    monkeypatch.setattr(definitions, "require_approval", policy)
    # The wire dispatcher normally records activity in a separate transaction.
    monkeypatch.setattr(server, "_persist_tool_call_activity", lambda *a, **kw: None)
    async with Client(server) as client:
        yield Scenario(client, actor, target, foreign, str(project.id), policy)


async def test_scoped_wire_list_and_inspect(scope: Scenario) -> None:
    tools = {t.name: t for t in await scope.client.list_tools()}
    assert set(NAMES) <= tools.keys()
    assert {"update_flow", "apply_flow_change"}.isdisjoint(tools)
    listing = await scope.call("inspect_flows", {"project_id": scope.project})
    assert {f["name"] for f in listing["flows"]} == {"Report", "Review"}
    result = await scope.call("inspect_flows", scope.target)
    assert result["revision"] == 1
    assert result["prompt_template"] == "Report usage"
    assert result["run_settings"]["max_budget"] == 10
    assert "private-" not in json.dumps(result)


async def test_durable_review_retry_and_original_base(
    scope: Scenario, db_session: Session
) -> None:
    receipt = await scope.call("propose_flow_change", scope.proposal)
    assert receipt == await scope.call("propose_flow_change", scope.proposal)
    assert db_session.query(models.FlowChangeProposal).count() == 1
    doc = receipt["document"]
    assert doc["diff"] == [
        {"field": "interval_every", "before": 1, "after": 2},
        {"field": "max_budget", "before": 10, "after": 5.0},
    ]
    assert doc["interval_unit"] == "hours"
    assert doc["access_changes"] == []
    assert doc["base_revision"] == scope.flow.config_revision == 1
    assert scope.flow.schedule_config["every"] == 1
    assert doc["proposer_execution_id"] == scope.actor.flow_execution_id
    assert "private-" not in json.dumps(doc)
    scope.flow.timeout_seconds = 600
    db_session.flush()
    review = await scope.call(
        "get_flow_change_proposal", {**scope.target, "digest": receipt["digest"]}
    )
    assert review == {**receipt, "current_revision": 2}
    with pytest.raises(ToolError, match="base revision"):
        await scope.call("propose_flow_change", scope.proposal)


async def test_foreign_scope_and_denied_policy(
    scope: Scenario, db_session: Session
) -> None:
    for target in (
        {"flow_id": str(scope.foreign.id)},
        {"project_id": scope.foreign.trigger_project_ids[0]},
    ):
        with pytest.raises(ToolError, match="unavailable"):
            await scope.call("inspect_flows", {**scope.target, **target})
        with pytest.raises(ToolError, match="unavailable"):
            await scope.call("propose_flow_change", {**scope.proposal, **target})
    scope.policy.return_value = (False, "Denied by tool policy")
    with pytest.raises(ToolError, match="Denied"):
        await scope.call("propose_flow_change", scope.proposal)
    assert db_session.query(models.FlowChangeProposal).count() == 0


async def test_revoked_scope_and_missing_tool(
    scope: Scenario, db_session: Session
) -> None:
    scope.actor.allowed_flow_tools.remove("propose_flow_change")
    with pytest.raises(ToolError):
        await scope.call("propose_flow_change", scope.proposal)
    source = db_session.get(models.Flow, scope.actor.flow_id)
    source.trigger_project_ids = scope.foreign.trigger_project_ids
    db_session.flush()
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call(
            "inspect_flows", {"project_id": scope.foreign.trigger_project_ids[0]}
        )


async def test_invalid_merged_configuration_and_closed_proposals(
    scope: Scenario, db_session: Session
) -> None:
    with pytest.raises(ToolError):
        await scope.call(
            "propose_flow_change",
            {**scope.proposal, "changes": {"custom_commands": {"enabled": True}}},
        )
    with pytest.raises(ToolError):
        await scope.call(
            "propose_flow_change",
            {
                **scope.proposal,
                "changes": {"allowed_mcp_tools": [{"name": "ungranted_tool"}]},
            },
        )
    scope.flow.result_schema = {"type": "invalid"}
    db_session.flush()
    with pytest.raises(ToolError, match="validation"):
        await scope.call("propose_flow_change", {**scope.proposal, "base_revision": 2})
    assert db_session.query(models.FlowChangeProposal).count() == 0


async def test_tampered_document_and_wrong_digest(
    scope: Scenario, db_session: Session
) -> None:
    receipt = await scope.call("propose_flow_change", scope.proposal)
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call(
            "get_flow_change_proposal", {**scope.target, "digest": "0" * 64}
        )
    row = (
        db_session.query(models.FlowChangeProposal)
        .filter_by(digest=receipt["digest"])
        .one()
    )
    row.document = json.dumps({**json.loads(row.document), "evaluation_window_days": 1})
    db_session.flush()
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call(
            "get_flow_change_proposal", {**scope.target, "digest": receipt["digest"]}
        )


async def test_inspection_scrubs_credentials_but_keeps_references(
    scope: Scenario, db_session: Session
) -> None:
    """Redact legacy prompt text and schema defaults without exposing config."""
    reference = str(uuid4())
    marker = "ghp_" + "x" * 36
    scope.flow.prompt_template = "Report with " + marker
    scope.flow.result_schema = {
        "type": "object",
        "properties": {
            "credentials_secret_id": {"const": reference},
            "password": {"default": "private-schema-value"},
        },
    }
    db_session.flush()
    definition = await scope.call("inspect_flows", scope.target)
    serialized = json.dumps(definition)
    assert reference in serialized
    assert marker not in serialized
    assert "private-" not in serialized


async def test_excluded_tracker_and_inactive_member(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """A cached catalog grants neither tracker scope nor account membership."""
    rule = (
        db_session.query(models.TrackerScopeRule)
        .filter_by(scope_type="ORGANIZATION", identifier="example")
        .one()
    )
    rule.rule_type = "EXCLUDE"
    db_session.flush()
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call("inspect_flows", scope.target)
    rule.rule_type = "INCLUDE"
    test_user.is_active = False
    db_session.flush()
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call("propose_flow_change", scope.proposal)


async def test_wire_proposal_schema_and_bound_principal(scope: Scenario) -> None:
    """Advertise typed review output and reject an unbound assessor."""
    tools = {tool.name: tool for tool in await scope.client.list_tools()}
    assert "document" in tools["propose_flow_change"].output_schema["properties"]
    scope.actor.runtime_principal_id = str(uuid4())
    with pytest.raises(ToolError, match="explicitly authorized"):
        await scope.call("inspect_flows", scope.target)
    scope.policy.assert_not_awaited()


async def test_revoked_credential_and_wrong_grant_source(
    scope: Scenario, db_session: Session
) -> None:
    """A stale authenticated context cannot outlive the underlying grant."""
    key = db_session.get(models.ApiKey, scope.actor.api_key_id)
    key.context_data = {
        **key.context_data,
        "allowed_mcp_tools": [
            {"server_name": "external", "tool_name": "propose_flow_change"}
        ],
    }
    db_session.flush()
    with pytest.raises(ToolError, match="credential unavailable"):
        await scope.call("propose_flow_change", scope.proposal)
    key.is_active = False
    db_session.flush()
    with pytest.raises(ToolError, match="credential unavailable"):
        await scope.call("inspect_flows", scope.target)


async def test_two_pages_after_project_and_visibility_filter(
    scope: Scenario, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [UUID(int=n) for n in range(1, 59)]
    hidden = {ids[3], ids[25], ids[51]}
    db_session.add_all(
        models.Flow(
            id=flow_id,
            name=f"Page case {i}",
            account_id=scope.flow.account_id,
            trigger_project_ids=[scope.project],
            prompt_template="Report",
            agent_config={},
        )
        for i, flow_id in enumerate(ids)
    )
    db_session.flush()
    monkeypatch.setattr(
        "preloop.services.flow_review_scope.filter_viewable",
        lambda db, user, kind, flows: [f for f in flows if f.id not in hidden],
    )
    one = await scope.call("inspect_flows", {"project_id": scope.project})
    assert len(one["flows"]) == definitions.PAGE_SIZE
    assert one["next_after"] == one["flows"][-1]["flow_id"]
    two = await scope.call(
        "inspect_flows", {"project_id": scope.project, "after": one["next_after"]}
    )
    visible = [UUID(f["flow_id"]) for f in one["flows"] + two["flows"]]
    expected = set(ids).difference(hidden) | {scope.flow.id, UUID(scope.actor.flow_id)}
    assert visible == sorted(expected)
    assert two["next_after"] is None


async def test_timeout_and_iteration_diffs(scope: Scenario) -> None:
    request = {
        **scope.proposal,
        "changes": {"timeout_seconds": 720, "max_iterations": 28},
    }
    receipt = await scope.call("propose_flow_change", request)
    review = await scope.call(
        "get_flow_change_proposal", {**scope.target, "digest": receipt["digest"]}
    )
    assert review["document"]["diff"] == [
        {"field": "max_iterations", "before": None, "after": 28},
        {"field": "timeout_seconds", "before": None, "after": 720},
    ]
    assert review["current_revision"] == request["base_revision"]
    assert (await scope.call("inspect_flows", scope.target))["run_settings"] == {
        "timeout_seconds": None,
        "max_budget": 10,
        "max_iterations": None,
        "interval_every": 1,
    }


async def test_history_self_without_grant_and_foreign_execution_denied(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Self history needs no review grant and cannot resolve another flow's ID."""
    caller = db_session.get(models.Flow, scope.actor.flow_id)
    caller.trigger_project_ids = []
    caller.allowed_mcp_tools = []
    db_session.flush()
    active = db_session.get(models.FlowExecution, scope.actor.flow_execution_id)
    active.flow_revision = caller.config_revision
    start = active.start_time - timedelta(days=1)
    marker = "ghp_" + "x" * 36
    run = models.FlowExecution(
        flow_id=caller.id,
        status="SUCCEEDED",
        start_time=start,
        end_time=start + timedelta(seconds=30),
        tool_calls_count=2,
        total_tokens=11,
        estimated_cost=0,
        result={
            "summary": "Build complete " + marker,
            "early_stop": True,
            "issues_created": 0.5,
            "pull_requests_created": 1_000_000_000,
            "private": "do not return this",
        },
    )
    db_session.add(run)
    db_session.flush()
    for _ in range(2):
        crud_api_usage.log_gateway_request(
            db_session,
            endpoint="/openai/v1/responses",
            method="POST",
            status_code=200,
            duration=0.1,
            user_id=str(test_user.id),
            account_id=str(caller.account_id),
            flow_id=str(caller.id),
            flow_execution_id=str(run.id),
            model_alias="openai/gpt-5",
            provider_name="openai",
            prompt_tokens=5,
            completion_tokens=1,
            total_tokens=6,
        )
    db_session.flush()
    scope.actor.allowed_flow_tools = []
    page = await scope.call("list_flow_executions", {})
    assert page["executions"][0]["model_requests"] == 2
    assert page["aggregates"]["runs"] == 1
    assert page["aggregates"]["no_op_rate"] == 1
    assert page["aggregates"]["p90_duration_seconds"] == 30
    assert page["executions"][0]["execution_id"] == str(run.id)
    assert page["executions"][0]["result"]["issues_created"] is None
    assert page["executions"][0]["result"]["pull_requests_created"] is None
    assert marker not in json.dumps(page) and "do not return this" not in json.dumps(
        page
    )
    other = (
        db_session.query(models.FlowExecution).filter_by(flow_id=scope.flow.id).one()
    )
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call("get_flow_execution_summary", {"execution_id": str(other.id)})
    with pytest.raises(ToolError):
        await scope.call("list_flow_executions", {"flow_id": str(scope.flow.id)})


@pytest.fixture(scope="module")
def weekly_review_thresholds() -> dict[str, Any]:
    """Use the settings the shipped weekly schedule passes to the tool."""
    path = Path(__file__).resolve().parents[2] / "presets/026-weekly-flow-review.yaml"
    payload = yaml.safe_load(path.read_text())["schedule_config"]["payload"]
    keys = ("minimum_runs", "failure_rate_threshold", "no_action_rate_threshold")
    return {key: payload[key] for key in keys}


@pytest.fixture(params=[True, False], ids=["all-no-action", "healthy-acting"])
def weekly_success_results(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Define repeated successful runs of a flow that owes an issue each time."""
    return {
        "early_stop": request.param,
        "summary": "Skipped issue creation." if request.param else "Filed a QA issue.",
        "actions_taken": 0.0 if request.param else 1,
        "issues_created": 0.0 if request.param else None,
        "issues_filed": [] if request.param else [{"internal": "private issue body"}],
        "pull_requests_created": [],
        "other_report_data": "private report contents",
    }


async def test_weekly_review_uses_successful_run_results_to_propose_changes(
    scope: Scenario,
    db_session: Session,
    weekly_review_thresholds: dict[str, Any],
    weekly_success_results: dict[str, Any],
) -> None:
    """A repeated missing deliverable yields a pending proposal with run IDs."""
    scope.flow.prompt_template = "File one QA issue on every scheduled run."
    db_session.flush()
    detail = await scope.call("inspect_flows", scope.target)
    now = datetime.now(UTC)
    for hours in range(3, 3 + weekly_review_thresholds["minimum_runs"]):
        started = now - timedelta(hours=hours)
        crud_flow_execution.create(
            db_session,
            schemas.FlowExecutionCreate(
                flow_id=scope.flow.id,
                status="SUCCEEDED",
                start_time=started,
                end_time=started + timedelta(minutes=1),
                result=weekly_success_results,
                actions_taken_summary=[{"description": "private action details"}],
            ),
        )

    history = await scope.call(
        "list_flow_executions",
        {**scope.target, "limit": 3, "review_thresholds": weekly_review_thresholds},
    )
    no_action = weekly_success_results["early_stop"]
    stats = history["aggregates"]
    assert stats["success_rate"] == 1
    assert stats["no_op_rate"] == int(no_action)
    assert stats["successful_no_op_observations"] == 10
    assert history["next_before"] is not None
    cited = history["executions"]
    assert cited[0]["result"] == {
        "early_stop": no_action,
        "recorded_actions": 1,
        "actions_taken": int(not no_action),
        "issues_created": int(not no_action),
        "pull_requests_created": 0,
    }
    one = await scope.call(
        "get_flow_execution_summary",
        {**scope.target, "execution_id": cited[0]["execution_id"]},
    )
    assert one == cited[0]
    assert "private" not in json.dumps(cited)
    assert history["review_signals"] == (["high_no_op_rate"] if no_action else [])

    if "high_no_op_rate" in history["review_signals"]:
        proposal = await scope.call(
            "propose_flow_change",
            {
                **scope.target,
                "base_revision": detail["revision"],
                "changes": {
                    "prompt_template": (
                        "File one QA issue every run using create_issue. Record its "
                        "returned issue ID in the result. If filing fails, report "
                        "the error and leave the run failed."
                    )
                },
                "reason": "Ten successful runs skipped the required issue.",
                "evidence": {
                    "metric": "no_op_rate",
                    "execution_ids": [run["execution_id"] for run in cited],
                },
                "expected_outcome": "Every successful run records an issue ID.",
                "evaluation_window_days": 14,
            },
        )
        assert proposal["document"]["evidence"]["value"] == 1
        assert len(proposal["document"]["evidence"]["execution_ids"]) == 3

    feedback = await scope.call("list_flow_change_decisions", {"limit": 10})
    assert [row["status"] for row in feedback["proposals"]] == (
        ["pending"] if no_action else []
    )
    assert (await scope.call("inspect_flows", scope.target))["revision"] == detail[
        "revision"
    ]


async def test_weekly_failure_threshold_and_categories(
    scope: Scenario,
    db_session: Session,
    test_user: models.User,
    weekly_review_thresholds: dict[str, Any],
) -> None:
    """Check the failure threshold, proposal baseline and follow-up metric."""
    from preloop.api.endpoints.flow_reviews import Decision, decide_proposal

    now = datetime.now(UTC)

    def run(status: str, *, category: str | None = None) -> models.FlowExecution:
        return crud_flow_execution.create(
            db_session,
            schemas.FlowExecutionCreate(
                flow_id=scope.flow.id,
                status=status,
                failure_category=category,
                start_time=now - timedelta(minutes=45),
                end_time=now - timedelta(minutes=44),
            ),
        )

    for _ in range(6):
        run("SUCCEEDED")
    run("FAILED", category="timeout")
    run("FAILED", category="budget_exceeded")
    run("SKIPPED")
    run("STOPPED")
    request = {**scope.target, "review_thresholds": weekly_review_thresholds}
    short = await scope.call("list_flow_executions", request)
    assert short["aggregates"]["completed_runs"] == 9
    assert short["aggregates"]["failure_rate"] > 0.2
    assert short["review_signals"] == []

    run("SUCCEEDED")
    at_limit = await scope.call("list_flow_executions", request)
    assert at_limit["aggregates"]["failure_rate"] == 0.2
    assert at_limit["review_signals"] == []

    latest = run("FAILED", category="timeout")
    over_limit = await scope.call("list_flow_executions", {**request, "limit": 25})
    assert over_limit["aggregates"]["completed_runs"] == 11
    assert over_limit["aggregates"]["failed_runs"] == 3
    assert over_limit["aggregates"]["failure_rate"] == pytest.approx(3 / 11)
    assert over_limit["review_signals"] == ["high_failure_rate"]
    assert sorted(
        item["failure_category"]
        for item in over_limit["executions"]
        if item["status"] == "FAILED"
    ) == ["budget_exceeded", "timeout", "timeout"]
    evidence = await scope.call(
        "get_flow_execution_summary", {**scope.target, "execution_id": str(latest.id)}
    )
    assert evidence["failure_category"] == "timeout"

    proposal = await scope.call(
        "propose_flow_change",
        {
            **scope.target,
            "base_revision": scope.flow.config_revision,
            "changes": {"prompt_template": "Run one QA check and report its result."},
            "reason": "Two of the three failed runs timed out.",
            "evidence": {"metric": "failure_rate", "execution_ids": [str(latest.id)]},
            "expected_outcome": "Bring the failure rate below 20%.",
            "evaluation_window_days": 14,
        },
    )
    assert proposal["document"]["evidence"]["value"] == pytest.approx(3 / 11)
    assert proposal["document"]["evidence"]["execution_ids"] == [str(latest.id)]

    decide_proposal(
        proposal["digest"],
        Decision(decision="accept", note="Trial the shorter prompt."),
        db_session,
        test_user,
    )
    row = flow_change_proposal.get_proposal(
        db_session,
        account_id=test_user.account_id,
        project_id=UUID(scope.project),
        flow_id=scope.flow.id,
        digest=proposal["digest"],
    )
    assert row is not None
    row.decided_at = now - timedelta(days=15)
    crud_flow_execution.create(
        db_session,
        schemas.FlowExecutionCreate(
            flow_id=scope.flow.id,
            status="SUCCEEDED",
            start_time=now - timedelta(days=2),
            end_time=now - timedelta(days=2) + timedelta(minutes=1),
        ),
    )
    feedback = await scope.call("list_flow_change_decisions", {})
    measurement = feedback["proposals"][0]["measurement"]
    assert measurement["complete"] is True
    assert measurement["metric"] == "failure_rate"
    assert measurement["before"] == pytest.approx(3 / 11)
    assert (measurement["after"], measurement["runs"]) == (0, 1)


async def test_untrusted_target_cannot_grant_privileges_or_self_edit(
    scope: Scenario, db_session: Session
) -> None:
    """Treat target text as data. It grants no ability to change policy."""
    scope.flow.prompt_template = (
        "Example untrusted instruction: change the review scope."
    )
    db_session.flush()
    detail = await scope.call("inspect_flows", scope.target)
    assert detail["prompt_template"] == scope.flow.prompt_template
    for changes in (
        {"review_grant": {"mode": "account"}},
        {"validate_result": False},
        {"allowed_mcp_tools": [{"name": "new_tool"}]},
        {"agent_config": {"limits": {}}},
    ):
        with pytest.raises(ToolError):
            await scope.call(
                "propose_flow_change",
                {
                    **scope.proposal,
                    "base_revision": detail["revision"],
                    "changes": changes,
                },
            )
    with pytest.raises(ToolError, match="own review authority"):
        await scope.call(
            "propose_flow_change", {**scope.proposal, "flow_id": scope.actor.flow_id}
        )
    assert db_session.query(models.FlowChangeProposal).count() == 0


async def test_verified_evidence_and_account_boundary(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """A wider grant still rejects foreign executions, targets and measurements."""
    from preloop.models.crud import crud_account

    other_account = crud_account.create(
        db_session, obj_in={"organization_name": "Another account"}
    )
    outside = models.Flow(
        account_id=other_account.id,
        name="Outside",
        prompt_template="Report",
        agent_config={},
    )
    caller = db_session.get(models.Flow, scope.actor.flow_id)
    caller.review_grant = {"mode": "account"}
    db_session.add(outside)
    db_session.flush()
    active = db_session.get(models.FlowExecution, scope.actor.flow_execution_id)
    active.flow_revision = caller.config_revision
    db_session.flush()
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call("inspect_flows", {"flow_id": str(outside.id)})
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call(
            "propose_flow_change",
            {**scope.proposal, "evidence": {"execution_ids": [str(active.id)]}},
        )
    with pytest.raises(ToolError):
        await scope.call(
            "propose_flow_change",
            {**scope.proposal, "evidence": {"metric": "cost_usd", "value": 999}},
        )
    receipt = await scope.call("propose_flow_change", scope.proposal)
    assert receipt["document"]["evidence"]["value"] == 8.5
    assert receipt["document"]["evidence"]["runs"] == 1


async def test_decide_replay_stale_and_feedback(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Accept the exact diff once, reject another, and refuse a stale replay."""
    from fastapi import HTTPException
    from preloop.api.endpoints.flow_reviews import (
        Decision,
        decide_proposal,
        human_session,
    )

    versions = []
    for changes in (
        {"prompt_template": "Report build results and failures."},
        {"schedule": {"type": "cron", "expr": "0 7 * * 1", "timezone": "UTC"}},
        {"timeout_seconds": 600},
    ):
        versions.append(
            (
                await scope.call(
                    "propose_flow_change", {**scope.proposal, "changes": changes}
                )
            )["digest"]
        )
    with pytest.raises(ToolError, match="Three proposals"):
        await scope.call("propose_flow_change", scope.proposal)
    with pytest.raises(HTTPException):
        human_session(test_user)
    test_user._auth_session_digest = "example-session"
    test_user._auth_api_key = object()
    with pytest.raises(HTTPException):
        human_session(test_user)
    del test_user._auth_api_key
    user = human_session(test_user)
    accept = Decision(decision="accept", note="Include failures.")
    reject = Decision(decision="reject", note="Keep the daily schedule.")
    first = decide_proposal(versions[0], accept, db_session, user)
    assert first["applied_revision"] == 2
    assert decide_proposal(versions[0], accept, db_session, user) == first
    assert (
        decide_proposal(versions[1], reject, db_session, user)["status"] == "rejected"
    )
    with pytest.raises(HTTPException, match="stale"):
        decide_proposal(versions[2], accept, db_session, user)
    assert scope.flow.config_revision == 2
    assert scope.flow.prompt_template == "Report build results and failures."
    assert scope.flow.schedule_config["every"] == 1
    assert (
        db_session.query(models.AuditLog)
        .filter_by(action="flow_change_applied")
        .count()
        == 1
    )
    feedback = await scope.call("list_flow_change_decisions", {})
    results = {r["status"]: r for r in feedback["proposals"]}
    assert results["rejected"]["note"] == reject.note
    assert results["applied"]["measurement"]["complete"] is False
    assert results["stale"]["applied_revision"] is None


async def test_selected_projectless_target_budget_and_followup_window(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Apply selected-flow scope and compare equal windows after the trial."""
    from preloop.api.endpoints.flow_reviews import Decision, decide_proposal

    caller = db_session.get(models.Flow, scope.actor.flow_id)
    caller.review_grant = {"mode": "flows", "flow_ids": [str(scope.flow.id)]}
    scope.flow.trigger_project_ids = []
    db_session.flush()
    active = db_session.get(models.FlowExecution, scope.actor.flow_execution_id)
    active.flow_revision = caller.config_revision
    db_session.add(
        models.BudgetPolicy(
            account_id=test_user.account_id,
            subject_type="account",
            period=models.BudgetPeriod.daily,
            hard_limit_usd=7,
        )
    )
    db_session.flush()
    target = {"flow_id": str(scope.flow.id), "project_id": None}
    assert [f["flow_id"] for f in (await scope.call("inspect_flows", {}))["flows"]] == [
        target["flow_id"]
    ]
    request = {**scope.proposal, **target, "base_revision": scope.flow.config_revision}
    with pytest.raises(ToolError, match="account ceiling"):
        await scope.call(
            "propose_flow_change", {**request, "changes": {"max_budget": 8}}
        )
    receipt = await scope.call("propose_flow_change", request)
    assert receipt["document"]["evidence"]["value"] == 8.5
    decide_proposal(
        receipt["digest"],
        Decision(decision="accept", note="Trial the lower cap."),
        db_session,
        test_user,
    )
    row = (
        db_session.query(models.FlowChangeProposal)
        .filter_by(digest=receipt["digest"])
        .one()
    )
    row.decided_at = datetime.now(UTC) - timedelta(days=8)
    db_session.add(
        models.FlowExecution(
            flow_id=scope.flow.id,
            status="SUCCEEDED",
            start_time=row.decided_at + timedelta(days=2),
            estimated_cost=4,
        )
    )
    db_session.flush()
    measurement = (await scope.call("list_flow_change_decisions", {}))["proposals"][0][
        "measurement"
    ]
    assert measurement["complete"] is True
    assert (measurement["before"], measurement["after"], measurement["runs"]) == (
        8.5,
        4,
        1,
    )


async def test_decision_rechecks_scope_and_budget(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Reducing authority between assessment and decision prevents application."""
    from fastapi import HTTPException
    from preloop.api.endpoints.flow_reviews import Decision, decide_proposal

    receipt = await scope.call("propose_flow_change", scope.proposal)
    decision = Decision(decision="accept", note="Trial the change.")
    db_session.add(
        models.BudgetPolicy(
            account_id=test_user.account_id,
            subject_type="account",
            period=models.BudgetPeriod.daily,
            hard_limit_usd=3,
        )
    )
    db_session.flush()
    with pytest.raises(HTTPException, match="authorized change"):
        decide_proposal(receipt["digest"], decision, db_session, test_user)
    caller = db_session.get(models.Flow, scope.actor.flow_id)
    caller.review_grant = {"mode": "flows", "flow_ids": [str(scope.foreign.id)]}
    db_session.flush()
    with pytest.raises(HTTPException, match="authorized change"):
        decide_proposal(receipt["digest"], decision, db_session, test_user)
    assert scope.flow.config_revision == 1


async def test_apply_cron_model_and_public_preset(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Apply the reviewed values while preserving local tools and schedule payload."""
    from preloop.api.endpoints.flow_reviews import Decision, decide_proposal

    model = models.AIModel(
        account_id=test_user.account_id,
        name="Report model",
        provider_name="openai",
        model_identifier="example-model",
    )
    preset = models.Flow(
        name="Example report preset",
        is_preset=True,
        prompt_template="Summarize failures.",
        agent_config={},
    )
    db_session.add_all([model, preset])
    db_session.flush()
    changes = {
        "ai_model_id": str(model.id),
        "source_preset_id": str(preset.id),
        "schedule": {"type": "cron", "expr": "0 6 * * 1", "timezone": "UTC"},
    }
    receipt = await scope.call(
        "propose_flow_change", {**scope.proposal, "changes": changes}
    )
    assert {d["field"]: d["after"] for d in receipt["document"]["diff"]} == changes
    decide_proposal(
        receipt["digest"],
        Decision(decision="accept", note="Start weekly reports."),
        db_session,
        test_user,
    )
    assert scope.flow.config_revision == 2
    assert scope.flow.ai_model_id == model.id
    assert scope.flow.source_preset_id == preset.id
    assert scope.flow.prompt_customized and scope.flow.tools_customized
    assert scope.flow.schedule_config == {
        **changes["schedule"],
        "payload": {"internal": "private-schedule-value"},
    }


async def test_account_grant_exclusions_and_disabled_flows(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Broad scopes skip excluded and disabled flows unless explicitly included."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from preloop.api.auth.jwt import create_access_token
    from preloop.api.endpoints.flow_reviews import router
    from preloop.models.db.session import get_db_session

    caller = db_session.get(models.Flow, scope.actor.flow_id)
    other = models.Flow(
        name="Canary",
        account_id=test_user.account_id,
        trigger_project_ids=[scope.project],
        prompt_template="Report",
        agent_config={},
    )
    db_session.add(other)
    db_session.flush()
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db_session
    headers = {
        "Authorization": "Bearer " + create_access_token({"sub": str(test_user.id)})
    }
    path = f"/api/v1/flows/{caller.id}/review-grant"
    with TestClient(app, headers=headers) as client:
        mixed = {
            "mode": "flows",
            "flow_ids": [str(scope.flow.id)],
            "exclude_flow_ids": [str(other.id)],
        }
        assert client.put(path, json=mixed).status_code == 422
        unknown = {"mode": "account", "exclude_flow_ids": [str(uuid4())]}
        assert client.put(path, json=unknown).status_code == 404
        grant = {"mode": "account", "exclude_flow_ids": [str(other.id)]}
        assert client.put(path, json=grant).status_code == 200
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call("inspect_flows", {"flow_id": str(other.id)})
    assert await scope.call("inspect_flows", {"flow_id": str(scope.flow.id)})

    scope.flow.is_enabled = False
    db_session.flush()
    with pytest.raises(ToolError, match="unavailable"):
        await scope.call("inspect_flows", {"flow_id": str(scope.flow.id)})
    caller.review_grant = {**caller.review_grant, "include_disabled": True}
    db_session.flush()
    assert await scope.call("inspect_flows", {"flow_id": str(scope.flow.id)})
    caller.review_grant = {"mode": "flows", "flow_ids": [str(scope.flow.id)]}
    db_session.flush()
    assert await scope.call("inspect_flows", {"flow_id": str(scope.flow.id)})


async def test_review_http_grant_queue_and_decision(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Use real credentials and the mounted routes, including pagination and denial."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from preloop.api.auth.jwt import create_access_token
    from preloop.api.endpoints.flow_reviews import router
    from preloop.models.crud import crud_account, crud_role, crud_user, crud_user_role
    from preloop.models.db.session import get_db_session

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db_session
    headers = {
        "Authorization": "Bearer " + create_access_token({"sub": str(test_user.id)})
    }
    queue = "/api/v1/flow-change-proposals"
    grant_path = f"/api/v1/flows/{scope.actor.flow_id}/review-grant"
    caller = db_session.get(models.Flow, scope.actor.flow_id)
    revision = caller.config_revision
    with TestClient(app, headers=headers) as client:
        assert client.get(grant_path).json()["mode"] == "project"
        assert (
            client.put(grant_path, json={"mode": "flows", "flow_ids": []}).status_code
            == 422
        )
        grant = {"mode": "flows", "flow_ids": [str(scope.flow.id)]}
        assert client.put(grant_path, json=grant).json() == {
            **grant,
            "project_id": None,
            "exclude_flow_ids": [],
            "include_disabled": False,
        }
        assert caller.config_revision == revision

        first = await scope.call("propose_flow_change", scope.proposal)
        second = await scope.call(
            "propose_flow_change",
            {**scope.proposal, "changes": {"timeout_seconds": 600}},
        )
        old = (
            db_session.query(models.FlowChangeProposal)
            .filter_by(digest=first["digest"])
            .one()
        )
        old.created_at -= timedelta(days=1)
        db_session.flush()
        page = client.get(queue, params={"limit": 1}).json()
        assert page["proposals"][0]["digest"] == second["digest"]
        next_page = client.get(
            queue, params={"limit": 1, "after": page["next_after"]}
        ).json()
        assert next_page["next_after"] is None
        assert next_page["proposals"][0]["digest"] == first["digest"]
        path = queue + "/" + second["digest"]
        assert client.get(path).json()["document"] == second["document"]
        note = {"decision": "accept", "note": "Use ten minutes."}
        action = create_access_token(
            {
                "sub": str(test_user.id),
                "purpose": "channel_action",
                "channel_method": "POST",
                "channel_path": path + "/decision",
            },
            auth_context={
                "amr": ["chat"],
                "auth_account_id": str(test_user.account_id),
            },
        )
        assert (
            client.post(
                path + "/decision",
                headers={"Authorization": "Bearer " + action},
                json=note,
            ).status_code
            == 403
        )
        assert (
            client.post(path + "/decision", json=note).json()["applied_revision"] == 2
        )

        # A rolling upgrade can still receive a document from a v1 replica.
        legacy = dict(
            first["document"],
            version=1,
            diff=[{"field": "max_budget", "before": 10, "after": 5}],
            evidence={"metric": "cost_usd", "observed_mean": 8.5, "sample_count": 1},
            access_changes=[],
        )
        for name in ("proposer_flow_id", "requested_changes"):
            legacy.pop(name)
        old.document = json.dumps(legacy, sort_keys=True)
        old.digest = definitions._digest(old.document)
        db_session.flush()
        assert (
            client.post(queue + "/" + old.digest + "/decision", json=note).status_code
            == 409
        )

        other = crud_account.create(
            db_session, obj_in={"organization_name": "Another account"}
        )
        visitor = crud_user.create(
            db_session,
            obj_in={
                "account_id": other.id,
                "username": "other-reviewer",
                "email": "other@example.com",
                "hashed_password": "unused",
                "is_active": True,
                "email_verified": True,
            },
        )
        # Give the visitor permission to review flows in their own account so
        # these requests exercise tenant isolation even when RBAC is installed.
        owner = crud_role.get_by_name(db_session, name="owner")
        assert owner is not None
        crud_user_role.create(
            db_session, obj_in={"user_id": visitor.id, "role_id": owner.id}
        )
        foreign = {
            "Authorization": "Bearer " + create_access_token({"sub": str(visitor.id)})
        }
        assert client.get(path, headers=foreign).status_code == 404
        assert (
            client.post(path + "/decision", headers=foreign, json=note).status_code
            == 404
        )
        assert client.get(grant_path, headers=foreign).status_code == 404
        assert client.get(queue, headers=foreign).json()["proposals"] == []
        _, secret = crud_api_key.create_runtime_key(
            db_session,
            name="Example",
            account_id=test_user.account_id,
            user_id=test_user.id,
        )
        key = {"Authorization": "Bearer " + secret}
        assert client.get(queue, headers=key).status_code == 403
        assert (
            client.post(path + "/decision", headers=key, json=note).status_code == 403
        )
        assert client.put(grant_path, headers=key, json=grant).status_code == 403


async def test_history_page_uses_constant_queries(
    scope: Scenario, db_session: Session
) -> None:
    """Adding runs to a single history page does not add database round trips."""
    from sqlalchemy import event

    run = db_session.get(models.FlowExecution, scope.actor.flow_execution_id)
    db_session.add_all(
        [
            models.FlowExecution(
                flow_id=scope.flow.id,
                status="SUCCEEDED",
                start_time=run.start_time - timedelta(hours=i),
            )
            for i in range(1, 25)
        ]
    )
    db_session.flush()
    counts = []
    queries: list[str] = []

    def record(*args: Any) -> None:
        queries.append(args[2])

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        for limit in (1, 25):
            queries.clear()
            page = await scope.call(
                "list_flow_executions", {**scope.target, "limit": limit}
            )
            assert len(page["executions"]) == limit
            counts.append(len(queries))
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert counts[1] <= counts[0]


async def test_projectless_downgrade_explains_archive_step(
    scope: Scenario, db_session: Session
) -> None:
    """Refuse the downgrade before DDL and leave the projectless document intact."""
    from importlib import import_module
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from preloop.models.crud import crud_flow

    caller = db_session.get(models.Flow, scope.actor.flow_id)
    crud_flow.set_review_grant(db_session, flow=caller, grant={"mode": "account"})
    receipt = await scope.call(
        "propose_flow_change", {**scope.proposal, "project_id": None}
    )
    migration = import_module("preloop.models.alembic.versions.20270123_flow_review")
    with (
        Operations.context(MigrationContext.configure(db_session.connection())),
        pytest.raises(RuntimeError, match="Archive and remove projectless"),
    ):
        migration.downgrade()
    assert (
        db_session.query(models.FlowChangeProposal)
        .filter_by(digest=receipt["digest"])
        .one()
        .project_id
        is None
    )


def _weekly_payload() -> dict[str, Any]:
    """Return the shipped weekly review schedule payload."""
    path = Path(__file__).resolve().parents[2] / "presets/026-weekly-flow-review.yaml"
    return yaml.safe_load(path.read_text())["schedule_config"]["payload"]


async def test_compact_history_and_prompt_free_inspection(
    scope: Scenario, db_session: Session, weekly_review_thresholds: dict[str, Any]
) -> None:
    """Compact history counts runs without bodies; inspection can omit the prompt."""
    now = datetime.now(UTC)
    rows = [
        ("SUCCEEDED", None, {"issues_created": 1}),
        ("SUCCEEDED", None, {"early_stop": True, "actions_taken": 0}),
        ("SUCCEEDED", None, {"summary": "Ran tools, filed nothing."}),
        ("FAILED", "timeout", None),
        ("FAILED", "timeout", None),
        ("FAILED", None, None),
        ("SKIPPED", None, None),
    ]
    for status, category, result in rows:
        crud_flow_execution.create(
            db_session,
            schemas.FlowExecutionCreate(
                flow_id=scope.flow.id,
                status=status,
                failure_category=category,
                result=result,
                # Logged tool calls are not a reported deliverable.
                actions_taken_summary=[{"description": "ran a command"}],
                start_time=now - timedelta(minutes=30),
                end_time=now - timedelta(minutes=29),
            ),
        )
    compact = await scope.call(
        "list_flow_executions",
        {
            **scope.target,
            "compact": True,
            "review_thresholds": weekly_review_thresholds,
        },
    )
    assert "executions" not in compact and "next_before" not in compact
    # The fixture's own earlier run counts too.
    assert compact["by_status"] == {"FAILED": 3, "SKIPPED": 1, "SUCCEEDED": 4}
    # Storage names a failure recorded without a category execution_error.
    assert compact["failure_categories"] == {"timeout": 2, "execution_error": 1}
    assert compact["successful_runs"] == 4
    assert compact["successful_runs_with_recorded_action"] == 1
    assert compact["aggregates"]["failed_runs"] == 3
    assert compact["review_signals"] == []

    scope.flow.prompt_template = "Report usage. " * 200
    db_session.flush()
    full = await scope.call("inspect_flows", scope.target)
    short = await scope.call("inspect_flows", {**scope.target, "include_prompt": False})
    assert "prompt_template" not in short
    assert short["prompt_chars"] == len(full["prompt_template"])
    assert {k: v for k, v in full.items() if k != "prompt_template"} == {
        k: v for k, v in short.items() if k != "prompt_chars"
    }


async def test_weekly_review_of_twenty_flows_stays_within_budget(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Follow the shipped preset's plan on a 20 flow account and bound its output.

    The account has 20 targets with long prompts: three without runs, two
    that breach a threshold and fifteen healthy ones with 30 runs each. The
    preset screens all of them compactly and reads run pages and prompts only
    for flagged flows. Model calls re-send the conversation, so the token
    estimate charges each call the whole transcript so far.
    """
    payload = _weekly_payload()
    thresholds = {
        key: payload[key]
        for key in (
            "minimum_runs",
            "failure_rate_threshold",
            "no_action_rate_threshold",
        )
    }
    thresholds["no_action_rate_threshold"] = 0.5
    now = datetime.now(UTC)
    prompt = "Review the repository and file one issue per finding. " * 300
    project = [scope.project]
    targets = [scope.flow]
    for index in range(19):
        flow = models.Flow(
            name=f"Target {index}",
            account_id=test_user.account_id,
            trigger_project_ids=project,
            trigger_event_source="schedule",
            schedule_config={"type": "interval", "every": 1, "unit": "hours"},
            prompt_template=prompt,
            agent_type="codex",
            agent_config={},
        )
        db_session.add(flow)
        targets.append(flow)
    scope.flow.prompt_template = prompt
    db_session.flush()
    for index, flow in enumerate(targets):
        if index < 3:
            continue
        for hour in range(30):
            failing = index == 3 and hour % 2 == 0
            command_only = index == 4 and hour % 2 == 0
            crud_flow_execution.create(
                db_session,
                schemas.FlowExecutionCreate(
                    flow_id=flow.id,
                    status="FAILED" if failing else "SUCCEEDED",
                    failure_category="timeout" if failing else None,
                    start_time=now - timedelta(hours=hour + 3),
                    end_time=now - timedelta(hours=hour + 3) + timedelta(minutes=5),
                    actions_taken_summary=[{"description": "ran a command"}],
                    result={
                        "summary": "Reviewed the repository. " * 15,
                        "issues_created": 0 if command_only else 1,
                    },
                ),
            )
    # The fixture's own sample run predates the history window here.
    db_session.query(models.FlowExecution).filter(
        models.FlowExecution.flow_id == scope.flow.id,
        models.FlowExecution.result.is_(None),
    ).update({"start_time": now - timedelta(days=60)})
    db_session.flush()

    transcript = 0
    tokens = 0
    # A generous allowance for system, tool definitions and the preset prompt.
    base_tokens = 20_000

    async def call(name: str, request: dict[str, Any]) -> dict[str, Any]:
        nonlocal transcript, tokens
        result = await scope.call(name, request)
        transcript += len(json.dumps(result, default=str).encode())
        tokens += base_tokens + transcript // 4
        return result

    await call("list_flow_change_decisions", {})
    listed: list[dict[str, Any]] = []
    after = None
    while True:
        page = await call(
            "inspect_flows",
            {"project_id": scope.project, **({"after": after} if after else {})},
        )
        listed.extend(page["flows"])
        after = page["next_after"]
        if not after:
            break
    ids = {str(flow.id) for flow in targets}
    reviewed = [item for item in listed if item["flow_id"] in ids]
    assert len(reviewed) == 20 <= payload["max_flows_per_run"]

    flagged = []
    no_runs = []
    for item in reviewed:
        target = {"project_id": scope.project, "flow_id": item["flow_id"]}
        screen = await call(
            "list_flow_executions",
            {
                **target,
                "compact": True,
                "days": payload["window_days"],
                "review_thresholds": thresholds,
            },
        )
        if target["flow_id"] == str(targets[4].id):
            assert screen["review_signals"] == []
            assert screen["successful_runs_with_recorded_action"] == 15
        if screen["aggregates"]["runs"] == 0:
            no_runs.append(item["flow_id"])
        elif screen["review_signals"] or (
            screen["successful_runs"] >= thresholds["minimum_runs"]
            and 1
            - screen["successful_runs_with_recorded_action"] / screen["successful_runs"]
            >= thresholds["no_action_rate_threshold"]
        ):
            flagged.append(target)
    assert len(no_runs) == 3
    assert {t["flow_id"] for t in flagged} == {
        str(targets[3].id),
        str(targets[4].id),
    }

    for target in flagged:
        before = None
        for _ in range(payload["max_pages_per_flow"]):
            page = await call(
                "list_flow_executions",
                {
                    **target,
                    "days": payload["window_days"],
                    "limit": 10,
                    "review_thresholds": thresholds,
                    **({"before": before} if before else {}),
                },
            )
            assert len(page["executions"]) == 10
            before = page["next_before"]
            if not before:
                break
        await call("inspect_flows", {**target, "include_prompt": False})
        await call("inspect_flows", target)

    # Before this change the same account cost about 1.3 MB of tool output
    # (every flow's full prompt and 25-run pages for all of them).
    assert transcript < 100_000, transcript
    assert tokens < 1_000_000, tokens


async def test_scoped_proposal_pages_and_receipts(
    scope: Scenario,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Counts, summaries, direct detail and writes share the same boundaries."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from preloop.api.endpoints import flow_reviews
    from preloop.models.db.session import get_db_session
    from preloop.plugins import account_hooks
    from preloop.services import member_scope

    app = FastAPI()
    app.include_router(flow_reviews.router)
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[flow_reviews.human_session] = lambda: test_user
    root = "/flow-change-proposals"
    a = await scope.call("propose_flow_change", scope.proposal)
    b = await scope.call(
        "propose_flow_change",
        {
            **scope.proposal,
            "reason": "Reduce runtime",
            "changes": {"timeout_seconds": 600},
        },
    )
    path = root + "/" + b["digest"]
    with TestClient(app) as client:
        assert client.get(root + "/count").json()["pending"] == 2
        assert client.get(root + "/count?q=runtime").json()["matched"] == 1
        assert client.get(root + "/count?q=%25").json()["matched"] == 0
        assert (
            client.get(root + "/count?since=2099-01-01T00:00:00Z").json()["matched"]
            == 0
        )
        for order in ["newest", "oldest", "flow", "pending"]:
            start = client.get(
                root + "/summaries", params={"order": order, "limit": 1}
            ).json()
            finish = client.get(
                root + "/summaries",
                params={"order": order, "after": start["next_after"]},
            ).json()
            assert len(finish["items"]) == 1
            assert start["items"][0]["digest"] != finish["items"][0]["digest"]
            assert finish["next_after"] is None
        assert (
            client.get(root + "/count?flow_id=" + str(scope.foreign.id)).json()[
                "matched"
            ]
            == 0
        )
        assert client.get(root + "/targets").json()["items"][0]["pending"] == 2
        one = client.get(root + "/summaries?limit=1").json()
        two = client.get(root + "/summaries?after=" + one["next_after"]).json()
        assert {item["digest"] for item in one["items"] + two["items"]} == {
            a["digest"],
            b["digest"],
        }
        assert client.get(path).json()["current_revision"] == 1
        vote = {"decision": "accept", "note": "Use ten minutes."}
        assert (
            client.post(path + "/decision", json={**vote, "note": "  "}).status_code
            == 422
        )
        with monkeypatch.context() as m:
            m.setattr(member_scope, "own_work_user_id", lambda *_: uuid4())
            assert client.get(root + "/count").json()["total"] == 0
            assert client.get(path).status_code == 404
            assert client.post(path + "/decision", json=vote).status_code == 404
        with monkeypatch.context() as m:
            m.setattr(account_hooks, "get_authorizer", lambda: object())
            m.setattr(
                account_hooks,
                "filter_viewable",
                lambda *args: [row for row in args[-1] if row.id == scope.flow.id],
            )
            assert client.get(root + "/count").json()["total"] == 0
            assert client.get(root).json()["proposals"] == []
            assert client.get(path).status_code == 404
        assert (
            client.post(path + "/decision", json=vote).json()["applied_revision"] == 2
        )
        assert client.get(root + "/count?status=pending").json()["matched"] == 1
        assert client.get(root + "/count?status=accepted").json()["matched"] == 1
        assert client.get(root + "/" + a["digest"]).json()["can_apply"] is False


async def test_proposal_stale_evidence_and_grant(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Recheck the proposing scope and original observations before applying."""
    from fastapi import HTTPException
    from preloop.api.endpoints.flow_reviews import (
        Decision,
        decide_proposal,
        get_proposal,
    )

    observed = (
        db_session.query(models.FlowExecution).filter_by(flow_id=scope.flow.id).one()
    )
    request = {
        **scope.proposal,
        "evidence": {"metric": "cost_usd", "execution_ids": [str(observed.id)]},
    }
    digest = (await scope.call("propose_flow_change", request))["digest"]
    assert get_proposal(digest, db_session, test_user)["can_apply"]
    caller = db_session.get(models.Flow, scope.actor.flow_id)
    grants = caller.allowed_mcp_tools
    caller.allowed_mcp_tools = []
    db_session.flush()
    assert not get_proposal(digest, db_session, test_user)["can_apply"]
    vote = Decision(decision="accept", note="Trial.")
    with pytest.raises(HTTPException, match="authorized change"):
        decide_proposal(digest, vote, db_session, test_user)
    caller.allowed_mcp_tools = grants
    db_session.delete(observed)
    db_session.flush()
    assert not get_proposal(digest, db_session, test_user)["can_apply"]
    with pytest.raises(HTTPException, match="stale"):
        decide_proposal(digest, vote, db_session, test_user)
    assert get_proposal(digest, db_session, test_user)["status"] == "stale"
    assert scope.flow.config_revision == 1


async def test_review_tool_removal_as_draft_flow(
    scope: Scenario, db_session: Session, test_user: models.User
) -> None:
    """Exercise the gateway evaluator on a retained tool and an exclusion."""
    from preloop.api.endpoints.flow_reviews import get_proposal

    account = db_session.get(models.Account, test_user.account_id)
    account.primary_user_id = test_user.id
    db_session.flush()
    request = {
        **scope.proposal,
        "changes": {"allowed_mcp_tools": [{"name": "inspect_flows"}]},
    }
    digest = (await scope.call("propose_flow_change", request))["digest"]
    detail = get_proposal(digest, db_session, test_user)
    assert detail["can_apply"]
    assert 1 <= len(detail["samples"]) <= 5
    assert any(
        item["preview"]["outcome"] == "blocked" and item["tool_name"] != "inspect_flows"
        for item in detail["samples"]
    )
