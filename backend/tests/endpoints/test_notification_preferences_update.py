"""Every accepted notification preference is stored by the update route."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from preloop.schemas.notification_preferences import NotificationPreferencesUpdate

URL = "/api/v1/notification-preferences/me"

#: One value per accepted field that differs from its default.
CHANGES: dict[str, Any] = {
    "preferred_channel": "mobile_push",
    "enable_email": False,
    "enable_mobile_push": True,
    "stagger_email": False,
    "notify_when_needed": False,
    "notify_talk_turn_finished": False,
    "notify_worker_questions": False,
    "notify_worker_failures": False,
    "notify_flow_failures": False,
    "notify_budgets": False,
    "notify_reports": False,
    "show_worker_text": False,
}


def test_every_field_of_the_update_is_covered() -> None:
    """A field added to the schema must be added to the round trip below."""
    assert set(NotificationPreferencesUpdate.model_fields) == set(CHANGES)


@pytest.mark.parametrize("field", CHANGES)
def test_an_updated_preference_is_stored(client: TestClient, field: str) -> None:
    """The next read returns the new value, and the other fields stay."""
    before = client.get(URL).json()
    value = CHANGES[field]
    assert before[field] != value

    response = client.put(URL, json={field: value})
    assert response.status_code == 200, response.text
    assert response.json()[field] == value

    after = client.get(URL).json()
    kept = {name: before[name] for name in CHANGES if name != field}
    assert {name: after[name] for name in CHANGES} == {**kept, field: value}

    # Null means unchanged, and a switch can be turned back.
    assert client.put(URL, json={field: None}).json()[field] == value
    assert client.put(URL, json={field: before[field]}).status_code == 200
    assert client.get(URL).json()[field] == before[field]


def test_an_older_app_changes_none_of_the_newer_switches(client: TestClient) -> None:
    """An app that does not know a switch leaves the person's choice alone."""
    older = {
        "preferred_channel",
        "enable_email",
        "enable_mobile_push",
        "stagger_email",
        "notify_when_needed",
        "notify_talk_turn_finished",
    }
    newer = {name: value for name, value in CHANGES.items() if name not in older}
    assert client.put(URL, json=newer).status_code == 200

    sent = {name: CHANGES[name] for name in older}
    assert client.put(URL, json=sent).status_code == 200

    after = client.get(URL).json()
    assert {name: after[name] for name in newer} == newer
