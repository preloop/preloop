"""An IntegrityError reaching the app is logged by name, and a blocked delete is 409."""

from __future__ import annotations

import logging

import fastapi
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.utils.integrity_errors import integrity_error_diagnostics


def _foreign_key_violation(db_session: Session) -> IntegrityError:
    """A real violation from Postgres: delete a row another row refers to."""
    db_session.execute(text("CREATE TEMP TABLE ie_parent (id int PRIMARY KEY)"))
    db_session.execute(
        text(
            "CREATE TEMP TABLE ie_child (parent_id int "
            "CONSTRAINT ie_child_parent_fkey REFERENCES ie_parent (id))"
        )
    )
    db_session.execute(text("INSERT INTO ie_parent VALUES (7)"))
    db_session.execute(text("INSERT INTO ie_child VALUES (7)"))
    savepoint = db_session.begin_nested()
    try:
        db_session.execute(text("DELETE FROM ie_parent WHERE id = 7"))
    except IntegrityError as exc:
        savepoint.rollback()
        return exc
    raise AssertionError("the delete should have been refused")


@pytest.fixture
def violation(db_session: Session) -> IntegrityError:
    return _foreign_key_violation(db_session)


def test_diagnostics_name_the_constraint_and_referring_table(
    violation: IntegrityError,
) -> None:
    diag = integrity_error_diagnostics(violation)
    assert diag.sqlstate == "23503"
    assert diag.constraint == "ie_child_parent_fkey"
    assert diag.table == "ie_child"


def _client(app: fastapi.FastAPI, violation: IntegrityError) -> TestClient:
    def fail() -> None:
        raise violation

    for method in ("delete", "post"):
        getattr(app, method)("/api/v1/test-integrity-error")(fail)
    return TestClient(app, raise_server_exceptions=False)


def test_blocked_delete_is_409_naming_what_refers_to_it(
    app: fastapi.FastAPI,
    violation: IntegrityError,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _client(app, violation)
    with caplog.at_level(logging.ERROR, logger="preloop.api.app"):
        response = client.delete("/api/v1/test-integrity-error")

    assert response.status_code == 409
    body = response.json()
    assert body["blocked_by"] == {
        "table": "ie_child",
        "constraint": "ie_child_parent_fkey",
    }
    assert "ie_child" in body["detail"]
    assert "DELETE FROM" not in response.text
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "constraint=ie_child_parent_fkey" in logged
    assert "table=ie_child" in logged
    assert "sqlstate=23503" in logged
    # Row values and the statement stay out of the log line.
    assert "(id)=(7)" not in logged and "DELETE FROM" not in logged


def test_other_integrity_errors_stay_500_but_are_named_in_the_log(
    app: fastapi.FastAPI,
    violation: IntegrityError,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _client(app, violation)
    with caplog.at_level(logging.ERROR, logger="preloop.api.app"):
        response = client.post("/api/v1/test-integrity-error")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "constraint=ie_child_parent_fkey" in logged
