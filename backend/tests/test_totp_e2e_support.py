"""Privacy checks for the standalone browser harness's failure diagnostics."""

import json
from pathlib import Path
from typing import IO

import pytest
from tests.e2e_support.totp_server import capture_email, failure_details


def test_failure_details_keep_stack_metadata_without_proofs() -> None:
    """SQL parameters, source lines and connection strings stay out of CI."""
    trace = """Traceback (most recent call last):
  File "/scratch/browser-fixture/totp_server.py", line 50, in seed_approval
    submit("synthetic-private-proof")
sqlalchemy.exc.OperationalError: postgresql://user:synthetic-password@localhost
[parameters: {"token": "synthetic-private-proof"}]
"""
    assert failure_details(trace) == (
        "totp_server.py:50 in seed_approval\nOperationalError"
    )


def test_failure_details_decode_json_traces_without_log_messages() -> None:
    """Structured app logs expose only the embedded traceback metadata."""
    log = json.dumps(
        {
            "message": "synthetic-private-proof",
            "exc_info": (
                '  File "/scratch/browser-fixture/app.py", line 10, in lifespan\n'
                "RuntimeError: synthetic-private-proof"
            ),
        }
    )
    assert failure_details(log) == "app.py:10 in lifespan\nRuntimeError"
    assert failure_details("synthetic-private-proof") == (
        "No traceback metadata available"
    )


@pytest.mark.parametrize("fail_write", [False, True])
def test_captured_email_is_published_only_after_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_write: bool
) -> None:
    """The browser can only read published messages with a complete JSON body."""
    monkeypatch.setenv("PRELOOP_E2E_DIR", str(tmp_path))
    outbox = tmp_path / "outbox"
    original_dump = json.dump

    def observe_write(message: dict[str, str], stream: IO[str]) -> None:
        assert not list(outbox.glob("*.json"))
        if fail_write:
            stream.write("{")
            raise OSError("fixture outbox write failed")
        original_dump(message, stream)

    monkeypatch.setattr(json, "dump", observe_write)
    if fail_write:
        with pytest.raises(OSError, match="fixture outbox write failed"):
            capture_email("jane@example.com", "Sign in", "Synthetic message")
        assert not list(outbox.iterdir())
    else:
        assert capture_email("jane@example.com", "Sign in", "Synthetic message")
        [published] = outbox.iterdir()
        assert published.suffix == ".json"
        assert json.loads(published.read_text(encoding="utf-8")) == {
            "to": "jane@example.com",
            "subject": "Sign in",
            "text": "Synthetic message",
        }
