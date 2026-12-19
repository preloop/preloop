"""Regression coverage for hosted runs written across a controller upgrade."""

from contextlib import nullcontext
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models, repair_session_bindings
from preloop.models.crud import (
    crud_api_usage,
    crud_flow,
    crud_runtime_session,
    flow_conversation,
    session_binding,
)
from preloop.models.crud.base import CRUDBase
from preloop.schemas.flow_conversation import InteractiveSettings
from tests.endpoints.test_session_saved_search_api import _act_as, _colleague
from tests.flow_fixtures import flow_run, running_execution

QUERY = "/api/v1/sessions/query"
RESOLVE = "/api/v1/sessions/resolve"
CASE = "/api/v1/cases/session/"
BINDINGS = CRUDBase(models.SessionBinding)
RUNS = CRUDBase(models.FlowExecution)
FLOWS = CRUDBase(models.Flow)


def _runtime(
    db: Session, thread: models.FlowConversation, run: models.FlowExecution
) -> models.RuntimeSession:
    """Upsert an exact execution source without dispatch."""
    return crud_runtime_session.upsert_by_source(
        db,
        account_id=thread.account_id,
        session_source_type="flow_execution",
        session_source_id=str(run.id),
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(run.id),
        started_at=datetime.now(UTC),
    )


def _pair(
    db: Session, owner: models.User, *, runtime_first: bool = False
) -> tuple[models.FlowConversation, models.FlowExecution, models.RuntimeSession]:
    """Record the two explicit sides in either arrival order."""
    flow, run = flow_run(db, owner.account_id, name=f"Example {uuid4()}")
    thread = flow_conversation.create(
        db,
        conversation_id=uuid4(),
        flow=flow,
        owner=owner,
        policy=InteractiveSettings(enabled=True),
    )
    RUNS.update(
        db,
        db_obj=run,
        commit=False,
        obj_in={
            "trigger_event_details": {
                "_conversation_id": str(thread.id),
                "_session_thread_id": str(thread.id),
                "_conversation_owner_user_id": str(owner.id),
            }
        },
    )
    flow_conversation.admit(
        db, thread, text="Example", request_id=uuid4(), starting=True
    )
    if runtime_first:
        runtime = _runtime(db, thread, run)
    flow_conversation.bind_execution(db, thread, UUID(str(run.id)))
    if not runtime_first:
        runtime = _runtime(db, thread, run)
    db.commit()
    return thread, run, runtime


def test_late_legacy_writes(
    db_session: Session,
    test_user: models.User,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Collapse both late pairs, preserving Classic lists and all four receipts."""
    db = db_session
    account = test_user.account_id
    # The first alias already exists at upgrade. Only the two old writers
    # omit the projection while still recording the message's execution.
    pairs = [_pair(db, test_user)]
    with patch.object(session_binding, "bind_run"):
        pairs.extend(
            _pair(db, test_user, runtime_first=first) for first in (True, False)
        )
    for index, (thread, run, runtime) in enumerate(pairs):
        assert _runtime(db, thread, run).id == runtime.id
        for source in [str(runtime.id), None] if index == 2 else [str(runtime.id)]:
            crud_api_usage.log_gateway_request(
                db,
                endpoint="/example",
                method="POST",
                status_code=200,
                duration=0.1,
                account_id=str(account),
                user_id=str(test_user.id),
                flow_id=str(thread.flow_id),
                flow_execution_id=str(run.id),
                runtime_session_id=source,
                model_alias="example",
                provider_name="example",
                total_tokens=10,
                estimated_cost=0.125,
                cost_source="catalog",
            )
    db.commit()

    def check_classic() -> None:
        """Classic browses runtime and conversation resources separately."""
        runtimes = client.get(
            "/api/v1/runtime-sessions", params={"session_source_type": "flow_execution"}
        ).json()
        assert runtimes["total"] == 3
        assert {item["id"] for item in runtimes["items"]} == {
            str(r.id) for _, _, r in pairs
        }
        assert sum(item["total_requests"] for item in runtimes["items"]) == 4
        assert sum(item["estimated_cost"] for item in runtimes["items"]) == 0.5
        conversations = client.get("/api/v1/flow-conversations").json()
        assert {item["id"] for item in conversations} == {
            str(t.id) for t, _, _ in pairs
        }

    def check_page(total: int, requests: int) -> None:
        """Count separately, then walk one row at a time without repeats."""
        assert client.post(QUERY, json={"count_only": True}).json()["total"] == total
        cursor = None
        rows = []
        for _ in range(total):
            page = client.post(QUERY, json={"limit": 1, "cursor": cursor}).json()
            assert page["total"] == total and len(page["items"]) == 1
            rows.extend(page["items"])
            cursor = page["next_cursor"]
        assert cursor is None
        assert len({row["id"] for row in rows}) == total
        assert sum(row["request_count"] for row in rows) == requests
        assert sum(row["estimated_cost"] or 0 for row in rows) == requests * 0.125

    check_classic()
    check_page(5, 4)
    thread, _, runtime = pairs[1]
    typed = f"thread-{thread.id}"
    assert client.get(RESOLVE, params={"session_id": typed}).json()["id"] == typed
    raw = client.get(RESOLVE, params={"session_id": str(runtime.id)}).json()
    assert raw["conversation_id"] is None and raw["request_count"] == 1
    with monkeypatch.context() as scoped:
        scoped.setattr(
            "preloop.services.session_reader.own_work_user_id", lambda db, user: user.id
        )
        check_page(3, 2)
    (original,) = BINDINGS.get_multi(db, account_id=str(account))
    preview = session_binding.reconcile(db, account_id=account)
    assert (preview.eligible, preview.inserted) == (2, 0)
    assert BINDINGS.get_multi(db, account_id=str(account)) == [original]
    result = session_binding.reconcile(db, account_id=account, apply=True)
    assert result.inserted == 2
    db.commit()
    check_page(3, 4)
    check_classic()
    with monkeypatch.context() as scoped:
        scoped.setattr(
            "preloop.services.session_reader.own_work_user_id", lambda db, user: user.id
        )
        check_page(3, 4)
    for index, (thread, _, runtime) in enumerate(pairs):
        for alias in (f"thread-{thread.id}", str(runtime.id)):
            row = client.get(RESOLVE, params={"session_id": alias}).json()
            assert row["id"] == str(runtime.id)
            assert row["conversation_id"] == str(thread.id)
            assert row["request_count"] == (2 if index == 2 else 1)
            assert row["estimated_cost"] == row["request_count"] * 0.125
            case = client.get(CASE + alias).json()
            assert case["id"] == row["id"]
            assert case["cost"]["requests"] == row["request_count"]
            assert case["cost"]["estimated_cost"] == row["estimated_cost"]
    monkeypatch.setattr(
        "preloop.services.session_reader.user_holds_permission", lambda *args: False
    )
    assert [
        row["estimated_cost"] for row in client.post(QUERY, json={}).json()["items"]
    ] == [None] * 3
    assert client.post(QUERY, json={"filters": {"sort": "cost"}}).status_code == 403
    withheld = client.get(CASE + typed).json()["cost"]
    assert not withheld["visible"] and withheld["estimated_cost"] is None
    assert session_binding.reconcile(db, account_id=account, apply=True).inserted == 0
    assert original in BINDINGS.get_multi(db, account_id=str(account))


def test_resume_and_first_turn(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """Preserve historical aliases and their first turns across runtime pages."""
    db = db_session
    account = test_user.account_id
    with patch.object(session_binding, "bind_run"):
        thread, first, runtime = _pair(db, test_user)
        # Older records may have no trigger snapshot or runtime principal.
        RUNS.update(
            db, db_obj=first, obj_in={"trigger_event_details": None}, commit=False
        )
        runtime.runtime_principal_type = runtime.runtime_principal_id = None
        flow_conversation.admit(
            db, thread, text="Again", request_id=uuid4(), starting=False
        )
        flow_conversation.admit(
            db, thread, text="Resume", request_id=uuid4(), starting=True
        )
        flow = crud_flow.get(db, id=thread.flow_id)
        assert flow is not None
        second = running_execution(db, flow)
        flow_conversation.bind_execution(db, thread, UUID(str(second.id)))
        later = _runtime(db, thread, second)
        flow_conversation.admit(
            db, thread, text="Again", request_id=uuid4(), starting=False
        )
        db.commit()

    preview = session_binding.reconcile(db, account_id=account, limit=1)
    assert preview.next_after == min(runtime.id, later.id)
    assert preview.eligible == 1 and preview.inserted == 0
    with db.begin_nested() as attempted:
        page = session_binding.reconcile(db, account_id=account, limit=1, apply=True)
        assert page.inserted == 1
        attempted.rollback()
    assert not BINDINGS.get_multi(db, account_id=str(account))
    page = session_binding.reconcile(db, account_id=account, limit=1, apply=True)
    db.commit()
    assert page.next_after == preview.next_after
    last = session_binding.reconcile(
        db, account_id=account, after=page.next_after, limit=1, apply=True
    )
    assert last.inserted == 1 and last.next_after is None
    db.commit()
    rows = BINDINGS.get_multi(db, account_id=str(account))
    assert {row.execution_id: row.first_turn for row in rows} == {
        first.id: 1,
        second.id: 3,
    }
    assert client.get(RESOLVE, params={"session_id": str(later.id)}).json()[
        "id"
    ] == str(runtime.id)
    assert session_binding.reconcile(db, account_id=account, apply=True).examined == 0


@pytest.mark.parametrize("runtime_first", [False, True])
@pytest.mark.parametrize("legacy_finishes", [False, True])
def test_incomplete_pairs_and_mixed_orders(
    db_session: Session,
    test_user: models.User,
    runtime_first: bool,
    legacy_finishes: bool,
) -> None:
    """Only a pair completed by the old writer needs a repair."""
    db = db_session
    account = test_user.account_id
    flow, run = flow_run(db, account)
    thread = flow_conversation.create(
        db,
        conversation_id=uuid4(),
        flow=flow,
        owner=test_user,
        policy=InteractiveSettings(enabled=True),
    )
    flow_conversation.admit(
        db, thread, text="Pending", request_id=uuid4(), starting=True
    )
    for index, create_runtime in enumerate((runtime_first, not runtime_first)):
        legacy = legacy_finishes if index else not legacy_finishes
        with patch.object(session_binding, "bind_run") if legacy else nullcontext():
            if create_runtime:
                _runtime(db, thread, run)
            else:
                flow_conversation.bind_execution(db, thread, UUID(str(run.id)))
            db.commit()
        if index == 0:
            assert (
                session_binding.reconcile(db, account_id=account, apply=True).inserted
                == 0
            )
            assert not BINDINGS.get_multi(db, account_id=str(account))
    assert session_binding.reconcile(
        db, account_id=account, apply=True
    ).inserted == int(legacy_finishes)
    db.commit()
    (link,) = BINDINGS.get_multi(db, account_id=str(account))
    assert link.conversation_id == thread.id and link.execution_id == run.id


def test_private_and_foreign_accounts(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    app: FastAPI,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reserved host and a different account stay outside the repair."""
    db = db_session
    account = test_user.account_id
    peer = _colleague(db, account)
    with patch.object(session_binding, "bind_run"):
        thread, _, runtime = _pair(db, test_user)
        private, _, hidden = _pair(db, test_user)
        foreign, _, other = _pair(db, test_viewer_user)
    flow = crud_flow.get(db, id=private.flow_id)
    assert flow is not None
    FLOWS.update(db, db_obj=flow, obj_in={"builtin_agent": True}, commit=False)
    db.commit()
    assert session_binding.reconcile(db, account_id=account, apply=True).inserted == 1
    db.commit()
    (link,) = BINDINGS.get_multi(db, account_id=str(account))
    assert link.runtime_session_id == runtime.id
    assert not BINDINGS.get_multi(db, account_id=str(foreign.account_id))
    for user in (test_user, peer):
        _act_as(app, user)
        assert client.post(QUERY, json={}).json()["total"] == 1
        for alias in (
            str(hidden.id),
            f"thread-{private.id}",
            str(other.id),
            f"thread-{foreign.id}",
        ):
            assert client.get(RESOLVE, params={"session_id": alias}).status_code == 404
        assert [
            row["id"] for row in client.get("/api/v1/flow-conversations").json()
        ] == [str(thread.id)]
        assert [
            row["id"] for row in client.get("/api/v1/runtime-sessions").json()["items"]
        ] == [str(runtime.id)]
    monkeypatch.setattr(
        "preloop.services.session_reader.own_work_user_id", lambda db, user: user.id
    )
    assert client.post(QUERY, json={}).json()["total"] == 0
    assert (
        client.get(RESOLVE, params={"session_id": str(runtime.id)}).status_code == 404
    )


def test_conflicting_links(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """Never infer identity from labels or choose among contradictory claims."""
    db = db_session
    account = test_user.account_id
    peer = _colleague(db, account)
    with patch.object(session_binding, "bind_run"):
        thread, run, _ = _pair(db, test_user)
        flow = crud_flow.get(db, id=thread.flow_id)
        assert flow is not None
        duplicate = flow_conversation.create(
            db,
            conversation_id=uuid4(),
            flow=flow,
            owner=peer,
            policy=InteractiveSettings(enabled=True),
        )
        flow_conversation.admit(
            db, duplicate, text="Example", request_id=uuid4(), starting=True
        )
        flow_conversation.bind_execution(db, duplicate, UUID(str(run.id)))
        _, wrong_owner, _ = _pair(db, test_user)
        RUNS.update(
            db,
            db_obj=wrong_owner,
            obj_in={
                "trigger_event_details": {"_conversation_owner_user_id": str(peer.id)}
            },
            commit=False,
        )
        _, wrong_thread, _ = _pair(db, test_user)
        RUNS.update(
            db,
            db_obj=wrong_thread,
            obj_in={"trigger_event_details": {"_conversation_id": str(thread.id)}},
            commit=False,
        )
        wrong_flow, _, _ = _pair(db, test_user)
        wrong_flow.flow_id = thread.flow_id
        wrong_member, _, _ = _pair(db, test_user)
        wrong_member.owner_user_id = test_viewer_user.id
        _, _, principal = _pair(db, test_user)
        principal.runtime_principal_id = str(run.id)
        _, _, suffix = _pair(db, test_user)
        suffix.session_source_id += ":other"
        suffix.session_reference = str(thread.id)
        _, _, foreign = _pair(db, test_user)
        foreign.account_id = test_viewer_user.account_id
        db.commit()
    for scope in (account, test_viewer_user.account_id):
        assert session_binding.reconcile(db, account_id=scope, apply=True).eligible == 0
        assert not BINDINGS.get_multi(db, account_id=str(scope))


def test_conflicting_receipt_and_private_ancestor(
    db_session: Session, test_user: models.User
) -> None:
    """A runtime must not carry another member's usage into an owned thread."""
    db = db_session
    account = test_user.account_id
    peer = _colleague(db, account)
    with patch.object(session_binding, "bind_run"):
        thread, run, runtime = _pair(db, test_user)
        hidden, _, parent = _pair(db, test_user)
        _, _, child = _pair(db, test_user)
    flow = crud_flow.get(db, id=hidden.flow_id)
    assert flow is not None
    FLOWS.update(db, db_obj=flow, obj_in={"builtin_agent": True}, commit=False)
    child.parent_session_id = parent.id
    crud_api_usage.log_gateway_request(
        db,
        endpoint="/example",
        method="POST",
        status_code=200,
        duration=0.1,
        account_id=str(account),
        user_id=str(peer.id),
        flow_id=str(thread.flow_id),
        flow_execution_id=str(run.id),
        runtime_session_id=str(runtime.id),
    )
    db.commit()
    assert session_binding.reconcile(db, account_id=account).eligible == 0
    assert session_binding.reconcile(db, account_id=account, apply=True).inserted == 0


def test_scoped_command(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Reject missing scope and unsafe sizes, then preview and apply one page."""
    db = db_session
    with patch.object(session_binding, "bind_run"):
        _pair(db, test_user)
    monkeypatch.setattr(
        repair_session_bindings, "get_session_factory", lambda: lambda: nullcontext(db)
    )
    scope = ["--account-id", str(test_user.account_id)]
    for arguments in (
        [],
        scope + ["--limit", "0"],
        scope + ["--limit", "501"],
        scope + ["--dry-run", "--apply"],
    ):
        monkeypatch.setattr("sys.argv", ["repair", *arguments])
        with pytest.raises(SystemExit) as failure:
            repair_session_bindings.main()
        assert failure.value.code == 2

    monkeypatch.setattr("sys.argv", ["repair", *scope])
    repair_session_bindings.main()
    assert (
        "dry-run examined=1 eligible=1 inserted=0 next_after=end"
        in capsys.readouterr().out
    )
    assert not BINDINGS.get_multi(db, account_id=str(test_user.account_id))
    monkeypatch.setattr("sys.argv", ["repair", *scope, "--apply"])
    repair_session_bindings.main()
    assert (
        "apply examined=1 eligible=1 inserted=1 next_after=end"
        in capsys.readouterr().out
    )
    assert len(BINDINGS.get_multi(db, account_id=str(test_user.account_id))) == 1


def test_recheck_after_preview(db_session: Session, test_user: models.User) -> None:
    """A competing bind and a withdrawn execution link invalidate the preview."""
    db = db_session
    account = test_user.account_id
    with patch.object(session_binding, "bind_run"):
        _, run, runtime = _pair(db, test_user)
        thread, _, _ = _pair(db, test_user)
    assert session_binding.reconcile(db, account_id=account).eligible == 2
    session_binding.bind_run(db, account, str(run.id))
    (current,) = BINDINGS.get_multi(db, account_id=str(account))
    assert current.runtime_session_id == runtime.id
    turn = flow_conversation.messages(db, thread.id)[0]
    turn.execution_id = None
    db.commit()

    batch = session_binding.reconcile(db, account_id=account, apply=True)
    assert batch.inserted == 0
    assert BINDINGS.get_multi(db, account_id=str(account)) == [current]
