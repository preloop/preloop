# ruff: noqa: F811 - imported fixtures are test parameters
"""The account governor in the trigger service (#2542), against the database.

A fake reader (or the real GitHub reader over a mock transport) replaces the
tracker; dispatch, claim and runner lease are mocks that a held tick must
never reach.
"""

from __future__ import annotations

from typing import Any, Dict
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from preloop.models.crud import crud_flow_execution, crud_flow_governor_policy
from preloop.models.models import Account
from preloop.models.models.project import Project
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services import flow_precheck as engine
from preloop.services import flow_precheck_reader as reader_module
from preloop.services.flow_precheck_reader import GitHubPrecheckReader, PrecheckBudget
from preloop.services.flow_trigger_service import FlowTriggerService
from tests.services.test_flow_precheck_engine import (
    FakeReader,
    green_branch,
    red_branch,
)
from tests.services.test_flow_precheck_reader import Recorder
from tests.test_flow_precheck_trigger import (  # noqa: F401 - fixtures
    REPO,
    _assert_nothing_dispatched,
    account,
    downstream,
    executions,
    make_flow,
    project,
    reader,
)

pytestmark = pytest.mark.asyncio

MAIN_RED = {"id": "main_red", "type": "default_branch_ci", "state": "failing"}
OBEY = {"governor": "obey", "checks": []}
OBEY_MANUAL = {**OBEY, "applies_to": ["schedule", "manual"]}


def enable(db: Session, account: Account, *rules: Dict[str, Any]) -> None:
    crud_flow_governor_policy.replace(
        db,
        account_id=account.id,
        enabled=True,
        rules=list(rules),
        escalate_after_hours=6,
    )


def _passthrough_routing() -> Any:
    return patch(
        "preloop.services.flow_trigger_service.prepare_execution_routing",
        side_effect=lambda db, flow, details, **kw: details,
    )


class TestHeldTick:
    async def test_a_held_tick_records_a_skip_and_never_executes(
        self, db_session, account, project, reader, downstream
    ) -> None:
        reader["r"] = FakeReader(branch=red_branch())
        enable(db_session, account, MAIN_RED)
        flow = make_flow(db_session, account, project, OBEY)

        with patch(
            "preloop.services.flow_trigger_service.execute_flow",
            new_callable=AsyncMock,
            create=True,
        ) as execute:
            outcome = await FlowTriggerService(db_session).run_scheduled_tick(flow.id)

        assert outcome == "skipped_precheck"
        execute.assert_not_called()
        _assert_nothing_dispatched(downstream)
        [row] = executions(db_session, flow)
        assert row.status == "SKIPPED"
        document = row.trigger_event_details["payload"]["precheck"]
        assert document["reason"] == "held"
        assert document["governor"]["held_by"] == "main_red"
        assert document["governor"]["measured"] == "failing"
        assert row.model_output_summary.startswith("Held by main_red")
        assert not row.total_tokens and not row.estimated_cost

    async def test_the_next_tick_after_the_rule_clears_runs(
        self, db_session, account, project, reader, downstream
    ) -> None:
        reader["r"] = FakeReader(branch=red_branch())
        enable(db_session, account, MAIN_RED)
        flow = make_flow(db_session, account, project, OBEY)
        service = FlowTriggerService(db_session)

        await service.run_scheduled_tick(flow.id)
        await service.run_scheduled_tick(flow.id)
        [row] = executions(db_session, flow)
        assert row.trigger_event_details["payload"]["precheck"]["skip_count"] == 2

        reader["r"] = FakeReader(branch=green_branch())
        assert await service.run_scheduled_tick(flow.id) == "triggered"
        downstream.start.assert_awaited_once()
        document = downstream.start.await_args.kwargs["event_data"]["payload"][
            "precheck"
        ]
        assert document["decision"] == "run"
        assert document["governor_rules"]["main_red"]["matched"] is False

    async def test_an_exempt_flow_on_the_same_account_runs(
        self, db_session, account, project, reader, downstream
    ) -> None:
        reader["r"] = FakeReader(branch=red_branch())
        enable(db_session, account, MAIN_RED)
        flow = make_flow(
            db_session,
            account,
            project,
            {"checks": [{"id": "red", "type": "default_branch_ci"}]},
        )
        assert await FlowTriggerService(db_session).run_scheduled_tick(flow.id) == (
            "triggered"
        )
        assert (
            "governor_rules"
            not in (
                downstream.start.await_args.kwargs["event_data"]["payload"]["precheck"]
            )
        )

    async def test_a_disabled_policy_holds_nothing_and_reads_nothing(
        self, db_session, account, project, reader, downstream
    ) -> None:
        reader["r"] = FakeReader(branch=red_branch())
        crud_flow_governor_policy.replace(
            db_session,
            account_id=account.id,
            enabled=False,
            rules=[MAIN_RED],
            escalate_after_hours=6,
        )
        flow = make_flow(db_session, account, project, OBEY)
        assert await FlowTriggerService(db_session).run_scheduled_tick(flow.id) == (
            "triggered"
        )
        assert reader["r"].calls == []


class TestBypass:
    async def test_a_manual_hold_and_skip_precheck(
        self, db_session, account, project, reader, downstream
    ) -> None:
        reader["r"] = FakeReader(branch=red_branch())
        enable(db_session, account, MAIN_RED)
        flow = make_flow(db_session, account, project, OBEY_MANUAL)
        service = FlowTriggerService(db_session)
        with (
            _passthrough_routing(),
            patch("preloop.services.runner_service.validate_runner_capabilities"),
        ):
            held = await service.trigger_flow(flow.id, evaluate_precheck=True)
            assert held["status"] == "SKIPPED"
            assert held["precheck"]["reason"] == "held"
            reads = len(reader["r"].calls)

            # skip_precheck in the API means evaluate_precheck=False here.
            bypass = await service.trigger_flow(flow.id, evaluate_precheck=False)
        assert bypass["status"] == "PENDING"
        assert len(reader["r"].calls) == reads
        downstream.start.assert_awaited_once()

    async def test_delegated_children_and_batches_are_never_held(
        self, db_session, account, project, reader, downstream
    ) -> None:
        reader["r"] = FakeReader(branch=red_branch())
        enable(db_session, account, MAIN_RED)
        flow = make_flow(db_session, account, project, OBEY_MANUAL)
        service = FlowTriggerService(db_session)
        with (
            _passthrough_routing(),
            patch("preloop.services.runner_service.validate_runner_capabilities"),
        ):
            parent = crud_flow_execution.create(
                db_session,
                obj_in=FlowExecutionCreate(flow_id=flow.id, status="RUNNING"),
            )
            db_session.commit()
            for kwargs in (
                {
                    "parent_execution_id": parent.id,
                    "root_execution_id": parent.id,
                    "delegation_depth": 1,
                },
                {"batch_id": uuid4()},
            ):
                result = await service.trigger_flow(
                    flow.id, evaluate_precheck=True, **kwargs
                )
                assert result["status"] == "PENDING"
        assert reader["r"].calls == []
        assert downstream.start.await_count == 2


class TestSharedReads:
    async def test_two_governed_flows_share_one_set_of_reads(
        self,
        db_session: Session,
        account: Account,
        project: Project,
        downstream: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The real reader's cache: the second flow's rules cost no request."""
        reader_module.RESULT_CACHE.clear()
        reader_module.ETAG_CACHE.clear()

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == f"/repos/{REPO}":
                return httpx.Response(200, json={"default_branch": "main"})
            if path.endswith("/check-runs"):
                return httpx.Response(
                    200,
                    json={
                        "check_runs": [
                            {
                                "name": "tests",
                                "status": "completed",
                                "conclusion": "failure",
                            }
                        ]
                    },
                )
            if path.endswith("/status"):
                return httpx.Response(200, json={"sha": "abc", "statuses": []})
            if path.endswith("/required_status_checks"):
                return httpx.Response(404, json={})
            if path.endswith("/actions/runs"):
                return httpx.Response(200, json={"total_count": 0, "workflow_runs": []})
            if path.endswith("/commits/main"):
                return httpx.Response(200, json={"sha": "abc"})
            return httpx.Response(404, json={})

        recorder = Recorder(handler)

        async def factory(tracker: Any, budget: PrecheckBudget) -> Any:
            return GitHubPrecheckReader(
                token="test-token",
                tracker_id=str(tracker.id),
                budget=budget,
                transport=recorder.transport,
            )

        monkeypatch.setattr(engine, "build_reader", factory)
        enable(
            db_session,
            account,
            MAIN_RED,
            {"id": "ci_backlog", "type": "ci_queue", "max_queued": 20},
        )
        first = make_flow(db_session, account, project, OBEY)
        second = make_flow(db_session, account, project, OBEY)
        service = FlowTriggerService(db_session)

        assert await service.run_scheduled_tick(first.id) == "skipped_precheck"
        reads = len(recorder.requests)
        assert reads > 0
        assert await service.run_scheduled_tick(second.id) == "skipped_precheck"
        assert len(recorder.requests) == reads
        for flow in (first, second):
            [row] = executions(db_session, flow)
            assert row.trigger_event_details["payload"]["precheck"]["reason"] == (
                "held"
            )
        assert {r.method for r in recorder.requests} <= {"GET"}
