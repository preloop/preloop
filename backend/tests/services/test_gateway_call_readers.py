"""Every reader gets the same content for calls stored before and after."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_flow_execution,
    crud_gateway_call_body,
    crud_runtime_session_activity,
)
from preloop.services.context_analysis import (
    build_session_context_profile,
    load_session_gateway_events,
)
from preloop.services.gateway_activity_body import BODY_KEYS, payload_bytes
from preloop.services.gateway_call_body import PREVIEW_MAX_BYTES, last_user_excerpt
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.runtime_session_explorer import RuntimeSessionExplorerService

from tests.gateway_calls import (
    PROMPT,
    SYSTEM,
    TOOLS,
    conversation,
    flow_execution,
    gateway_payload,
    record_session,
    runtime_session,
    usage_row,
)

CALLS = 4
crud = crud_runtime_session_activity


@pytest.fixture
def sessions(db_session: Session, test_user: models.User) -> dict[str, Any]:
    """The same conversation, stored in the old form and in the new one."""
    result = {}
    for name in ("old", "new"):
        session = runtime_session(db_session, test_user.account_id)
        record_session(db_session, session, conversation(CALLS), legacy=name == "old")
        result[name] = session
    return result


def _same(payload: Any) -> Any:
    """Drop what identifies the row and where its preview window starts."""
    payload = copy.deepcopy(payload)
    payload.pop("api_usage_id", None)
    metadata = payload.get("conversation_preview", {}).get("metadata", {})
    for key in (
        "history_window_start",
        "history_window_elided_count",
        "last_user_position",
    ):
        metadata.pop(key, None)
    return payload


def _payloads(rows: Any) -> list[Any]:
    return [_same(row.metadata_) for row in rows]


def _scope(session: models.RuntimeSession) -> dict[str, Any]:
    return {"account_id": session.account_id, "runtime_session_id": session.id}


def test_row_keeps_facts_only(db_session: Session, sessions: dict[str, Any]) -> None:
    rows = db_session.query(models.RuntimeSessionActivity).filter_by(
        runtime_session_id=sessions["new"].id
    )
    for row in rows:
        assert not set(BODY_KEYS) & set(row.metadata_)
        assert row.metadata_["total_tokens"] == 1050
        assert (
            row.metadata_["body_ref"]["api_usage_id"] == row.metadata_["api_usage_id"]
        )
    bodies = db_session.query(models.GatewayCallBody).all()
    assert len(bodies) == CALLS
    assert all(payload_bytes(body.preview) <= PREVIEW_MAX_BYTES for body in bodies)
    # Tool definitions are the same on every call and stored once. The system
    # prompt of this wire shape is a message, sent as new only by the first.
    (context,) = db_session.query(models.GatewayRequestContext).all()
    assert context.body == {"tools": TOOLS}


def test_payload_readers_agree(db_session: Session, sessions: dict[str, Any]) -> None:
    def read(session: models.RuntimeSession) -> dict[str, Any]:
        now = datetime.now(UTC)
        first = (
            db_session.query(models.RuntimeSessionActivity)
            .filter_by(runtime_session_id=session.id)
            .order_by(models.RuntimeSessionActivity.timestamp.desc())
            .first()
        )
        rows, oversized, _, complete = (
            crud.list_bounded_model_gateway_call_payloads_for_session(
                db_session,
                **_scope(session),
                start_date=now - timedelta(days=1),
                end_date=now,
            )
        )
        assert complete and not oversized
        return {
            "full": _payloads(
                crud.list_full_model_gateway_call_payloads_for_session(
                    db_session, **_scope(session)
                )
            ),
            "bounded": _payloads(rows),
            "recent": [
                _same(payload)
                for payload in crud.list_recent_model_gateway_call_payloads_for_session(
                    db_session, **_scope(session)
                )
            ],
            "detail": _payloads(
                [
                    crud.get_model_gateway_call_for_session(
                        db_session, **_scope(session), activity_id=first.id
                    )
                ]
            ),
            "metadata_only": _payloads(
                crud.list_model_gateway_calls_for_session(
                    db_session, **_scope(session), metadata_only=True
                )
            ),
        }

    old, new = read(sessions["old"]), read(sessions["new"])

    assert new == old
    assert len(new["full"]) == CALLS
    last = new["detail"][0]
    # The prompt behind the call, although the first call stored it.
    assert last["conversation_preview"]["messages"][0]["text"] == PROMPT.strip()
    assert last["request"]["tools"] == TOOLS


def test_loader_reads_old_and_new_calls(
    db_session: Session, sessions: dict[str, Any]
) -> None:
    loaded = {}
    for name, session in sessions.items():
        usage_ids = db_session.query(models.ApiUsage.id).filter_by(
            runtime_session_id=session.id
        )
        loaded[name] = [
            _same(
                crud_gateway_call_body.load_gateway_call(
                    db_session, usage_id, account_id=session.account_id
                )
            )
            for (usage_id,) in usage_ids.order_by(models.ApiUsage.timestamp)
        ]
    assert loaded["new"] == loaded["old"]
    (usage_id,) = usage_ids.first()
    preview = crud_gateway_call_body.load_gateway_call(
        db_session, usage_id, ("preview",), account_id=session.account_id
    )
    assert "request" not in preview and preview["conversation_preview"]
    # Another account cannot read it by id.
    assert (
        crud_gateway_call_body.load_gateway_call(
            db_session, usage_id, account_id=_unknown_id()
        )
        is None
    )


def _unknown_id() -> Any:
    """Return an id that no row has."""
    import uuid

    return uuid.uuid4()


def test_analysis_and_titles_agree(
    db_session: Session, sessions: dict[str, Any], test_user: models.User
) -> None:
    """Context analysis, the interaction summary, titles and their EE callers."""
    account = db_session.get(models.Account, test_user.account_id)
    results = {}
    for name, session in sessions.items():
        now = datetime.now(UTC)
        rows, *_ = crud.list_bounded_model_gateway_call_payloads_for_session(
            db_session,
            **_scope(session),
            start_date=now - timedelta(days=1),
            end_date=now,
        )
        digest = load_session_gateway_events(
            db_session,
            account=account,
            runtime_session_id=str(session.id),
            activity_rows=rows,
        )
        events = load_session_gateway_events(
            db_session, account=account, runtime_session_id=str(session.id)
        )
        analysis = build_session_context_profile(
            db_session, account=account, runtime_session_id=str(session.id)
        ).model_dump(exclude={"session_id"})
        ids = {str(row.id): index for index, row in enumerate(rows)}
        results[name] = {
            "digest": [_same(event.payload) for event in digest],
            "events": [_same(event.payload) for event in events],
            "analysis": _renamed(analysis, ids),
            "messages": [
                RuntimeSessionExplorerService.extract_request_messages(row.metadata_)
                for row in rows
            ],
            "summaries": [
                RuntimeSessionExplorerService._local_interaction_summary(
                    event_id="event", payload=row.metadata_
                ).model_dump()
                for row in rows
            ],
            "titles": [
                OpenAIGatewayService._compact_gateway_event_payload(row.metadata_)
                for row in rows
            ],
        }
    assert results["new"] == results["old"]


def _renamed(value: Any, ids: dict[str, int]) -> Any:
    if isinstance(value, dict):
        return {key: _renamed(item, ids) for key, item in value.items()}
    if isinstance(value, list):
        if value and all(isinstance(item, str) and item in ids for item in value):
            return sorted(ids[item] for item in value)
        return [_renamed(item, ids) for item in value]
    return ids.get(value, value) if isinstance(value, str) else value


@pytest.mark.parametrize(
    "sources",
    [
        ["user"],
        ["system"],
        ["agent"],
        ["tool"],
        ["user", "tool"],
        ["user", "agent", "system", "developer", "tool"],
    ],
)
def test_optimization_review_selects_the_same_calls(
    db_session: Session, sessions: dict[str, Any], sources: list[str]
) -> None:
    results = {}
    for name, session in sessions.items():
        window = crud.optimization_window(
            db_session,
            **_scope(session),
            start_date=None,
            watermark=None,
            first=1,
            through=None,
            sources=sources,
            payloads=True,
        )
        results[name] = {
            "counts": {key: window[key] for key in ("requests", "turns", "too_large")},
            "rows": [(row.turn, _same(row.metadata_)) for row in window["rows"]],
        }
    assert results["new"] == results["old"]
    assert results["new"]["rows"]


def test_size_limits_count_the_stored_content(
    db_session: Session, sessions: dict[str, Any]
) -> None:
    """A byte budget stops at the same call whichever form is stored."""
    now = datetime.now(UTC)
    fetched = {}
    for name, session in sessions.items():
        rows, _, _, complete = (
            crud.list_bounded_model_gateway_call_payloads_for_session(
                db_session,
                **_scope(session),
                start_date=now - timedelta(days=1),
                end_date=now,
                max_payload_bytes=30_000,
            )
        )
        assert not complete
        fetched[name] = len(rows)
    assert 0 < fetched["new"] < CALLS


def test_turn_list_finds_the_typed_prompt(
    db_session: Session, test_user: models.User
) -> None:
    """Also when a long harness reminder pushed it out of the preview."""
    reminder = "<system-reminder>" + "rule " * 3000 + "</system-reminder>\n"
    found = {}
    for legacy in (True, False):
        session = runtime_session(db_session, test_user.account_id)
        record_session(
            db_session,
            session,
            conversation(2, prompt=reminder + "Fix the login page."),
            legacy=legacy,
        )
        found[legacy] = crud.opening_prompts(
            db_session,
            account_id=session.account_id,
            session_ids=[session.id],
            captured_since=None,
        ).get(session.id)
    assert found[False] == found[True] == "Fix the login page."


def test_session_pages(
    client: TestClient, db_session: Session, sessions: dict[str, Any]
) -> None:
    """The list is capped, the detail endpoint returns everything."""
    pages = {
        name: client.get(
            f"/api/v1/runtime-sessions/{session.id}/gateway-events?limit=10"
        ).json()["logs"]
        for name, session in sessions.items()
    }
    for old, new in zip(pages["old"], pages["new"], strict=True):
        payload = new["payload"]
        assert "body_ref" not in payload and "request" not in payload
        shown = payload["conversation_preview"]["messages"]
        full = old["payload"]["conversation_preview"]["messages"]
        for message in shown:
            (match,) = [m for m in full if m["position"] == message["position"]]
            assert message["text"][:200] == match["text"][:200]
            assert message["truncated"] or message["text"] == match["text"]
        assert [(t["kind"], t["call_id"], t["name"]) for t in payload["tools"]] == [
            (t["kind"], t["call_id"], t["name"]) for t in old["payload"]["tools"]
        ]
        details = [
            client.get(
                f"/api/v1/runtime-sessions/{sessions[name].id}"
                f"/gateway-events/{event['id']}"
            ).json()["payload"]
            for name, event in (("old", old), ("new", new))
        ]
        assert _same(details[1]) == _same(details[0])
    newest = pages["new"][0]["payload"]
    assert all(
        message["role"] != "user"
        for message in newest["conversation_preview"]["messages"]
    )
    assert last_user_excerpt(newest).startswith("Fix the login page.")
    assert newest["conversation_preview"]["metadata"]["last_user_position"] == 1


def test_flow_run_reads(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A run's gateway events and logs, for both stored forms."""
    results = {}
    for legacy in (True, False):
        execution = flow_execution(db_session, test_user.account_id)
        for request, response in conversation(CALLS):
            usage = usage_row(
                db_session, test_user.account_id, flow_execution_id=execution.id
            )
            payload = gateway_payload(usage.id, request, response)
            if legacy:
                db_session.add(
                    models.FlowExecutionLog(
                        execution_id=execution.id,
                        log_type="model_gateway_call",
                        metadata_=payload,
                    )
                )
            else:
                crud_flow_execution.append_log(
                    db_session,
                    str(execution.id),
                    {"type": "model_gateway_call", "payload": payload},
                )
            db_session.flush()
        base = f"/api/v1/flows/executions/{execution.id}"

        def read(path: str, base: str = base) -> list[Any]:
            response = client.get(base + path)
            assert response.status_code == 200, response.text
            return [_same(log["payload"]) for log in response.json()["logs"]]

        events = client.get(f"{base}/gateway-events?model_calls_only=true").json()
        results[legacy] = {
            "full": read("/gateway-events?model_calls_only=true"),
            "delta": read("/gateway-events?model_calls_only=true&history=delta"),
            "facts": read("/gateway-events?model_calls_only=true&metadata_only=true"),
            "logs": read("/logs?exclude_model_calls=false"),
            "detail": _same(
                client.get(f"{base}/gateway-events/{events['logs'][0]['id']}").json()[
                    "payload"
                ]
            ),
            "default": read("/logs"),
        }
    assert results[False]["default"] == []
    assert len(results[False]["logs"]) == CALLS
    assert results[False] == results[True]
    log = (
        db_session.query(models.FlowExecutionLog)
        .filter_by(execution_id=execution.id)
        .first()
    )
    assert not set(BODY_KEYS) & set(log.metadata_)
    assert SYSTEM in str(results[False]["full"][-1]["request"]["messages"][0])
