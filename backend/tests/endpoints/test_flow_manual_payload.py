"""Regression coverage for manual trigger payloads and prompt rendering."""

import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from pytest_mock import MockerFixture

from preloop.api.endpoints import flows
from preloop.models import models
from preloop.services import flow_trigger_service
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.flow_precheck import PrecheckOutcome


async def render_prompt(
    db: MagicMock, flow: models.Flow, dispatch: AsyncMock, nats: AsyncMock
) -> str:
    """Render the prompt from the event handed to the mocked dispatcher."""
    event = dispatch.call_args.kwargs["event_data"]
    orchestrator = FlowExecutionOrchestrator(db, flow.id, event, nats.return_value)
    orchestrator.flow = flow
    return await orchestrator._resolve_prompt()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "template", "expected", "with_precheck"),
    [
        ({"lookback_days": 4}, "Analyze {{trigger_event.payload}}", None, False),
        (
            {"lookback_days": 4},
            "Analyze {{ trigger_event.payload.lookback_days | truncate }}",
            None,
            False,
        ),
        (
            {
                "source": "manual",
                "payload": {"lookback_days": 4},
                "ref": "release",
                "_runner": "workstation",
            },
            "Analyze {{trigger_event.payload}} for {{ref}} via {{trigger_event.source}}",
            '"lookback_days": 4',
            False,
        ),
        (
            {"lookback_days": 4},
            "Analyze {{trigger_event.lookback_days}} days for {{lookback_days}}",
            "Analyze 4 days for 4",
            False,
        ),
        (
            {"lookback_days": 4},
            "Analyze {{trigger_event.payload.precheck.decision}}",
            "Analyze run",
            True,
        ),
    ],
)
async def test_manual_trigger_payload_shape(
    mocker: MockerFixture,
    body: dict[str, Any],
    template: str,
    expected: str | None,
    with_precheck: bool,
) -> None:
    """Render the dispatched event locally, or reject it before any dispatch."""
    user = models.User(id=uuid.uuid4(), account_id=uuid.uuid4())
    flow = models.Flow(
        id=uuid.uuid4(),
        account_id=user.account_id,
        name="Analyze changes",
        trigger_event_source="manual",
        prompt_template=template,
    )
    db = MagicMock()
    mocker.patch.object(flows, "ensure_permission_in_oss")
    mocker.patch.object(flows.crud_flow, "get", return_value=flow)
    mocker.patch.object(flow_trigger_service.crud_flow, "get", return_value=flow)
    mocker.patch.object(flow_trigger_service, "flows_halted", return_value=False)
    mocker.patch.object(
        flow_trigger_service,
        "prepare_execution_routing",
        side_effect=lambda db, flow, details, **kwargs: details,
    )
    mocker.patch("preloop.services.runner_service.validate_runner_capabilities")
    mocker.patch(
        "preloop.services.issue_triage_controller.is_triage_flow", return_value=False
    )
    create = mocker.patch.object(flow_trigger_service.crud_flow_execution, "create")
    nats = mocker.patch.object(
        flow_trigger_service, "get_nats_client", new_callable=AsyncMock
    )
    dispatch = mocker.patch.object(
        flow_trigger_service.FlowTriggerService, "_start_flow_execution"
    )
    if with_precheck:
        mocker.patch(
            "preloop.services.flow_precheck.evaluate_precheck",
            return_value=PrecheckOutcome(
                action="run", summary="Proceed", document={"decision": "run"}
            ),
        )

    trigger = flows.trigger_flow_execution(
        db=db,
        flow_id=flow.id,
        current_user=user,
        trigger_event_data=body,
        if_match=None,
        skip_precheck=not with_precheck,
    )
    if expected is None:
        with pytest.raises(HTTPException) as raised:
            await trigger
            pytest.fail(
                f"Dispatched agent prompt: {await render_prompt(db, flow, dispatch, nats)}"
            )
        assert raised.value.status_code == 422
        assert '{"payload":{"lookback_days":4}}' in raised.value.detail
        create.assert_not_called()
        dispatch.assert_not_awaited()
    else:
        await trigger
        dispatch.assert_awaited_once()
        event = dispatch.call_args.kwargs["event_data"]
        assert {key: event[key] for key in body} == body
        prompt = await render_prompt(db, flow, dispatch, nats)
        assert "{{" not in prompt
        assert expected in prompt
