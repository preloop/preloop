"""Account governor stage of the pre-check engine (#2542), over a fake reader."""
# ruff: noqa: F811 - the imported ``facts`` fixture is a test parameter

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from pydantic import ValidationError

from preloop.models.schemas.flow_governor import FlowGovernorPolicyDocument
from preloop.services import flow_precheck as engine
from preloop.services.flow_precheck import GovernorPolicy, PrecheckConfigError
from preloop.services.flow_precheck_reader import PrecheckError

from .test_flow_precheck_engine import (  # noqa: F401 - fixtures
    NOW,
    PRS,
    REPO,
    FakeReader,
    facts,
    green_branch,
    pr,
    red_branch,
    run,
)

pytestmark = pytest.mark.asyncio

BOT = "preloop[bot]"
MAIN_RED = {"id": "main_red", "type": "default_branch_ci", "state": "failing"}
BOT_CAP = {
    "id": "bot_pr_cap",
    "type": "open_pull_requests",
    "authors": {"include": [BOT]},
    "include_drafts": True,
    "min_count": 6,
}
OBEY = {"governor": "obey", "checks": []}


def policy(*rules: Dict[str, Any], revision: int = 4) -> GovernorPolicy:
    parsed = FlowGovernorPolicyDocument.model_validate(
        {"enabled": True, "rules": list(rules)}
    )
    return GovernorPolicy(rules=list(parsed.rules), revision=revision)


def bot_prs(count: int) -> List[Any]:
    # Approved, mergeable and green: a flow check would leave these out.
    return [
        pr(n, author=BOT, review_decision="APPROVED", checks_state="SUCCESS")
        for n in range(1, count + 1)
    ]


class TestPolicySchema:
    def test_defaults_are_empty_and_off(self) -> None:
        parsed = FlowGovernorPolicyDocument.model_validate({})
        assert parsed.enabled is False
        assert parsed.rules == []
        assert parsed.escalate_after_hours is None

    def test_rules_round_trip_as_stored(self) -> None:
        parsed = FlowGovernorPolicyDocument.model_validate(
            {"enabled": True, "escalate_after_hours": 6, "rules": [MAIN_RED, BOT_CAP]}
        )
        stored = parsed.rules_as_json()
        assert stored == [MAIN_RED, BOT_CAP]
        FlowGovernorPolicyDocument.model_validate({"rules": stored})

    @pytest.mark.parametrize(
        "document",
        [
            {"rules": [{"id": "x", "type": "failed_ci_runs"}]},
            {"rules": [{"id": "x", "type": "issues"}]},
            {"rules": [{**MAIN_RED, "repositories": [REPO]}]},
            {"rules": [{**BOT_CAP, "repositories": [REPO]}]},
            {"rules": [{**BOT_CAP, "needs_any": ["failing_checks"]}]},
            {"rules": [{**BOT_CAP, "idle_hours": 2}]},
            {"rules": [{**BOT_CAP, "exclude": {}}]},
            {"rules": [{**MAIN_RED, "skip_if_own_fix_open": True}]},
            {"rules": [MAIN_RED, MAIN_RED]},
            {"rules": [{**MAIN_RED, "id": f"r{i}"} for i in range(9)]},
            {"rules": [{**MAIN_RED, "typo": 1}]},
            {"escalate_after_hours": 0},
            {"hold_if": []},
        ],
    )
    def test_refused(self, document: Dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            FlowGovernorPolicyDocument.model_validate(document)


class TestGovernorStage:
    async def test_red_main_holds_and_reads_no_flow_check(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        reader = FakeReader(branch=red_branch(), prs=[pr(1)])
        outcome = await run({"governor": "obey", **PRS}, reader)
        assert outcome.action == "skip"
        assert outcome.reason == "held"
        assert outcome.document["decision"] == "skip"
        assert outcome.document["reason"] == "held"
        assert outcome.document["governor"] == {
            "held_by": "main_red",
            "rule_type": "default_branch_ci",
            "measured": "failing",
            "threshold": None,
            "repository": REPO,
            "policy_revision": 4,
        }
        assert outcome.summary.startswith("Held by main_red: ")
        # The hold short-circuits the flow's own checks.
        assert outcome.document["checks"] == {}
        assert [call["kind"] for call in reader.calls] == ["branch"]

    async def test_runs_on_the_next_tick_after_the_rule_clears(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        held = await run(OBEY, FakeReader(branch=red_branch()))
        assert held.reason == "held"
        cleared = await run(OBEY, FakeReader(branch=green_branch()))
        assert cleared.action == "run"
        assert cleared.document["governor"] == "obey"
        assert cleared.document["governor_rules"]["main_red"]["matched"] is False

    async def test_pass_continues_to_the_flow_checks(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        reader = FakeReader(branch=green_branch())
        outcome = await run({"governor": "obey", **PRS}, reader)
        assert outcome.action == "skip"
        assert outcome.reason == "nothing_to_do"
        assert [call["kind"] for call in reader.calls] == ["branch", "prs"]

    async def test_bot_cap_counts_every_open_bot_pull_request(self, facts) -> None:
        facts["policy"] = policy(BOT_CAP)
        prs = bot_prs(8) + [pr(100, author="jane-doe")]
        outcome = await run(OBEY, FakeReader(prs=prs))
        assert outcome.reason == "held"
        governor = outcome.document["governor"]
        assert governor["held_by"] == "bot_pr_cap"
        assert governor["measured"] == 8
        assert governor["threshold"] == 6
        assert outcome.summary == "Held by bot_pr_cap: 8 open pull requests, cap 6"

        under = await run(OBEY, FakeReader(prs=bot_prs(5)))
        assert under.action == "run"

    async def test_first_matching_rule_holds(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED, BOT_CAP)
        reader = FakeReader(branch=green_branch(), prs=bot_prs(6))
        outcome = await run(OBEY, reader)
        assert outcome.document["governor"]["held_by"] == "bot_pr_cap"
        assert set(outcome.document["governor_rules"]) == {"main_red", "bot_pr_cap"}

    async def test_max_skip_hours_never_overrides_a_hold(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        facts["last_real_run_at"] = NOW - timedelta(hours=300)
        outcome = await run(
            {"governor": "obey", "max_skip_hours": 24, **PRS},
            FakeReader(branch=red_branch()),
        )
        assert outcome.action == "skip"
        assert outcome.reason == "held"
        assert outcome.document["forced"] is False

    async def test_exempt_flow_never_loads_the_policy(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        reader = FakeReader(branch=red_branch(), prs=[pr(1)])
        outcome = await run(PRS, reader)
        assert outcome.action == "run"
        assert facts["policy_loads"] == 0
        assert [call["kind"] for call in reader.calls] == ["prs"]
        assert "governor_rules" not in outcome.document

    async def test_no_policy_issues_no_reads(self, facts) -> None:
        reader = FakeReader(branch=red_branch())
        outcome = await run(OBEY, reader)
        assert outcome.action == "run"
        assert facts["policy_loads"] == 1
        assert reader.calls == []

    async def test_event_triggers_are_never_held(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        reader = FakeReader(branch=red_branch(), prs=[pr(1)])
        outcome = await run(
            {"governor": "obey", "applies_to": ["event"], **PRS}, reader, kind="event"
        )
        assert outcome.action == "run"
        assert facts["policy_loads"] == 0

    async def test_manual_trigger_is_held_when_gated(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        gated = {**OBEY, "applies_to": ["schedule", "manual"]}
        outcome = await run(gated, FakeReader(branch=red_branch()), kind="manual")
        assert outcome.reason == "held"
        # Not listed in applies_to: the pre-check, and so the governor, is off.
        assert await run(OBEY, FakeReader(branch=red_branch()), kind="manual") is None

    async def test_read_error_fails_by_default(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        reader = FakeReader(error=PrecheckError("server_error", "GitHub returned 502"))
        outcome = await run(OBEY, reader)
        assert outcome.action == "fail"
        assert outcome.failure_category == "precheck_failed"
        assert outcome.document["precheck_error"] == {
            "check": "main_red",
            "cause": "server_error",
        }

    async def test_read_error_with_on_error_run_starts(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        reader = FakeReader(error=PrecheckError("server_error", "GitHub returned 502"))
        outcome = await run({**OBEY, "on_error": "run"}, reader)
        assert outcome.action == "run"
        assert outcome.document["precheck_error"]["check"] == "main_red"

    async def test_invalid_stored_policy_is_a_config_failure(
        self, facts, monkeypatch
    ) -> None:
        def broken(db: Any, account_id: Any) -> Any:
            raise PrecheckConfigError("stored flow governor policy is not valid: x")

        monkeypatch.setattr(engine, "_load_governor_policy", broken)
        outcome = await run(OBEY, FakeReader())
        assert outcome.action == "fail"
        assert outcome.failure_category == "flow_config"


class TestLoadPolicy:
    """``_load_governor_policy`` over a patched CRUD read."""

    @staticmethod
    def _patch(monkeypatch: pytest.MonkeyPatch, row: Any) -> None:
        from preloop.models.crud import crud_flow_governor_policy

        monkeypatch.setattr(
            crud_flow_governor_policy,
            "get_for_account",
            lambda db, *, account_id: row,
        )

    async def test_absent_disabled_or_empty_is_none(self, monkeypatch) -> None:
        load = engine._load_governor_policy
        for row in (
            None,
            SimpleNamespace(enabled=False, rules=[MAIN_RED], revision=2),
            SimpleNamespace(enabled=True, rules=[], revision=2),
        ):
            self._patch(monkeypatch, row)
            assert load(None, "account-1") is None  # type: ignore[arg-type]
        assert load(None, None) is None  # type: ignore[arg-type]

    async def test_enabled_rules_are_parsed(self, monkeypatch) -> None:
        self._patch(
            monkeypatch,
            SimpleNamespace(enabled=True, rules=[MAIN_RED, BOT_CAP], revision=7),
        )
        loaded = engine._load_governor_policy(None, "account-1")  # type: ignore[arg-type]
        assert loaded is not None
        assert [rule.id for rule in loaded.rules] == ["main_red", "bot_pr_cap"]
        assert loaded.revision == 7

    async def test_invalid_stored_rules_raise(self, monkeypatch) -> None:
        self._patch(
            monkeypatch,
            SimpleNamespace(
                enabled=True, rules=[{"id": "x", "type": "issues"}], revision=1
            ),
        )
        with pytest.raises(PrecheckConfigError):
            engine._load_governor_policy(None, "account-1")  # type: ignore[arg-type]
