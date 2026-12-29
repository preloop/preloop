"""Reading and writing the account's connection note."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_api_key
from preloop.schemas.connection_note import MAX_CONNECTION_NOTE_LENGTH

PATH = "/api/v1/account/connection-note"


def _changes(db: Session, user: models.User) -> list[models.AuditLog]:
    rows = (
        db.query(models.AuditLog)
        .filter(models.AuditLog.account_id == user.account_id)
        .order_by(models.AuditLog.timestamp)
        .all()
    )
    return [
        row
        for row in rows
        if (row.details or {}).get("config_type") == "mcp_connection_note"
    ]


def test_note_round_trip_is_audited(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A note is trimmed, saved for this account only, and recorded."""
    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    limit = MAX_CONNECTION_NOTE_LENGTH
    assert client.get(PATH).json() == {"note": "", "max_length": limit}

    saved = client.put(PATH, json={"note": "  Line one\r\nLine two\n"})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"note": "Line one\nLine two", "max_length": limit}
    assert client.get(PATH).json() == saved.json()
    db_session.refresh(other)
    assert other.mcp_connection_note is None

    # Saving the same text again changes nothing, so nothing is recorded.
    assert client.put(PATH, json={"note": "Line one\nLine two"}).status_code == 200
    assert client.put(PATH, json={"note": " \n "}).json()["note"] == ""
    account = crud_account.get(db_session, id=test_user.account_id)
    db_session.refresh(account)
    assert account.mcp_connection_note is None
    assert [
        (row.user_id, row.details["old_value"], row.details["new_value"])
        for row in _changes(db_session, test_user)
    ] == [
        (test_user.id, {"note": ""}, {"note": "Line one\nLine two"}),
        (test_user.id, {"note": "Line one\nLine two"}, {"note": ""}),
    ]


def test_note_limits(client: TestClient) -> None:
    """The limit counts the trimmed text, and only plain text is accepted."""
    full = "a" * MAX_CONNECTION_NOTE_LENGTH
    assert client.put(PATH, json={"note": f" {full} "}).status_code == 200
    for note in (full + "a", "a\x00b", "a\x1b[31mb", None, 5):
        assert client.put(PATH, json={"note": note}).status_code == 422, note
    assert client.get(PATH).json()["note"] == full


@pytest.mark.parametrize("scopes", [["mcp:read", "mcp:write"], ["*"]])
def test_agents_cannot_write_the_note(
    client: TestClient,
    app: object,
    db_session: Session,
    test_user: models.User,
    scopes: list[str],
) -> None:
    """One agent's credential cannot change what every other agent is told."""
    from preloop.api.auth import get_current_active_user

    _, secret = crud_api_key.create_runtime_key(
        db_session,
        name="Agent key",
        account_id=test_user.account_id,
        user_id=test_user.id,
        scopes=scopes,
        context_data={"runtime_principal": {"type": "managed_agent", "id": "1"}},
    )
    overrides = app.dependency_overrides  # type: ignore[attr-defined]
    kept = overrides.pop(get_current_active_user, None)
    try:
        response = client.put(
            PATH, json={"note": "x"}, headers={"Authorization": f"Bearer {secret}"}
        )
    finally:
        if kept is not None:
            overrides[get_current_active_user] = kept
    assert response.status_code == 403, response.text
    assert client.get(PATH).json()["note"] == ""
