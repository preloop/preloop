"""Workers that finished since a time, and the last thing a worker did."""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_inbox as api
from preloop.models import models
from preloop.models.crud import (
    crud_audit_log,
    crud_runtime_session_activity,
)
from preloop.services.model_gateway_events import ModelGatewayEventEmitter
from tests.api import test_console_inbox_workers as workers

add = workers.add
parent = workers.parent
Worker = workers.Worker
RESULTS = workers.RESULTS
COUNTS = RESULTS + "/results/counts"
SECRET = "sk-example0123456789abcdef"


def test_worker_counts_since_a_time_use_the_exit(
    client: TestClient, add: Callable[..., Worker], parent: models.RuntimeSession
) -> None:
    """Without ``since`` nothing changes. With it only later exits count."""
    now = workers.utcnow()
    old = now - timedelta(days=2)
    add("clean", exited_at=old, finalized_at=old)
    # Started long ago, finished now.
    add("clean", created_at=old)
    add("failed")
    add("needs_owner", running=True)

    def counts(**params: Any) -> dict[str, int]:
        response = client.get(COUNTS, params=params)
        assert response.status_code == 200, response.text
        found: dict[str, int] = response.json()["counts"]
        return found

    hour_ago = (now - timedelta(hours=1)).replace(tzinfo=UTC)
    everything = counts()
    assert everything["all"] == 4 and everything["clean"] == 2
    today = counts(since=hour_ago.isoformat())
    assert today == {"clean": 1, "failed": 1, "exceptions": 1, "all": 2}
    # The same moment in another offset, and without one.
    east = hour_ago.astimezone(tz=None).isoformat()
    assert counts(since=east) == today
    assert counts(since=hour_ago.replace(tzinfo=None).isoformat()) == today
    assert counts(since=(hour_ago + timedelta(hours=2)).isoformat())["all"] == 0
    assert counts(since=hour_ago.isoformat(), parent=str(uuid4()))["all"] == 0
    assert client.get(COUNTS, params={"since": "yesterday"}).status_code == 422
    edge = client.get(COUNTS, params={"since": "0001-01-01T00:00:00+14:00"})
    assert edge.status_code == 422


def capture(
    db: Session,
    spawn: models.SessionSpawn,
    *,
    calls: Sequence[tuple[str, str, Any]] = (),
    results: Sequence[tuple[str, Any]] = (),
    ago: int = 0,
) -> None:
    """Store one model call as the gateway does, with its own redaction."""
    request = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": key, "content": text}
                    for key, text in results
                ],
            }
        ]
    }
    response = {
        "content": [
            {"type": "tool_use", "id": key, "name": name, "input": value}
            for key, name, value in calls
        ]
    }
    db.add(
        models.RuntimeSessionActivity(
            account_id=spawn.account_id,
            runtime_session_id=spawn.runtime_session_id,
            activity_type="model_gateway_call",
            metadata_={
                "tools": ModelGatewayEventEmitter(db)._extract_structured_tools(
                    request, response
                )
            },
            timestamp=datetime.now(UTC) - timedelta(seconds=ago),
        )
    )
    db.flush()


def last_step(client: TestClient, spawn: models.SessionSpawn) -> Any:
    """Read the step from both single-item reads, which must agree."""
    node = client.get(f"{RESULTS}/spawns/{spawn.id}")
    assert node.status_code == 200, node.text
    row = workers.items(client, q=workers.key(spawn))[workers.key(spawn)]
    assert row["evidence"]["last_step"] == node.json()["last_step"]
    return node.json()["last_step"]


@pytest.mark.parametrize("state", ["failed", "needs_owner", None])
def test_the_last_step_pairs_a_call_with_its_result(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    state: str | None,
) -> None:
    """The newest call wins, and later model calls only add its result."""
    spawn, _ = add(state)
    assert last_step(client, spawn) is None
    capture(db_session, spawn, calls=[("a", "Read", {"path": "README.md"})], ago=30)
    capture(
        db_session,
        spawn,
        calls=[("b", "Read", {"path": "x"}), ("c", "Bash", {"command": "make docs"})],
        results=[("a", "old text")],
        ago=20,
    )
    capture(
        db_session,
        spawn,
        results=[("b", "x"), ("c", [{"type": "text", "text": "exit 2"}])],
        ago=10,
    )
    step = last_step(client, spawn)
    assert step["tool"] == "Bash"
    assert "make docs" in step["input"]
    assert step["output"] == "exit 2"
    # The gate records the same call a moment later, under its short name.
    crud_runtime_session_activity.log_tool_call(
        db_session,
        account_id=spawn.account_id,
        runtime_session_id=spawn.runtime_session_id,
        server_name="claude_code",
        tool_name="Bash",
        status="allowed",
        metadata={"origin": "native_hook"},
    )
    assert last_step(client, spawn) == step


def test_a_clean_worker_and_a_list_carry_no_step(
    db_session: Session, client: TestClient, add: Callable[..., Worker]
) -> None:
    """Only failures and questions are read, and only one at a time."""
    clean, _ = add("clean", outcome={"summary": "Done"})
    capture(db_session, clean, calls=[("a", "Bash", {"command": "true"})])
    node = client.get(f"{RESULTS}/spawns/{clean.id}").json()
    assert node["last_step"] is None
    never, _ = add("failed", registered=False)
    assert last_step(client, never) is None
    failed, _ = add("failed")
    capture(db_session, failed, calls=[("a", "Bash", {"command": "false"})])
    assert last_step(client, failed)["output"] is None
    for row in workers.items(client).values():
        assert "last_step" not in row["evidence"]
    for row in client.get(RESULTS + "/results").json()["items"]:
        assert "last_step" not in row


def test_listing_workers_costs_no_query_per_row(
    db_session: Session, client: TestClient, add: Callable[..., Worker]
) -> None:
    """The list reads no session, however many failures it shows."""

    def queries(**params: Any) -> list[str]:
        seen: list[str] = []
        # Adding rows expires what this shared session holds. Load it again, and
        # fill the per-process caches, before counting.
        workers.items(client, **params)

        def note(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
            seen.append(statement)

        connection = db_session.connection()
        event.listen(connection, "before_cursor_execute", note)
        try:
            workers.items(client, **params)
        finally:
            event.remove(connection, "before_cursor_execute", note)
        return seen

    first, _ = add("failed")
    capture(db_session, first, calls=[("a", "Bash", {"command": "false"})])
    one = workers.key(first)
    listed, single = len(queries()), len(queries(q=one))
    assert single > listed
    for _ in range(9):
        spawn, _ = add("failed")
        capture(db_session, spawn, calls=[("a", "Bash", {"command": "false"})])
    print(f"list: {listed} queries, single item: {single}")
    assert len(queries()) == listed
    assert len(queries(q=one)) == single


@pytest.mark.parametrize(
    ("data", "result", "asked", "answered"),
    [
        (
            {"type": "tool_use", "id": "t1", "input": {"command": "make docs"}},
            {"type": "tool_result", "tool_use_id": "t1", "content": "exit 2"},
            "make docs",
            "exit 2",
        ),
        (
            {"toolCallId": "t1", "arguments": {"command": "make docs"}},
            {"toolCallId": "t1", "result": {"content": "exit 2"}},
            "make docs",
            "exit 2",
        ),
        (
            {"type": "tool_use", "id": "t1", "input": {"command": "make docs"}},
            {"type": "tool_result", "tool_use_id": "t2", "content": "other"},
            "make docs",
            None,
        ),
    ],
)
def test_a_runner_session_keeps_both_parts_itself(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    data: dict[str, Any],
    result: dict[str, Any],
    asked: str,
    answered: str | None,
) -> None:
    """The rows of a runner are matched by the harness's own call id."""
    spawn, _ = add("failed")
    now = datetime.now(UTC)
    for kind, found in (("tool_call", data), ("tool_result", result)):
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=spawn.account_id,
                runtime_session_id=spawn.runtime_session_id,
                activity_type=kind,
                tool_name="Bash" if kind == "tool_call" else None,
                metadata_={"payload": {"data": found}},
                timestamp=now,
            )
        )
        now += timedelta(seconds=1)
    db_session.flush()
    step = last_step(client, spawn)
    assert step["tool"] == "Bash" and asked in step["input"]
    assert step["output"] == answered


def test_a_result_is_found_behind_many_others(
    db_session: Session, client: TestClient, add: Callable[..., Worker]
) -> None:
    """Parallel calls may put any number of results before the right one."""
    spawn, _ = add("failed")
    now = datetime.now(UTC)
    rows: list[tuple[str, dict[str, Any]]] = [
        ("tool_call", {"id": "mine", "input": {"command": "make docs"}}),
        *(("tool_result", {"id": f"other-{n}", "content": "no"}) for n in range(15)),
        ("tool_result", {"tool_use_id": "mine", "content": "exit 2"}),
    ]
    for offset, (kind, data) in enumerate(rows):
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=spawn.account_id,
                runtime_session_id=spawn.runtime_session_id,
                activity_type=kind,
                tool_name="Bash" if kind == "tool_call" else None,
                metadata_={"payload": {"data": data}},
                timestamp=now + timedelta(seconds=offset),
            )
        )
    db_session.flush()
    assert last_step(client, spawn)["output"] == "exit 2"


@pytest.mark.parametrize(
    ("server", "tool", "metadata", "expected"),
    [
        # The server tells the two apart.
        ("alpha", "search", {}, "from alpha"),
        ("beta", "search", {}, "from beta"),
        # So does the harness's id, whatever the name.
        ("native", "search", {"tool_use_id": "a"}, "from alpha"),
        # Governed tools reach the agent through one server.
        ("tracker", "update_issue", {}, "from preloop"),
        # A third server's tool is none of these. Its own row is shown.
        ("gamma", "search", {}, "row summary"),
    ],
)
def test_a_tool_of_the_same_name_on_another_server_is_not_mixed_up(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    server: str,
    tool: str,
    metadata: dict[str, Any],
    expected: str,
) -> None:
    """One answer may call the same short name on two servers."""
    spawn, _ = add("failed")
    calls = [
        ("a", "mcp__alpha__search", {"q": "one"}),
        ("p", "mcp__preloop__update_issue", {"q": "two"}),
        ("b", "mcp__beta__search", {"q": "three"}),
    ]
    results = [("a", "from alpha"), ("p", "from preloop"), ("b", "from beta")]
    capture(db_session, spawn, calls=calls, ago=20)
    capture(db_session, spawn, results=results, ago=10)
    crud_runtime_session_activity.log_tool_call(
        db_session,
        account_id=spawn.account_id,
        runtime_session_id=spawn.runtime_session_id,
        server_name=server,
        tool_name=tool,
        status="failed",
        summary="row summary",
        metadata=metadata,
    )
    assert last_step(client, spawn)["output"] == expected


def test_a_governed_call_takes_its_input_from_the_audit_log(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The timeline has no arguments. The audit log does, for who may read it."""
    from preloop.services import evidence_selection

    spawn, _ = add("failed")
    call = {"correlation_id": uuid4().hex}
    crud_audit_log.log_action(
        db_session,
        account_id=spawn.account_id,
        action="tool_call",
        resource_type="tool",
        status="failure",
        details={
            **call,
            "runtime_session_id": str(spawn.runtime_session_id),
            "tool_args": {"issue": "12", "password": "opensesame", "note": SECRET},
        },
    )
    crud_runtime_session_activity.log_tool_call(
        db_session,
        account_id=spawn.account_id,
        runtime_session_id=spawn.runtime_session_id,
        server_name="tracker",
        tool_name="update_issue",
        status="failed",
        summary=f"Refused with {SECRET}",
        metadata=call,
    )
    step = last_step(client, spawn)
    assert step["tool"] == "update_issue" and '"issue": "12"' in step["input"]
    assert step["output"].startswith("Refused with")
    assert SECRET not in str(step) and "opensesame" not in str(step)

    monkeypatch.setattr(evidence_selection, "agent_fact_allowed", lambda *_: False)
    step = last_step(client, spawn)
    assert step["input"] is None and step["output"]


@pytest.mark.parametrize(
    "text",
    [
        f"export KEY={SECRET}",
        "Authorization: Bearer abcdef0123456789",
        '{"password": "opensesame-example"}',
        "x" * 485 + " " + SECRET,
        "-----BEGIN RSA PRIVATE KEY-----\nMIIexample0123456789\n",
    ],
)
def test_secrets_do_not_come_through(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    text: str,
) -> None:
    """Rows stored without redaction are redacted on the way out, before the cut."""
    spawn, _ = add("failed")
    entry = {"call_id": "a", "name": "Bash", "source": "response"}
    db_session.add(
        models.RuntimeSessionActivity(
            account_id=spawn.account_id,
            runtime_session_id=spawn.runtime_session_id,
            activity_type="model_gateway_call",
            metadata_={
                "tools": [
                    {**entry, "kind": "call", "text": text},
                    {**entry, "kind": "result", "text": text},
                ]
            },
        )
    )
    db_session.flush()
    step = last_step(client, spawn)
    for part in (step["input"], step["output"]):
        assert "REDACTED" in part or "Hidden" in part or part.endswith("…")
        assert len(part) <= 500
        for secret in ("sk-exam", "abcdef0123", "opensesame", "MIIexample"):
            assert secret not in part


def test_a_secret_inside_a_text_block_does_not_come_through(
    db_session: Session, client: TestClient, add: Callable[..., Worker]
) -> None:
    """Unpacking the blocks of a result keeps both kinds of redaction."""
    spawn, _ = add("failed")
    capture(db_session, spawn, calls=[("a", "Bash", {"command": "env"})], ago=20)
    blocks = [{"type": "text", "text": '{"password": "hunter-example", "ok": 1}'}]
    capture(db_session, spawn, results=[("a", blocks)], ago=10)
    assert "hunter-example" not in last_step(client, spawn)["output"]
    other, _ = add("failed")
    capture(db_session, other, calls=[("b", "Bash", {"command": "env"})], ago=20)
    blocks = [{"type": "text", "text": f"key {SECRET}"}, {"type": "text", "text": "x"}]
    capture(db_session, other, results=[("b", blocks)], ago=10)
    output = last_step(client, other)["output"]
    assert SECRET not in output and output.endswith("x")


def test_long_parts_are_cut_and_withheld_content_is_null(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At most 500 characters, and no placeholder when capture is off."""
    from preloop.config import settings

    spawn, _ = add("failed")
    capture(
        db_session,
        spawn,
        calls=[("a", "Bash", {"command": "ß" * 900})],
        ago=5,
    )
    step = last_step(client, spawn)
    assert len(step["input"]) == 500 and step["input"].endswith("…")
    monkeypatch.setattr(settings, "model_gateway_capture_content", False)
    capture(db_session, spawn, calls=[("b", "Bash", {"command": "make"})])
    assert last_step(client, spawn) == {"tool": "Bash", "input": None, "output": None}


def test_the_step_is_as_visible_as_the_session(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Own-work members and private sessions follow the transcript's rules."""
    from sqlalchemy import select

    from preloop.api.endpoints import session_supervision as supervision
    from preloop.services import member_scope, session_reader

    agent = models.ManagedAgent(
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        display_name="Mine",
        agent_kind="opencode",
        session_source_type="opencode",
        session_source_id=f"mine-{uuid4().hex}",
        lifecycle_updated_at=workers.utcnow(),
        last_seen_at=workers.utcnow(),
        lifecycle_state="active",
    )
    db_session.add(agent)
    db_session.flush()
    mine, _ = add("failed")
    theirs, _ = add("failed")
    child = db_session.get(models.RuntimeSession, mine.runtime_session_id)
    assert child is not None
    child.session_source_id = f"{agent.session_source_id}:child"
    for spawn in (mine, theirs):
        capture(db_session, spawn, calls=[("a", "Bash", {"command": "make"})])
    assert last_step(client, theirs)["tool"] == "Bash"

    with monkeypatch.context() as patch:
        for module in (api, supervision, member_scope, session_reader):
            patch.setattr(module, "own_work_user_id", lambda *_: test_user.id)
        assert last_step(client, mine)["tool"] == "Bash"
        assert client.get(f"{RESULTS}/spawns/{theirs.id}").status_code == 404
        assert workers.items(client, q=workers.key(theirs)) == {}

    # The worker is listed, but its transcript is refused: the step goes too.
    with monkeypatch.context() as patch:
        patch.setattr(session_reader, "own_work_user_id", lambda *_: test_user.id)
        turns = client.get(
            f"/api/v1/runtime-sessions/{theirs.runtime_session_id}/turns"
        )
        assert turns.status_code == 404
        assert last_step(client, theirs) is None

    with monkeypatch.context() as patch:
        patch.setattr(
            "preloop.models.crud.agent_settings.history_owner",
            lambda *_: (uuid4(), uuid4()),
        )
        patch.setattr(
            "preloop.models.crud.agent_settings.private_aliases",
            lambda *_: [
                select(models.RuntimeSession.id).where(
                    models.RuntimeSession.id == theirs.runtime_session_id
                )
            ],
        )
        assert client.get(f"{RESULTS}/spawns/{theirs.id}").status_code == 404
        assert workers.items(client, q=workers.key(theirs)) == {}
