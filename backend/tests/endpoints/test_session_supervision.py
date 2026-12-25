"""Supervised exits use the claimed run and produce one parent note."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import DEFAULT, patch
from uuid import UUID, uuid4

import pytest
from fastapi import BackgroundTasks, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.api.endpoints import agent_permission
from preloop.api.endpoints import session_supervision as endpoint
from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_api_key,
    crud_managed_agent,
    crud_runtime_session,
    session_supervision,
)
from preloop.services.agent_session_lineage import (
    register_session_start,
    session_source_id_for,
)


@pytest.fixture
def parent(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> tuple[agent_permission.PermissionIdentity, UUID]:
    """Build a conductor and route the supervision endpoints to the test DB."""
    account_id = str(test_user.account_id)
    key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="Supervisor",
        account_id=test_user.account_id,
        user_id=test_user.id,
    )
    result = register_session_start(
        db_session,
        account_id=account_id,
        principal_type="claude_code",
        principal_id="conductor",
        principal_name=None,
        external_session_id="parent",
    )
    assert result is not None
    parent_id = UUID(result.runtime_session_id)
    conductor = agent_permission.PermissionIdentity(
        account_id=account_id,
        user_id=test_user.id,
        api_key_id=key.id,
        managed_agent_id=None,
        runtime_session_id=parent_id,
        managed_agent_name="Conductor",
        runtime_principal_type="claude_code",
        runtime_principal_id="conductor",
    )

    def session_factory() -> nullcontext[Session]:
        return nullcontext(db_session)

    monkeypatch.setattr(endpoint, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(
        agent_permission, "get_session_factory", lambda: session_factory
    )
    return conductor, parent_id


def test_claim_and_finalize_exit_with_late_outcome(
    db_session: Session,
    parent: tuple[agent_permission.PermissionIdentity, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cross-harness claim receives its late result and one parent note."""
    conductor, parent_id = parent
    ticket = endpoint.create_spawn(
        endpoint.SpawnRequest(parent_session_id=parent_id, alias="review"), conductor
    )
    worker = agent_permission.PermissionIdentity(
        account_id=conductor.account_id,
        user_id=conductor.user_id,
        api_key_id=uuid4(),
        managed_agent_id=None,
        runtime_session_id=None,
        managed_agent_name="Worker",
        runtime_principal_type="codex",
        runtime_principal_id="worker",
    )
    claim = agent_permission._register_session_start(
        worker,
        agent_permission.AgentSessionStartRequest(
            session_id="codex-thread", alias="review", spawn_ticket=ticket.ticket
        ),
    )
    assert claim is not None
    assert claim.parent_session_id == str(parent_id)
    child = crud_runtime_session.get_account_session(
        db_session,
        account_id=worker.account_id,
        runtime_session_id=claim.runtime_session_id,
    )
    assert child is not None and child.root_session_id == parent_id

    report = endpoint.ExitReport(exit_code=0)
    assert 0 < endpoint._record_exit(ticket.id, report, conductor) <= 10
    monkeypatch.setattr(
        endpoint, "resolve_permission_identity_in_session", lambda *_: worker
    )
    endpoint.declare_outcome(
        endpoint.OutcomeRequest(
            ticket=ticket.ticket,
            state="clean",
            summary="Review finished",
            pull_requests=["https://example.test/project/pull/42"],
        ),
        Request({"type": "http"}),
        "worker-token",
        BackgroundTasks(),
    )
    assert endpoint._finalize_exit(ticket.id, conductor) == "completed"
    assert endpoint._record_exit(ticket.id, report, conductor) == 0
    assert endpoint._finalize_exit(ticket.id, conductor) is None

    notes = crud_agent_control_command.list_notes(
        db_session, account_id=conductor.account_id, runtime_session_id=parent_id
    )
    assert len(notes) == 1
    assert "Review finished" in notes[0].body
    assert "https://example.test/project/pull/42" in notes[0].body
    db_session.refresh(child)
    assert child.ended_at is not None

    monkeypatch.setattr(
        endpoint, "resolve_permission_identity_in_session", lambda *_: conductor
    )
    tree = endpoint.read_tree(parent_id, Request({"type": "http"}), "parent-token")
    assert [entry.id for entry in tree] == [parent_id, child.id]
    assert tree[1].supervision_state == "completed"
    rows = session_supervision.worker_results(
        db_session, conductor.account_id, result="clean"
    )
    assert rows[0][0].runtime_session_id == child.id


def test_worker_results(
    db_session: Session,
    client: TestClient,
    parent: tuple[agent_permission.PermissionIdentity, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep repeated unregistered runs distinct and scoped before paging."""
    conductor, parent_id = parent
    payload = endpoint.SpawnRequest(parent_session_id=parent_id, alias="review")
    first = endpoint.create_spawn(payload, conductor)
    for state in ("failed", "needs_owner"):
        session_supervision.append_outcome(
            db_session,
            first.id,
            declared_by="parent",
            state=state,
            question="Which branch?",
            pull_requests=[],
        )
    second = endpoint.create_spawn(payload, conductor)
    endpoint._record_exit(second.id, endpoint.ExitReport(exit_code=0), conductor)
    endpoint._finalize_exit(second.id, conductor)
    results = session_supervision.worker_results
    account = conductor.account_id
    assert not results(db_session, str(uuid4()))
    assert not results(db_session, account, owner_id=uuid4())
    agent = crud_managed_agent.upsert_external_agent(
        db_session,
        account_id=account,
        session_source_type="claude_code",
        session_source_id="conductor",
        agent_kind="claude_code",
        display_name="Supervisor",
    )
    crud_managed_agent.update(
        db_session, db_obj=agent, obj_in={"owner_user_id": conductor.user_id}
    )
    assert len(results(db_session, account, owner_id=conductor.user_id)) == 2
    assert not results(db_session, account, result="clean")
    assert not results(db_session, account, result="failed")
    assert len(results(db_session, account, limit=1, offset=1)) == 1
    missing = results(db_session, account, result="ended_without_outcome")
    assert len(missing) == 1 and missing[0][0].id == second.id
    decision = results(db_session, account, result="needs_owner")
    assert len(decision) == 1 and decision[0][0].id == first.id
    monkeypatch.setattr(
        endpoint, "resolve_permission_identity_in_session", lambda *_: conductor
    )
    nodes = endpoint.read_tree(parent_id, Request({"type": "http"}), "parent-token")
    node = next(row for row in nodes if row.spawn_id == first.id)
    assert node.outcome and node.outcome.question == "Which branch?"
    assert first.ticket not in node.model_dump_json()
    path = "/api/v1/runtime-sessions/workers/results"
    response = client.get(path, params={"result": "exceptions", "limit": 1})
    assert response.status_code == 200
    assert response.json()["has_more"]
    assert first.ticket not in response.text and "ticket_hash" not in response.text
    assert client.get(path, params={"limit": 51}).status_code == 422
    # Search, parent and counts share the page's scope.
    assert len(client.get(path, params={"q": "REV"}).json()["items"]) == 2
    assert client.get(path, params={"q": "100%"}).json()["items"] == []
    assert client.get(path, params={"parent": str(uuid4())}).json()["items"] == []
    by_parent = client.get(path, params={"parent": str(parent_id)}).json()
    assert len(by_parent["items"]) == 2
    counts = client.get(path + "/counts").json()["counts"]
    assert counts["needs_owner"] == 1
    assert counts["ended_without_outcome"] == 1
    assert counts["exceptions"] == 2 and counts["all"] == 2
    assert client.get(path + "/counts", params={"q": "nothing"}).json()["counts"] == {
        "exceptions": 0,
        "all": 0,
    }
    # One spawn by id, including an unclaimed worker shown through its parent.
    spawn_path = "/api/v1/runtime-sessions/workers/spawns/"
    one = client.get(spawn_path + str(first.id))
    assert one.status_code == 200, one.text
    assert one.json()["spawn_id"] == str(first.id)
    assert one.json()["parent_session_id"] == str(parent_id)
    assert first.ticket not in one.text
    assert client.get(spawn_path + str(uuid4())).status_code == 404
    monkeypatch.setattr(endpoint, "own_work_user_id", lambda *_: uuid4())
    assert client.get(path).json()["items"] == []
    assert client.get(path + "/counts").json()["counts"]["all"] == 0
    # A hidden worker is not found rather than forbidden.
    assert client.get(spawn_path + str(first.id)).status_code == 404


def test_supervised_start_retries_duplicate_source_inside_savepoint(
    db_session: Session,
    parent: tuple[agent_permission.PermissionIdentity, UUID],
) -> None:
    """Retain the spawn claim when a gateway insert wins the source race."""
    conductor, parent_id = parent
    ticket = endpoint.create_spawn(
        endpoint.SpawnRequest(parent_session_id=parent_id, alias="review"), conductor
    )
    worker = replace(
        conductor,
        runtime_session_id=None,
        runtime_principal_type="codex",
        runtime_principal_id="worker",
    )
    external_id = "codex-race"
    gateway_row = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=worker.account_id,
        session_source_type="codex",
        session_source_id=session_source_id_for("worker", external_id),
        started_at=datetime.now(UTC),
    )
    gateway_id = gateway_row.id
    db_session.commit()
    request = agent_permission.AgentSessionStartRequest(
        session_id=external_id, alias="review", spawn_ticket=ticket.ticket
    )

    upsert = crud_runtime_session.upsert_by_source
    conflicts: list[str] = []

    def observe_upsert(db: Session, **kwargs: Any) -> models.RuntimeSession:
        """Check the database conflict before the savepoint unwinds."""
        try:
            return upsert(db, **kwargs)
        except IntegrityError as exc:
            assert db.in_nested_transaction()
            diagnostic = getattr(exc.orig, "diag", None)
            assert diagnostic is not None
            conflicts.append(diagnostic.constraint_name)
            raise

    # The gateway wins after both initial reads. Resolve the winner through
    # the real account and visibility checks on retry.
    with (
        patch.object(
            crud_runtime_session,
            "get_by_source",
            wraps=crud_runtime_session.get_by_source,
            side_effect=[None, None, DEFAULT],
        ) as source_lookup,
        patch.object(crud_runtime_session, "upsert_by_source", observe_upsert),
        patch.object(db_session, "rollback", wraps=db_session.rollback) as rollback,
        patch.object(
            session_supervision, "claim_spawn", wraps=session_supervision.claim_spawn
        ) as claim_spawn,
    ):
        result = agent_permission._register_session_start(worker, request)

    assert conflicts == ["uq_runtime_session_account_source"]
    assert source_lookup.call_count == 3
    rollback.assert_not_called()
    claim_spawn.assert_called_once()
    assert result is not None
    assert result.runtime_session_id == str(gateway_id)
    assert result.parent_session_id == str(parent_id)
    assert result.alias == "review"
    assert result.created is False
    spawn = session_supervision.lock_spawn(db_session, worker.account_id, ticket.id)
    assert spawn is not None and spawn.runtime_session_id == gateway_id


def test_stop_unclaimed_process_and_reject_unrelated_runtime(
    db_session: Session,
    parent: tuple[agent_permission.PermissionIdentity, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deliberate stop travels via heartbeat, including before registration."""
    conductor, parent_id = parent
    ticket = endpoint.create_spawn(
        endpoint.SpawnRequest(parent_session_id=parent_id, alias="review"), conductor
    )
    assert (
        session_supervision.claimable_spawn(db_session, str(uuid4()), ticket.ticket)
        is None
    )
    request = Request({"type": "http"})
    payload = endpoint.StopRequest(
        parent_session_id=parent_id, reason="Handled elsewhere"
    )
    stranger = agent_permission.PermissionIdentity(
        account_id=conductor.account_id,
        user_id=conductor.user_id,
        api_key_id=uuid4(),
        managed_agent_id=None,
        runtime_session_id=uuid4(),
        managed_agent_name="Unrelated",
        runtime_principal_type="claude_code",
        runtime_principal_id="conductor",
    )
    monkeypatch.setattr(
        endpoint, "resolve_permission_identity_in_session", lambda *_: stranger
    )
    with pytest.raises(HTTPException) as error:
        endpoint.stop_spawn(ticket.id, payload, request, "stranger-token")
    assert error.value.status_code == 404

    monkeypatch.setattr(
        endpoint, "resolve_permission_identity_in_session", lambda *_: conductor
    )
    endpoint.stop_spawn(ticket.id, payload, request, "parent-token")
    assert endpoint.heartbeat(
        ticket.id, endpoint.Heartbeat(pid=413, process_group=413), conductor
    ).stop_requested
    assert (
        endpoint._record_exit(
            ticket.id, endpoint.ExitReport(exit_code=143, exit_signal=15), conductor
        )
        == 0
    )
    assert endpoint._finalize_exit(ticket.id, conductor) == "stopped"
    tree = endpoint.read_tree(parent_id, request, "parent-token")
    assert tree[1].id == ticket.id
    assert tree[1].supervision_state == "stopped"


def test_remote_supervisor_claims_controller_lineage_once(
    db_session: Session,
    parent: tuple[agent_permission.PermissionIdentity, UUID],
    test_user: models.User,
) -> None:
    """Only a remote supervisor in the same account can take the process run."""
    conductor, parent_id = parent
    prepared = endpoint.create_spawn(
        endpoint.SpawnRequest(parent_session_id=parent_id, alias="review", remote=True),
        conductor,
    )
    remote_key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="Remote supervisor",
        account_id=test_user.account_id,
        user_id=test_user.id,
    )
    worker = replace(
        conductor,
        api_key_id=remote_key.id,
        runtime_session_id=None,
        runtime_principal_type="codex",
        runtime_principal_id="remote-worker",
    )
    handoff = endpoint.SupervisorHandoff(handoff=prepared.ticket, host="worker-host")
    with pytest.raises(HTTPException) as foreign:
        endpoint.handoff_spawn(handoff, replace(worker, account_id=str(uuid4())))
    assert foreign.value.status_code == 404

    transferred = endpoint.handoff_spawn(handoff, worker)
    assert transferred.id == prepared.id
    assert transferred.parent_session_id == parent_id
    assert transferred.ticket != prepared.ticket
    with pytest.raises(HTTPException) as replay:
        endpoint.handoff_spawn(handoff, worker)
    assert replay.value.status_code == 404
    assert (
        session_supervision.claimable_spawn(
            db_session, conductor.account_id, prepared.ticket
        )
        is None
    )

    claimed = agent_permission._register_session_start(
        worker,
        agent_permission.AgentSessionStartRequest(
            session_id="remote-run",
            spawn_ticket=transferred.ticket,
            alias="review",
        ),
    )
    assert claimed is not None
    assert claimed.parent_session_id == str(parent_id)

    pulse = endpoint.Heartbeat(pid=413, process_group=413)
    assert not endpoint.heartbeat(prepared.id, pulse, worker).stop_requested
    with pytest.raises(HTTPException) as previous:
        endpoint.heartbeat(prepared.id, pulse, conductor)
    assert previous.value.status_code == 404


def test_replayed_claim_cannot_create_another_child(
    db_session: Session,
    parent: tuple[agent_permission.PermissionIdentity, UUID],
) -> None:
    """A retry keeps its run, while a different harness id rolls back."""
    conductor, parent_id = parent
    issued = endpoint.create_spawn(
        endpoint.SpawnRequest(parent_session_id=parent_id, alias="review"), conductor
    )
    request = agent_permission.AgentSessionStartRequest(
        session_id="original", spawn_ticket=issued.ticket
    )
    original = agent_permission._register_session_start(conductor, request)
    assert original is not None
    repeated = agent_permission._register_session_start(conductor, request)
    assert (
        repeated is not None
        and repeated.runtime_session_id == original.runtime_session_id
    )
    with pytest.raises(HTTPException) as rejection:
        with db_session.begin_nested():
            agent_permission._register_session_start(
                conductor, request.model_copy(update={"session_id": "replay"})
            )
    assert rejection.value.status_code == 409
    children = crud_runtime_session.list_live_children(
        db_session, account_id=conductor.account_id, parent_session_ids=[parent_id]
    )
    assert [str(child.id) for child in children] == [original.runtime_session_id]


def test_expired_unclaimed_handoff_is_terminal(
    db_session: Session,
    parent: tuple[agent_permission.PermissionIdentity, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An allocation that was never launched cannot keep the parent waiting."""
    from datetime import timedelta

    conductor, parent_id = parent
    issued = endpoint.create_spawn(
        endpoint.SpawnRequest(parent_session_id=parent_id, alias="review", remote=True),
        conductor,
    )
    spawn = session_supervision.lock_spawn(db_session, conductor.account_id, issued.id)
    assert spawn is not None
    spawn.ticket_expires_at = session_supervision.now() - timedelta(seconds=1)
    db_session.commit()
    monkeypatch.setattr(
        endpoint, "resolve_permission_identity_in_session", lambda *_: conductor
    )
    tree = endpoint.read_tree(parent_id, Request({"type": "http"}), "parent-token")
    child = next(node for node in tree if node.id == issued.id)
    assert child.supervision_state == "never_started"
    assert child.exited
    with pytest.raises(HTTPException) as expired:
        endpoint.handoff_spawn(
            endpoint.SupervisorHandoff(handoff=issued.ticket), conductor
        )
    assert expired.value.status_code == 404
