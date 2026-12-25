"""A session's calls show what they did to readers of the audit log."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session

from preloop.api.endpoints import account
from preloop.models import models
from preloop.models.crud import (
    crud_audit_log,
    crud_runtime_session,
    crud_runtime_session_activity,
)
from preloop.services import evidence_selection
from preloop.services.audit.service import AuditService


class Calls:
    """One session with calls on its timeline and, for some, in the audit log."""

    def __init__(self, db: Session, user: models.User) -> None:
        self.db, self.user = db, user
        self.session = self.start()
        app = FastAPI()
        app.include_router(account.router)
        app.dependency_overrides[account.get_current_active_user] = lambda: user
        app.dependency_overrides[account.get_db_session] = lambda: db
        self.client = TestClient(app)

    def start(self) -> models.RuntimeSession:
        return crud_runtime_session.upsert_by_source(
            self.db,
            account_id=self.user.account_id,
            session_source_type="test",
            session_source_id=str(uuid4()),
            last_activity_at=datetime.now(UTC),
        )

    def add(self, name: str, when: datetime | None = None, **metadata: Any) -> str:
        row = crud_runtime_session_activity.log_tool_call(
            self.db,
            account_id=self.user.account_id,
            runtime_session_id=self.session.id,
            server_name="example",
            tool_name=name,
            status="allowed",
            metadata=metadata,
            timestamp=when or datetime.now(UTC),
        )
        return str(row.id)

    def audit(self, args: dict[str, Any], action: str = "allow", **details: Any) -> str:
        """Record a rule decision with the writer that masks its arguments."""
        AuditService().log_policy_decision(
            self.db,
            account_id=self.user.account_id,
            tool_name="Example",
            action=action,
            tool_args=args,
            extra_details={"runtime_session_id": str(self.session.id), **details},
        )
        row = (
            self.db.query(models.AuditLog)
            .filter(models.AuditLog.account_id == self.user.account_id)
            .order_by(models.AuditLog.timestamp.desc())
            .first()
        )
        return str(row.id)

    def read(self, query: str = "arguments=true&page_by_turn=true") -> dict[str, Any]:
        reply = self.client.get(f"/runtime-sessions/{self.session.id}/activity?{query}")
        assert reply.status_code == 200, reply.text
        return {item["activity_id"]: item for item in reply.json()["items"]}


@pytest.fixture
def calls(db_session: Session, test_user: models.User) -> Calls:
    return Calls(db_session, test_user)


def test_calls_show_what_the_audit_log_shows(calls: Calls) -> None:
    """Masked values stay masked, and a missing record says so."""
    hook = calls.add("Bash", call_id="call-a")
    event_id = calls.audit(
        {"command": "make check", "api_key": "synthetic", "env": {"password": "x"}},
        call_id="call-a",
    )
    gateway = calls.add("lookup", correlation_id="call-b")
    calls.audit({"id": 7}, correlation_id="call-b")
    unlinked = calls.add("old", arguments_summary={"command": 4})

    shown = calls.read()
    assert shown[hook]["arguments"] == {
        "command": "make check",
        "api_key": "Hidden",
        "env": {"password": "Hidden"},
    }
    assert shown[hook]["arguments_state"] == "recorded"
    assert shown[hook]["audit_event_id"] == event_id
    assert shown[gateway]["arguments"] == {"id": 7}
    assert shown[unlinked]["arguments"] is None
    assert shown[unlinked]["arguments_state"] == "absent"
    # Other readers of the timeline get what they always got.
    assert calls.read("page_by_turn=true")[hook]["arguments_state"] is None


def test_values_need_the_audit_permission(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader without it learns why, and not whether the values exist."""
    asked = []

    def allowed(db: Session, user: models.User, permission: str) -> bool:
        asked.append(permission)
        return False

    monkeypatch.setattr(evidence_selection, "agent_fact_allowed", allowed)
    known = calls.add("Bash", call_id="call-a")
    calls.audit({"command": "make check"}, call_id="call-a")
    unknown = calls.add("Bash")
    shown = calls.read()
    assert asked == ["view_audit_logs"]
    for id_ in (known, unknown):
        assert shown[id_]["arguments"] is None
        assert shown[id_]["audit_event_id"] is None
        assert shown[id_]["arguments_state"] == "withheld"


def test_a_call_never_shows_another_sessions_values(calls: Calls) -> None:
    """The id alone is not enough: account and session must match as well."""
    mine = calls.add("Bash", call_id="same")
    other = calls.start()
    calls.audit({"command": "other"}, call_id="same", runtime_session_id=str(other.id))
    assert calls.read()[mine]["arguments_state"] == "absent"


def test_long_and_reduced_arguments_say_so(calls: Calls) -> None:
    """A long command is a preview here, and the audit event has the rest."""
    long = calls.add("Write", call_id="long")
    calls.audit({"path": "a.txt", "content": "x" * 9000, "zz_after": 1}, call_id="long")
    named = calls.add("send", call_id="named")
    calls.audit(
        {"_preloop_reference": True, "arg_keys": ["to", "body"]}, call_id="named"
    )
    shown = calls.read()
    assert shown[long]["arguments"]["path"] == "a.txt"
    assert len(shown[long]["arguments"]["content"]) < 4100
    assert "zz_after" not in shown[long]["arguments"]
    assert shown[long]["arguments_state"] == "cut"
    assert shown[long]["audit_event_id"]
    assert shown[named]["arguments"] is None
    assert shown[named]["arguments_state"] == "names_only"


def test_the_ran_call_wins_and_a_wait_is_covered(calls: Calls) -> None:
    """One call can have a decision hours before the row of its result."""
    now = datetime.now(UTC)
    held = calls.add("Bash", now, call_id="held", duration_ms=40 * 3_600_000)
    calls.audit({"command": "asked"}, "require_approval", call_id="held")
    row = (
        calls.db.query(models.AuditLog)
        .filter(models.AuditLog.account_id == calls.user.account_id)
        .one()
    )
    row.timestamp = (now - timedelta(hours=40)).replace(tzinfo=None)
    calls.db.flush()
    assert calls.read()[held]["arguments"] == {"command": "asked"}

    ran = crud_audit_log.log_action(
        calls.db,
        account_id=calls.user.account_id,
        user_id=None,
        action="tool_call",
        resource_type="tool",
        resource_id="Bash",
        status="executed",
        details={
            "tool_args": {"command": "ran"},
            "runtime_session_id": str(calls.session.id),
            "call_id": "held",
        },
        commit=False,
    )
    calls.db.flush()
    shown = calls.read()[held]
    assert shown["arguments"] == {"command": "ran"}
    assert shown["audit_event_id"] == str(ran.id)


def test_a_page_of_calls_costs_one_more_read(calls: Calls) -> None:
    """The audit log is read once for a page, however many calls it has."""
    for number in range(12):
        calls.add("Bash", call_id=f"call-{number}")
        calls.audit({"command": f"step {number}"}, call_id=f"call-{number}")
    statements: list[str] = []
    engine = calls.db.get_bind()

    def seen(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    sa_event.listen(engine, "before_cursor_execute", seen)
    try:
        shown = calls.read()
    finally:
        sa_event.remove(engine, "before_cursor_execute", seen)
    states = [i["arguments_state"] for i in shown.values() if i["tool_name"]]
    assert states == ["recorded"] * 12
    assert sum("FROM audit_log" in statement for statement in statements) == 1
