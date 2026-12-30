"""The source of Preloop as the agent's evidence: who gets it, what it proves.

Same rig as ``test_agent_guiding.py``. The scripted model is a function of what
the tools returned. No test reaches a real model or provider.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from preloop.models.crud import agent_settings as host_settings
from preloop.models.crud import crud_flow
from preloop.schemas.flow_conversation import RuntimeTurnUpdate
from preloop.api.endpoints import flow_conversations as api
from preloop.services import agent_answer, agent_setup, agent_source, capabilities
from preloop.services import flow_conversations as service
from preloop.services import model_gateway_budget_enforcer as budget

from .agent_acting_support import Desk, desk  # noqa: F401
from .test_agent_guiding import ASSESS, LOOKUP, _open

ROOT = Path(agent_source.__file__).resolve().parents[1]
#: The hook adds this to every result. ``test_opencode_source.py`` holds it.
LIMITS = "(Source of this version: what the software can do.)"


COMMIT = "a1" * 20


@pytest.fixture
def known(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make this server one that knows the public commit it runs."""
    monkeypatch.setattr(agent_source, "COMMIT", COMMIT)


@pytest.mark.parametrize(
    ("recorded", "manifest", "expected"),
    [
        (COMMIT, None, COMMIT),
        (None, {"oss_sha": COMMIT, "version": "1.2.3"}, COMMIT),
        ("b2" * 20, {"oss_sha": COMMIT}, "b2" * 20),
        ("", {"oss_sha": COMMIT}, ""),
        (None, None, ""),
        (None, {"version": "1.2.3"}, ""),
        (None, {"oss_sha": None}, ""),
        (None, [], ""),
        ("main", None, ""),
        (COMMIT[:12], None, ""),
        (f"{COMMIT}/../main", None, ""),
        (COMMIT + "\n", None, ""),
    ],
)
def test_only_a_full_commit_is_a_known_one(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    recorded: str | None,
    manifest: Any,
    expected: str,
) -> None:
    """A branch, a tag or a short form could name something else tomorrow."""
    monkeypatch.delenv(agent_source.VARIABLE, raising=False)
    if recorded is not None:
        monkeypatch.setenv(agent_source.VARIABLE, recorded)
    path = tmp_path / "EE-RELEASE.json"
    if manifest is not None:
        path.write_text(json.dumps(manifest))
    assert agent_source.load_commit(path) == expected


def test_the_image_records_its_commit_and_carries_no_source() -> None:
    """The name in the recipe is the one the server reads."""
    recipe = ROOT.parents[1] / "Dockerfile"
    if not recipe.exists():
        pytest.skip("Not a checkout of the public repository")
    text = recipe.read_text()
    name = agent_source.VARIABLE
    assert f'ARG {name}=""\nENV {name}=${name}\n' in text
    assert "preloop-source" not in text


def _runtime(desk: Desk) -> dict[str, str]:  # noqa: F811
    """Mint what the orchestrator gives the workspace of this conversation."""
    row = desk.row
    assert row
    env: dict[str, str] = service.runtime_environment(
        desk.rig.db,
        {
            "model_gateway_enabled": True,
            "account_id": str(row.account_id),
            "flow_id": str(row.flow_id),
            "execution_id": str(row.execution_id),
            "trigger_event_data": {
                "_conversation_id": str(row.id),
                "_conversation_owner_user_id": str(row.owner_user_id),
            },
        },
    )
    return env


def test_only_the_agents_workspace_is_told_the_commit(
    desk: Desk,  # noqa: F811
    known: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A server without a known commit names none, so nothing is downloaded."""
    desk.open("Hello there.")
    assert _runtime(desk)["PRELOOP_CONVERSATION_SOURCE"] == COMMIT
    monkeypatch.setattr(agent_source, "COMMIT", "")
    assert "PRELOOP_CONVERSATION_SOURCE" not in _runtime(desk)


def test_a_workspace_of_the_previous_release_gets_a_clean_no(
    desk: Desk,  # noqa: F811
    known: None,
) -> None:
    """During a rolling deploy it still asks this server for an archive."""
    row = desk.open("Hello there.")
    token = _runtime(desk)["PRELOOP_CONVERSATION_TOKEN"]
    answer = desk.rig.client.get(
        f"/api/v1/flow-conversations/{row.id}/source",
        headers={"Authorization": "Bearer " + token},
    )
    assert answer.status_code == 404


def test_the_instructions_follow_what_the_server_has(
    desk: Desk,  # noqa: F811
    known: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent without the source is not told to search it."""
    row = desk.open("Hello there.")
    flow = crud_flow.get(desk.rig.db, id=row.flow_id)
    policy = host_settings.get(desk.rig.db, desk.rig.user.account_id)
    assert flow and policy
    told = " ".join(flow.prompt_template.split())
    assert host_settings.SERVER_VERSION in told
    for rule in (
        "come first. Look in the source when they do not settle",
        "before you say that Preloop does not have a thing",
        '"It is on here" and "it is set up in your account" come only from',
        "What is not in it can still be in this edition",
        "names the file",
        "you open no pull request",
        "at the exact commit this server runs",
        "its documentation (docs) and its Helm chart (helm)",
        "say in one sentence that you cannot read the source here, and go on",
    ):
        assert rule in told
    assert "{{conversation.message}}" in told and "{{agent.source}}" not in told
    monkeypatch.setattr(agent_source, "COMMIT", "")
    host_settings.refresh(desk.rig.db, policy, flow)
    told = " ".join(flow.prompt_template.split())
    assert "Search it with grep" not in told
    assert "You cannot read Preloop's source here." in told
    assert "say so in one sentence and go on" in told
    assert "{{agent.source}}" not in flow.prompt_template


def test_the_opening_amount_covers_the_source(
    monkeypatch: pytest.MonkeyPatch, known: None
) -> None:
    """A turn never starts that its longer first request cannot pay for."""
    priced: list[int] = []

    def price(model: Any, payload: dict[str, Any], override: Any) -> int:
        priced.append(len(payload["instructions"]))
        return 0

    monkeypatch.setattr(budget, "maximum_agent_cost", price)
    budget.opening_agent_cost(None)
    monkeypatch.setattr(agent_source, "COMMIT", "")
    budget.opening_agent_cost(None)
    assert priced[0] - priced[1] == budget.AGENT_SOURCE_BYTES
    assert len(host_settings.SOURCE_INSTRUCTIONS) < budget.AGENT_SOURCE_BYTES


def _search(pattern: str) -> str:
    """Search the real source the way the file tool answers: file, line, text."""
    for path in sorted((ROOT / "services").glob("*.py")):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(pattern, line):
                name = path.relative_to(ROOT.parents[1]).as_posix()
                return f"{name}:\n  Line {number}: {line}\n{LIMITS}"
    return f"No files found\n{LIMITS}"


def _model(found: str, looked_up: dict[str, Any], key: str) -> str:
    """Answer as the instructions say, from these results and nothing else."""
    file = found.split(":", 1)[0]
    state = next(item for item in looked_up["capabilities"] if item["id"] == key)
    here = (
        "It is available here."
        if not state["in_the_way"]
        else "It is not available on this server now."
    )
    return f"Preloop has this. I looked in its source, in {file}. {here}"


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [False, True])
async def test_what_is_in_the_source_and_off_here_is_not_called_available(
    desk: Desk,  # noqa: F811
    known: None,
    monkeypatch: pytest.MonkeyPatch,
    on: bool,
) -> None:
    """The source says that it exists, the live setup whether it is on here."""
    key = "devices"
    feature = capabilities.capabilities()[key].needs.feature
    assert feature
    real = agent_setup.features
    monkeypatch.setattr(
        agent_setup, "features", lambda db, user: {**real(db, user), feature: on}
    )
    row = _open(desk, "Can I see the machines my agents run on?")
    # The same source either way: it cannot tell the two servers apart.
    found = _search(feature)
    assert found.startswith("backend/preloop/services/")
    looked_up = await desk.tool(LOOKUP, query="machines fleet laptops")
    said = _model(found, looked_up, key)
    # A model that claims more than the setup shows does not get it past here.
    verdict = await desk.tool(ASSESS, served="fully", scope="in", capabilities=[key])
    assert ("other_plan" in verdict["in_the_way"]) is not on
    db = desk.rig.db
    api.runtime_update(
        RuntimeTurnUpdate(turn=row.turns, answer=said, finished=True), row, db
    )
    snapshot = desk.events().json()
    card = snapshot["verdicts"][0]["card"]
    [message] = agent_answer.flow_conversation.messages(db, row.id, after=0, limit=1)
    # The file is named for whoever wants to check, and survives the last check.
    assert found.split(":", 1)[0] in message.answer
    assert ("not available on this server" in message.answer) is not on
    assert ("does not have" in " ".join(card["sentences"])) is not on
