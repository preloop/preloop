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
from preloop.services.flow_precheck_reader import PrecheckError, QueuedRun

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
CI_BACKLOG = {
    "id": "ci_backlog",
    "type": "ci_queue",
    "max_queued": 20,
    "max_oldest_minutes": 30,
}


def queued(count: int, *, oldest_minutes: int = 5, workflow: str = "tests") -> List:
    """``count`` queued runs, the oldest waiting ``oldest_minutes``."""
    return [
        QueuedRun(
            repository=REPO,
            id=n,
            url=f"https://github.example.com/{REPO}/actions/runs/{n}",
            workflow=workflow,
            branch="main",
            created_at=NOW - timedelta(minutes=oldest_minutes - n + 1),
        )
        for n in range(1, count + 1)
    ]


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
        # Decision 3 of #2542: six hours unless the policy turns it off.
        assert parsed.escalate_after_hours == 6
        assert (
            FlowGovernorPolicyDocument.model_validate(
                {"escalate_after_hours": None}
            ).escalate_after_hours
            is None
        )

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


class TestCiQueue:
    """The ``ci_queue`` check (#2542), as a flow check and as a rule."""

    def test_needs_a_threshold_and_refuses_min_count(self) -> None:
        from preloop.models.schemas.flow_precheck import FlowPrecheck

        with pytest.raises(ValidationError, match="max_queued or max_oldest"):
            FlowPrecheck.model_validate({"checks": [{"id": "q", "type": "ci_queue"}]})
        with pytest.raises(ValidationError, match="min_count"):
            FlowPrecheck.model_validate(
                {
                    "checks": [
                        {"id": "q", "type": "ci_queue", "max_queued": 3, "min_count": 2}
                    ]
                }
            )

    def test_is_an_allowed_rule_without_repositories(self) -> None:
        FlowGovernorPolicyDocument.model_validate({"rules": [CI_BACKLOG]})
        with pytest.raises(ValidationError, match="repositories"):
            FlowGovernorPolicyDocument.model_validate(
                {"rules": [{**CI_BACKLOG, "repositories": [REPO]}]}
            )

    async def test_count_threshold_holds(self, facts) -> None:
        facts["policy"] = policy(CI_BACKLOG)
        outcome = await run(OBEY, FakeReader(queued=queued(20)))
        assert outcome.reason == engine.SKIP_HELD
        hold = outcome.document["governor"]
        assert (hold["rule_type"], hold["measured"], hold["threshold"]) == (
            "ci_queue",
            20,
            20,
        )
        assert outcome.summary.startswith("Held by ci_backlog: 20 queued CI runs")

    async def test_age_threshold_holds(self, facts) -> None:
        facts["policy"] = policy(CI_BACKLOG)
        outcome = await run(OBEY, FakeReader(queued=queued(2, oldest_minutes=45)))
        hold = outcome.document["governor"]
        assert (hold["measured"], hold["threshold"]) == (45, 30)

    async def test_below_both_thresholds_passes(self, facts) -> None:
        facts["policy"] = policy(CI_BACKLOG)
        outcome = await run(OBEY, FakeReader(queued=queued(19, oldest_minutes=29)))
        assert outcome.action == "run"
        assert outcome.document["governor_rules"]["ci_backlog"]["count"] == 19

    async def test_workflow_filter_and_truncation(self, facts) -> None:
        check = {
            "id": "q",
            "type": "ci_queue",
            "max_queued": 2,
            "workflows": ["Lint"],
            "max_items": 1,
        }
        runs = queued(3) + queued(5, workflow="lint")
        outcome = await run({"checks": [check]}, FakeReader(queued=runs))
        entry = outcome.document["checks"]["q"]
        assert entry["count"] == 5
        assert entry["matched"] is True
        assert entry["truncated"] is True
        assert len(entry["items"]) == 1
        assert entry["items"][0]["url"].startswith("https://github.example.com/")

    async def test_runs_not_read_count_without_a_workflow_filter(self, facts) -> None:
        """A long queue: the tracker's total counts, the oldest run is exact."""
        reader = FakeReader(queued=queued(3, oldest_minutes=10), queued_truncated=True)
        reader.queued_total = 900
        facts["policy"] = policy(CI_BACKLOG)
        outcome = await run(OBEY, reader)
        hold = outcome.document["governor"]
        assert (hold["measured"], hold["threshold"]) == (900, 20)

    async def test_a_filtered_truncated_read_is_best_effort(self, facts) -> None:
        """Documented limit: a skipped page may hide the oldest matching run.

        The read is marked truncated and nothing is invented: only the runs
        read count, for the count and for the age.
        """
        runs = queued(2, oldest_minutes=10, workflow="lint")
        reader = FakeReader(queued=runs, queued_truncated=True)
        reader.queued_total = 900
        check = {
            "id": "q",
            "type": "ci_queue",
            "max_queued": 20,
            "max_oldest_minutes": 30,
            "workflows": ["lint"],
        }
        outcome = await run({"checks": [check]}, reader)
        entry = outcome.document["checks"]["q"]
        assert (entry["count"], entry["matched"], entry["truncated"]) == (
            2,
            False,
            True,
        )

    async def test_empty_queue_does_not_match(self, facts) -> None:
        check = {"id": "q", "type": "ci_queue", "max_oldest_minutes": 1}
        outcome = await run({"checks": [check]}, FakeReader())
        assert outcome.action == "skip"
        assert outcome.document["checks"]["q"]["summary"] == "No queued CI runs"


class TestDryRunOverrides:
    """``governor_policy`` and ``governor_only`` for ``/flow-governor/evaluate``."""

    async def _evaluate(self, reader: FakeReader, **kwargs: Any) -> Any:
        from .test_flow_precheck_engine import flow_with

        async def factory(tracker: Any, budget: Any) -> FakeReader:
            return reader

        return await engine.evaluate_precheck(
            None,  # type: ignore[arg-type]
            flow_with({**OBEY, "checks": [{"id": "x", "type": "issues"}]}),
            {"payload": {}},
            trigger_kind="dry_run",
            reader_factory=factory,
            now=NOW,
            **kwargs,
        )

    async def test_a_draft_replaces_the_stored_policy(self, facts) -> None:
        draft = FlowGovernorPolicyDocument.model_validate(
            {"enabled": True, "rules": [MAIN_RED]}
        )
        outcome = await self._evaluate(
            FakeReader(branch=red_branch()), governor_policy=draft
        )
        assert outcome.reason == engine.SKIP_HELD
        assert outcome.document["governor"]["policy_revision"] == 0
        assert facts["policy_loads"] == 0

    async def test_governor_only_reads_no_flow_check(self, facts) -> None:
        facts["policy"] = policy(MAIN_RED)
        reader = FakeReader(branch=green_branch())
        outcome = await self._evaluate(reader, governor_only=True)
        assert outcome.action == "run"
        assert [call["kind"] for call in reader.calls] == ["branch"]
