"""Bounded cost reads still honor links outside the selected window."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud.api_usage import ModelSessionScope
from preloop.models.crud.base import CRUDBase
from tests.endpoints.test_cost_session_scope import SESSIONS, _client, _read
from tests.endpoints.test_model_interaction_visibility import (
    _members,
    _model,
    _session,
    _usage,
)
from tests.models.crud.test_report_visibility import _reserve, _run


def test_imported_window_keys(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old receipts can hide a key or just its parent across principal filters."""
    db = db_session
    user, peer = _members(db, "view_cost", SESSIONS)
    theirs = _session(db, peer, "Peer")
    end = datetime.now(UTC)
    start = end - timedelta(hours=1)
    account_id = str(user.account_id)
    usage = crud.crud_api_usage
    for source, key in (
        ("example", "alias"),
        ("example", "parent"),
        ("other", "child"),
    ):
        usage.log_imported_usage_event(
            db,
            account_id=account_id,
            timestamp=start - timedelta(days=90),
            source=source,
            conversation_id=key,
            runtime_session_id=theirs.id,
            runtime_principal_id="previous",
            model_alias="old",
            cost_usd=99,
            cost_basis="estimated",
        )
    for minutes, key in enumerate(("alias", "child", "child"), 1):
        usage.log_imported_usage_event(
            db,
            account_id=account_id,
            timestamp=end - timedelta(minutes=minutes),
            source="example",
            conversation_id=key,
            parent_conversation_id="parent",
            runtime_principal_id="current",
            model_alias="sample",
            cost_usd=0,
            cost_basis="estimated",
            total_tokens=10,
        )
    # The hidden newest key must not consume the limit. A repeated parent
    # must neither multiply the child's charges nor disappear from the check.
    (child,) = usage.get_imported_usage_by_conversation(
        db,
        account_id=account_id,
        start_date=start,
        end_date=end,
        source="example",
        runtime_principal_id="current",
        limit=1,
        session_scope=ModelSessionScope(True, user.id),
    )
    assert child["conversation_id"] == "child"
    assert child["parent_conversation_id"] is None
    assert (child["event_count"], child["total_tokens"]) == (2, 20)
    assert child["estimated_cost"] == 0 and child["reconciled_cost"] is None

    client = _client(db, user, monkeypatch)
    client.params = {"start_date": start.isoformat(), "end_date": end.isoformat()}

    def check(visible: bool) -> None:
        """Recheck the same aggregate after ownership and grant changes."""
        block = _read(
            client,
            projection="sections",
            breakdown="imported",
            runtime_principal_id="current",
        )["imported_usage"]
        assert block["event_count"] == 3 and block["imported_cost"] == 0
        rows = block["usage_by_conversation"]
        assert [row["conversation_id"] for row in rows] == (
            ["alias", "child"] if visible else ["child"]
        )
        assert rows[-1]["parent_conversation_id"] == ("parent" if visible else None)

    check(False)
    agent = crud.crud_managed_agent.get_by_source(
        db,
        account_id=account_id,
        session_source_type="custom",
        session_source_id=str(theirs.runtime_principal_id),
    )
    assert agent is not None
    crud.crud_managed_agent.update_operator_state(
        db,
        account_id=account_id,
        agent_id=str(agent.id),
        owner_user_id=user.id,
        set_owner=True,
    )
    check(True)
    (role,) = crud.crud_user_role.get_user_roles(db, user_id=user.id)
    grant = crud.crud_permission.get_by_name(db, name=SESSIONS)
    assert grant is not None
    assert crud.crud_role.remove_permission(db, role_id=role.id, permission_id=grant.id)
    check(False)


def test_session_window_ancestor(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old conflicting ancestor excludes a pair before paging and attribution."""
    db = db_session
    user, _ = _members(db, "view_cost", SESSIONS)
    client = _client(db, user, monkeypatch)
    model = _model(db, user)
    run = _run(db, user.account_id, "Private", 1)
    _reserve(db, run.flow, monkeypatch)
    root = _session(db, user, "Root")
    child = _session(db, user, "Child")
    CRUDBase(models.RuntimeSession).update(
        db, db_obj=child, obj_in={"parent_session_id": root.id}
    )
    _usage(
        db,
        model,
        60 * 24 * 90,
        99,
        runtime_session_id=root.id,
        flow_execution_id=run.id,
    )
    first, second = _session(db, user, "First"), _session(db, user, "Second")
    _usage(db, model, 1, 7, runtime_session_id=child.id)
    _usage(db, model, 2, 0, runtime_session_id=first.id)
    _usage(db, model, 3, 5, runtime_session_id=second.id)
    other_model = CRUDBase(models.AIModel).create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            name="Second",
            provider_name="example",
            model_identifier="second",
        ),
    )
    _usage(db, other_model, 4, 3, runtime_session_id=first.id)
    page = _read(client, breakdown="sessions", session_limit=1)
    assert page["estimated_cost"] == 15 and page["total_sessions"] == 2
    assert [(r["title"], r["estimated_cost"]) for r in page["usage_by_session"]] == [
        (first.title, 0),
        (first.title, 3),
    ]
    later = _read(
        client,
        projection="sections",
        breakdown="sessions",
        session_limit=1,
        session_offset=1,
    )
    assert later["total_sessions"] is None
    assert [r["title"] for r in later["usage_by_session"]] == [second.title]
    rows = _read(client, projection="attribution")["attribution"]
    assert {r["name"]: r["estimated_cost"] for r in rows} == {
        "First": 3,
        "Second": 5,
        "Other": 7,
    }


def test_imported_source_history(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check both source-only and older parent links against all ancestor evidence."""
    db = db_session
    user, _ = _members(db, "view_cost", SESSIONS)
    source = _session(db, user, "Source")
    parent = _session(db, user, "Parent")
    root = _session(db, user, "Root")
    CRUDBase(models.RuntimeSession).update(
        db, db_obj=parent, obj_in={"root_session_id": root.id}
    )
    end = datetime.now(UTC)
    start = end - timedelta(hours=1)
    old = start - timedelta(days=90)
    usage = crud.crud_api_usage
    account_id = str(user.account_id)
    for account, session in (
        (user, parent),
        (test_user, _session(db, test_user, "Elsewhere")),
    ):
        usage.log_imported_usage_event(
            db,
            account_id=str(account.account_id),
            timestamp=old,
            source="example",
            conversation_id="parent",
            runtime_session_id=session.id,
            model_alias="old",
        )
    for key in ("child", source.session_source_id):
        usage.log_imported_usage_event(
            db,
            account_id=account_id,
            timestamp=end - timedelta(minutes=1),
            source="example",
            conversation_id=key,
            parent_conversation_id="parent",
            model_alias="sample",
        )

    def links(scope: ModelSessionScope) -> dict[str, str | None]:
        """Read the same keys after each change in historical evidence."""
        rows = usage.get_imported_usage_by_conversation(
            db,
            account_id=account_id,
            start_date=start,
            end_date=end,
            session_scope=scope,
        )
        return {r["conversation_id"]: r["parent_conversation_id"] for r in rows}

    own = ModelSessionScope(True, user.id)
    assert links(own) == {"child": "parent", source.session_source_id: "parent"}
    assert links(ModelSessionScope(False)) == {"child": None}

    run = _run(db, user.account_id, "Private", 1)
    _reserve(db, run.flow, monkeypatch)
    CRUDBase(models.FlowExecution).update(
        db,
        db_obj=run,
        obj_in={
            "trigger_event_details": {
                "_agent_control": {"history_session_id": str(root.id)}
            }
        },
    )
    assert links(own) == {"child": None, source.session_source_id: None}

    # The current receipt has no session FK. A conflicting run on an older
    # ledger row must still hide the session matched by its source key alone.
    foreign = _run(db, test_user.account_id, "Foreign", 1)
    _usage(
        db,
        _model(db, user),
        90 * 1440,
        runtime_session_id=source.id,
        runtime_principal_type="flow_execution",
        runtime_principal_id=f"{foreign.id}:client",
    )
    assert links(ModelSessionScope(True)) == {"child": None}
    assert links(own) == {"child": None}
