"""Cross-agent sessions list and ``session_progress`` resume."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Iterator

import pytest

from preloop.models.crud import crud_runtime_session
from preloop.services import session_progress_log

from tests.endpoints.test_agent_control_persistence import _setup_controllable_agent


@pytest.fixture(autouse=True)
def _clear_log() -> Iterator[None]:
    session_progress_log.clear()
    yield
    session_progress_log.clear()


def _session(db_session, test_user, *, source_type="codex", ago=timedelta(0), **kw):
    when = datetime.now(UTC) - ago
    return crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type=source_type,
        session_source_id=f"{source_type}-{uuid.uuid4()}",
        started_at=when,
        last_activity_at=when,
        **kw,
    )


def _ids(body):
    return [item["runtime_session_id"] for item in body["items"]]


def test_live_sessions_come_first_then_recent(client, db_session, test_user):
    old = _session(db_session, test_user, ago=timedelta(hours=3))
    live = _session(db_session, test_user, source_type="opencode")
    stale = _session(db_session, test_user, ago=timedelta(days=30))
    other_kind = _session(db_session, test_user, source_type="gateway")

    response = client.get("/api/v1/agent-sessions")
    assert response.status_code == 200, response.text
    ids = _ids(response.json())
    assert ids.index(str(live.id)) < ids.index(str(old.id))
    assert str(stale.id) not in ids
    assert str(other_kind.id) not in ids

    live_only = _ids(client.get("/api/v1/agent-sessions?status=live").json())
    assert str(live.id) in live_only and str(old.id) not in live_only
    recent = _ids(client.get("/api/v1/agent-sessions?status=recent").json())
    assert str(old.id) in recent and str(live.id) not in recent


def test_session_item_carries_agent_seq_and_offline_reason(
    client, db_session, test_user
):
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="sessions-list-agent"
    )
    session = crud_runtime_session.get(db_session, agent.runtime_session_id)
    session.last_activity_at = datetime.now(UTC)
    db_session.commit()
    session_progress_log.record(str(session.id), {"kind": "turn_started"})

    body = client.get("/api/v1/agent-sessions?status=live").json()
    item = next(i for i in body["items"] if i["runtime_session_id"] == str(session.id))
    assert item["managed_agent_id"] == str(agent.id)
    assert item["latest_seq"] == 1
    assert item["control_online"] is False
    assert item["control_offline_reason"] is not None


def test_pagination_cursor(client, db_session, test_user):
    for minutes in range(3):
        _session(db_session, test_user, ago=timedelta(hours=1, minutes=minutes))
    first = client.get("/api/v1/agent-sessions?limit=2").json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    second = client.get(
        f"/api/v1/agent-sessions?limit=2&cursor={first['next_cursor']}"
    ).json()
    assert not set(_ids(first)) & set(_ids(second))
    assert client.get("/api/v1/agent-sessions?cursor=nope").status_code == 400


def test_progress_resume_returns_missed_events(client, db_session, test_user):
    session = _session(db_session, test_user)
    for index in range(5):
        session_progress_log.record(
            str(session.id), {"kind": "assistant_delta", "delta": str(index)}
        )

    body = client.get(
        f"/api/v1/runtime-sessions/{session.id}/progress?after_seq=3"
    ).json()
    assert [event["seq"] for event in body["events"]] == [4, 5]
    assert body["latest_seq"] == 5
    assert body["reset"] is False

    ahead = client.get(
        f"/api/v1/runtime-sessions/{session.id}/progress?after_seq=99"
    ).json()
    assert ahead["reset"] is True


def test_progress_resume_is_account_scoped(client, db_session, test_user):
    response = client.get(f"/api/v1/runtime-sessions/{uuid.uuid4()}/progress")
    assert response.status_code == 404
    assert client.get("/api/v1/runtime-sessions/x/progress").status_code == 404
