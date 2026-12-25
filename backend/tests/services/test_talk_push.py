"""Talk pushes: turn finished and waiting for input."""

from unittest.mock import patch

from preloop.models.crud import notification_preferences
from preloop.services import talk_push

from tests.endpoints.test_agent_control_persistence import (
    _persist_command,
    _setup_controllable_agent,
)

_SEND = "preloop.services.policy_notice_delivery.send_push_to_owners"


def _agent(client, db_session, test_user, name):
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id=name
    )
    return agent


def _notify(db_session, test_user, agent, **kwargs):
    with patch(_SEND, return_value=1) as send:
        sent = talk_push.notify_talk_event(
            db_session,
            agent_account_id=str(test_user.account_id),
            runtime_session_id=str(agent.runtime_session_id),
            managed_agent_id=str(agent.id),
            **kwargs,
        )
    return sent, send


def test_remote_turn_finished_pushes_the_sender(client, db_session, test_user):
    agent = _agent(client, db_session, test_user, "push-turn-finished")
    command = _persist_command(db_session, test_user, agent)

    sent, send = _notify(
        db_session,
        test_user,
        agent,
        kind="turn_completed",
        command_id=command.command_id,
        text="\nAll tests pass now.\nDetails follow.",
    )

    assert sent == 1
    assert send.call_args.kwargs["body"] == "All tests pass now."
    kwargs = send.call_args.kwargs
    assert send.call_args.args[1][0].id == test_user.id
    assert kwargs["category"] == "TALK_TURN_FINISHED"
    assert kwargs["data"]["runtime_session_id"] == str(agent.runtime_session_id)
    assert kwargs["data"]["managed_agent_id"] == str(agent.id)
    assert kwargs["data"]["account_id"] == str(test_user.account_id)
    assert kwargs["preference"] == "notify_talk_turn_finished"


def test_terminal_turn_finished_does_not_push(client, db_session, test_user):
    agent = _agent(client, db_session, test_user, "push-terminal-turn")
    sent, send = _notify(
        db_session, test_user, agent, kind="turn_completed", command_id=None
    )
    assert sent == 0
    send.assert_not_called()


def test_turn_finished_respects_its_preference(client, db_session, test_user):
    agent = _agent(client, db_session, test_user, "push-pref-off")
    command = _persist_command(db_session, test_user, agent)
    prefs = notification_preferences.get_by_user(
        db_session, test_user.id
    ) or notification_preferences.create(db_session, test_user.id)
    prefs.notify_talk_turn_finished = False
    db_session.commit()

    sent, send = _notify(
        db_session,
        test_user,
        agent,
        kind="turn_completed",
        command_id=command.command_id,
    )
    assert sent == 0
    send.assert_not_called()


def test_waiting_input_pushes_the_owner_with_the_question(
    client, db_session, test_user
):
    agent = _agent(client, db_session, test_user, "push-waiting-input")
    agent.owner_user_id = test_user.id
    db_session.commit()

    sent, send = _notify(
        db_session,
        test_user,
        agent,
        kind="waiting_input",
        command_id=None,
        text="Which branch should I use?\nmore detail",
    )
    assert sent == 1
    kwargs = send.call_args.kwargs
    assert kwargs["category"] == "TALK_WAITING_INPUT"
    assert kwargs["body"] == "Which branch should I use?"
    assert kwargs["preference"] == "notify_when_needed"


def test_other_kinds_never_push(client, db_session, test_user):
    agent = _agent(client, db_session, test_user, "push-other-kind")
    sent, send = _notify(
        db_session, test_user, agent, kind="assistant_delta", command_id="x"
    )
    assert sent == 0
    send.assert_not_called()


def test_send_push_to_owners_sets_category_and_can_skip_the_when_needed_gate() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from preloop.services import policy_notice_delivery as delivery
    from preloop.services import push_notifications

    apns = MagicMock(send_notification=AsyncMock(return_value=(True, 200, None)))
    prefs = SimpleNamespace(
        enable_mobile_push=True,
        notify_when_needed=False,
        get_device_entries=lambda platform=None: (
            [("a" * 64, "production")] if platform == "ios" else []
        ),
    )
    owner = SimpleNamespace(id="u1")
    with (
        patch.object(
            delivery.notification_preferences, "get_by_user", return_value=prefs
        ),
        patch.object(push_notifications, "get_apns_service", return_value=apns),
        patch.object(push_notifications, "select_apns_service", return_value=apns),
        patch.object(push_notifications, "is_fcm_configured", return_value=False),
    ):
        gated = delivery.send_push_to_owners(
            None, [owner], title="t", body="b", data={}, category="TALK_WAITING_INPUT"
        )
        sent = delivery.send_push_to_owners(
            None,
            [owner],
            title="t",
            body="b",
            data={"x": 1},
            category="TALK_TURN_FINISHED",
            preference="notify_talk_turn_finished",
        )
    assert gated == 0
    assert sent == 1
    payload = apns.send_notification.call_args.kwargs["payload"]
    assert payload["aps"]["category"] == "TALK_TURN_FINISHED"
    assert payload["data"] == {"x": 1, "category": "TALK_TURN_FINISHED"}
