"""A run resumed after an approval must not repeat what is already done."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.db.session import SyncApprovalSession
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
from preloop.services import approval_park, chain_replay, dynamic_fastmcp
from preloop.services.approval_attribution import attribution_from_user_context
from preloop.services.chain_replay import ApprovedCall, EarlierWork, PostedCall
from preloop.services.dynamic_fastmcp import _hash_arguments
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.fleet_work_refs import classify_tool_call
from preloop.services.initialize_mcp import initialize_mcp_with_tools
from preloop.services.policy_evaluator import PolicyDecision
from preloop.services.sensitive_data.reference import POLICY_HELD_ARGS_KEY
from tests.park_chain import make_flow
from tests.services.test_parked_approval_replay import _caller

PR = "https://bitbucket.org/example/api/pull-requests/7"
VERDICT = {
    "pull_request": PR,
    "review_action": "approve",
    "review_body": "Looks good.",
}
REWORDED = {**VERDICT, "review_body": "Approved after a second look."}


def _decide(work: EarlierWork, tool: str, args: dict[str, Any], **values: Any) -> Any:
    return chain_replay.decide(
        work,
        tool_name=tool,
        server_name=values.get("server"),
        proxied=values.get("proxied", False),
        arguments=args,
        digest=_hash_arguments(args),
    )


def _approved(
    state: Any, args: dict[str, Any], tool: str = "update_pull_request", **values: Any
) -> EarlierWork:
    return EarlierWork(
        approvals=(
            ApprovedCall(str(uuid4()), tool, args, state, result={"ok": 1}, **values),
        )
    )


def _posted(
    tool: str, args: dict[str, Any], told: tuple[dict[str, Any], ...] = ()
) -> EarlierWork:
    work_ref = classify_tool_call(None, tool, args)
    assert work_ref is not None
    return EarlierWork(
        posts=(PostedCall(tool, _hash_arguments(args), work_ref),),
        told=frozenset(_hash_arguments(item) for item in told),
    )


# --- the comparison ----------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        VERDICT,
        REWORDED,
        {**VERDICT, "pull_request": "7"},
        {**VERDICT, "title": None, "draft": False},
    ],
)
def test_waiting_approved_verdict_is_run_instead_of_asked_again(
    args: dict[str, Any],
) -> None:
    decision = _decide(_approved("pending", VERDICT), "update_pull_request", args)
    assert decision.kind == "run"


@pytest.mark.parametrize("args", [VERDICT, REWORDED])
def test_verdict_that_already_ran_is_answered_every_time(args: dict[str, Any]) -> None:
    work = _approved("done", VERDICT)
    told = EarlierWork(work.approvals, told=frozenset({_hash_arguments(args)}))
    for case in (work, told):
        decision = _decide(case, "update_pull_request", args)
        assert (decision.kind, decision.result) == ("answer", {"ok": 1})


@pytest.mark.parametrize(
    "args",
    [
        {**VERDICT, "review_action": "request_changes"},
        {**VERDICT, "pull_request": PR.replace("/7", "/8")},
        {**VERDICT, "pull_request": PR.replace("api", "web")},
        {"pull_request": PR, "title": "New title"},
    ],
)
def test_a_different_action_or_object_is_a_new_call(args: dict[str, Any]) -> None:
    for state in ("pending", "done"):
        assert _decide(_approved(state, VERDICT), "update_pull_request", args) is None


def test_failed_approved_call_can_be_requested_again() -> None:
    assert _decide(_approved("failed", VERDICT), "update_pull_request", VERDICT) is None


def test_proxied_call_matches_only_its_exact_arguments() -> None:
    work = _approved("pending", {"env": "test"}, tool="deploy", proxied=True)
    assert _decide(work, "deploy", {"env": "test"}, proxied=True).kind == "run"
    assert _decide(work, "deploy", {"env": "other"}, proxied=True) is None
    # A builtin and a proxied tool can share a name.
    assert _decide(work, "deploy", {"env": "test"}, proxied=False) is None


def test_other_approved_call_is_answered_once_then_is_new() -> None:
    args = {"env": "test"}
    work = _approved("done", args, tool="deploy", proxied=True)
    assert _decide(work, "deploy", args, proxied=True).kind == "answer"
    told = EarlierWork(work.approvals, told=frozenset({_hash_arguments(args)}))
    assert _decide(told, "deploy", args, proxied=True) is None


def test_posted_verdict_and_identical_comment_are_never_sent_again() -> None:
    work = _posted("update_pull_request", VERDICT, told=(REWORDED,))
    assert _decide(work, "update_pull_request", REWORDED).kind == "refuse"
    comment = {"target": PR, "comment": "Summary"}
    work = _posted("add_comment", comment, told=(comment,))
    assert _decide(work, "add_comment", comment).kind == "refuse"


def test_new_comment_on_the_same_target_needs_a_second_call() -> None:
    first = {"target": PR, "comment": "Started"}
    second = {"target": PR, "comment": "Finished: two findings"}
    assert _decide(_posted("add_comment", first), "add_comment", second).kind == (
        "refuse"
    )
    assert (
        _decide(_posted("add_comment", first, (second,)), "add_comment", second) is None
    )
    elsewhere = {"target": PR.replace("/7", "/8"), "comment": "Started"}
    assert _decide(_posted("add_comment", first), "add_comment", elsewhere) is None


def test_reads_are_never_compared() -> None:
    work = _posted("update_pull_request", VERDICT)
    assert _decide(work, "get_pull_request", {"pull_request": PR}) is None


# --- through the server ------------------------------------------------------


class Review:
    """One review whose verdict is held by an approval rule."""

    def __init__(self, db: Session, user: models.User) -> None:
        self.db, self.user = db, user
        self.flow = make_flow(
            db,
            user.account_id,
            allowed_mcp_tools=[
                {"tool_name": "update_pull_request"},
                {"tool_name": "add_comment"},
            ],
        )
        self.workflow = crud.crud_approval_workflow.create(
            db,
            account_id=str(user.account_id),
            obj_in={"name": "Review", "approval_type": "standard"},
        )
        self.config = crud.crud_tool_configuration.create(
            db,
            config_in=ToolConfigurationCreate(
                account_id=str(user.account_id),
                tool_source="builtin",
                tool_name="update_pull_request",
            ),
        )
        self.run = crud.crud_flow_execution.create(
            db, obj_in=FlowExecutionCreate(flow_id=self.flow.id, status="RUNNING")
        )
        self.caller = self._context()
        self.asked: list[dict[str, Any]] = []
        self.sent = AsyncMock(
            return_value=SimpleNamespace(model_dump_json=lambda: '{"posted": true}')
        )
        self.policy: tuple[Any, ...] = ("require_approval", self.workflow.id, "verdict")

    def _context(self) -> UserContext:
        caller = _caller(self.db, self.user, self.flow, UUID(str(self.run.id)))
        caller.has_tracker, caller.tracker_types = True, ["github"]
        if caller.runtime_session_id is None:
            session = models.RuntimeSession(
                account_id=self.user.account_id,
                session_source_type="flow_execution",
                session_source_id=str(self.run.id),
                started_at=datetime.now(UTC),
            )
            self.db.add(session)
            self.db.commit()
            caller.runtime_session_id = str(session.id)
        return caller

    async def hold(self, **kwargs: Any) -> tuple[bool, str]:
        """Stand in for the approval helper: record who would be asked."""
        if dynamic_fastmcp._bypass_approval_var.get(False):
            return True, ""
        self.asked.append(kwargs["arguments"])
        return False, "waiting for a person"

    async def call(self, tool: str, args: dict[str, Any]) -> Any:
        return await self.server.call_tool(tool, dict(args))

    async def approve_and_resume(self, args: dict[str, Any]) -> models.ApprovalRequest:
        """Park this run on ``args``, approve it and continue as a new run."""
        source = attribution_from_user_context(self.caller)
        request = crud.crud_approval_request.create(
            self.db,
            obj_in={
                "account_id": str(self.user.account_id),
                "approval_workflow_id": self.workflow.id,
                "tool_configuration_id": self.config.id,
                "tool_name": "update_pull_request",
                "tool_args": args,
                "execution_id": source.execution_id,
                "api_key_id": source.api_key_id,
                "rule_context": {"mcp_execution": "poll"},
            },
        )
        runs = crud.crud_flow_execution
        assert runs.request_park(
            self.db, execution_id=self.run.id, approval_request_id=request.id
        )
        assert runs.confirm_park(self.db, execution_id=self.run.id, compute_seconds=1)
        crud.crud_api_key.deactivate(self.db, key_id=source.api_key_id)
        crud.crud_approval_request.update(
            self.db,
            db_obj=request,
            obj_in={"status": "approved", "resolved_at": datetime.now(UTC)},
        )
        with (
            patch(
                "preloop.models.db.session.get_session_factory",
                return_value=lambda: nullcontext(self.db),
            ),
            patch(
                "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
                return_value=True,
            ),
            patch("preloop.services.flow_execution_dispatcher.dispatch_execute"),
            patch(
                "preloop.services.model_routing.prepare_execution_routing",
                side_effect=lambda db, flow, details, **kwargs: details,
            ),
        ):
            (resumed,) = await approval_park.resume_parked_executions(request.id)
        self.run = crud.crud_flow_execution.get(self.db, id=resumed)
        self.run.status = "RUNNING"
        self.db.commit()
        self.caller = self._context()
        return request

    def prompt(self) -> str:
        return str(self.run.trigger_event_details["_answers_prompt"])


@pytest_asyncio.fixture
async def review(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Review]:
    """A review run behind the real MCP server with its tracker calls stubbed."""
    review = Review(db_session, test_user)
    server = initialize_mcp_with_tools()
    review.server = server

    async def inline(operation: Any, *args: Any, **_: Any) -> Any:
        return operation()

    async def evaluate(db: Any, **_: Any) -> PolicyDecision:
        """Serve the initial call and the replay check on its own session."""
        return PolicyDecision(*review.policy)

    monkeypatch.setattr(db_session, "close", lambda: None)
    module = "preloop.services.dynamic_fastmcp"
    monkeypatch.setattr(f"{module}.get_db", lambda: iter([db_session]))
    monkeypatch.setattr(f"{module}.run_db_off_loop", inline)
    monkeypatch.setattr(server, "_get_current_user_context", lambda: review.caller)
    monkeypatch.setattr(
        "preloop.services.dynamic_fastmcp_http.get_current_user_context",
        lambda: review.caller,
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.evaluate_policy_async", evaluate
    )
    monkeypatch.setattr(
        "preloop.models.db.session.get_async_db_session",
        lambda: nullcontext(SyncApprovalSession(db_session)),
    )
    monkeypatch.setattr(
        "preloop.services.approval_service.enqueue_approval_audit", AsyncMock()
    )
    monkeypatch.setattr(
        "preloop.services.approval_service.ApprovalService._broadcast_approval_update",
        AsyncMock(),
    )
    # The audit writer uses its own thread, which cannot share this session.
    monkeypatch.setattr(
        "preloop.plugins.base.get_plugin_manager",
        lambda: MagicMock(get_service=lambda _name: None),
    )
    monkeypatch.setattr("preloop.services.initialize_mcp.require_approval", review.hold)
    monkeypatch.setattr("preloop.api.endpoints.mcp.update_pull_request", review.sent)
    yield review


def _text(result: Any) -> str:
    return "\n".join(block.text for block in result.content)


@pytest.mark.asyncio
async def test_restarted_review_posts_the_approved_verdict_once(review: Review) -> None:
    """The resumed run starts over and sends a new verdict."""
    await review.call("update_pull_request", VERDICT)
    assert len(review.asked) == 1
    await review.approve_and_resume(VERDICT)

    first = await review.call("update_pull_request", REWORDED)
    second = await review.call("update_pull_request", REWORDED)

    assert len(review.asked) == 1, "the approved verdict was asked for again"
    review.sent.assert_awaited_once()
    assert review.sent.await_args.kwargs["review_body"] == VERDICT["review_body"]
    assert not first.is_error and "once, with the approved arguments" in _text(first)
    assert not second.is_error and "already run" in _text(second)


@pytest.mark.asyncio
async def test_a_later_run_of_the_chain_still_knows_the_first_approval(
    review: Review,
) -> None:
    """A second park must not make the first approved call a new one."""
    request = await review.approve_and_resume(VERDICT)
    await review.approve_and_resume({"pull_request": PR, "title": "Clearer title"})
    result = await review.call("update_pull_request", REWORDED)
    assert not result.is_error, _text(result)
    assert review.asked == []
    review.sent.assert_awaited_once()
    review.db.refresh(request)
    assert request.tool_result is not None


@pytest.mark.asyncio
async def test_a_denied_tool_stays_denied(review: Review) -> None:
    await review.approve_and_resume(VERDICT)
    review.policy = ("deny", None, "no verdicts")
    result = await review.call("update_pull_request", VERDICT)
    assert result.is_error and "Access denied" in _text(result)
    review.sent.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_changed_route_prevents_replay(review: Review) -> None:
    """The original approval cannot satisfy a different required route."""
    await review.approve_and_resume(VERDICT)
    review.policy = ("require_approval", uuid4(), "another route")
    await review.call("update_pull_request", VERDICT)
    review.sent.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_different_verdict_still_asks(review: Review) -> None:
    await review.approve_and_resume(VERDICT)
    await review.call(
        "update_pull_request", {**VERDICT, "review_action": "request_changes"}
    )
    assert len(review.asked) == 1
    review.sent.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_first_run_is_not_compared(review: Review) -> None:
    review.policy = ("allow", None, None)
    with patch.object(chain_replay, "decide") as decide:
        await review.call("update_pull_request", VERDICT)
    decide.assert_not_called()


@pytest.mark.asyncio
async def test_verdict_posted_without_approval_is_not_posted_twice(
    review: Review,
) -> None:
    """Posts of the parked run are read back from its activity."""
    allow, held = ("allow", None, None), review.policy
    with patch(
        "preloop.services.initialize_mcp.require_approval",
        AsyncMock(return_value=(True, "")),
    ):
        review.policy = allow
        await review.call("update_pull_request", VERDICT)
        review.sent.assert_awaited_once()
        review.policy = held
        await review.approve_and_resume({"pull_request": PR, "title": "Clearer title"})
        review.policy = allow
        result = await review.call("update_pull_request", REWORDED)
    assert result.is_error and "already did this" in _text(result)
    review.sent.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_approval_without_stored_arguments_does_not_hide_the_others(
    review: Review,
) -> None:
    """A policy can keep the arguments of a held call out of the database."""
    await review.approve_and_resume(VERDICT)
    await review.approve_and_resume({POLICY_HELD_ARGS_KEY: True})
    assert json.dumps(VERDICT["review_body"]) not in review.prompt()
    assert "git rev-parse HEAD" in review.prompt()
    result = await review.call("update_pull_request", REWORDED)
    assert not result.is_error, _text(result)
    assert review.asked == []
    review.sent.assert_awaited_once()


@pytest.mark.asyncio
async def test_receipts_of_the_chain_belong_to_the_last_run(review: Review) -> None:
    first = review.run.id
    crud.crud_review_publication_receipt.record(
        review.db,
        account_id=review.user.account_id,
        execution_id=first,
        provider="bitbucket",
        repository="example/api",
        pull_request=7,
        review_action="approve",
    )
    await review.approve_and_resume(VERDICT)
    receipts = crud.crud_review_publication_receipt.list_for_execution(
        review.db, account_id=review.user.account_id, execution_id=review.run.id
    )
    assert [row.execution_id for row in receipts] == [first]


@pytest.mark.asyncio
async def test_resumed_run_is_told_what_was_done(review: Review) -> None:
    review.policy = ("allow", None, None)
    with patch(
        "preloop.services.initialize_mcp.require_approval",
        AsyncMock(return_value=(True, "")),
    ):
        await review.call(
            "update_pull_request", {**VERDICT, "review_action": "comment"}
        )
    request = await review.approve_and_resume(VERDICT)
    prompt = review.prompt()
    assert "Continue from where you stopped" not in prompt
    assert "session could not be restored" in prompt
    assert str(request.id) in prompt
    assert json.dumps(VERDICT["review_body"]) in prompt
    assert "update_pull_request commented on example/api#7" in prompt
    assert "git rev-parse HEAD" in prompt
    assert len(prompt) <= 8000
