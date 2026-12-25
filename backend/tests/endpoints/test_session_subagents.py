"""Subagents are listed under the session that started them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session

from preloop.models import models

QUERY = "/api/v1/sessions/query"


class Family:
    """Write sessions with a lineage, as the gateway does."""

    def __init__(self, db: Session, user: models.User) -> None:
        self.db, self.user = db, user

    def add(
        self,
        parent: models.RuntimeSession | None = None,
        *,
        task: str | None = None,
        ago: timedelta = timedelta(0),
        **fields: Any,
    ) -> models.RuntimeSession:
        when = datetime.now(UTC) - ago
        row = models.RuntimeSession(
            account_id=self.user.account_id,
            session_source_type="claude_code",
            session_source_id=str(uuid4()),
            runtime_principal_name="Claude Code",
            started_at=when,
            last_activity_at=when,
            parent_session_id=parent.id if parent else None,
            **fields,
        )
        self.db.add(row)
        self.db.flush()
        if task:
            self.db.add(
                models.RuntimeSessionActivity(
                    account_id=self.user.account_id,
                    runtime_session_id=row.id,
                    activity_type="model_gateway_call",
                    timestamp=when,
                    metadata_={
                        "conversation_preview": {
                            "messages": [
                                {"source": "request", "role": "user", "text": task}
                            ]
                        }
                    },
                )
            )
        self.db.commit()
        return row


@pytest.fixture
def family(db_session: Session, test_user: models.User) -> Family:
    return Family(db_session, test_user)


def ask(client: TestClient, **query: Any) -> dict[str, Any]:
    response = client.post(QUERY, json=query)
    assert response.status_code == 200, response.text
    return response.json()


def ids(page: dict[str, Any]) -> set[str]:
    return {row["id"] for row in page["items"]}


def test_subagents_fold_under_their_parent_at_any_depth(
    client: TestClient, family: Family
) -> None:
    root = family.add(title="Plan the release")
    other = family.add(title="Another session")
    child = family.add(root, task="Check the changelog\nand report")
    done = family.add(root, task="Run the tests", ended_at=datetime.now(UTC))
    waits = family.add(root, task="Read the notes", ago=timedelta(hours=2))
    grandchild = family.add(child, task="Open each link", turn_state="your_turn")

    page = ask(client, nest=True)
    assert ids(page) == {str(root.id), str(other.id)}
    assert (page["total"], page["nested"]) == (2, 4)
    rows = {row["id"]: row for row in page["items"]}
    # One is quiet: neither running nor reported as finished.
    assert rows[str(root.id)]["subagents"] == {
        "total": 4,
        "running": 1,
        "finished": 2,
    }
    assert rows[str(other.id)]["subagents"] is None
    counted = ask(client, nest=True, count_only=True)
    assert (counted["total"], counted["nested"]) == (2, 4)

    children = ask(client, parent_id=str(root.id))
    assert ids(children) == {str(child.id), str(done.id), str(waits.id)}
    titles = {row["id"]: row["title"] for row in children["items"]}
    assert titles == {
        str(child.id): "Check the changelog",
        str(done.id): "Run the tests",
        str(waits.id): "Read the notes",
    }
    for row in children["items"]:
        assert row["is_subagent"]
        assert row["parent"] == {"id": str(root.id), "title": "Plan the release"}
    below = {row["id"]: row["subagents"] for row in children["items"]}
    assert below[str(child.id)] == {"total": 1, "running": 0, "finished": 1}
    assert ids(ask(client, parent_id=str(child.id))) == {str(grandchild.id)}

    # A client that does not ask for the fold keeps the flat list.
    flat = ask(client)
    assert (flat["total"], flat["nested"], len(flat["items"])) == (6, 0, 6)


def test_a_match_shows_when_its_parent_does_not_match(
    client: TestClient, family: Family
) -> None:
    """A filter must not hide the only session that answers it."""
    root = family.add(title="Quiet parent", ago=timedelta(hours=3))
    child = family.add(root, task="Still busy")
    page = ask(client, nest=True, filters={"state": "live"})
    assert ids(page) == {str(child.id)}
    assert (page["total"], page["nested"]) == (1, 0)
    assert page["items"][0]["parent"]["title"] == "Quiet parent"


@pytest.mark.parametrize("cap", [500, 1, 0])
def test_folded_and_lone_subagents_are_listed_together(
    client: TestClient, family: Family, monkeypatch: pytest.MonkeyPatch, cap: int
) -> None:
    """Naming the lone ones and looking them up give the same list."""
    monkeypatch.setattr("preloop.models.crud.session_collection.LONE_CAP", cap)
    root = family.add(title="Plan the release")
    family.add(root, task="Check the changelog")
    quiet = family.add(title="Quiet parent", ago=timedelta(hours=3))
    lone = family.add(quiet, task="Still busy")
    family.add(lone, task="Below the lone one")
    page = ask(client, nest=True, filters={"state": "live"})
    assert ids(page) == {str(root.id), str(lone.id)}
    assert (page["total"], page["nested"]) == (2, 2)


def test_one_session_names_its_parent_and_counts_its_subagents(
    client: TestClient, family: Family
) -> None:
    root = family.add(title="Plan the release")
    child = family.add(root, subagent_role="Explore")
    resolve = "/api/v1/sessions/resolve"
    parent = client.get(resolve, params={"session_id": str(root.id)}).json()
    assert parent["subagents"]["total"] == 1
    assert parent["parent"] is None
    row = client.get(resolve, params={"session_id": str(child.id)}).json()
    # Nothing was captured: the role is what is known.
    assert row["title"] == "Explore subagent"
    assert row["parent"]["id"] == str(root.id)


def test_a_title_needs_the_permission_to_read_what_was_said(
    client: TestClient, family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = family.add(title="Plan the release")
    family.add(root, task="Check the changelog")
    monkeypatch.setattr(
        "preloop.services.session_reader.can_search_session_content", lambda *_: False
    )
    [row] = ask(client, parent_id=str(root.id))["items"]
    assert row["title"] == "Subagent"


@pytest.mark.parametrize("kind", ["user_prompt", "transcript_message"])
@pytest.mark.parametrize("state", ["withheld", "metadata_only"])
@pytest.mark.parametrize("copy", ["request", "document"])
def test_a_withheld_prompt_is_no_title(
    client: TestClient,
    family: Family,
    db_session: Session,
    kind: str,
    state: str,
    copy: str,
) -> None:
    """The request that carried the prompt still has its text."""
    root = family.add(title="Plan the release")
    shown = family.add(root, task="Check the changelog")
    hidden = family.add(root, task="Removed later" if copy == "request" else None)
    typed = models.RuntimeSessionActivity(
        account_id=hidden.account_id,
        runtime_session_id=hidden.id,
        activity_type=kind,
        summary="Removed later",
        metadata_={"role": "user"},
        timestamp=hidden.started_at,
    )
    db_session.add(typed)
    db_session.flush()

    def document(source_id: str, content: str, redaction_state: str) -> None:
        db_session.add(
            models.SessionSearchDocument(
                account_id=hidden.account_id,
                runtime_session_id=hidden.id,
                source_kind="transcript_message",
                source_id=source_id,
                chunk_index=0,
                content=content,
                content_hash=uuid4().hex,
                role="user",
                redaction_state=redaction_state,
                occurred_at=hidden.started_at,
            )
        )

    document(str(typed.id), "", state)
    if copy == "document":
        document(str(uuid4()), "Removed later", "clear")
    db_session.commit()
    rows = {
        row["id"]: row["title"] for row in ask(client, parent_id=str(root.id))["items"]
    }
    assert rows == {
        str(shown.id): "Check the changelog",
        str(hidden.id): "Subagent",
    }


def test_a_hidden_parent_is_neither_named_nor_counted(
    client: TestClient, family: Family, db_session: Session, test_user: models.User
) -> None:
    """A member with own work only must not learn about another person's run."""
    from preloop.services import session_reader

    mine = models.ManagedAgent(
        account_id=test_user.account_id,
        display_name="Mine",
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id=str(uuid4()),
        owner_user_id=test_user.id,
        last_seen_at=datetime.now(UTC),
        lifecycle_updated_at=datetime.now(UTC),
    )
    db_session.add(mine)
    db_session.flush()
    root = family.add(title="Not visible")
    child = family.add(
        root,
        title="Visible",
        runtime_principal_type="managed_agent",
        runtime_principal_id=str(mine.id),
    )
    from dataclasses import replace

    scope = replace(session_reader.reader_scope(db_session, test_user), own_only=True)
    page = session_reader.read_page(
        db_session,
        test_user,
        session_reader.SessionQuery.model_validate({"nest": True}),
        scope=scope,
    )
    assert [row.id for row in page.items] == [str(child.id)]
    assert page.items[0].is_subagent
    assert page.items[0].parent is None
    assert "Not visible" not in page.model_dump_json()


def test_a_folded_list_pages_without_gaps(client: TestClient, family: Family) -> None:
    roots = [
        family.add(title=f"Session {n}", ago=timedelta(minutes=n)) for n in range(5)
    ]
    for root in roots:
        family.add(root, title="Below")
    seen: list[str] = []
    cursor = None
    while True:
        page = ask(client, nest=True, limit=2, cursor=cursor)
        seen += [row["id"] for row in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == [str(root.id) for root in roots]


def test_more_subagents_cost_no_more_statements(
    client: TestClient, family: Family, db_session: Session
) -> None:
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        statements.append(statement)

    seen = []
    for rows in (1, 12):
        for _ in range(rows):
            root = family.add(title="Root")
            family.add(family.add(root, task="One"), task="Two")
        statements.clear()
        bind = db_session.get_bind()
        sa_event.listen(bind, "before_cursor_execute", count)
        try:
            ask(client, nest=True)
        finally:
            sa_event.remove(bind, "before_cursor_execute", count)
        seen.append(len(statements))
    assert seen[0] == seen[1]
