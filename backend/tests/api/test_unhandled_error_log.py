"""The 500 handler logs where an error came from, never what it carried."""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

import fastapi
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError, ResourceClosedError

from preloop.models.db.session import release_transaction
from preloop.utils.exception_frames import exception_frames

SECRET = "customer-secret-value"


def _logged(
    app: fastapi.FastAPI, caplog: pytest.LogCaptureFixture, error: str
) -> tuple[fastapi.Response, str]:
    client = TestClient(app, raise_server_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="preloop.api.app"):
        response = client.post("/api/v1/test-unhandled", json={"note": SECRET})
    lines = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith(f"Unhandled {error}")
    ]
    assert len(lines) == 1
    return response, lines[0]


def test_a_closed_connection_is_logged_with_its_location(
    app: fastapi.FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    @app.post("/api/v1/test-unhandled")
    def closed_connection() -> None:
        connection = create_engine("sqlite://").connect()
        connection.close()
        connection.execute(text("SELECT 1"))

    response, line = _logged(app, caplog, ResourceClosedError.__name__)

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "in POST /api/v1/test-unhandled at engine/base.py:" in line


def test_the_log_leaves_out_the_message_and_request_data(
    app: fastapi.FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    @app.post("/api/v1/test-unhandled")
    def failing_statement() -> None:
        note = SECRET
        raise ProgrammingError(f"SELECT '{note}'", {"note": note}, Exception(note))

    response, line = _logged(app, caplog, ProgrammingError.__name__)

    assert "test_unhandled_error_log.py:" in line
    assert "in failing_statement" in line
    assert SECRET not in line and "SELECT" not in line
    assert SECRET not in response.text


def test_frames_name_the_preloop_caller_with_a_relative_path() -> None:
    class Broken:
        def in_transaction(self) -> bool:
            raise RuntimeError(SECRET)

    with pytest.raises(RuntimeError) as caught:
        release_transaction(Broken())  # type: ignore[arg-type]
    where = exception_frames(caught.value)

    raised, caller = where.split(" <- ")
    assert raised.endswith("in in_transaction")
    assert caller.startswith("preloop/models/db/session.py:")
    assert caller.endswith("in release_transaction")
    assert exception_frames(caught.value, limit=1) == raised


def test_a_symlinked_install_still_names_its_frames(tmp_path: Path) -> None:
    import preloop

    (tmp_path / "preloop").symlink_to(Path(preloop.__file__).resolve().parent)
    script = f"""
import sys
sys.path.insert(0, {str(tmp_path)!r})
from preloop.utils.exception_frames import exception_frames
try:
    exception_frames(None)
except AttributeError as exc:
    print(exception_frames(exc))
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert result.stdout.startswith("preloop/utils/exception_frames.py:")


def test_an_exception_never_raised_has_no_location() -> None:
    assert exception_frames(RuntimeError(SECRET)) == "unknown"
