"""Audit log filters, retention, file isolation and one-use evidence."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
import tarfile
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account_halt,
    crud_audit_log,
    crud_runtime_session,
    audit_events,
    crud_user,
    evidence_job as jobs,
)
from preloop.models.crud import runtime_session_artifact as files
from preloop.services import record_signing, retention_export
from preloop.services.evidence_job import snapshot
from preloop.services.evidence_selection import EvidenceSelection

EVENTS = "/api/v1/audit-logs/events"
# Counts below the cap are exact.
EXACT = {"matched_more": False, "total_more": False}
EXPORT = "/api/v1/retention/evidence"
NOW = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
START = NOW - timedelta(days=1)
WINDOW = {"start": START.isoformat(), "end": NOW.isoformat()}


@pytest.fixture
def console(client: TestClient) -> TestClient:
    """Enable the new frame for this authenticated person only."""
    me = "/api/v1/console/me"
    revision = client.get(me).json()["revision"]
    assert client.patch(me, json={"new_console": True, "revision": revision}).is_success
    return client


def event(
    db: Session, user: models.User, when: datetime, **details: Any
) -> models.AuditLog:
    """Record a synthetic call using the real audit writer."""
    log = crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action="tool_call",
        resource_type="tool",
        resource_id="lookup",
        status="success",
        details=details,
        commit=False,
    )
    log.timestamp = when.replace(tzinfo=None)
    db.flush()
    return log


def test_frame_off(client: TestClient) -> None:
    """New reads require the switch while old reads remain available."""
    assert client.post(EVENTS + "/page", json=WINDOW).status_code == 403
    assert client.get("/api/v1/audit-logs/grouped").status_code == 200


@pytest.mark.parametrize("field", ["tool_args", "arguments"])
def test_group_marks_masked_call_arguments(
    console: TestClient, db_session: Session, test_user: models.User, field: str
) -> None:
    """Distinguish a display mask from a literal argument with the same text."""
    for key, value, masked in [
        ("password", "[REDACTED]", True),
        ("visibility", "Hidden", False),
    ]:
        args = {"nested": [{key: value}]}
        call = event(db_session, test_user, START, **{field: args})
        group = console.get(EVENTS + "/group", params={"reference": str(call.id)})
        details = group.json()["items"][0]["details"]
        assert details[field] == {"nested": [{key: "Hidden"}]}
        assert details.get("tool_args_redacted", False) is masked
        assert call.details[field] == args


def test_deep_child_and_cursor(
    console: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Find a deep child across dates, count groups and retain equal timestamps."""
    first = event(db_session, test_user, START, correlation_id="same")
    child = event(
        db_session, test_user, START - timedelta(days=50), correlation_id="same"
    )
    for _ in range(55):
        event(db_session, test_user, START, agent_name="Example")
    event(db_session, test_user, NOW, agent_name="Example")
    page = console.post(EVENTS + "/page", json=WINDOW).json()
    assert len(page["items"]) == 50
    second = console.post(
        EVENTS + "/page", params={"cursor": page["nextCursor"]}, json=WINDOW
    ).json()
    assert len({r["id"] for r in page["items"] + second["items"]}) == 56
    assert console.post(
        EVENTS + "/count", json={**WINDOW, "q": "example", "agent": "Example"}
    ).json() == {"matched": 55, "total": 56, **EXACT}
    for ref in (str(child.id), "same"):
        group = console.get(EVENTS + "/group", params={"reference": ref}).json()
        assert {r["id"] for r in group["items"]} == {str(child.id), str(first.id)}
    assert (
        console.get(EVENTS + "/group", params={"reference": str(uuid4())}).status_code
        == 404
    )


def test_capped_count_says_more(
    console: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A count that passes the cap is marked; the base total stays exact."""
    monkeypatch.setattr(audit_events, "COUNT_CAP", 5)
    for _ in range(8):
        event(db_session, test_user, START, agent_name="Example")
    event(db_session, test_user, START)
    assert console.post(
        EVENTS + "/count", json={**WINDOW, "agent": "Example"}
    ).json() == {"matched": 5, "total": 9, "matched_more": True, "total_more": False}


def agent_calls(
    db: Session, user: models.User, agent_id: UUID, name: str
) -> list[models.AuditLog]:
    """Record five calls of one agent, one per outcome, as enforcement does."""
    workflow = models.ApprovalWorkflow(
        account_id=user.account_id,
        name=f"Review {uuid4()}",
        approval_type="manual",
        channel="email",
    )
    db.add(workflow)
    db.flush()
    principal = {
        "runtime_principal_type": "managed_agent",
        "runtime_principal_id": str(agent_id),
        "runtime_principal_name": name,
    }
    rows = []
    for status, outcome in (
        ("executed", "allow"),
        ("executed", "approved"),
        ("declined", "declined"),
        ("declined", "deny"),
        ("declined", "tool_set"),
    ):
        details: dict[str, Any] = {**principal, "correlation_id": str(uuid4())}
        if outcome in ("approved", "declined"):
            db.add(
                models.ApprovalRequest(
                    account_id=user.account_id,
                    approval_workflow_id=workflow.id,
                    tool_name="lookup",
                    tool_args={},
                    status=outcome,
                    correlation_id=details["correlation_id"],
                    managed_agent_id=agent_id,
                    managed_agent_name=name,
                    requested_at=START.replace(tzinfo=None),
                )
            )
        if outcome == "tool_set":
            # This refusal names the agent by id and has no principal type.
            details = {
                "managed_agent_id": str(agent_id),
                "runtime_principal_name": name,
                "reason_code": "tool_set_denied",
            }
        log = crud_audit_log.log_action(
            db,
            account_id=user.account_id,
            user_id=None,
            action="tool_call",
            resource_type="tool",
            resource_id="lookup",
            status=status,
            details=details,
            commit=False,
        )
        log.timestamp = START.replace(tzinfo=None)
        rows.append(log)
    db.flush()
    return rows


def test_enrolled_agent_and_owner_are_named_for_its_own_calls(
    console: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key of an enrolled agent carries the agent's own runtime kind."""
    agent = models.ManagedAgent(
        account_id=test_user.account_id,
        display_name="Build bot",
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id=f"source-{uuid4()}",
        owner_user_id=test_user.id,
        last_seen_at=START.replace(tzinfo=None),
        lifecycle_updated_at=START.replace(tzinfo=None),
    )
    db_session.add(agent)
    db_session.flush()
    rows = {}
    for action, details in (
        (
            "model_gateway_request",
            {
                "runtime_principal_type": "claude_code",
                "runtime_principal_id": agent.session_source_id,
                "runtime_principal_name": "Build bot",
                "api_key_name": "Build key",
                "total_tokens": 120,
                "estimated_cost": 0.25,
            },
        ),
        (
            "policy_allow",
            {"managed_agent_id": str(agent.id), "managed_agent_name": "Build bot"},
        ),
        # A bare key and an outside client are not agents.
        (
            "session_timeout",
            {"runtime_principal_type": "api_key", "runtime_principal_name": "CI key"},
        ),
    ):
        log = crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            user_id=None,
            action=action,
            resource_type="example",
            resource_id="example",
            status="success",
            details=details,
            commit=False,
        )
        log.timestamp = START.replace(tzinfo=None)
        rows[action] = log
    db_session.flush()

    def page(**chosen: Any) -> dict[str, dict[str, Any]]:
        body = console.post(EVENTS + "/page", json={**WINDOW, **chosen}).json()
        return {item["action"]: item for item in body["items"]}

    owner = test_user.full_name or test_user.username
    shown = page()
    for action in ("model_gateway_request", "policy_allow"):
        assert (shown[action]["actor"], shown[action]["actor_kind"]) == (
            "Build bot",
            "agent",
        )
        assert shown[action]["agent_owner"] == owner
    assert shown["session_timeout"]["actor"] is None
    assert shown["session_timeout"]["agent_owner"] is None
    assert shown["model_gateway_request"]["details"]["estimated_cost"] == 0.25
    for chosen in ({"actor": "Build bot"}, {"agent": "Build bot"}, {"q": "build bot"}):
        assert set(page(**chosen)) == {"model_gateway_request", "policy_allow"}, chosen

    # Prices need their own permission; the counts do not.
    monkeypatch.setattr(
        "preloop.services.evidence_selection.can_view_session_cost",
        lambda db, user: False,
    )
    details = page()["model_gateway_request"]["details"]
    assert "estimated_cost" not in details
    assert details["total_tokens"] == 120
    assert details["api_key_name"] == "Build key"


def test_agent_is_named_and_found_for_every_outcome(
    console: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The agent behind a call is its actor, and every search finds all calls."""
    agent = models.ManagedAgent(
        account_id=test_user.account_id,
        display_name="Renamed since",
        agent_kind="custom",
        session_source_type="custom",
        session_source_id=f"custom:{uuid4()}",
        last_seen_at=START.replace(tzinfo=None),
        lifecycle_updated_at=START.replace(tzinfo=None),
    )
    db_session.add(agent)
    db_session.flush()
    calls = agent_calls(db_session, test_user, agent.id, "Orders bot")
    ids = {str(row.id) for row in calls}
    agent_calls(db_session, test_user, uuid4(), "Support bot")
    # A key's label is not an agent identity, however much it looks like one.
    event(db_session, test_user, START, api_key_name="Orders bot credential")
    system = crud_audit_log.log_action(
        db_session,
        account_id=test_user.account_id,
        user_id=None,
        action="session_timeout",
        resource_type="session",
        resource_id="s",
        status="success",
        details={"api_key_name": "Orders bot credential"},
        commit=False,
    )
    system.timestamp = START.replace(tzinfo=None)
    db_session.flush()

    page = console.post(EVENTS + "/page", json=WINDOW).json()["items"]
    actors = {item["id"]: (item["actor"], item["actor_kind"]) for item in page}
    assert {actors[i] for i in ids} == {("Orders bot", "agent")}
    assert actors[str(system.id)] == (None, None)

    for chosen in (
        {"q": "orders bot"},
        {"agent": "Orders bot"},
        {"agent": str(agent.id)},
        {"actor": "Orders bot"},
    ):
        selection = {**WINDOW, **chosen}
        found = console.post(EVENTS + "/page", json=selection).json()["items"]
        assert {item["id"] for item in found} == ids, chosen
        count = console.post(EVENTS + "/count", json=selection).json()
        assert count["matched"] == 5, chosen
        exported = snapshot(
            db_session,
            test_user.account,
            test_user,
            EvidenceSelection.model_validate({"events": selection}),
        )
        lines = [
            json.loads(line)
            for line in exported.bodies["events.jsonl"].decode().splitlines()
        ]
        assert {line["id"] for line in lines} == ids, chosen
        assert {line["actor"] for line in lines} == {"Orders bot"}


def test_agent_search_stays_in_the_account(
    console: TestClient, db_session: Session, test_viewer_user: models.User
) -> None:
    """Another account's agent is never named or counted here."""
    agent = uuid4()
    agent_calls(db_session, test_viewer_user, agent, "Orders bot")
    for chosen in ({"q": "Orders bot"}, {"agent": str(agent)}):
        selection = {**WINDOW, **chosen}
        assert console.post(EVENTS + "/page", json=selection).json()["items"] == []
        assert console.post(EVENTS + "/count", json=selection).json()["matched"] == 0


def make_job(client: TestClient, selection: dict[str, Any]) -> dict[str, Any]:
    """Accept an exact reviewed digest."""
    review = client.post(EXPORT + "/preview", json=selection)
    assert review.is_success, review.text
    result = client.post(
        EXPORT + "/jobs",
        json={"digest": review.json()["digest"], "selection": selection},
    )
    assert result.status_code == 201, result.text
    return dict(result.json())


def test_selection_and_history(
    console: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Another agent and midnight are excluded, and a retired key still verifies."""
    chosen = event(db_session, test_user, START, agent_name="One", password="omit-me")
    event(db_session, test_user, START, agent_name="Two")
    event(db_session, test_user, NOW, agent_name="One")
    selection = {"events": {**WINDOW, "agent": "One"}}
    job = make_job(console, selection)
    record_signing.rotate_key(
        db_session, account_id=test_user.account_id, user_id=test_user.id
    )
    url = EXPORT + "/jobs/" + job["job_id"] + "/download"
    download = console.post(url)
    assert download.is_success
    assert (
        sha256(download.content).hexdigest()
        == download.headers["X-Preloop-Archive-Sha256"]
    )
    with tarfile.open(fileobj=BytesIO(download.content)) as archive:

        def read(name: str) -> bytes:
            member = archive.extractfile(name)
            assert member
            return member.read()

        manifest = json.loads(read("manifest.json"))
        assert manifest["counts"]["events"] == 1
        assert json.loads(read("events.jsonl"))["id"] == str(chosen.id)
        assert b"omit-me" not in read("events.jsonl")
        assert sha256(read("manifest.json")).hexdigest() == job["digest"]
        for member in manifest["members"]:
            assert sha256(read(member["name"])).hexdigest() == member["sha256"]
        key = record_signing.get_key_by_id(
            db_session, account_id=test_user.account_id, key_id=job["key_id"]
        )
        assert (
            key
            and key.retired_at
            and record_signing.verify_signature_document(
                json.loads(read("signature.json")),
                public_key=key.public_key,
                digest=job["digest"],
            )
        )
    assert console.post(url).status_code == 410


def test_stale_unsigned_oversized_and_cancelled(
    console: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Never silently trim, refresh an approved claim or degrade signing."""
    event(db_session, test_user, START)
    selection = {"events": WINDOW}
    job = make_job(console, selection)
    url = EXPORT + "/jobs/" + job["job_id"]
    event(db_session, test_user, START)
    assert console.post(url + "/download").status_code == 409
    assert console.delete(url).status_code == 204
    assert console.post(url + "/download").status_code == 410
    preview = console.post(EXPORT + "/preview", json=selection).json()
    monkeypatch.setattr(record_signing, "sign_manifest", lambda *a, **k: None)
    assert (
        console.post(
            EXPORT + "/jobs", json={"selection": selection, "digest": preview["digest"]}
        ).status_code
        == 409
    )
    monkeypatch.setattr(settings, "retention_export_max_rows", 1)
    assert console.post(EXPORT + "/preview", json=selection).status_code == 413


def test_files(
    console: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A file belongs to one session. Losing bytes leaves searchable metadata."""
    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="custom",
        session_source_id="example",
        session_reference="run",
        runtime_principal_type="agent",
        runtime_principal_id="agent",
        runtime_principal_name="Example",
        started_at=START,
        last_activity_at=START,
    )
    file = files.store(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        source="test",
        source_ref=None,
        kind="document",
        name="summary.txt",
        content_type="text/plain",
        plaintext=b"example",
        manifest={},
    )
    file.created_at = START
    db_session.flush()
    url = f"/api/v1/runtime-sessions/{session.id}/artifacts/{file.id}/download"
    assert console.post(url).content == b"example"
    assert console.post(url.replace(str(session.id), str(uuid4()))).status_code in (
        403,
        404,
    )
    legacy = retention_export.build_period_export(
        db_session, account=test_user.account, start=START, end=NOW, include_files=False
    )
    with tarfile.open(fileobj=BytesIO(legacy.archive)) as packed:
        document = packed.extractfile("manifest.json")
        assert document
        manifest = json.loads(document.read())
        assert manifest["artifact_scope"]["include_files"] is False
        assert manifest["counts"]["artifacts"] == 0
        assert manifest == legacy.manifest
    period = {"scope": "period", "events": WINDOW}
    review = console.post(EXPORT + "/preview", json=period).json()["manifest"]
    assert review["counts"]["files"] == 0 and review["omissions"]
    choice = {**period, "include_files": True, "file_ids": [str(file.id)]}
    assert console.post(
        EXPORT + "/preview", json={**choice, "runtime_session_id": str(uuid4())}
    ).status_code in (403, 404)
    job = make_job(console, {**choice, "runtime_session_id": str(session.id)})
    file.ciphertext = None
    db_session.flush()
    assert (
        console.post(EXPORT + "/jobs/" + job["job_id"] + "/download").status_code == 409
    )
    assert console.post(url).status_code == 410
    read = console.post("/api/v1/artifacts/records/page", json={"q": "summary"}).json()
    assert read["items"][0]["availability"] == "unavailable"
    assert not read["items"][0]["can_include"]
    assert console.post(
        "/api/v1/artifacts/records/count", json={"availability": "available"}
    ).json() == {"matched": 0, "total": 1, "facets": {"kind": {}, "site": {}}}


def test_purge_proposals(console: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The preview respects floors and never promises deletion while disabled."""
    url = "/api/v1/retention/purge-preview"
    monkeypatch.setattr(settings, "retention_purge_enabled", False)
    assert console.post(url, json={"classes": {"audit": 1}}).status_code == 422
    result = console.post(url, json={"classes": {"audit": 200}}).json()
    assert result["purge_enabled"] is False
    assert (
        next(r for r in result["classes"] if r["record_class"] == "audit")[
            "retention_days"
        ]
        == 200
    )


def test_period_bounds() -> None:
    """Never reinterpret filtered or local boundaries as a full UTC period."""
    for bad in (
        {"agent": "Example"},
        {"end": (START + timedelta(days=367)).isoformat()},
        {"start": START.replace(hour=1).isoformat()},
        {"end": START.isoformat()},
    ):
        with pytest.raises(ValueError):
            EvidenceSelection.model_validate(
                {"scope": "period", "events": {**WINDOW, **bad}}
            )


def test_group_bridges_and_narrow_selection(
    console: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Legacy approval children stay linked without widening a focused export."""
    event(db_session, test_user, START, correlation_id="unrelated")
    event(db_session, test_user, START, correlation_id="selected")
    parent = event(
        db_session, test_user, START, correlation_id="selected", approval_id="legacy"
    )
    parent.action = "approval_created"
    child = event(db_session, test_user, START, approval_id="legacy")
    child.action = "approval_notification_sent"
    db_session.flush()
    group = console.get(EVENTS + "/group", params={"reference": str(child.id)}).json()
    assert len(group["items"]) == 3
    assert {item["group"] for item in group["items"]} == {"call:selected"}
    response = console.post(
        EXPORT + "/preview", json={"events": {**WINDOW, "group_id": "call:selected"}}
    )
    assert response.json()["manifest"]["counts"]["events"] == 3


def test_decider_and_caller(
    console: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A later vote belongs to the decider, never to the original caller."""
    account_id = test_user.account_id
    actor = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=account_id,
            email="decider@example.com",
            username="decider",
            full_name="Jane Doe",
            hashed_password="unused",
            is_active=True,
            user_source="local",
        ),
    )
    workflow = models.ApprovalWorkflow(
        account_id=account_id, name="Review", approval_type="manual", channel="email"
    )
    db_session.add(workflow)
    db_session.flush()
    call = event(db_session, test_user, START, correlation_id="one")
    run_id = uuid4()
    approval = models.ApprovalRequest(
        execution_id=str(run_id),
        account_id=account_id,
        approval_workflow_id=workflow.id,
        correlation_id="one",
        tool_name="lookup",
        tool_args={},
        status="approved",
        managed_agent_name="One",
        requested_at=START.replace(tzinfo=None),
        resolved_at=START.replace(tzinfo=None) + timedelta(minutes=1),
    )
    db_session.add(approval)
    db_session.flush()
    db_session.add(
        models.ApprovalEvent(
            account_id=account_id,
            approval_request_id=approval.id,
            event_type="vote_received",
            actor_id=actor.id,
            detail="Approved",
        )
    )
    db_session.flush()
    filters = {**WINDOW, "decider": "Jane", "decision": "approved", "agent": "One"}
    result = console.post(EVENTS + "/page", json=filters).json()
    assert len(result["items"]) == 1
    row = result["items"][0]
    assert row["id"] == str(call.id)
    for key, value in (("approval_id", approval.id), ("flow_execution_id", run_id)):
        linked = console.post(EVENTS + "/page", json={**WINDOW, key: str(value)}).json()
        assert [r["id"] for r in linked["items"]] == [str(call.id)]
    assert row["decider"] == "Jane Doe" and row["actor"] == test_user.full_name
    assert row["approval"]["workflow_name"] == "Review"
    assert row["approval"]["requested_at"] and row["approval"]["resolved_at"]
    assert row["approval"]["did_not_run"] is row["approval"]["awaiting_poll"] is False
    assert (
        console.post(EVENTS + "/count", json={**filters, "actor": "Jane"}).json()[
            "matched"
        ]
        == 0
    )
    review = console.post(EXPORT + "/preview", json={"events": filters}).json()
    assert review["manifest"]["counts"] == dict(
        events=1, decisions=1, receipts=0, files=0
    )


@pytest.mark.parametrize("halted", [False, True])
def test_a_request_past_its_deadline_reads_expired(
    console: TestClient, db_session: Session, test_user: models.User, halted: bool
) -> None:
    """The list, its filters, its count and the export follow the expiry sweep."""
    account_id = test_user.account_id
    workflow = models.ApprovalWorkflow(
        account_id=account_id,
        name="Review",
        approval_type="manual",
        channel="email",
    )
    db_session.add(workflow)
    db_session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    # Minutes left, what happens at the deadline and the tool.
    cases: dict[str, tuple[int | None, str, str]] = {
        "early": (-60, "decline", "lookup"),
        "late": (-1, "decline", "lookup"),
        "approves": (-60, "approve", "lookup"),
        "desktop": (-60, "decline", "desktop_control"),
        "open": (60, "decline", "lookup"),
        "endless": (None, "decline", "lookup"),
    }
    for key, (left, timeout, tool) in cases.items():
        # The call itself records no state, so only the request answers a filter.
        event(db_session, test_user, START, correlation_id=key)
        db_session.add(
            models.ApprovalRequest(
                execution_id=str(uuid4()),
                account_id=account_id,
                approval_workflow_id=workflow.id,
                correlation_id=key,
                tool_name=tool,
                tool_args={},
                status="pending",
                timeout_decision=timeout,
                requested_at=START.replace(tzinfo=None),
                expires_at=None if left is None else now + timedelta(minutes=left),
            )
        )
    db_session.flush()
    if halted:
        # It stops the clock of a request whose deadline comes after it.
        crud_account_halt.set_scopes(
            db_session,
            account_id=account_id,
            scopes=["tools"],
            active=True,
            user_id=test_user.id,
            now=datetime.now(UTC) - timedelta(minutes=30),
        )
    expired = {"early"} if halted else {"early", "late"}

    def page(**filters: Any) -> dict[str, str]:
        answer = console.post(EVENTS + "/page", json={**WINDOW, **filters})
        assert answer.is_success, answer.text
        rows = answer.json()["items"]
        assert all(row["decision"] == row["approval"]["status"] for row in rows)
        count = console.post(EVENTS + "/count", json={**WINDOW, **filters}).json()
        assert count["matched"] == len(rows)
        return {
            row["details"]["correlation_id"]: row["approval"]["status"] for row in rows
        }

    shown = {key: "expired" if key in expired else "pending" for key in cases}
    assert page() == shown
    for state in ("expired", "pending"):
        wanted = {key: value for key, value in shown.items() if value == state}
        assert page(decision=state) == wanted
        assert page(outcome=[state]) == wanted
    # A link to one event reads it alone.
    log = db_session.query(models.AuditLog).filter_by(account_id=account_id).first()
    linked = console.get(EVENTS + "/group", params={"reference": str(log.id)}).json()
    (row,) = linked["items"]
    assert row["decision"] == shown[row["details"]["correlation_id"]]

    account = db_session.get(models.Account, account_id)
    pack = snapshot(
        db_session,
        account,
        test_user,
        EvidenceSelection.model_validate({"events": WINDOW}),
    )
    exported = [json.loads(line) for line in pack.bodies["events.jsonl"].splitlines()]
    assert {
        row["details"]["correlation_id"]: row["decision"] for row in exported
    } == shown


@pytest.mark.parametrize(
    "failure,status", [("expire", 410), ("tamper", 409), ("access", 403)]
)
def test_claim_rechecks(
    console: TestClient,
    db_session: Session,
    test_user: models.User,
    failure: str,
    status: int,
) -> None:
    """No bytes after a switch change, proof substitution or timeout."""
    event(db_session, test_user, START)
    result = make_job(console, {"events": WINDOW})
    uid = UUID(result["job_id"])
    assert jobs.lock(db_session, test_user, uuid4(), uid) is None
    job = jobs.lock(db_session, test_user, None, uid)
    assert job
    if failure == "expire":
        job.expires_at = START
    elif failure == "tamper":
        job.signature = {**job.signature, "signature": "AA=="}
    else:
        path = "/api/v1/console/me"
        revision = console.get(path).json()["revision"]
        assert console.patch(
            path, json={"new_console": False, "revision": revision}
        ).is_success
    db_session.flush()
    assert console.post(f"{EXPORT}/jobs/{uid}/download").status_code == status


def test_multi_outcome_scope(
    console: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Intermediate and final states can belong to different children."""
    call = event(db_session, test_user, START, correlation_id="tool")
    call.status = "failed"
    policy = event(
        db_session, test_user, START, correlation_id="tool", decision="require_approval"
    )
    policy.action = "policy_require_approval"
    other = event(db_session, test_user, START, correlation_id="other")
    other.status = "failed"
    db_session.flush()
    filters = {**WINDOW, "outcome": ["require_approval", "failed"]}
    page = console.post(EVENTS + "/page", json=filters).json()
    assert [r["id"] for r in page["items"]] == [str(call.id)]
    result = console.post(
        EVENTS + "/count", json={**filters, "outcome_match": "any"}
    ).json()
    assert result == {"matched": 2, "total": 2, **EXACT}


@pytest.mark.parametrize("key", ["approval_id", "flow_execution_id"])
def test_case_filters(
    console: TestClient, db_session: Session, test_user: models.User, key: str
) -> None:
    """A linked old case finds only its own records, including after export review."""
    reference = str(uuid4())
    selected = event(
        db_session, test_user, START - timedelta(days=400), **{key: reference}
    )
    event(db_session, test_user, START, **{key: str(uuid4())})
    filters = {**WINDOW, "start": "1970-01-01T00:00:00Z", key: reference}
    assert [
        r["id"] for r in console.post(EVENTS + "/page", json=filters).json()["items"]
    ] == [str(selected.id)]
    assert console.post(EVENTS + "/count", json=filters).json() == {
        "matched": 1,
        "total": 2,
        **EXACT,
    }
    assert (
        console.post(EXPORT + "/preview", json={"events": filters}).json()["manifest"][
            "counts"
        ]["events"]
        == 1
    )


def test_only_linked_receipts(
    console: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Only matched executions contribute receipts. Never export pack bytes."""
    from tests.services.test_retention_export import _evidence

    first, receipt = _evidence(db_session, test_user, START)
    other, _ = _evidence(db_session, test_user, START)
    event(
        db_session,
        test_user,
        START,
        agent_name="Selected",
        flow_execution_id=str(first.id),
    )
    event(
        db_session,
        test_user,
        START,
        agent_name="Other",
        flow_execution_id=str(other.id),
    )
    result = make_job(console, {"events": {**WINDOW, "agent": "Selected"}})
    response = console.post(EXPORT + "/jobs/" + result["job_id"] + "/download")
    assert response.status_code == 200
    with tarfile.open(fileobj=BytesIO(response.content)) as packed:
        member = packed.extractfile("receipts.jsonl")
        assert member
        record = json.loads(member.read())
        assert record["id"] == str(receipt.id)
        assert "ciphertext" not in record
        assert "holds.jsonl" not in packed.getnames()


@pytest.fixture
def oauth_request(
    db_session: Session, test_user: models.User
) -> models.ApprovalRequest:
    """A signed-in member whose display name has changed."""
    test_user.full_name = "Jane Doe"
    recorded = "Notebook, signed in as old-handle"
    workflow = models.ApprovalWorkflow(
        account_id=test_user.account_id,
        name="Review",
        approval_type="manual",
        channel="email",
    )
    db_session.add(workflow)
    db_session.flush()
    request = models.ApprovalRequest(
        account_id=test_user.account_id,
        approval_workflow_id=workflow.id,
        tool_name="lookup",
        tool_args={},
        status="pending",
        correlation_id="lookup",
        managed_agent_name=recorded,
        rule_context={"requester_user_id": str(test_user.id)},
        requested_at=START.replace(tzinfo=None),
    )
    db_session.add(request)
    db_session.flush()
    return request


def test_oauth_actor_across_audit_and_evidence(
    console: TestClient,
    db_session: Session,
    test_user: models.User,
    oauth_request: models.ApprovalRequest,
) -> None:
    """A client's recorded identity follows the person through a request."""
    request = oauth_request
    caller = {
        "runtime_principal_type": "mcp_oauth",
        "runtime_principal_name": request.managed_agent_name,
    }
    standalone = event(db_session, test_user, START, **caller)
    old = event(db_session, test_user, START, runtime_principal_type="mcp_oauth")
    for action in (
        "tool_call",
        "permission_check",
        "policy_require_approval",
        "approval_created",
    ):
        created = action == "approval_created"
        log = crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            user_id=None if created else test_user.id,
            action=action,
            resource_type="tool",
            resource_id="lookup",
            status="success",
            details={"approval_id": str(request.id)}
            if created
            else {**caller, "correlation_id": "lookup"},
            commit=False,
        )
        log.timestamp = START.replace(tzinfo=None)
    db_session.flush()
    original_hash = standalone.row_hash
    for field in ("actor", "agent", "q"):
        for term in ("notebook", "Jane Doe"):
            args = {**WINDOW, field: term}
            items = console.post(EVENTS + "/page", json=args).json()["items"]
            expected = 3 if field != "agent" and term == "Jane Doe" else 2
            assert len(items) == expected
            assert (
                console.post(EVENTS + "/count", json=args).json()["matched"] == expected
            )
            for item in items:
                if item["id"] == str(old.id):
                    assert item["actor"] == "Jane Doe"
                else:
                    assert item["actor"] == "Notebook, signed in as Jane Doe"
                    assert item["agent"] is None
    group = console.get(EVENTS + "/group", params={"reference": str(log.id)})
    rows = group.json()["items"]
    assert len(rows) == 4
    for row in rows:
        assert row["actor"] == "Notebook, signed in as Jane Doe"
        assert row["actor_kind"] == "person"
        assert row["agent"] is None and row["agent_owner"] is None
    exported = snapshot(
        db_session,
        test_user.account,
        test_user,
        EvidenceSelection.model_validate({"events": {**WINDOW, "agent": "Notebook"}}),
    )
    lines = exported.bodies["events.jsonl"].decode().splitlines()
    assert len(lines) == 5
    assert {json.loads(line)["actor"] for line in lines} == {
        "Notebook, signed in as Jane Doe"
    }
    assert standalone.details == caller
    assert standalone.row_hash == original_hash


def test_oauth_approval_without_a_call(
    console: TestClient, db_session: Session, oauth_request: models.ApprovalRequest
) -> None:
    """An approval can outlive its log entries and still name its requester."""
    oauth_request.status = "approved"
    oauth_request.resolved_at = START.replace(tzinfo=None)
    db_session.flush()
    for field in ("actor", "agent", "q"):
        for term in ("Notebook", "Jane Doe"):
            args = {**WINDOW, field: term}
            items = console.post(EVENTS + "/page", json=args).json()["items"]
            assert len(items) == 1
            assert items[0]["actor"] == "Notebook, signed in as Jane Doe"
            assert items[0]["agent"] is None
