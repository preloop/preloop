"""Typed prompts in Live come from the captured request, as in Replay."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session

from preloop.models import models
from tests.endpoints.test_agent_sessions import _session

NOW = datetime.now(UTC) - timedelta(minutes=30)


def ask(text: Any, **more: Any) -> dict[str, Any]:
    """One request message, as the gateway stores its preview."""
    return {"source": "request", "role": "user", "text": text, **more}


def reply(text: str, source: str = "response") -> dict[str, Any]:
    return {"source": source, "role": "assistant", "text": text}


class Recorder:
    """Write a session as the hooks and the gateway do."""

    def __init__(self, db: Session, user: models.User) -> None:
        self.db, self.user = db, user
        self.runtime = _session(db, user, prompt=None)
        self.at = 0

    def row(self, kind: str, **fields: Any) -> models.RuntimeSessionActivity:
        self.at += 1
        row = models.RuntimeSessionActivity(
            account_id=self.user.account_id,
            runtime_session_id=self.runtime.id,
            activity_type=kind,
            timestamp=fields.pop("timestamp", NOW + timedelta(seconds=self.at)),
            **fields,
        )
        self.db.add(row)
        self.db.commit()
        return row

    def typed(self, **fields: Any) -> models.RuntimeSessionActivity:
        """The hook reports that a person prompted, never the text."""
        return self.row("user_prompt", metadata_={"source": "claude_code"}, **fields)

    def call(self, *messages: dict[str, Any], **fields: Any) -> Any:
        meta = {"model_alias": "model-a", **fields.pop("meta", {})}
        if messages:
            meta["conversation_preview"] = {"messages": list(messages)}
        return self.row("model_gateway_call", metadata_=meta, **fields)

    @property
    def url(self) -> str:
        return f"/api/v1/runtime-sessions/{self.runtime.id}"


@pytest.fixture
def record(db_session: Session, test_user: models.User) -> Recorder:
    return Recorder(db_session, test_user)


def prompts(client: TestClient, record: Recorder, **params: Any) -> list[Any]:
    response = client.get(record.url + "/turns", params=params)
    assert response.status_code == 200, response.text
    return [turn["prompt"] for turn in response.json()["items"]]


def test_a_typed_prompt_is_read_from_its_request(
    client: TestClient, record: Recorder
) -> None:
    """Not the history it replays, nor what the harness adds around it."""
    record.typed()
    record.call(ask("Check the totals"), reply("Two are wrong."))
    record.typed()
    history = [ask("Check the totals"), reply("Two are wrong.", "request")]
    record.call(ask("Please write a 5-10 word title for the following conversation"))
    record.call(
        *history,
        ask("<system-reminder>Internal\nnote</system-reminder>\nFix both"),
        ask("<system-reminder>Another note</system-reminder>"),
        reply("Fixed."),
    )
    record.call(
        *history, ask("Fix both"), ask("file contents", tool_call_ids=["call-1"])
    )
    assert prompts(client, record) == ["Check the totals", "Fix both"]


def test_the_same_prompt_twice_shows_twice(
    client: TestClient, record: Recorder
) -> None:
    for _ in range(2):
        record.typed()
        record.call(ask("Continue"), reply("Done."))
    assert prompts(client, record) == ["Continue", "Continue"]


def test_a_long_turn_keeps_its_prompt(client: TestClient, record: Recorder) -> None:
    """Hundreds of calls can follow the prompt. It stays with the first."""
    record.typed()
    record.call(ask("Check every batch"), reply("Starting."))
    for index in range(60):
        record.call(
            ask("Check every batch"),
            reply("Starting.", "request"),
            ask(f"batch {index}", tool_call_ids=[f"call-{index}"]),
        )
    assert prompts(client, record) == ["Check every batch"]


def test_calls_without_hooks_show_each_prompt_once(
    client: TestClient, record: Recorder
) -> None:
    """Each call is a turn here, but only the first carries the prompt."""
    record.call(ask("List the files"), reply("Reading."))
    record.call(
        ask("List the files"),
        reply("Reading.", "request"),
        ask("a.txt", tool_call_ids=["call-1"]),
        reply("One file."),
    )
    # Rows written before the preview kept call ids: the request still says so.
    record.call(
        ask("List the files"),
        ask("b.txt"),
        meta={
            "request": {
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "tool_result", "content": "b.txt"}],
                    }
                ]
            }
        },
    )
    assert prompts(client, record) == ["List the files", None, None]


def test_a_prompt_that_was_not_captured_is_named(
    client: TestClient, record: Recorder
) -> None:
    """Capture off stores only the length. A turn still running says nothing."""
    record.typed()
    record.call(ask(None, redacted=True, original_length=12))
    record.typed()
    record.call()
    record.typed()
    items = client.get(record.url + "/turns").json()["items"]
    assert [item["prompt"] for item in items] == [None, None, None]
    assert [item["prompt_missing"] for item in items] == [True, True, False]


def test_captured_prompts_are_masked_and_bounded(
    client: TestClient, record: Recorder
) -> None:
    record.typed()
    record.call(ask("password=example-value " + "x" * 5000))
    response = client.get(record.url + "/turns")
    assert "example-value" not in response.text
    prompt = response.json()["items"][0]["prompt"]
    assert len(prompt) == 512 and prompt.endswith("…")


def test_live_reads_no_prompt_that_replay_refuses(
    client: TestClient, record: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Captured text ends at the same history limit in Live and Replay."""
    old = datetime.now(UTC) - timedelta(days=40)
    record.typed(timestamp=old)
    record.call(ask("An old question"), timestamp=old + timedelta(seconds=1))
    record.typed()
    record.call(ask("A new question"))
    assert prompts(client, record) == ["An old question", "A new question"]
    monkeypatch.setattr(
        "preloop.services.analytics_history.analytics_history_days",
        lambda *args, **kwargs: 30,
    )
    replay = client.get(record.url + "/gateway-events").text
    assert "A new question" in replay and "An old question" not in replay
    assert prompts(client, record) == [None, "A new question"]


def test_a_withheld_prompt_stays_withheld(
    client: TestClient, record: Recorder, db_session: Session
) -> None:
    """Text removed from a prompt row or its request does not come back."""
    typed = record.typed(summary="Removed later")
    call = record.call(ask("Removed later"))
    record.typed()
    other = record.call(ask("Removed too"))
    for source, kind in ((typed, "transcript_message"), (other, "gateway_event")):
        db_session.add(
            models.SessionSearchDocument(
                account_id=call.account_id,
                runtime_session_id=call.runtime_session_id,
                source_kind=kind,
                source_id=str(source.id),
                chunk_index=0,
                content="",
                content_hash=uuid4().hex,
                redaction_state="withheld",
                occurred_at=source.timestamp,
            )
        )
    db_session.commit()
    assert prompts(client, record) == [None, None]


@pytest.mark.parametrize(
    "address, kind",
    [
        ("/runtime-sessions", "transcript_message"),
        ("/runtime-sessions?query=Removed", "transcript_message"),
        ("/runtime-sessions/{id}", "transcript_message"),
        ("/agent-sessions", "user_prompt"),
    ],
)
def test_withheld_text_is_not_used_as_a_title(
    client: TestClient, record: Recorder, db_session: Session, address: str, kind: str
) -> None:
    """Nor does a later prompt stand in for the first one."""
    first = record.row(kind, summary="Removed later", metadata_={"role": "user"})
    record.row(kind, summary="Another question", metadata_={"role": "user"})
    record.call(ask("Removed later"))
    url = "/api/v1" + address.format(id=record.runtime.id)
    assert "Removed later" in client.get(url).text
    db_session.add(
        models.SessionSearchDocument(
            account_id=first.account_id,
            runtime_session_id=first.runtime_session_id,
            source_kind="transcript_message",
            source_id=str(first.id),
            chunk_index=0,
            content="",
            content_hash=uuid4().hex,
            redaction_state="withheld",
            occurred_at=first.timestamp,
        )
    )
    db_session.commit()
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert "Removed later" not in response.text
    assert "Another question" not in response.text
    assert (str(record.runtime.id) in response.text) is ("query" not in address)


def test_the_prompts_of_a_page_are_one_read(
    client: TestClient, record: Recorder, db_session: Session
) -> None:
    """The number of statements does not grow with the turns."""
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        statements.append(statement)

    seen: list[int] = []
    for turns in (2, 20):
        while record.at < turns * 2:
            record.typed()
            record.call(ask(f"Question {record.at}"))
        statements.clear()
        bind = db_session.get_bind()
        sa_event.listen(bind, "before_cursor_execute", count)
        try:
            assert all(prompts(client, record))
        finally:
            sa_event.remove(bind, "before_cursor_execute", count)
        seen.append(len(statements))
    assert seen[0] == seen[1]
