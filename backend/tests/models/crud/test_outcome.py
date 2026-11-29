"""CRUD of outcome definitions and events."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_outcome_definition, crud_outcome_event
from preloop.models.crud import outcome as outcome_crud
from tests import outcomes_support as support


def test_create_list_and_update_stay_inside_the_account(db_session: Session) -> None:
    """Protects account scoping: another account's definition is never
    returned by id or in a list (rejects a cross-account read)."""
    mine, other = support.account(db_session), support.account(db_session)
    row = support.definition(db_session, mine.id, name="Emails")
    support.definition(db_session, other.id, name="Emails")
    assert [
        d.id
        for d in crud_outcome_definition.list_for_account(
            db_session, account_id=mine.id
        )
    ] == [row.id]
    assert (
        crud_outcome_definition.get_for_account(
            db_session, account_id=other.id, definition_id=row.id
        )
        is None
    )
    crud_outcome_definition.update(
        db_session, definition=row, values={"unit_label": "replies sent"}
    )
    assert (
        crud_outcome_definition.get_for_account(
            db_session, account_id=mine.id, definition_id=row.id
        ).unit_label
        == "replies sent"
    )


def test_enabled_for_account_drops_disabled_definitions(db_session: Session) -> None:
    """Protects AC 16's input: a disabled definition is not matched (rejects
    matching against every stored definition)."""
    mine = support.account(db_session)
    on = support.definition(db_session, mine.id)
    support.definition(db_session, mine.id, is_enabled=False)
    assert [
        d.id for d in crud_outcome_definition.enabled_for_account(db_session, mine.id)
    ] == [on.id]


def test_delete_cascades_events(db_session: Session) -> None:
    """Protects the DELETE contract: events go with their definition
    (rejects orphaned events that would still count)."""
    mine = support.account(db_session)
    row = support.definition(db_session, mine.id)
    crud_outcome_event.record(
        db_session,
        definition=row,
        source_ref="execution:x",
        object_key="k",
        occurred_at=support.NOW,
        subject="s",
    )
    crud_outcome_definition.delete(db_session, definition=row)
    db_session.expire_all()
    assert support.events(db_session, row.id) == []


def test_the_fifty_first_definition_is_refused(db_session: Session) -> None:
    """Protects the per-account cap of 50 (rejects an unbounded matcher list
    that would make each tool call slower)."""
    mine = support.account(db_session)
    for index in range(outcome_crud.MAX_DEFINITIONS_PER_ACCOUNT):
        support.definition(db_session, mine.id, name=f"Outcome {index}")
    with pytest.raises(outcome_crud.OutcomeDefinitionLimitError):
        support.definition(db_session, mine.id, name="One too many")


def test_names_are_unique_per_account(db_session: Session) -> None:
    """Protects ``uq_outcome_definition_name`` (rejects two rows of one name
    in one account, but allows it across accounts)."""
    mine = support.account(db_session)
    support.definition(db_session, mine.id, name="Emails")
    with pytest.raises(IntegrityError), db_session.begin_nested():
        support.definition(db_session, mine.id, name="Emails")


def test_reported_types_are_unique_per_account(db_session: Session) -> None:
    """Protects the partial unique index on ``reported_type`` (rejects two
    definitions an agent's report could both match)."""
    mine = support.account(db_session)
    values = dict(
        matcher_type="reported",
        tool_name=None,
        reported_type="ticket_resolved",
        dedupe_key="reference",
    )
    support.definition(db_session, mine.id, name="A", **values)
    with pytest.raises(IntegrityError), db_session.begin_nested():
        support.definition(db_session, mine.id, name="B", **values)


def test_record_is_idempotent_per_source(db_session: Session) -> None:
    """Protects ON CONFLICT DO NOTHING: the same source recorded twice is
    one row and the second call returns None (rejects a double count when
    live matching and backfill both see a call)."""
    mine = support.account(db_session)
    row = support.definition(db_session, mine.id)
    kwargs = dict(
        definition=row,
        source_ref="activity:1",
        object_key="call:1",
        occurred_at=support.NOW,
        subject="send_email",
    )
    assert crud_outcome_event.record(db_session, **kwargs) is not None
    assert crud_outcome_event.record(db_session, **kwargs) is None
    assert len(support.events(db_session, row.id)) == 1


def test_window_rows_are_half_open_and_skip_disabled(db_session: Session) -> None:
    """Protects the window bounds ``[since, until)`` and the enabled join
    (rejects an event at ``until`` or of a disabled definition)."""
    mine = support.account(db_session)
    on = support.definition(db_session, mine.id)
    off = support.definition(db_session, mine.id, is_enabled=False)
    since, until = support.NOW - timedelta(days=1), support.NOW
    for ref, at, owner in (
        ("in", since, on),
        ("edge", until, on),
        ("before", since - timedelta(seconds=1), on),
        ("disabled", since, off),
    ):
        crud_outcome_event.record(
            db_session,
            definition=owner,
            source_ref=ref,
            object_key=ref,
            occurred_at=at,
            subject=ref,
        )
    rows = crud_outcome_event.window_rows(
        db_session, account_id=mine.id, since=since, until=until, limit=10
    )
    assert [r.object_key for r in rows] == ["in"]


def test_seed_enables_report_outcome_once_and_keeps_a_disable(
    db_session: Session,
) -> None:
    """Protects AC 13 at the CRUD level: no row -> one enabled row; an
    existing disabled row stays disabled (rejects overriding an explicit
    disable)."""
    fresh, disabled = support.account(db_session), support.account(db_session)
    assert outcome_crud.seed_report_outcome_tool(db_session, account_id=fresh.id)
    assert not outcome_crud.seed_report_outcome_tool(db_session, account_id=fresh.id)
    db_session.add(
        models.ToolConfiguration(
            account_id=disabled.id,
            tool_name="report_outcome",
            tool_source="builtin",
            is_enabled=False,
        )
    )
    db_session.flush()
    assert not outcome_crud.seed_report_outcome_tool(db_session, account_id=disabled.id)
    rows = {
        r.account_id: r.is_enabled
        for r in db_session.query(models.ToolConfiguration).filter(
            models.ToolConfiguration.tool_name == "report_outcome",
            models.ToolConfiguration.account_id.in_([fresh.id, disabled.id]),
        )
    }
    assert rows == {fresh.id: True, disabled.id: False}
