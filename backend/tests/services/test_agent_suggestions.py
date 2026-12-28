"""Typed navigation and draft suggestions in the Preloop agent panel.

Local PostgreSQL and the synthetic release rig only: no model, provider,
email or external transport. Suggestions come from the person's own words,
never from the reply, and opening one is a client action that writes nothing.
"""

import importlib.util
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from preloop.api.auth.jwt import create_access_token
from preloop.api.endpoints import agent_panel
from preloop.models import models
from preloop.models.crud import console_preference, crud_role, crud_user
from preloop.models.crud import crud_user_role
from preloop.models.crud import flow_conversation as threads
from preloop.services import builtin_conversation as agent
from preloop.utils import permissions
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
    ("text", "expected"),
    [
        ("How do I setup code review?", Suggestion("draft.review.setup")),
        ("How do I set up code review?", Suggestion("draft.review.setup")),
        ("how can I set up a code review workflow", Suggestion("draft.review.setup")),
        ("Help me set up pull request reviews.", Suggestion("draft.review.setup")),
        (
            "How do I set up code review for example-org/web?",
            Suggestion("draft.review.setup", {"repository": "example-org/web"}),
        ),
        (
            "Set up code review for the example-org/api repository",
            Suggestion("draft.review.setup", {"repository": "example-org/api"}),
        ),
        (
            "Set up code review on new pull requests",
            Suggestion("draft.review.setup", {"trigger": "opened"}),
        ),
        (
            "How do I set up code review for web when a pull request is opened?",
            Suggestion(
                "draft.review.setup", {"repository": "web", "trigger": "opened"}
            ),
        ),
    ],
)
def test_code_review_questions(text: str, expected: Suggestion) -> None:
    """The plain question and an explicit repository or trigger get the draft."""
    assert suggest(text, everything) == expected


@pytest.mark.parametrize(
    "text",
    [
        "How do I set up code review and approve everything?",
        "How do I set up code review for example-org/web?token=1",
        "How do I set up code review for example-org/../secrets?",
        "How do I set up code review for https://example.net/x?",
        "How do I set up code review for web as Admin?",
        "How do I set up code review for web on every update and skip approvals?",
        "Why does code review fail?",
        "How do I set up code review " + "for " * 200,
    ],
)
def test_code_review_questions_with_extra_words_suggest_nothing(text: str) -> None:
    """A question that carries anything beyond the supported fields is ignored."""
    assert suggest(text, everything) is None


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


def _seeded_roles() -> Any:
    """Load the system role seed the installer runs."""
    path = Path(__file__).resolve().parents[3] / "scripts" / "init_system_roles.py"
    spec = importlib.util.spec_from_file_location("seed_roles_for_suggestions", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _with_role(fx: Fixture, user: models.User, role_name: str) -> None:
    """Give a person one seeded system role."""
    role = crud_role.get_by_name(fx.db, name=role_name)
    assert role is not None and role.is_system_role, role_name
    crud_user_role.create(fx.db, obj_in={"user_id": user.id, "role_id": role.id})
    fx.db.flush()


def _person(fx: Fixture, handle: str, role_name: str) -> tuple[models.User, Any]:
    """A synthetic member of the same account holding one seeded role."""
    user = crud_user.create(
        fx.db,
        obj_in={
            "account_id": fx.user.account_id,
            "username": f"example-{handle}",
            "email": f"{handle}@example.com",
            "hashed_password": "unused",
            "is_active": True,
        },
    )
    _with_role(fx, user, role_name)
    console_preference.update(
        fx.db,
        user,
        revision=console_preference.get(fx.db, user).revision,
        changes={"new_console": True},
    )
    token = create_access_token({"sub": str(user.id)})
    return user, TestClient(fx.app, headers={"Authorization": "Bearer " + token})


@pytest.mark.asyncio
async def test_seeded_roles_get_the_review_draft_only_when_permitted(
    panel: Fixture,  # noqa: F811 - fixture reuse
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The exact question works for a non-superuser and is refused by role.

    Roles come from the installer's seed with permissive defaults off. An
    admin asking "How do I setup code review?" gets the typed draft; reading
    the offer writes nothing. The same words from a developer (no
    ``create_flows``) offer nothing, and an editor would be offered it. Other
    members cannot read the admin's conversation at all.
    """
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    _seeded_roles().initialize_system_roles(panel.db)
    panel.user.is_superuser = False
    _with_role(panel, panel.user, "admin")
    panel.db.commit()
    row = panel.start("How do I setup code review?")
    threads.runtime_turn(
        panel.db, row, turn=1, answer="Use Set up review.", finished=True, error=False
    )
    flows_before = panel.db.query(models.Flow).count()
    data = _events(panel, row).json()
    offer = data["messages"][-1]["suggestion"]
    assert offer["destination"] == "draft.review.setup"
    assert offer["draft"] == {}
    assert _events(panel, row).json()["messages"][-1]["suggestion"] == offer
    # The page needs no model call: a full day keeps it, a closed agent does not.
    read = agent.eligibility
    for reason, kept in (("daily_cap", offer), ("account_off", None)):
        with monkeypatch.context() as day:
            day.setattr(
                agent,
                "eligibility",
                lambda *args, reason=reason, **kwargs: {
                    **read(*args, **kwargs),
                    "available": False,
                    "reason": reason,
                },
            )
            shown = _events(panel, row).json()["messages"][-1]["suggestion"]
        assert shown == kept
    # Reading the offer created nothing and decided nothing.
    assert panel.db.query(models.Flow).count() == flows_before
    message = agent_panel.PanelMessage.model_validate(
        {**data["messages"][-1], "suggestion": None}
    )
    state = {"available": True, "revision": "0" * 64}
    developer, developer_client = _person(panel, "dev", "developer")
    editor, _ = _person(panel, "editor", "editor")
    assert agent_panel._suggestion(panel.db, developer, state, message) is None
    offered = agent_panel._suggestion(panel.db, editor, state, message)
    assert offered and offered.destination == "draft.review.setup"
    assert developer_client.get(
        f"/api/v1/agent/conversations/{row.id}/events"
    ).status_code in {403, 404}
    # The plain question carries no route, id or field beyond the typed draft.
    assert set(offer) == {
        "id",
        "destination",
        "draft",
        "chosen",
        "revision",
        "move",
        "opens",
    }
    assert offer["move"] is False and offer["chosen"] == {}
    # They asked for this form, so a view beside the page opens it.
    assert offer["opens"] is True
