"""A synthetic agent session, stored before and after ``gateway_call_body``."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_runtime_session_activity
from preloop.services.gateway_activity_body import slim_gateway_payload
from preloop.services.gateway_tool_activity import normalize_tool_activity
from preloop.services.model_gateway_events import ModelGatewayEventEmitter

PROMPT = "Fix the login page. " + "Keep the current design. " * 200
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": f"{name} a file",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
            },
        },
    }
    for name in ("read_file", "write_file")
]
SYSTEM = "You are a careful assistant."


def gateway_payload(
    usage_id: Any, request: dict[str, Any], response: dict[str, Any]
) -> dict[str, Any]:
    """Return the slim payload the emitter hands to the activity log."""
    emitter = ModelGatewayEventEmitter(None)  # type: ignore[arg-type]
    return slim_gateway_payload(
        {
            "api_usage_id": str(usage_id),
            "model_alias": "example/model",
            "endpoint_kind": "chat_completions",
            "outcome": "success",
            "status_code": 200,
            "prompt_tokens": 1000,
            "completion_tokens": 50,
            "total_tokens": 1050,
            "estimated_cost": 0.01,
            "capture_policy": {"content_capture_enabled": True},
            "tools": emitter._extract_structured_tools(request, response),
            "tool_activity": normalize_tool_activity(
                request_payload=request,
                response_payload=response,
                capture_content=True,
                redact_text=emitter._redact_for_tool_activity,
            ),
            "conversation_preview": emitter._build_conversation_preview(
                request_payload=request, response_payload=response
            ),
            "request": request,
            "response": response,
        },
        max_bytes=0,
    )


def conversation(
    calls: int, *, prompt: str = PROMPT
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Return request and response of each call of one prompt's tool loop."""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": prompt},
    ]
    result = []
    for index in range(calls):
        reply = {
            "role": "assistant",
            "content": f"Step {index}. " + "I read the next file. " * 150,
            "tool_calls": [
                {
                    "id": f"call_{index}",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": f"src/page_{index}.py"}),
                    },
                }
            ],
        }
        result.append(
            (
                {"model": "example", "tools": TOOLS, "messages": list(messages)},
                {"choices": [{"message": reply}]},
            )
        )
        messages += [
            reply,
            {
                "role": "tool",
                "tool_call_id": f"call_{index}",
                "content": f"page {index} " + "def view(): ... " * 300,
            },
        ]
    return result


def runtime_session(
    db: Session, account_id: Any, *, held: bool = False, started: Any = None
) -> models.RuntimeSession:
    """Add one agent session."""
    started = started or datetime.now(UTC) - timedelta(hours=1)
    session = models.RuntimeSession(
        account_id=account_id,
        session_source_type="custom",
        session_source_id=f"example-{uuid.uuid4().hex[:8]}",
        started_at=started,
        last_activity_at=started,
        legal_hold=held,
    )
    db.add(session)
    db.flush()
    return session


def flow_execution(
    db: Session, account_id: Any, *, held: bool = False
) -> models.FlowExecution:
    """Add one flow run."""
    flow = models.Flow(
        account_id=account_id,
        name=f"flow-{uuid.uuid4().hex[:8]}",
        prompt_template="Example",
        agent_config={},
    )
    db.add(flow)
    db.flush()
    execution = models.FlowExecution(
        flow_id=flow.id, legal_hold=held, status="SUCCEEDED"
    )
    db.add(execution)
    db.flush()
    return execution


def usage_row(db: Session, account_id: Any, **values: Any) -> models.ApiUsage:
    """Add the usage row of one gateway call."""
    usage = models.ApiUsage(
        account_id=account_id,
        endpoint="/openai/v1/chat/completions",
        method="POST",
        status_code=200,
        duration=0.1,
        action_type="model_gateway",
        meta_data={},
        **values,
    )
    db.add(usage)
    db.flush()
    return usage


def record_session(
    db: Session,
    session: models.RuntimeSession,
    calls: list[tuple[dict[str, Any], dict[str, Any]]],
    *,
    legacy: bool = False,
    start: datetime | None = None,
) -> list[models.RuntimeSessionActivity]:
    """Store calls as this release does, or as the release before it did."""
    start = start or datetime.now(UTC) - timedelta(minutes=30)
    rows = []
    for index, (request, response) in enumerate(calls):
        at = start + timedelta(minutes=index)
        usage = usage_row(
            db, session.account_id, runtime_session_id=session.id, timestamp=at
        )
        payload = gateway_payload(usage.id, request, response)
        if legacy:
            row = models.RuntimeSessionActivity(
                account_id=session.account_id,
                runtime_session_id=session.id,
                activity_type="model_gateway_call",
                status="success",
                metadata_=payload,
                timestamp=at,
            )
            db.add(row)
            db.flush()
        else:
            row = crud_runtime_session_activity.log_model_gateway_call(
                db,
                account_id=session.account_id,
                runtime_session_id=session.id,
                status="success",
                metadata=payload,
                timestamp=at,
                commit=False,
            )
            db.flush()
        rows.append(row)
    return rows
