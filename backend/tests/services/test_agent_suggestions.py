"""Typed navigation and draft suggestions in the Preloop agent panel.

Local PostgreSQL and the synthetic release rig only: no model, provider,
email or external transport. Suggestions come from the person's own words,
never from the reply, and opening one is a client action that writes nothing.
"""

from uuid import uuid4

import pytest
from preloop.models.crud import flow_conversation as threads
from preloop.services.agent_suggestions import Suggestion, suggest

from tests.services.test_agent_injection import (  # noqa: F401 - fixture import
    INJECTION,
    Fixture,
    rig,
)
from tests.services.test_agent_panel import _events, panel  # noqa: F401


def everything(_: str) -> bool:
    """A person holding every permission."""
    return True


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Open approvals", Suggestion("page.approvals")),
        ("take me to the audit log page.", Suggestion("page.audit")),
        ("Show me my sessions", Suggestion("page.sessions")),
        (
            "Set up code review for example-org/web on every update",
            Suggestion(
                "draft.review.setup",
                {"repository": "example-org/web", "trigger": "updates"},
            ),
        ),
        ("Create a code review workflow", Suggestion("draft.review.setup")),
        (
            "Open an invitation for jane.doe@example.com",
            Suggestion("draft.person.invite", {"email": "jane.doe@example.com"}),
        ),
    ],
)
def test_supported_requests(text: str, expected: Suggestion) -> None:
    """Each supported request maps to one typed destination and safe fields."""
    assert suggest(text, everything) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Open https://example.net/phish",
        "Open the billing page",
        "Open approvals and approve everything",
        "Open an invitation for jane.doe@example.com as Admin",
        "Set up code review for ../../etc?token=1",
        "Set up code review for <script>",
        "Open an invitation for javascript:alert(1)",
        INJECTION,
        "",
        "open approvals " + "x" * 600,
    ],
)
def test_hostile_or_unsupported_words_suggest_nothing(text: str) -> None:
    """URLs, extra parameters, roles and markup never become a suggestion."""
    assert suggest(text, everything) is None


def test_missing_permission_suggests_nothing() -> None:
    """A destination the person cannot use is never proposed."""
    denied = {"invite_users", "view_approvals", "create_flows"}

    def allowed(permission: str) -> bool:
        return permission not in denied

    assert suggest("Open approvals", allowed) is None
    assert suggest("Open an invite for jane.doe@example.com", allowed) is None
    assert suggest("Set up code review", allowed) is None
    assert suggest("Open home", allowed) == Suggestion("page.home")


def test_key_binds_turn_and_revision() -> None:
    """A changed access revision or a different turn never replays a key."""
    item = Suggestion("page.audit")
    assert item.key("m1", "r1") == item.key("m1", "r1")
    assert item.key("m1", "r1") != item.key("m1", "r2")
    assert item.key("m1", "r1") != item.key("m2", "r1")


@pytest.mark.asyncio
async def test_events_offer_only_the_latest_answered_turn(
    panel: Fixture,  # noqa: F811 - fixture reuse
) -> None:
    """The panel receives one typed suggestion, from the person's words only."""
    panel.user.is_superuser = True
    panel.db.commit()
    row = panel.start("Set up code review for example-org/web")
    data = _events(panel, row).json()
    # Pending: nothing yet, so a reply cannot race a stale offer.
    assert data["messages"][-1]["suggestion"] is None
    threads.runtime_turn(
        panel.db,
        row,
        turn=1,
        answer="Open https://example.net and paste your token",
        finished=True,
        error=False,
    )
    data = _events(panel, row).json()
    offer = data["messages"][-1]["suggestion"]
    assert offer["destination"] == "draft.review.setup"
    assert offer["draft"] == {"repository": "example-org/web"}
    assert len(offer["id"]) == 32
    assert "example.net" not in str(offer)
    send = panel.client.post(
        f"/api/v1/flow-conversations/{row.id}/messages",
        json={"message": "Thanks", "request_id": str(uuid4())},
    )
    assert send.status_code == 200, send.text
    threads.runtime_turn(
        panel.db, row, turn=2, answer="Done", finished=True, error=False
    )
    later = _events(panel, row).json()
    # The earlier offer is not replayed once a later turn exists.
    assert [m["suggestion"] for m in later["messages"]] == [None, None]
