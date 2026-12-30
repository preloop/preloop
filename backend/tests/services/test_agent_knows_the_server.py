"""What this server has is a fact: on, switched off, or really missing.

Same rig as ``test_agent_guiding.py``. The test is the model, and it makes
the mistakes a real one made. No model, provider or GitHub is reached.
"""

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastmcp.exceptions import ToolError
from preloop.api.endpoints.policies import create_model_io_rule, remove_model_io_rule
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import agent_guide as store
from preloop.models.crud import crud_account
from preloop.models.crud import flow_conversation as threads
from preloop.services import (
    agent_answer,
    agent_guide,
    agent_openers,
    agent_setup,
    agent_verdict,
    capabilities,
    public_issues,
    server_switches,
)
from preloop.services.audit import get_audit_service
from preloop.services.contribution_publisher import REPOSITORY
from preloop.services.instance_service import HOSTED_ENV
from preloop.services.policy.schema import ModelIORule
from preloop.services.server_switches import SWITCHES

from .agent_acting_support import Desk, desk  # noqa: F401
from .test_agent_guiding import ASSESS, GUIDE, LOOKUP, _guide, _issues, _open, _step

QUESTION = (
    "I want a private model to guard requests for safety before sending them "
    "to public models"
)
FLAG = "PRELOOP_CLASSIFIER_DETECTOR"
PART = "own-model-guard"
TITLE = "Let your own model judge requests first"


@pytest.fixture(autouse=True)
def _server(monkeypatch: pytest.MonkeyPatch) -> None:
    """A self-hosted server with records, a public list and the classifier on."""
    monkeypatch.setattr(get_audit_service(), "enabled", True)
    monkeypatch.setenv(public_issues.SWITCH, "true")
    monkeypatch.setenv(FLAG, "true")
    monkeypatch.delenv(HOSTED_ENV, raising=False)
    monkeypatch.setattr(public_issues, "_reported", set())


async def _mistaken(desk: Desk) -> dict[str, Any]:  # noqa: F811
    """Answer the question the way the model did that called it missing."""
    await desk.tool(LOOKUP, query="private model guard requests safety")
    await desk.tool(LOOKUP, query="sensitive data before public models")
    claim = {
        "served": "partly",
        "scope": "in",
        "capabilities": ["content-policies"],
        "missing": "private model",
    }
    with pytest.raises(ToolError, match=PART):
        await desk.tool(ASSESS, **claim)
    found = {key for e in desk.usage()["lookups"] for key in e["answer_for"]}
    # It insists that what it was shown is something else.
    ruled_out = sorted(found - {"content-policies"})
    return dict(await desk.tool(ASSESS, **claim, ruled_out=ruled_out))


def _card(desk: Desk) -> dict[str, Any]:  # noqa: F811
    """Read the only card of the conversation."""
    (shown,) = desk.events().json()["verdicts"]
    return dict(shown["card"])


# -- The question that was answered wrongly ---------------------------------


@pytest.mark.asyncio
async def test_a_feature_that_is_on_is_never_called_missing(
    desk: Desk,  # noqa: F811
) -> None:
    """One card says that Preloop can do it, and where to start."""
    _open(desk, QUESTION)
    found = await desk.tool(LOOKUP, query=QUESTION)
    assert [item["id"] for item in found["capabilities"]] == [PART]
    result = await _mistaken(desk)
    assert result["served"] == "fully" and result["may_propose_issue"] is False
    assert [item["id"] for item in result["serves_the_missing_part"]] == [PART]
    card = _card(desk)
    assert card["served"] == "fully"
    assert card["headline"] == "Preloop can do this"
    assert card["sentences"] == [
        f"Covered by: {TITLE} and Check what is sent to models.",
        "It is not set up in this account yet.",
    ]
    assert card["actions"][0]["destination"] == "draft.classifier.add"
    assert card["issues"] == [] and card["can_propose"] is False
    assert "could not find" not in json.dumps(card)
    # Nothing it read or wrote talks about a switch that is on.
    assert FLAG not in desk.seen() and FLAG.replace("_", "") not in desk.seen()
    assert "switched off" not in json.dumps(card)


@pytest.mark.asyncio
async def test_a_feature_that_is_off_names_the_switch_to_its_operator(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Built and switched off is no gap: one card, with who can change it."""
    monkeypatch.delenv(FLAG)
    _open(desk, QUESTION)
    result = await _mistaken(desk)
    assert result["in_the_way"] == ["switched_off"]
    card = _card(desk)
    assert card["headline"] == "Preloop does this"
    assert (
        f"“{TITLE}” is part of Preloop and switched off on this server. The "
        f"operator can turn it on with {FLAG}=true." in card["sentences"]
    )
    assert "draft.classifier.add" not in {a["destination"] for a in card["actions"]}
    assert card["can_propose"] is False and card["open_tracker"] is False
    # The operator turned it on: the stored card says nothing about it any more.
    monkeypatch.setenv(FLAG, "true")
    assert FLAG not in json.dumps(_card(desk))


@pytest.mark.asyncio
async def test_preloop_cloud_names_no_setting(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody who reads it could change one."""
    monkeypatch.delenv(FLAG)
    monkeypatch.setenv(HOSTED_ENV, "true")
    _open(desk, QUESTION)
    await _mistaken(desk)
    card = _card(desk)
    assert (
        f"“{TITLE}” is part of Preloop but not available on this server."
        in card["sentences"]
    )
    for text in (json.dumps(card), desk.seen()):
        assert not server_switches.named(text)


@pytest.mark.asyncio
async def test_a_missing_goal_needs_an_answer_for_what_was_found(
    desk: Desk,  # noqa: F811
) -> None:
    """Not found is refused as well while a finding was passed over."""
    _open(desk, QUESTION)
    await desk.tool(LOOKUP, query="private model guard requests")
    await desk.tool(LOOKUP, query="screen prompts for safety")
    with pytest.raises(ToolError, match=PART):
        await desk.tool(ASSESS, served="not_found", scope="in")


@pytest.mark.asyncio
async def test_documentation_alone_also_finds_a_part(
    desk: Desk,  # noqa: F811
) -> None:
    """A page describes a feature whose name shares no word with the search."""
    _open(desk, "Do segments and verdicts exist?")
    found = await desk.tool(LOOKUP, query="segment verdict cached threshold")
    listed = found.get("described_in_documentation", []) + found["capabilities"]
    assert PART in {item["id"] for item in listed}
    assert PART in found["use_or_rule_out"]


@pytest.mark.asyncio
async def test_a_page_named_like_the_missing_part_has_to_be_read(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Documentation and operations count as findings too."""
    _open(desk, "Set budgets and give me zebra stripes")
    await desk.tool(LOOKUP, query="budget")
    await desk.tool(LOOKUP, query="telephone audio archive")
    claim: dict[str, Any] = {
        "served": "partly",
        "scope": "in",
        "capabilities": ["budgets"],
        "missing": "zebra stripes",
    }
    found = {k for e in desk.usage()["lookups"] for k in e["answer_for"]}
    claim["ruled_out"] = sorted(found - {"budgets"})
    monkeypatch.setattr(capabilities, "named_pages", lambda _: ["guide/appearance"])
    with pytest.raises(ToolError, match="guide/appearance"):
        await desk.tool(ASSESS, **claim)
    claim["ruled_out"].append("guide/appearance")
    assert (await desk.tool(ASSESS, **claim))["served"] == "partly"


@pytest.mark.asyncio
@pytest.mark.parametrize("served", ["not_found", "partly"])
@pytest.mark.parametrize("source", ["documentation", "operations"])
async def test_a_page_or_operation_that_matched_has_to_be_answered_for(
    desk: Desk,  # noqa: F811
    served: str,
    source: str,
) -> None:
    """What a search returned counts, also where it belongs to no part."""
    _open(desk, "Set budgets and rotate database passwords")
    if source == "documentation":
        key, query = "operations/database-credentials", "rotate database passwords"
        assert not capabilities.documented_parts([key])
    else:
        found = await desk.tool(LOOKUP, query="flow", **{"in": ["operations"]})
        key, query = found["operations"][0]["id"], found["operations"][0]["title"]
    found = await desk.tool(LOOKUP, query=query)
    assert key in found["use_or_rule_out"]
    await desk.tool(LOOKUP, query="telephone audio archive")
    lookups = desk.usage()["lookups"]
    others = {
        k for e in lookups for k in (*e["blocked"], *e["limits"], *e["answer_for"])
    } - {key, "budgets"}
    claim: dict[str, Any] = {"served": served, "scope": "in"}
    if served == "partly":
        claim |= {"capabilities": ["budgets"], "missing": "passwords"}
    else:
        others |= {"budgets"}
    with pytest.raises(ToolError, match=f"ruled_out: {key}\\."):
        await desk.tool(ASSESS, **claim, ruled_out=sorted(others))
    result = await desk.tool(ASSESS, **claim, ruled_out=sorted({*others, key}))
    assert result["served"] == served


# -- Next steps -------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_steps_open_the_classifier_and_then_the_rule(
    desk: Desk,  # noqa: F811
) -> None:
    """Both forms open, and each is done when the server recorded it."""
    _open(desk, QUESTION)
    await desk.tool(
        GUIDE,
        steps=[
            _step("draft.classifier.add", "Name it and pick your model."),
            _step("draft.rule.model", "Choose what happens to a flagged request."),
        ],
    )
    from .test_agent_guiding import _record

    _record(desk, "policy", "settings", action="applied")
    guide = _guide(desk)
    assert guide and guide["steps"][0]["line"] == "Detector settings saved: settings"
    assert guide["steps"][1]["state"] == "open"
    db, user = desk.rig.db, desk.rig.user
    account = crud_account.get(db, id=user.account_id)
    rule = ModelIORule.model_validate(
        {
            "id": "guard",
            "target": "model.request",
            "conditions": [{"expression": "pii.found == true", "action": "deny"}],
        }
    )
    create_model_io_rule(rule=rule, account=account, current_user=user, db=db)
    guide = _guide(desk)
    assert guide and guide["steps"][1]["line"] == "Rule saved: guard"
    remove_model_io_rule(rule_id="guard", account=account, current_user=user, db=db)
    rows = db.query(models.AuditLog).filter_by(account_id=user.account_id).all()
    changes = [
        (row.details or {}).get("action") or (row.details or {}).get("verb")
        for row in rows
        if (row.details or {}).get("config_type") == "model_io_rule"
    ]
    assert len(changes) == 2


def test_every_guided_form_has_a_record_that_finishes_it() -> None:
    """A step without one would stay open for ever."""
    from preloop.services.console_destinations import registry

    done = {spec.done for spec in registry().values() if spec.done}
    assert done <= set(agent_guide.EVENTS)


# -- Server switches --------------------------------------------------------


def test_every_switch_belongs_to_something_the_catalogue_names() -> None:
    """A switch nobody can meet in the catalogue would never be mentioned."""
    from preloop.services.console_destinations import registry

    used = {item.switch for item in capabilities.capabilities().values()}
    used |= {spec.feature for spec in registry().values()}
    assert set(SWITCHES) <= used


@pytest.mark.parametrize("key", sorted(SWITCHES))
def test_a_switch_reads_the_state_of_the_feature(
    key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each entry follows the setting the feature itself follows."""
    fields = {
        "ticket_readiness": "ticket_readiness_enabled",
        "desktop_views": "desktop_views_enabled",
        "webhook_delivery": "webhook_delivery_enabled",
        "session_search": "session_search_index_enabled",
        "session_embedding": "session_embedding_enabled",
        "content_capture": "model_gateway_capture_content",
        "retention_purge": "retention_purge_enabled",
        "audit_chain": "audit_chain_enabled",
        "copilot_usage": "copilot_usage_sync_enabled",
        "anthropic_usage": "anthropic_usage_sync_enabled",
        "model_catalog_sync": "model_catalog_sync_scheduled_enabled",
    }
    switch = SWITCHES[key]
    monkeypatch.setattr(settings, "disable_rbac", False)
    for on in (True, False):
        if key in fields:
            monkeypatch.setattr(settings, fields[key], on)
        elif key in {"otlp", "vault"}:
            group = settings.otlp if key == "otlp" else settings.vault_kv_v2
            monkeypatch.setattr(group, "enabled", on)
        else:
            other = "false" if switch.value == "true" else "true"
            monkeypatch.setenv(switch.setting, switch.value if on else other)
        assert server_switches.states()[key] is on


@pytest.mark.parametrize("hosted", [False, True])
def test_every_feature_that_is_off_says_so(
    hosted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off is its own reason, and never "not set up" or "another plan"."""
    monkeypatch.setenv(HOSTED_ENV, "true" if hosted else "")
    setup = agent_setup.Setup(
        allowed=lambda _: True,
        features={"rbac": True, "chat_connections": True},
        counts={name: 0 for name in agent_setup.FACTS},
        plans=hosted,
        switches=dict.fromkeys(SWITCHES, False),
    )
    named = [i for i in capabilities.capabilities().values() if i.switch]
    assert len(named) >= 20
    for item in named:
        assert setup.reasons(item) == ("switched_off",), item.id
        said = setup.switched_off(item) or ""
        assert item.title in said
        assert (SWITCHES[str(item.switch)].setting in said) is not hosted
    # The Rules page can be hidden. The rules themselves keep working.
    rules = setup.switched_off(capabilities.capabilities()["rules"]) or ""
    assert rules.startswith("The Rules page is part of Preloop")


@pytest.mark.asyncio
async def test_the_first_message_says_what_is_switched_off(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent knows it before any lookup, without a setting name."""

    def facts() -> str:
        found = agent_openers.read(desk.rig.db, desk.rig.user)
        return "\n".join(agent_openers.lines(found))

    assert TITLE not in facts()
    monkeypatch.delenv(FLAG)
    text = facts()
    assert "switched off on this server" in text and TITLE in text
    assert not server_switches.named(text)


@pytest.mark.parametrize("hosted", [False, True])
def test_an_answer_names_a_setting_only_where_the_reader_runs_the_server(
    hosted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same rule as on the card, for what the model wrote itself."""
    monkeypatch.setenv(HOSTED_ENV, "true" if hosted else "")
    help_ = f"The operator sets {FLAG}=true."
    said = f"Preloop does this with a classifier. {help_}"
    read, dropped = agent_answer.plain(said, QUESTION)
    assert (help_ in read, dropped) == (not hosted, int(hosted))
    assert read.startswith("Preloop does this with a classifier.")
    # However it is spelled.
    lower = agent_answer.plain(said.replace(FLAG, FLAG.lower()), QUESTION)
    assert (FLAG.lower() in lower[0]) is not hosted
    # A word the person used themselves may be answered with.
    assert agent_answer.plain(said, f"What is {FLAG}?") == (said, 0)


# -- A stored pair of an earlier release ------------------------------------


def _entry(**more: Any) -> dict[str, Any]:
    """A verdict as an earlier release stored it."""
    return {
        "id": "00000000-0000-0000-0000-000000000001",
        "served": "partly",
        "scope": "in",
        "about": "goal",
        "reasons": ["not_built"],
        "capabilities": ["reports"],
        "documentation": [],
        "limit": None,
        "checked": [],
        "version": "1.1.0",
        "latest": None,
        "issues_searched": False,
        "issues": [],
        **more,
    }


@pytest.mark.asyncio
async def test_an_old_pair_of_cards_reads_as_one(desk: Desk) -> None:  # noqa: F811
    """A conversation from before the change does not contradict itself."""
    row = _open(desk, "Send a report and phone me.")
    _issues(desk, "Phone reports")
    gap = _entry(
        about="gap",
        served="not_found",
        capabilities=[],
        issues_searched=True,
        issues=[{"number": 101, "title": "Phone reports"}],
    )
    for entry in (_entry(), gap):
        threads.record_turn_entry(
            desk.rig.db, row.id, row.turns, agent_verdict.VERDICTS, entry, keep=2
        )
    card = _card(desk)
    assert card["served"] == "partly" and card["can_propose"] is True
    assert "I could not find one part of it." in card["sentences"]
    assert [issue["number"] for issue in card["issues"]] == [101]
    # A part that was found after all leaves nothing missing.
    whole = agent_verdict.settled([_entry(), _entry(about="gap", served="fully")])
    assert whole and whole["served"] == "fully"


# -- No list of public issues -----------------------------------------------


@pytest.mark.asyncio
async def test_without_the_list_the_card_says_what_to_do_and_the_log_why(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The person has a way on, and the operator reads the fault once."""
    _open(desk, "Can Preloop fold my laundry?")
    await desk.tool(LOOKUP, query="fold laundry")
    await desk.tool(LOOKUP, query="ironing clothes")
    found = {
        key
        for e in desk.usage()["lookups"]
        for key in (*e["blocked"], *e["limits"], *e["answer_for"])
    }
    with caplog.at_level(logging.ERROR):
        for _ in range(2):
            await desk.tool(
                ASSESS, served="not_found", scope="in", ruled_out=sorted(found)
            )
    faults = [r for r in caplog.records if "no list of public issues" in r.message]
    assert len(faults) == 1 and "no copy was stored yet" in faults[0].message
    card = _card(desk)
    text = " ".join(card["sentences"])
    assert "Describe here what you need" in text and "yourself" in text
    assert card["open_tracker"] is True and card["can_propose"] is False
    # Switched off on purpose is no fault.
    monkeypatch.setattr(public_issues, "_reported", set())
    monkeypatch.setenv(public_issues.SWITCH, "false")
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        public_issues.report_missing()
    assert not caplog.records
    assert _card(desk)["open_tracker"] is True


@pytest.mark.asyncio
async def test_a_refresh_that_leaves_nothing_reports_its_reason(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed read counts only while there is no earlier copy."""

    async def local(operation: Callable[[Any], Any]) -> Any:
        return operation(desk.rig.db)

    monkeypatch.setattr(public_issues, "run_db_async", local)
    broken = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(503))
    )
    with caplog.at_level(logging.ERROR):
        for _ in range(2):
            assert await public_issues.refresh(broken) is None
    (fault,) = caplog.records
    assert "failed with HTTPStatusError" in fault.message
    caplog.clear()
    monkeypatch.setattr(public_issues, "_reported", set())
    store.store_public_issues(
        desk.rig.db, REPOSITORY, [{"number": 1, "title": "One"}], datetime.now(UTC)
    )
    with caplog.at_level(logging.ERROR):
        assert await public_issues.refresh(broken) is None
    assert not caplog.records


@pytest.mark.asyncio
async def test_a_worker_without_the_agent_setting_reports_it(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The API has the agent on, the process that fills the list does not."""
    _open(desk, QUESTION)
    monkeypatch.setenv("PRELOOP_AGENT", "false")
    with caplog.at_level(logging.ERROR):
        public_issues.report_unscheduled(desk.rig.db)
        public_issues.report_unscheduled(desk.rig.db)
    (fault,) = [r for r in caplog.records if "public issues" in r.message]
    assert "switched off in this process, but accounts use the agent" in fault.message
