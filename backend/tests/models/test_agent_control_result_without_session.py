"""A command result for a prompt that never got a session must not fail."""

from typing import Any

from preloop.models.crud import crud_runtime_session_activity


def test_error_result_without_session_is_not_logged(
    db_session: Any, test_user: Any
) -> None:
    """A new-session prompt the plugin refuses has no session to log into."""
    result = crud_runtime_session_activity.log_agent_control_result(
        db_session,
        account_id=test_user.account_id,
        command_id="cmd-no-session",
        fallback_runtime_session_id=None,
        status="failed",
        message="could not start a session",
        metadata={},
        commit=True,
    )
    assert result is None
