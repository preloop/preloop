"""Scoped session pages, typed aliases and bounded change reads."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from preloop.models import models
from preloop.models.crud import crud_runtime_session, crud_user
from sqlalchemy import String, case, cast, func, insert, literal, select, text
from sqlalchemy.orm import Session

from tests.endpoints.agent_control_support import _setup_controllable_agent
from tests.endpoints.test_agent_sessions import _session
from tests.endpoints.test_session_saved_search_api import (
    SAVED_URL,
    VIEW_PARAMS,
    _act_as,
    _colleague,
    _indexed_session,
)
from tests.services import test_flow_conversations

thread = test_flow_conversations.thread

CASE = "/api/v1/cases/session/"
QUERY = "/api/v1/sessions/query"
RESOLVE = "/api/v1/sessions/resolve"


def test_live_first_snapshot_and_control(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Scope and admit rows before counting, even on a one-row page."""
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="example-reader"
    )
    active = crud_runtime_session.get(db_session, agent.runtime_session_id)
    assert active is not None
    active.last_activity_at = datetime.now(UTC)
    active.title = "Check retries"
    active.terminal_location = {
        "multiplexer": "herdr",
        "tab_label": " api\x1f-fixes ",
        "terminal_title": "private",
        "tab_id": "hidden",
    }
    _session(db_session, test_user, ago=timedelta(days=2))
    db_session.commit()
    response = client.post(QUERY, json={"limit": 1})
    assert response.status_code == 200, response.text
    page = response.json()
    assert page["total"] == 2
    assert page["items"][0]["display_title"] == "api-fixes · Check retries"
    assert "private" not in response.text and "hidden" not in response.text
    _session(db_session, test_user)
    second = client.post(QUERY, json={"cursor": page["next_cursor"]}).json()
    assert second["total"] == 2 and second["items"][0]["state"] == "idle"
    filters = {"can_continue": True}
    admitted = client.post(QUERY, json={"filters": filters}).json()
    assert admitted["total"] == 1
    assert admitted["items"][0]["control"]["delivery"] == "queue"
    agent.lifecycle_state = "disabled"
    db_session.commit()
    assert client.post(QUERY, json={"filters": filters}).json()["total"] == 0


def test_filtered_search_ranks_only_matching_sessions(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Apply activity and control eligibility before the search page limit."""
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="example-control"
    )
    admitted = crud_runtime_session.get(db_session, agent.runtime_session_id)
    assert admitted is not None
    admitted.last_activity_at = datetime.now(UTC) - timedelta(minutes=1)
    admitted.title = "Example match"
    quiet = _session(db_session, test_user, ago=timedelta(days=2), prompt=None)
    quiet.title = "Example match"
    recent = _session(db_session, test_user, prompt=None)
    recent.title = "Example match"
    db_session.commit()

    for filters, first_id, total in (
        ({"state": "live"}, recent.id, 2),
        ({"state": "idle"}, quiet.id, 1),
        ({"can_continue": True}, admitted.id, 1),
    ):
        query = {"query": "match", "limit": 1, "filters": filters}
        page = client.post(QUERY, json=query).json()
        count = client.post(QUERY, json={**query, "count_only": True}).json()
        assert count["total"] == page["total"] == total
        assert [row["id"] for row in page["items"]] == [str(first_id)]


def test_filter_only_view(client: TestClient) -> None:
    """A blank question needs a meaningful, versioned definition."""
    data = {"name": "Live", "query": ""}
    for invalid in ({}, {"version": 2}, {"version": 2, "sort": "cost"}):
        assert (
            client.post(
                SAVED_URL, params=VIEW_PARAMS, json={**data, "filters": invalid}
            ).status_code
            == 422
        )
    filters = {"version": 2, "state": "live", "relative_minutes": 60}
    response = client.post(
        SAVED_URL, params=VIEW_PARAMS, json={**data, "filters": filters}
    )
    assert response.status_code == 201, response.text
    saved = response.json()
    url = f"{SAVED_URL}/{saved['id']}"
    assert saved["visibility"] == "private"
    assert (
        client.patch(url, params=VIEW_PARAMS, json={"filters": {}}).status_code == 422
    )
    page = client.post(f"{url}/run", params=VIEW_PARAMS, json={}).json()
    assert page["search"]["total"] == 0
    assert page["saved_search"]["filters"]["relative_minutes"] == 60


def test_hosted_alias_and_delta(
    client: TestClient, db_session: Session, thread: models.FlowConversation
) -> None:
    """Binding replaces one canonical id and preserves old typed links."""
    from preloop.models.crud import crud_api_usage, flow_conversation

    crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/example",
        method="POST",
        status_code=200,
        duration=0.1,
        account_id=str(thread.account_id),
        user_id=str(thread.owner_user_id),
        flow_id=str(thread.flow_id),
        flow_execution_id=str(thread.execution_id),
        model_alias="example",
        provider_name="example",
        total_tokens=10,
        estimated_cost=0.01,
        cost_source="catalog",
    )
    alias = f"thread-{thread.id}"
    row = client.get(RESOLVE, params={"session_id": alias}).json()
    assert row["id"] == alias and not row["can_continue"]
    assert row["model"] == "example" and row["request_count"] == 1
    url = f"/api/v1/flow-conversations/{thread.id}/turns"
    window = client.get(url).json()
    assert len(window["items"]) == 1
    assert window["items"][0]["total_tokens"] == 10
    assert window["items"][0]["estimated_cost"] == 0.01
    assert window["cost_withheld"] is False
    assert client.get(url, params={"count_only": True}).json()["cost_withheld"] is False
    for amount, unit in [(None, "USD"), (0.02, "USD"), (0.03, "EUR")]:
        crud_api_usage.log_gateway_request(
            db_session,
            endpoint="/example",
            method="POST",
            status_code=200,
            duration=0.1,
            account_id=str(thread.account_id),
            user_id=str(thread.owner_user_id),
            flow_id=str(thread.flow_id),
            flow_execution_id=str(thread.execution_id),
            model_alias="example",
            # Used tokens without a price; a call that used none misses none.
            total_tokens=5 if amount is None else 0,
            estimated_cost=amount,
            currency=unit,
        )
        turn = client.get(url).json()["items"][0]
        assert turn["unpriced_requests"] == 1 and turn["total_tokens"] == 15
        if unit == "EUR":
            assert turn["estimated_cost"] is None and turn["currency"] == "MIXED"
        else:
            assert turn["estimated_cost"] == pytest.approx(0.01 + (amount or 0))
    flow_conversation.runtime_turn(
        db_session, thread, turn=1, answer="Part", finished=False, error=False
    )
    delta = client.get(url, params={"changed_since": window["watermark"]}).json()
    assert delta["items"][0]["answer"] == "Part"
    assert not client.get(url, params={"changed_since": delta["watermark"]}).json()[
        "items"
    ]
    flow_conversation.runtime_turn(
        db_session, thread, turn=1, answer="Done", finished=True, error=False
    )
    runtime = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=thread.account_id,
        session_source_type="flow_execution",
        session_source_id=str(thread.execution_id),
        started_at=datetime.now(UTC),
    )
    db_session.commit()
    assert client.get(RESOLVE, params={"session_id": alias}).json()["id"] == str(
        runtime.id
    )
    page = client.post(QUERY, json={}).json()
    assert page["total"] == 1 and page["items"][0]["can_continue"]


@pytest.mark.parametrize("hosted", [True, False])
def test_legacy_writes_advance_reader_watermark(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    thread: models.FlowConversation,
    hosted: bool,
) -> None:
    """Writers predating reader revisions still produce insert and update deltas."""
    # Use the old column lists to exercise database behavior without ORM defaults.
    if hosted:
        target = thread.id
        url = f"/api/v1/flow-conversations/{target}/turns"
        create = text("""
            INSERT INTO flow_conversation_message
                (id, conversation_id, request_id, turn, text, answer, status)
            VALUES (:id, :target, :request, 2, 'Question', '', 'pending')
        """)
        edit = text("""
            UPDATE flow_conversation_message SET answer = 'Updated' WHERE id = :id
        """)
    else:
        target = _session(db_session, test_user, prompt=None).id
        url = f"/api/v1/runtime-sessions/{target}/turns"
        create = text("""
            INSERT INTO runtime_session_activity
                (id, runtime_session_id, account_id, activity_type, timestamp)
            VALUES (:id, :target, :account, 'user_prompt', now())
        """)
        edit = text("""
            UPDATE runtime_session_activity SET status = 'completed' WHERE id = :id
        """)
    watermark = client.get(url).json()["watermark"]
    row_id = uuid4()
    params = {
        "id": row_id,
        "target": target,
        "request": uuid4(),
        "account": test_user.account_id,
    }
    for statement in (create, edit):
        db_session.execute(statement, params)
        db_session.commit()
        delta = client.get(url, params={"changed_since": watermark}).json()
        assert delta["watermark"] > watermark
        assert [item["id"] for item in delta["items"]] == [str(row_id)]
        watermark = delta["watermark"]
    if hosted:
        assert delta["items"][0]["answer"] == "Updated"
    assert not client.get(url, params={"changed_since": watermark}).json()["items"]


def test_turn_window(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A late tool receipt changes its turn without shifting older boundaries."""
    runtime = _session(db_session, test_user, prompt=None)
    now = datetime.now(UTC)
    prompts = [
        models.RuntimeSessionActivity(
            account_id=test_user.account_id,
            runtime_session_id=runtime.id,
            activity_type="user_prompt",
            timestamp=now + timedelta(seconds=i),
            metadata_={"request_body": "private" * 10000},
        )
        for i in range(5)
    ]
    db_session.add_all(prompts)
    db_session.commit()
    url = f"/api/v1/runtime-sessions/{runtime.id}/turns"
    result = client.get(url, params={"limit": 2})
    assert result.status_code == 200, result.text
    assert "private" not in result.text and len(result.content) < 8000
    page = result.json()
    assert page["total"] == 5
    assert page["items"][0]["next_timestamp"] == page["items"][1]["timestamp"]
    assert page["items"][1]["next_timestamp"] is None
    assert [turn["id"] for turn in page["items"]] == [str(p.id) for p in prompts[-2:]]
    receipt = models.RuntimeSessionActivity(
        account_id=test_user.account_id,
        runtime_session_id=runtime.id,
        timestamp=now + timedelta(seconds=1.5),
        activity_type="tool_call",
        tool_name="read",
        status="refused",
        summary="private",
    )
    db_session.add(receipt)
    db_session.commit()
    changed = client.get(url, params={"changed_since": page["watermark"]}).json()
    assert [item["id"] for item in changed["items"]] == [str(prompts[1].id)]
    assert changed["items"][0]["tools"][0]["decision"] == "denied"
    assert "private" not in str(changed)
    older = client.get(url, params={"before": page["next_before"]}).json()
    assert len(older["items"]) == 3
    assert client.get(url, params={"around": str(uuid4())}).status_code == 404
    assert client.get(url, params={"after": "bad", "before": "bad"}).status_code == 422


def test_scale_and_stable_ties(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Page fifty rows at a time through a synthetic account with tied dates."""
    now = datetime.now(UTC)
    seed = func.generate_series(1, 20418).column_valued("seed")
    db_session.execute(
        insert(models.RuntimeSession).from_select(
            [
                "id",
                "account_id",
                "session_source_type",
                "session_source_id",
                "started_at",
                "ended_at",
            ],
            select(
                func.gen_random_uuid(),
                literal(test_user.account_id),
                literal("custom"),
                cast(seed, String),
                literal(now),
                case((seed > 61, now)),
            ),
        )
    )
    db_session.flush()
    page = client.post(QUERY, json={}).json()
    assert page["total"] == 20418 and len(page["items"]) == 50
    assert {row["state"] for row in page["items"]} == {"live"}
    ids = {row["id"] for row in page["items"]}
    next_page = client.post(QUERY, json={"cursor": page["next_cursor"]}).json()
    assert [row["state"] for row in next_page["items"]] == ["live"] * 11 + [
        "ended"
    ] * 39
    assert ids.isdisjoint(row["id"] for row in next_page["items"])
    ids.update(row["id"] for row in next_page["items"])
    for _ in range(3, 51):
        next_page = client.post(QUERY, json={"cursor": next_page["next_cursor"]}).json()
        ids.update(row["id"] for row in next_page["items"])
    assert len(ids) == 2500 and next_page["total"] == 20418
    wrong = {"cursor": page["next_cursor"], "filters": {"state": "ended"}}
    assert client.post(QUERY, json=wrong).status_code == 422
    count = client.post(
        QUERY, json={"count_only": True, "filters": {"state": "ended"}}
    ).json()
    assert count["items"] == [] and count["total"] == 20418 - 61


def test_search_saved_view_reruns_as_viewer(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shared question cannot disclose a removed session or a private excerpt."""
    runtime = _indexed_session(db_session, test_user.account_id, "visible amber")
    colleague = _colleague(db_session, test_user.account_id)
    view = {
        "query": "amber",
        "name": "Example",
        "filters": {"version": 2},
        "visibility": "account",
    }
    response = client.post(SAVED_URL, params=VIEW_PARAMS, json=view)
    assert response.status_code == 201, response.text
    url = f"{SAVED_URL}/{response.json()['id']}/run"
    first = client.post(url, params=VIEW_PARAMS, json={})
    assert first.status_code == 200, first.text
    assert first.json()["search"]["items"][0]["excerpt"] == "visible amber"
    _act_as(app, colleague)
    monkeypatch.setattr(
        "preloop.services.session_reader.own_work_user_id", lambda db, user: user.id
    )
    assert client.post(url, params=VIEW_PARAMS, json={}).json()["search"]["total"] == 0
    assert client.post(QUERY, json={"query": "amber"}).json()["items"] == []
    assert client.get(RESOLVE, params={"session_id": runtime.id}).status_code == 404
    assert client.get(f"/api/v1/runtime-sessions/{runtime.id}/turns").status_code == 404
    monkeypatch.undo()
    db_session.delete(runtime)
    db_session.commit()
    assert client.post(url, params=VIEW_PARAMS, json={}).json()["search"]["total"] == 0


def test_thread_cap_idle_and_multiple_runs(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    thread: models.FlowConversation,
    app: FastAPI,
) -> None:
    """The original id survives resume. Ownership and the current gate still apply."""
    from preloop.models.crud import crud_flow_execution, flow_conversation
    from preloop.models.schemas.flow_execution import FlowExecutionCreate

    def admitted() -> int:
        return int(
            client.post(QUERY, json={"filters": {"can_continue": True}}).json()["total"]
        )

    def bind() -> str:
        runtime = crud_runtime_session.upsert_by_source(
            db_session,
            account_id=test_user.account_id,
            session_source_type="flow_execution",
            session_source_id=str(thread.execution_id),
            started_at=datetime.now(UTC),
        )
        db_session.commit()
        return str(runtime.id)

    first = bind()
    flow_conversation.runtime_turn(
        db_session, thread, turn=1, answer="Ready", finished=True, error=False
    )
    assert admitted() == 1
    thread.idle_deadline = datetime.now(UTC) - timedelta(seconds=30)
    db_session.commit()
    assert admitted() == 0
    flow_conversation.admit(
        db_session, thread, text="Again", request_id=uuid4(), starting=True
    )
    run = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate.model_validate(
            {"flow_id": thread.flow_id, "status": "RUNNING"}
        ),
    )
    flow_conversation.bind_execution(db_session, thread, UUID(str(run.id)))
    second = bind()
    assert first != second
    assert client.get(RESOLVE, params={"session_id": second}).json()["id"] == first
    flow_conversation.runtime_turn(
        db_session, thread, turn=2, answer="Done", finished=True, error=False
    )
    assert admitted() == 1
    thread.max_turns = 2
    db_session.commit()
    assert admitted() == 0
    thread.max_turns = 4
    db_session.commit()
    _act_as(app, _colleague(db_session, test_user.account_id))
    assert admitted() == 0
    result = client.post(QUERY, json={}).json()
    assert result["total"] == 1 and result["items"][0]["turn_count"] == 2
    url = f"/api/v1/flow-conversations/{thread.id}/turns"
    tail = client.get(url, params={"limit": 1}).json()
    assert tail["items"][0]["turn"] == 2
    assert tail["control"]["delivery"] == "blocked"
    assert (
        client.get(url, params={"before": tail["next_before"]}).json()["items"][0][
            "turn"
        ]
        == 1
    )


def test_model_metering_focus_and_deleted_anchor(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Group requests into one turn, mask previews and authorize costs separately."""
    runtime = _session(db_session, test_user, prompt=None)
    now = datetime.now(UTC)

    def event(
        kind: str, index: int, **metadata: object
    ) -> models.RuntimeSessionActivity:
        return models.RuntimeSessionActivity(
            account_id=test_user.account_id,
            runtime_session_id=runtime.id,
            activity_type=kind,
            timestamp=now + timedelta(seconds=index),
            metadata_=metadata,
        )

    prompt = event("user_prompt", 0)
    prompt.summary = "password=example-value"
    usage = str(uuid4())
    rows = [
        prompt,
        event(
            "model_gateway_call",
            1,
            model_alias="model-a",
            total_tokens=123,
            estimated_cost=1,
        ),
        event(
            "model_gateway_call",
            2,
            model_alias="model-b",
            api_usage_id=usage,
            total_tokens=4,
            estimated_cost=2,
        ),
        event("user_prompt", 3),
    ]
    db_session.add_all(rows)
    db_session.commit()
    url = f"/api/v1/runtime-sessions/{runtime.id}/turns"
    response = client.get(url, params={"around": usage, "limit": 1})
    assert response.status_code == 200, response.text
    assert "example-value" not in response.text
    page = response.json()
    assert page["total"] == 2 and page["next_after"] == str(prompt.id)
    turn = page["items"][0]
    assert (
        turn["model"] == "model-b"
        and turn["total_tokens"] == 127
        and turn["estimated_cost"] == 3
    )
    assert turn["last_gateway_id"] == str(rows[2].id)
    assert not page["cost_withheld"]
    assert turn["currency"] == "USD" and turn["unpriced_requests"] == 0
    from preloop.models.crud.base import CRUDBase

    activity = CRUDBase(models.RuntimeSessionActivity)

    def append_receipt(meta: dict[str, object]) -> None:
        activity.create(
            db_session,
            obj_in={
                "account_id": test_user.account_id,
                "runtime_session_id": runtime.id,
                "activity_type": "model_gateway_call",
                "timestamp": now + timedelta(seconds=2.5),
                "metadata_": meta,
            },
        )

    append_receipt({"total_tokens": 7})
    partial = client.get(url).json()["items"][0]
    assert partial["estimated_cost"] == 3 and partial["unpriced_requests"] == 1
    append_receipt({"estimated_cost": 1, "currency": "EUR"})
    mixed = client.get(url).json()["items"][0]
    assert mixed["estimated_cost"] is None and mixed["currency"] == "MIXED"
    assert client.get(url, params={"after": page["next_after"]}).json()["items"][0][
        "id"
    ] == str(rows[-1].id)
    monkeypatch.setattr(
        "preloop.services.session_reader.user_holds_permission", lambda *args: False
    )
    assert client.get(url).json()["items"][0]["estimated_cost"] is None
    db_session.delete(prompt)
    db_session.commit()
    assert client.get(url, params={"after": page["next_after"]}).status_code == 404


def test_a_reply_is_covered_only_by_its_own_requests(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Coverage comes from the usage record a request names, never a guess."""
    runtime = _session(db_session, test_user)
    start = datetime.now(UTC).replace(tzinfo=None)

    def add(kind: str, second: float, **metadata: Any) -> None:
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=test_user.account_id,
                runtime_session_id=runtime.id,
                activity_type=kind,
                timestamp=start + timedelta(seconds=second),
                metadata_=metadata,
            )
        )

    def call(second: float, source: str | None, tokens: int = 10) -> None:
        usage = models.ApiUsage(
            account_id=test_user.account_id,
            runtime_session_id=runtime.id,
            endpoint="/example",
            method="POST",
            status_code=200 if tokens else 403,
            duration=0.1,
            action_type="model_gateway",
            total_tokens=tokens,
            estimated_cost=0 if source else None,
            cost_source=source,
        )
        db_session.add(usage)
        db_session.flush()
        add(
            "model_gateway_call",
            second,
            api_usage_id=str(usage.id),
            total_tokens=tokens,
            **({"estimated_cost": 0} if source else {}),
        )

    # Covered; covered plus a record nobody can find; a real zero; a refusal.
    add("user_prompt", 0)
    call(1, "subscription")
    call(2, "subscription")
    add("user_prompt", 10)
    call(11, "subscription")
    add("model_gateway_call", 12, api_usage_id=str(uuid4()), total_tokens=1)
    add("user_prompt", 20)
    call(21, "catalog")
    add("user_prompt", 30)
    call(31, None, tokens=0)
    db_session.commit()
    turns = client.get(f"/api/v1/runtime-sessions/{runtime.id}/turns").json()["items"]
    assert [
        (t["request_count"], t["covered_requests"], t["unpriced_requests"])
        for t in turns[-4:]
    ] == [(2, 2, 0), (2, None, 0), (1, 0, 0), (1, 0, 0)]


def test_control_receipts_and_revoked_owner_scope(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only acknowledged control releases or claims change the observed holder."""
    from preloop.models.crud import crud_agent_control_command

    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="example-control"
    )
    agent.owner_user_id = test_user.id
    agent.control_last_heartbeat_at = datetime.now(UTC)
    agent.control_session_mode = "remote"
    db_session.commit()
    target = str(agent.runtime_session_id)

    def state() -> dict[str, object]:
        return dict(
            client.get(RESOLVE, params={"session_id": target}).json()["control"]
        )

    def command(name: str) -> str:
        identifier = str(uuid4())
        crud_agent_control_command.create_command(
            db_session,
            account_id=test_user.account_id,
            managed_agent_id=agent.id,
            runtime_session_id=agent.runtime_session_id,
            command_id=identifier,
            envelope={"name": name, "payload": {"target_session_id": target}},
            created_by_user_id=test_user.id,
        )
        return identifier

    claim = command("request_takeover")
    before = state()
    assert before["delivery"] == "send" and not before["can_release"]
    crud_agent_control_command.mark_acked(
        db_session,
        account_id=test_user.account_id,
        command_id=claim,
        acked_at=datetime.now(UTC),
    )
    held = state()
    assert held["controller"] == "you" and held["can_release"]
    colleague = _colleague(db_session, test_user.account_id)
    agent.owner_user_id = colleague.id
    db_session.commit()
    claimed = client.get(RESOLVE, params={"session_id": target}).json()
    assert claimed["owner_name"] == "Jane Doe"
    assert claimed["controller_name"] == "You"
    agent.owner_user_id = test_user.id
    db_session.commit()
    assert before["version"] != held["version"]
    release = command("release")
    assert state()["can_release"]
    crud_agent_control_command.mark_acked(
        db_session,
        account_id=test_user.account_id,
        command_id=release,
        acked_at=datetime.now(UTC),
    )
    assert not state()["can_release"]
    command("send_message")
    assert state()["queued_prompts"] == 1
    monkeypatch.setattr(
        "preloop.services.session_reader.own_work_user_id", lambda db, user: user.id
    )
    assert client.post(QUERY, json={}).json()["total"] == 1
    monkeypatch.setattr(
        "preloop.api.endpoints.account.own_work_user_id", lambda db, user: user.id
    )
    facts_url = "/api/v1/runtime-sessions"
    facts: dict[str, str | bool] = {"session_ids": target, "include_related": True}
    assert client.get(facts_url, params=facts).json()["items"][0]["id"] == target
    agent.owner_user_id = None
    db_session.commit()
    assert client.post(QUERY, json={}).json()["total"] == 0
    hidden = client.get(facts_url, params=facts).json()
    assert (
        hidden["total"] == 0 and not hidden["items"] and not hidden["related_sessions"]
    )
    assert client.get(RESOLVE, params={"session_id": target}).status_code == 404


def test_private_view_share_permission_and_name_collision(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused share or conflicting rename keeps the author's original view."""
    _act_as(app, _colleague(db_session, test_user.account_id))
    monkeypatch.setattr(
        "preloop.api.endpoints.session_saved_searches.user_holds_permission",
        lambda *args: False,
    )
    payload = {
        "name": "Active",
        "query": "",
        "filters": {"version": 2, "state": "live"},
    }
    created = client.post(SAVED_URL, params=VIEW_PARAMS, json=payload).json()
    url = f"{SAVED_URL}/{created['id']}"
    assert (
        client.patch(
            url, params=VIEW_PARAMS, json={"visibility": "account"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            SAVED_URL, params=VIEW_PARAMS, json={**payload, "name": "Other"}
        ).status_code
        == 201
    )
    assert (
        client.patch(url, params=VIEW_PARAMS, json={"name": "Other"}).status_code == 409
    )
    unchanged = client.get(url, params=VIEW_PARAMS).json()
    assert unchanged["visibility"] == "private" and unchanged["name"] == "Active"


@pytest.mark.parametrize("sort", ["started", "last_activity", "cost", "requests"])
def test_paging_without_live_rank(
    client: TestClient, db_session: Session, test_user: models.User, sort: str
) -> None:
    """Non-live sorts use the same constant rank across cursor boundaries."""
    ids = {str(_session(db_session, test_user).id) for _ in range(2)}
    params = {"filters": {"sort": sort}, "limit": 1}
    first = client.post(QUERY, json=params)
    assert first.status_code == 200, first.text
    page = first.json()
    assert page["next_cursor"]
    second = client.post(QUERY, json={**params, "cursor": page["next_cursor"]})
    assert second.status_code == 200, second.text
    last = second.json()
    assert last["next_cursor"] is None
    assert {page["items"][0]["id"], last["items"][0]["id"]} == ids


def test_list_metering_and_safe_label_changes(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Project model calls separately from prompt counts and respect cost visibility."""
    runtime = _session(db_session, test_user)
    runtime.title = "Example"
    runtime.started_at = datetime.now(UTC) - timedelta(seconds=30)
    for index in range(2):
        db_session.add(
            models.ApiUsage(
                account_id=test_user.account_id,
                runtime_session_id=runtime.id,
                endpoint="/example",
                method="POST",
                status_code=200,
                duration=0.1,
                action_type="model_gateway",
                estimated_cost=0.5,
                model_alias=f"model-{index}",
                timestamp=datetime.now(UTC) + timedelta(seconds=index),
            )
        )
    db_session.commit()
    for location, expected in [
        ({"multiplexer": "herdr", "tab_label": "First"}, "First · Example"),
        ({"multiplexer": "herdr", "tab_label": "New"}, "New · Example"),
        ({"multiplexer": "herdr", "tab_label": "  "}, "Example"),
        ({"multiplexer": "herdr", "tab_label": {"private": 1}}, "Example"),
        ({"multiplexer": "other", "tab_label": "New"}, "Example"),
        (None, "Example"),
    ]:
        runtime.terminal_location = location
        db_session.commit()
        response = client.post(QUERY, json={"filters": {"sort": "cost"}})
        assert response.status_code == 200, response.text
        row = response.json()["items"][0]
        assert row["display_title"] == expected
        assert row["model"] == "model-1" and row["estimated_cost"] == 1
        assert row["turn_count"] == 1 and row["request_count"] == 2
        assert row["duration_seconds"] >= 30
    monkeypatch.setattr(
        "preloop.services.session_reader.user_holds_permission", lambda *args: False
    )
    assert client.post(QUERY, json={"filters": {"sort": "cost"}}).status_code == 403
    assert client.post(QUERY, json={}).json()["items"][0]["estimated_cost"] is None


def test_covered_requests_say_so_and_carry_their_list_price(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A subscription's requests are neither free nor missing a price."""
    runtime = _session(db_session, test_user)

    def log(cost: float | None, source: str, **meta: Any) -> None:
        db_session.add(
            models.ApiUsage(
                account_id=test_user.account_id,
                runtime_session_id=runtime.id,
                endpoint="/example",
                method="POST",
                status_code=200,
                duration=0.1,
                action_type="model_gateway",
                total_tokens=10,
                estimated_cost=cost,
                cost_source=source,
                meta_data=meta,
            )
        )

    def read() -> tuple[dict[str, Any], dict[str, Any]]:
        row = client.post(QUERY, json={}).json()["items"][0]
        return row, client.get(CASE + str(runtime.id)).json()["cost"]

    log(0, "subscription", api_equivalent_cost=1.5)
    log(None, "subscription", api_equivalent_cost=2)
    log(None, "subscription")
    db_session.commit()
    for view in read():
        # The counters are not filled yet: the count is known, the value is not.
        assert view["unpriced_requests"] == 0
        assert view["subscription"] == {
            "request_count": 3,
            "covered_requests": None,
            "api_equivalent_cost": None,
        }

    log(None, "unpriced")
    state = db_session.get(models.AgentUsageBackfill, "agents")
    if state is None:
        state = models.AgentUsageBackfill(name="agents")
        db_session.add(state)
    state.ready = True
    db_session.commit()
    for view in read():
        assert view["unpriced_requests"] == 1
        assert view["subscription"] == {
            "request_count": 3,
            "covered_requests": 2,
            "api_equivalent_cost": 3.5,
        }

    monkeypatch.setattr(
        "preloop.services.session_reader.user_holds_permission", lambda *args: False
    )
    row, cost = read()
    assert row["subscription"] is None and cost["subscription"] is None


def test_the_page_and_the_list_leave_out_the_cost_of_the_summary(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Preloop's own summary request is a cost of its own, not of the session."""
    runtime = _session(db_session, test_user)
    for cost, purpose in ((0.5, None), (0.25, None), (0.125, "session_summary")):
        db_session.add(
            models.ApiUsage(
                account_id=test_user.account_id,
                runtime_session_id=runtime.id,
                endpoint="/example",
                method="POST",
                status_code=200,
                duration=0.1,
                action_type="model_gateway",
                total_tokens=10,
                estimated_cost=cost,
                currency="USD",
                meta_data={"purpose": purpose} if purpose else None,
            )
        )
    db_session.commit()
    row = client.post(QUERY, json={}).json()["items"][0]
    cost = client.get(CASE + str(runtime.id)).json()["cost"]
    assert row["estimated_cost"] == cost["estimated_cost"] == 0.75
    assert cost["requests"] == 2
    assert cost["internal_cost"] == 0.125


def test_a_hosted_thread_adds_up_the_list_price_of_its_runs(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    thread: models.FlowConversation,
) -> None:
    """The counters are kept per run, and the row stands for all of them."""
    from preloop.models.crud import crud_flow_execution, flow_conversation
    from preloop.models.schemas.flow_execution import FlowExecutionCreate

    def run(cost: float) -> None:
        runtime = crud_runtime_session.upsert_by_source(
            db_session,
            account_id=test_user.account_id,
            session_source_type="flow_execution",
            session_source_id=str(thread.execution_id),
            started_at=datetime.now(UTC),
        )
        db_session.add(
            models.ApiUsage(
                account_id=test_user.account_id,
                runtime_session_id=runtime.id,
                endpoint="/example",
                method="POST",
                status_code=200,
                duration=0.1,
                action_type="model_gateway",
                estimated_cost=0,
                cost_source="subscription",
                meta_data={"api_equivalent_cost": cost},
            )
        )
        db_session.commit()

    run(1.5)
    flow_conversation.runtime_turn(
        db_session, thread, turn=1, answer="Ready", finished=True, error=False
    )
    thread.idle_deadline = datetime.now(UTC) - timedelta(seconds=30)
    flow_conversation.admit(
        db_session, thread, text="Again", request_id=uuid4(), starting=True
    )
    execution = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate.model_validate(
            {"flow_id": thread.flow_id, "status": "RUNNING"}
        ),
    )
    flow_conversation.bind_execution(db_session, thread, UUID(str(execution.id)))
    run(2)
    state = db_session.get(models.AgentUsageBackfill, "agents")
    if state is None:
        state = models.AgentUsageBackfill(name="agents")
        db_session.add(state)
    state.ready = True
    db_session.commit()
    rows = client.post(QUERY, json={}).json()["items"]
    assert [row["subscription"] for row in rows] == [
        {"request_count": 2, "covered_requests": 2, "api_equivalent_cost": 3.5}
    ]
    # The page of the thread names the same price as its row.
    case = client.get(f"/api/v1/cases/session/thread-{thread.id}").json()
    assert case["cost"]["subscription"] == rows[0]["subscription"]


def test_find_session_names_only_before_limit(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Find ranks exact permitted labels and never searches prompt text."""
    exact = _session(db_session, test_user, ago=timedelta(days=2), prompt=None)
    exact.title = "Review  Ｒelease Notes"
    for index in range(10):
        _session(
            db_session, test_user, prompt=None
        ).title = f"Review release notes {index}"
    _session(db_session, test_user, prompt="Review release notes").title = "Processor"
    db_session.commit()
    scope = client.get("/api/v1/console/navigation").json()["scope"]
    params = {"query": "review release notes", "limit": 8, "find_scope": scope}
    response = client.post(QUERY, json=params)
    assert response.status_code == 200
    page = response.json()
    assert page["coverage"] == "names_only"
    assert page["total"] == 11
    assert page["items"][0]["id"] == str(exact.id)
    assert all(not row["excerpt"] and not row["match_id"] for row in page["items"])
    last = client.post(QUERY, json={**params, "cursor": page["next_cursor"]}).json()
    assert len(last["items"]) == 3
    assert client.post(QUERY, json={**params, "query": "sso"}).json()["items"] == []
    assert (
        client.post(QUERY, json={**params, "find_scope": "0" * 64}).status_code == 403
    )


@pytest.mark.parametrize("consent", [False, True])
def test_session_browsing_and_explicit_find_audit(
    client: TestClient, db_session: Session, test_user: models.User, consent: bool
) -> None:
    """Browsing exact rows is read-only. Find records words only by opt-in."""
    from preloop.models.crud import crud_account
    from preloop.services.session_search_audit import QUERY_TEXT_OPT_IN_KEY, query_hash
    from tests.endpoints.test_session_search_audit_api import _rows

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    account.meta_data = {QUERY_TEXT_OPT_IN_KEY: consent}
    target = _session(db_session, test_user, prompt=None)
    target.title = "Review release notes"
    _session(db_session, test_user, prompt=None)
    db_session.commit()
    scope = client.get("/api/v1/console/navigation").json()["scope"]
    url = "/api/v1/runtime-sessions"
    assert client.post(QUERY, json={}).json()["total"] == 2
    for related in (False, True):
        response = client.get(
            url,
            params={"session_ids": [str(target.id)], "include_related": related},
        )
        assert response.status_code == 200
        assert [row["id"] for row in response.json()["items"]] == [str(target.id)]
    assert not client.get(url, params={"session_ids": str(uuid4())}).json()["items"]
    assert (
        client.get(url, params={"session_ids": [str(target.id)] * 51}).status_code
        == 422
    )
    assert client.get(url, params={"session_ids": "words"}).status_code == 422
    assert (
        client.get(
            url, params={"session_ids": str(target.id), "query": "notes"}
        ).status_code
        == 422
    )
    assert not _rows(db_session, test_user.account_id)

    words = "review release notes"
    result = client.post(
        QUERY,
        json={"find_scope": scope, "query": words, "include_snippet_text": False},
    )
    assert result.status_code == 200
    assert result.json()["items"][0]["id"] == str(target.id)
    (event,) = _rows(db_session, test_user.account_id)
    assert event.user_id == test_user.id
    assert event.details["query_hash"] == query_hash(words)
    # Title-only Find always records a digest. Ranked content search applies
    # the existing account-level opt-in for recording search words.
    assert event.details["query_text_stored"] is False
    assert words not in str(event.details)
    ranked = client.post(url + "/find", json={"query": "release", "limit": 8})
    assert ranked.status_code == 200
    events = _rows(db_session, test_user.account_id)
    assert len(events) == 2
    (event,) = [
        row for row in events if row.details["query_hash"] == query_hash("release")
    ]
    assert event.details["query_text_stored"] is consent
    if consent:
        assert event.details["query_text"] == "release"
    else:
        assert "query_text" not in event.details


def test_personal_history_separates_titles_from_messages(
    client: TestClient,
    db_session: Session,
    thread: models.FlowConversation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A personal history link remains usable without searching its messages."""
    from preloop.models.crud.base import CRUDBase
    from preloop.plugins import account_hooks
    from preloop.services import builtin_conversation as agent

    flows = CRUDBase(models.Flow)
    flow = flows.get(db_session, thread.flow_id)
    assert flow
    flows.update(db_session, db_obj=flow, obj_in={"builtin_agent": True})
    monkeypatch.setattr(agent, "instance_enabled", lambda: True)
    monkeypatch.setattr(agent, "personal", lambda user: True)
    monkeypatch.setattr(
        agent,
        "eligibility",
        lambda db, user: {"history_flow_id": flow.id, "available": False},
    )
    query = {"query": "amber", "filters": {"source": "preloop_agent"}}
    alias = f"thread-{thread.id}"
    scope = client.get("/api/v1/console/navigation").json()["scope"]
    for allowed in (True, False):
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource, allowed=allowed: account_hooks.Decision(
                "deny"
                if not allowed and action == "search_session_content"
                else "allow"
            ),
        )
        for filters in (query, {"query": "amber"}):
            result = client.post(QUERY, json=filters).json()
            assert result["total"] == int(allowed)
            names = client.post(QUERY, json={**filters, "find_scope": scope}).json()
            assert names["total"] == 0
        row = client.get(RESOLVE, params={"session_id": alias}).json()
        assert row["id"] == alias and not row["can_continue"]
        assert ("amber" in row["title"]) == allowed
    # The list names a row by the first words, for the person who wrote them.
    listed = {"filters": {"source": "preloop_agent"}, "include_snippet_text": True}
    (row,) = client.post(QUERY, json=listed).json()["items"]
    assert "amber" not in row["display_title"]
    monkeypatch.setattr(account_hooks, "_authorizer", None)
    (row,) = client.post(QUERY, json=listed).json()["items"]
    assert "amber" in row["display_title"]
    owner = thread.owner_user_id
    thread.owner_user_id = crud_user.create(
        db_session,
        obj_in={
            "username": f"colleague-{uuid4().hex[:8]}",
            "email": f"{uuid4().hex[:8]}@example.com",
            "account_id": thread.account_id,
            "hashed_password": "x",
        },
    ).id
    db_session.commit()
    assert client.post(QUERY, json=listed).json()["items"] == []
    thread.owner_user_id = owner
    db_session.commit()
    monkeypatch.setattr(agent, "instance_enabled", lambda: False)
    assert not client.post(QUERY, json={}).json()["items"]
    assert client.get(RESOLVE, params={"session_id": alias}).status_code == 404


def test_reader_activity_boundary(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A stale busy signal cannot keep an abandoned session live."""
    runtime = _session(db_session, test_user, prompt=None)
    runtime.turn_state = "working"
    for age, expected in [(0, "live"), (3, "idle"), (0, "ended")]:
        runtime.last_activity_at = datetime.now(UTC) - timedelta(days=age)
        if expected == "ended":
            runtime.ended_at = datetime.now(UTC)
        db_session.commit()
        row = client.get(RESOLVE, params={"session_id": str(runtime.id)}).json()
        assert row["state"] == expected
        assert row["control"]["blocked_reason"]


@pytest.mark.parametrize("kind", ["claude_code", "codex"])
def test_native_session_routes(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compare the two readers without creating a runtime credential."""
    from preloop.models.crud import crud_managed_agent, crud_managed_agent_enrollment

    runtime = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type=kind,
        session_source_id=f"example:{uuid4()}",
        started_at=datetime.now(UTC),
    )
    runtime.start_directory = "/example"
    runtime.control_owned = kind == "codex"
    agent = crud_managed_agent.upsert_from_runtime_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=runtime.id,
        session_source_type=kind,
        session_source_id="example",
        display_name="Example",
        agent_kind=kind,
        owner_user_id=test_user.id,
    )
    agent.control_last_heartbeat_at = datetime.now(UTC)
    db_session.commit()

    def control() -> dict[str, object]:
        """Read detail admission for the current synthetic session."""
        return dict(
            client.get(RESOLVE, params={"session_id": str(runtime.id)}).json()[
                "control"
            ]
        )

    assert control()["delivery"] == "blocked"
    assert control()["blocked_reason"] == "not_installed"
    crud_managed_agent_enrollment.create_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=agent.id,
        created_by_user_id=test_user.id,
        enrollment_type="cli_managed_config",
        adapter_key=kind,
        managed_config={},
        validation_result={"control_channel_configured": True},
    )
    db_session.commit()
    classic = client.get(f"/api/v1/runtime-sessions/{runtime.id}/control").json()
    if kind == "claude_code":
        assert classic["reason_code"] == "terminal_session"
        assert control()["delivery"] == "queue"
        bulk = client.post(QUERY, json={}).json()["items"][0]["control"]
        assert bulk["delivery"] == "blocked"
        assert bulk["blocked_reason"] == "ownership"
    else:
        assert classic["delivery_preview"]["state"] == "resumes_session"
        assert control()["delivery"] == "send"
        # A reachable id alone does not establish a legacy sidecar's ownership.
        runtime.control_owned = None
        runtime.last_activity_at = datetime.now(UTC) - timedelta(days=1)
        native = runtime.session_source_id.split(":")[1]
        agent.control_session_mode = "remote"
        agent.control_reachable_session_ids = [native]
        db_session.commit()
        with monkeypatch.context() as patch:
            owned: list[str] = []
            patch.setattr(
                "preloop.services.talk_capabilities.sidecar_features",
                lambda db, agent: {"owned_session_ids": owned},
            )
            assert control()["blocked_reason"] == "session_owner_unknown"
            owned.append(native)
            assert control()["delivery"] == "send"
        runtime.control_owned = True
    parent = _session(db_session, test_user, prompt=None)
    runtime.parent_session_id = parent.id
    db_session.commit()
    assert control()["blocked_reason"] == "subagent"
    runtime.parent_session_id = None
    agent.lifecycle_state = "disabled"
    db_session.commit()
    assert control()["delivery"] == "blocked"
    agent.lifecycle_state = "active"
    runtime.ended_at = datetime.now(UTC)
    db_session.commit()
    assert control()["delivery"] == "blocked"
    runtime.ended_at = None
    db_session.commit()
    with monkeypatch.context() as patch:
        patch.setattr(
            "preloop.services.session_reader.user_holds_permission",
            lambda db, user, name: name != "control_managed_agent",
        )
        assert control()["blocked_reason"] == "permission"

    from preloop.models.crud import crud_agent_control_command

    claim = str(uuid4())
    colleague = _colleague(db_session, test_user.account_id)
    crud_agent_control_command.create_command(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        runtime_session_id=runtime.id,
        command_id=claim,
        envelope={
            "name": "request_takeover",
            "payload": {"target_session_id": str(runtime.id)},
        },
        created_by_user_id=colleague.id,
    )
    crud_agent_control_command.mark_acked(
        db_session,
        account_id=test_user.account_id,
        command_id=claim,
        acked_at=datetime.now(UTC),
    )
    assert control()["blocked_reason"] == "held"
    assert not control()["can_release"]
    agent.control_session_mode = "local"
    agent.control_last_heartbeat_at = datetime.now(UTC)
    db_session.commit()
    assert control()["controller"] == "local"


def test_session_people_and_hosts(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prefer the worker and endpoint over enrollment and respect membership."""
    from preloop.services import session_reader

    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="example-machine"
    )
    agent.owner_user_id = test_user.id
    agent.enrollment_hostname = "enrolled"
    session = crud_runtime_session.get(db_session, agent.runtime_session_id)
    assert session

    def read() -> dict[str, Any]:
        """Resolve the same session after each change."""
        db_session.commit()
        return dict(client.get(RESOLVE, params={"session_id": str(session.id)}).json())

    assert read()["owner_name"] == "You"
    assert read()["machine"] == "enrolled"
    child = _session(
        db_session,
        test_user,
        parent_session_id=session.id,
        runtime_principal_type="managed_agent",
        runtime_principal_id=str(agent.id),
    )
    db_session.commit()
    nested = client.get(RESOLVE, params={"session_id": str(child.id)}).json()
    assert nested["same_controller_as_parent"] and nested["same_machine_as_parent"]
    other = _colleague(db_session, test_user.account_id)
    agent.owner_user_id = other.id
    session.desktop_endpoint_id = "desktop"
    db_session.add(
        models.DesktopEndpoint(
            account_id=test_user.account_id,
            managed_agent_id=agent.id,
            endpoint_id="desktop",
            hostname="current",
        )
    )
    assert read()["owner_name"] == "Jane Doe"
    assert read()["machine"] == "current"
    nested = client.get(RESOLVE, params={"session_id": str(child.id)}).json()
    assert nested["same_owner_as_parent"] and not nested["same_machine_as_parent"]
    db_session.add(
        models.SessionSpawn(
            account_id=test_user.account_id,
            runtime_session_id=session.id,
            ticket_hash=uuid4().hex,
            ticket_expires_at=datetime.now(UTC),
            alias="task",
            host="worker",
        )
    )
    assert read()["machine"] == "worker"
    with monkeypatch.context() as patch:
        patch.setattr(
            session_reader,
            "user_holds_permission",
            lambda db, user, name: name not in {"view_users", "view_agents"},
        )
        row = read()
        assert not row["owner_name"] and not row["machine"]
    other.full_name = "hidden@example.com"
    assert not read()["owner_name"]
    agent.owner_user_id = test_viewer_user.id
    assert not read()["owner_name"]
    agent.owner_user_id = None
    assert not read()["owner_name"]


def test_session_runner_visibility(
    client: TestClient,
    db_session: Session,
    thread: models.FlowConversation,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a visible runner may replace the hosted label."""
    from preloop.models.crud import crud_flow_execution
    from preloop.plugins import account_hooks
    from preloop.services import session_reader

    run = db_session.get(models.FlowExecution, thread.execution_id)
    assert run

    def place() -> str | None:
        """Read location through the public page."""
        db_session.commit()
        name = client.post(QUERY, json={}).json()["items"][0]["machine"]
        assert name is None or isinstance(name, str)
        return name

    assert place() is None
    monkeypatch.setattr(
        "preloop.services.runner_service.is_hosted_instance", lambda: True
    )
    crud_flow_execution.update(
        db_session, run, {"agent_session_reference": "container:example"}
    )
    assert place() == "Preloop hosted"
    crud_flow_execution.update(
        db_session, run, {"agent_session_reference": f"runner:queued:pool:{run.id}"}
    )
    assert place() is None
    runner = models.FlowRunner(
        account_id=thread.account_id, name="Build pool", token_hash=uuid4().hex
    )
    db_session.add(runner)
    db_session.flush()
    crud_flow_execution.update(
        db_session, run, {"agent_session_reference": f"runner:{runner.id}:{run.id}"}
    )
    assert place() == "Build pool"
    crud_flow_execution.update(
        db_session, run, {"agent_session_reference": None, "runner_id": runner.id}
    )
    assert place() == "Build pool"
    runner.account_id = test_viewer_user.account_id
    assert place() is None
    monkeypatch.setattr(
        account_hooks,
        "extra_visible_ids",
        lambda db, account, kind: (
            [runner.id] if kind == account_hooks.VISIBLE_RUNNER else []
        ),
    )
    assert place() == "Build pool"
    with monkeypatch.context() as patch:
        patch.setattr(session_reader, "filter_viewable", lambda *args: [])
        assert place() is None
    monkeypatch.setattr(
        session_reader,
        "user_holds_permission",
        lambda db, user, name: name != "view_flows",
    )
    assert place() is None


@pytest.mark.parametrize("source", ["codex", "flow_execution"])
def test_session_context_batch(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    thread: models.FlowConversation,
    source: str,
) -> None:
    """Raw flow runs and unknown agents each use one lookup at both sizes."""
    from sqlalchemy import event

    runner = models.FlowRunner(
        account_id=test_user.account_id, name="Test pool", token_hash=uuid4().hex
    )
    db_session.add(runner)
    db_session.flush()
    for _ in range(50):
        session = _session(db_session, test_user, prompt="")
        if source == "flow_execution":
            run = models.FlowExecution(
                id=uuid4(),
                flow_id=thread.flow_id,
                status="SUCCEEDED",
                runner_id=runner.id,
            )
            db_session.add(run)
            session.session_source_type = source
            session.session_source_id = str(run.id)
    db_session.commit()
    expected = "Test pool" if source == "flow_execution" else None

    def count(size: int) -> int:
        """Count statements on the test connection."""
        statements: list[str] = []
        connection = db_session.connection()

        def capture(*args: Any) -> None:
            """Record each statement."""
            statements.append(args[2])

        event.listen(connection, "before_cursor_execute", capture)
        try:
            rows = client.post(
                QUERY, json={"limit": size, "filters": {"source": source}}
            ).json()["items"]
            assert len(rows) == size
            assert all(
                row["machine"] == expected and not row["owner_name"] for row in rows
            )
            assert sum("AS session_labels (" in sql for sql in statements) == 1
            return len(statements)
        finally:
            event.remove(connection, "before_cursor_execute", capture)

    # Warm the authenticated user after the fixture commit expires it.
    count(1)
    assert count(1) == count(50) > 0
