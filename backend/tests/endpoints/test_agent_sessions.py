"""Cross-agent sessions list and ``session_progress`` resume."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Iterator

import pytest

from preloop.models.crud import crud_runtime_session, crud_runtime_session_activity
from preloop.services import session_progress_log

from tests.endpoints.test_agent_control_persistence import _setup_controllable_agent


@pytest.fixture(autouse=True)
def _clear_log() -> Iterator[None]:
    session_progress_log.clear()
    yield
    session_progress_log.clear()


def _prompt(db_session, test_user, session, text="Say hi", at=None, **metadata):
    crud_runtime_session_activity.log_agent_control_message(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        message=text,
        status="completed",
        metadata=metadata or {"kind": "operator_command"},
        timestamp=at or session.last_activity_at,
    )


def _session(
    db_session,
    test_user,
    *,
    source_type="codex",
    ago=timedelta(0),
    prompt="Say hi",
    **kw,
):
    when = datetime.now(UTC) - ago
    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type=source_type,
        session_source_id=f"{source_type}-{uuid.uuid4()}",
        started_at=when,
        last_activity_at=when,
        **kw,
    )
    if prompt:
        _prompt(db_session, test_user, session, prompt)
    return session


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
    _prompt(db_session, test_user, session)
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


def test_sessions_without_a_conversation_are_hidden(client, db_session, test_user):
    """Onboarding and presence sessions nobody typed in are not listed."""
    empty = _session(db_session, test_user, prompt=None)
    talked = _session(db_session, test_user)
    ids = _ids(client.get("/api/v1/agent-sessions").json())
    assert str(talked.id) in ids
    assert str(empty.id) not in ids


def test_untitled_session_is_titled_from_its_first_prompt(
    client, db_session, test_user
):
    session = _session(db_session, test_user, prompt=None)
    start = datetime.now(UTC) - timedelta(minutes=5)
    for offset, (text, metadata) in enumerate(
        [
            ("interrupt", {"kind": "interrupt"}),
            ("Hello", {"role": "assistant"}),
            ("\nFix the failing build\nthen push", {}),
            ("A later prompt", {}),
            ("Stop", {"kind": "interrupt"}),
            ("Progress", {"source": "agent_control_progress", "role": "assistant"}),
        ]
    ):
        _prompt(
            db_session,
            test_user,
            session,
            text,
            at=start + timedelta(seconds=offset),
            **(metadata or {"kind": "operator_command"}),
        )
    titled = _session(db_session, test_user)
    titled.title = "Named session"
    db_session.commit()

    items = {
        item["runtime_session_id"]: item
        for item in client.get("/api/v1/agent-sessions").json()["items"]
    }
    assert items[str(session.id)]["title"] == "Fix the failing build"
    exchange = datetime.fromisoformat(items[str(session.id)]["last_exchange_at"])
    assert exchange == start + timedelta(seconds=3)
    assert items[str(titled.id)]["title"] == "Named session"


def test_ended_resumable_session_is_idle_not_ended(client, db_session, test_user):
    """A sidecar restart ends the process, not the Claude Code conversation."""
    ended_at = datetime.now(UTC)
    claude = _session(
        db_session, test_user, source_type="claude_code", ended_at=ended_at
    )
    opencode = _session(
        db_session, test_user, source_type="opencode", ended_at=ended_at
    )
    items = {
        item["runtime_session_id"]: item
        for item in client.get("/api/v1/agent-sessions").json()["items"]
    }
    assert items[str(claude.id)]["status"] == "idle"
    assert items[str(opencode.id)]["status"] == "ended"


def test_agent_filter_finds_the_latest_conversation_past_the_recent_window(
    client, db_session, test_user
):
    """Talk lands on an agent's latest conversation, however old it is."""
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="latest-agent"
    )
    older = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type=agent.session_source_type,
        session_source_id=f"{agent.session_source_id}:older",
        started_at=datetime.now(UTC) - timedelta(days=40),
        last_activity_at=datetime.now(UTC) - timedelta(days=40),
    )
    _prompt(db_session, test_user, older)
    latest = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type=agent.session_source_type,
        session_source_id=f"{agent.session_source_id}:latest",
        started_at=datetime.now(UTC) - timedelta(days=30),
        last_activity_at=datetime.now(UTC) - timedelta(days=30),
    )
    _prompt(db_session, test_user, latest)
    other = _session(db_session, test_user)

    response = client.get(
        f"/api/v1/agent-sessions?status=all&limit=1&managed_agent_id={agent.id}"
    )
    assert response.status_code == 200, response.text
    assert _ids(response.json()) == [str(latest.id)]
    assert str(other.id) not in _ids(
        client.get(f"/api/v1/agent-sessions?managed_agent_id={agent.id}").json()
    )
    assert (
        client.get(f"/api/v1/agent-sessions?managed_agent_id={uuid.uuid4()}")
    ).status_code == 404
