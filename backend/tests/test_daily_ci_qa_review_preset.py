"""Daily CI and QA review preset (023).

Pins what the preset promises: one server-side collector call instead of
agent-side CI paging, a failure ledger across runs, the knobs (value bar,
pull request cap, protected branches, critical-path jobs, budget,
report-only mode for the first two weeks, repositories), an early stop
when nothing changed, publication left to the platform, and the guardrails
against greening tests by skipping them, raising timeouts, or loading
shared environments. Deterministic: parses the shipped YAML, no agent, no
network.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from preloop.models import schemas

PRESET_PATH = (
    Path(__file__).resolve().parents[1] / "presets" / "023-daily-ci-qa-review.yaml"
)


@pytest.fixture(scope="module")
def preset() -> dict[str, Any]:
    """Load the shipped preset YAML.

    Returns:
        The parsed preset mapping.
    """
    return yaml.safe_load(PRESET_PATH.read_text())


@pytest.fixture(scope="module")
def prompt(preset: dict[str, Any]) -> str:
    """Return the prompt with whitespace collapsed for phrase matching.

    Args:
        preset: The parsed preset mapping.

    Returns:
        The normalized prompt text.
    """
    return " ".join(preset["prompt_template"].split())


def test_preset_validates_as_a_flow(preset: dict[str, Any]) -> None:
    """The preset is a valid FlowCreate payload, disabled until cloned."""
    data = {k: v for k, v in preset.items() if k not in {"slug"}}
    flow = schemas.FlowCreate(**data)
    assert flow.is_enabled is False
    assert flow.agent_type == "codex"


KNOBS = {
    "ci_repositories": [],
    "ci_window_hours": 24,
    "critical_path_jobs": [],
    "protected_branches": [],
    "report_only": "auto",
    "report_only_days": 14,
    "value_threshold_dev_minutes_per_week": 60,
    "value_threshold_runner_minutes_per_week": 60,
    "max_open_pull_requests": 2,
    "focus": "",
    "job_duration_warn_minutes": 5,
    "job_duration_fail_minutes": 10,
    "red_branch_min_failing_commits": 2,
    "flaky_min_occurrences": 2,
    "queue_p95_budget_minutes": 10,
    "max_new_issues_per_run": 3,
}


def test_schedule_payload_carries_the_knobs(preset: dict[str, Any]) -> None:
    """Every knob is in the payload with a generic default."""
    schedule = preset["schedule_config"]
    assert preset["trigger_event_types"] == ["schedule"]
    assert (schedule["type"], schedule["every"], schedule["unit"]) == (
        "interval",
        1,
        "hours",
    )
    assert schedule["payload"] == KNOBS


def test_prompt_reads_every_knob(prompt: str) -> None:
    """The knobs only reach the agent through the payload placeholder."""
    assert "{{trigger_event.payload}}" in prompt
    for knob in KNOBS:
        assert knob in prompt, knob
    assert "precheck" in prompt


def test_each_run_is_capped_in_spend_and_time(preset: dict[str, Any]) -> None:
    """The budget and wall-clock caps are part of the preset, not the prompt."""
    assert 0 < preset["agent_config"]["limits"]["max_usd"] <= 25
    assert 0 < preset["agent_config"]["limits"]["max_total_tokens"] <= 5_000_000
    assert 600 <= preset["timeout_seconds"] <= 7200


def test_tools_are_the_collector_state_and_issue_tools(
    preset: dict[str, Any],
) -> None:
    """CI is read by the collector; breaches act through issue tools only.

    The platform opens the one pull request, so no pull request write tool
    is granted.
    """
    from preloop.api.endpoints.tools import BUILTIN_TOOLS

    tools = {tool["name"] for tool in preset["allowed_mcp_tools"]}
    assert tools == {
        "list_flow_executions",
        "ci_health_report",
        "get_flow_state",
        "put_flow_state",
        "search_issues",
        "get_issue",
        "get_pull_request",
        "create_issue",
        "add_comment",
        "update_issue",
    }
    assert tools <= {tool["name"] for tool in BUILTIN_TOOLS}
    assert not tools & {"create_pull_request", "update_pull_request"}
    clone = preset["git_clone_config"]
    assert clone["create_pull_request"] is True
    assert clone["publication_mode"] == "legacy"


def test_publication_mode_is_runnable_without_a_profile(
    preset: dict[str, Any],
) -> None:
    """Isolated publication needs a trusted gate profile and pinned image.

    The preset is generic, so it cannot ship a repository's profile; it must
    therefore not ask for isolated publication, which would refuse every run
    before the agent starts.
    """
    from preloop.services.verification import (
        pinned_verification_image,
        resolve_verification_policy,
    )

    clone = preset["git_clone_config"]
    policy = resolve_verification_policy(clone)
    image = (clone.get("verification") or {}).get("image", "")
    isolated_ready = (
        policy.mode == "gate"
        and policy.profile is not None
        and pinned_verification_image(image) is not None
    )
    assert clone["publication_mode"] != "isolated" or isolated_ready


def test_agent_never_reads_ci_with_a_token(prompt: str) -> None:
    """The collector holds the credential; the prompt names no token."""
    from preloop.utils.git_credentials import git_token_env_var

    assert git_token_env_var(0) not in prompt
    assert "GITHUB_TOKEN" not in prompt
    assert "ci_health_report is the only CI reader" in prompt
    assert prompt.index("Call ci_health_report first") < prompt.index(
        "## 3. Check the budgets"
    )


def test_published_body_comes_from_the_result(prompt: str) -> None:
    """The PR body with the numbers is the agent's result metadata."""
    from preloop.utils.pr_metadata import read_result_metadata

    assert 'pull_request {"title", "body"}' in prompt
    raw = b'{"pull_request": {"title": "t", "body": "before 3/20 after 0/20"}}'
    _, body, _ = read_result_metadata(raw)
    assert body == "before 3/20 after 0/20"


def test_result_feeds_the_value_summary(prompt: str) -> None:
    """The fields the ledger and the weekly summary read are instructed."""
    for field in (
        "estimated_runner_minutes_saved_per_week",
        "estimated_dev_minutes_saved_per_week",
        "change.signatures",
        "early_stop",
    ):
        assert field in prompt, field
    # The collector reads exactly these keys from an execution result.
    from preloop.services.ci_health.tool import published_pull_requests

    published = published_pull_requests(
        [
            {
                "id": "e1",
                "end_time": None,
                "start_time": None,
                "result": {
                    "pr_url": "https://github.com/example-org/app/pull/1",
                    "change": {
                        "estimated_runner_minutes_saved_per_week": 30,
                        "signatures": ["abc"],
                    },
                },
            }
        ]
    )
    assert published[0]["estimated_minutes_saved_per_week"] == 30
    assert published[0]["signatures"] == ["abc"]


@pytest.mark.parametrize(
    "phrase",
    [
        "Never push to, rebase or otherwise touch an existing pull request",
        "approved and mergeable",
        "skipping it, marking it xfail",
        "raising a timeout",
        "no load against staging or production",
        "drop any candidate an open item already covers",
        "Measure before and after",
        "pre-commit run --files",
        "PRELOOP_DISABLE_TELEMETRY=true",
        "Playwright",
        "If changed_since_last_run is false, partial is false, unavailable is empty",
        "If mode.report_only is true: change nothing",
        "max_open_pull_requests open pull requests",
        "If no candidate clears the value bar: change nothing",
        'Do not mark a signature "fixed" yourself',
    ],
)
def test_prompt_states_the_guardrails(prompt: str, phrase: str) -> None:
    """Each guardrail and decision rule is spelled out to the agent."""
    assert phrase in prompt


def test_prompt_defines_the_report_and_result(prompt: str) -> None:
    """The report and the machine result are both instructed."""
    assert "/workspace/evidence/ci-qa-report.md" in prompt
    assert '"status": "success" | "failure"' in prompt
    assert "default_branch_red_time" in prompt
    assert "covered_from" in prompt


def test_preset_names_no_deployment(preset: dict[str, Any]) -> None:
    """The preset is generic: no organisation, repository or job names."""
    text = PRESET_PATH.read_text().lower()
    for word in ("spacecode", "preloop-ee", "preloop/preloop"):
        assert word not in text


# -- the pre-check (#2544) ---------------------------------------------------

GUIDE_PATH = (
    Path(__file__).resolve().parents[2] / "docs/guide/flows/daily-ci-qa-review.md"
)


def _guide_precheck_setup() -> dict[str, Any]:
    """Read the hourly setup documented for GitHub and GitLab."""
    text = GUIDE_PATH.read_text()
    section = text[text.index("## Running it often, cheaply") :]
    block = section[section.index("```yaml") + len("```yaml") :]
    loaded: dict[str, Any] = yaml.safe_load(block[: block.index("```")])
    return loaded


def test_the_preset_ships_the_documented_precheck(preset: dict[str, Any]) -> None:
    """The preset stores the exact hourly schedule and pre-check from the guide."""
    setup = _guide_precheck_setup()
    assert setup["precheck"] == preset["precheck"]
    assert setup["schedule_config"] == {
        k: v for k, v in preset["schedule_config"].items() if k != "payload"
    }
    flow = schemas.FlowCreate(**preset)
    assert flow.precheck is not None
    assert flow.precheck.max_skip_hours == 24
    assert flow.precheck.skip_unchanged is True
    assert flow.precheck.governor == "exempt"
    assert flow.precheck.checks[0].skip_if_own_fix_open is True
    assert preset["git_clone_config"]["default_branch_fix_label"] == "ci-fix"
    assert [c.type for c in flow.precheck.checks] == [
        "default_branch_ci",
        "failed_ci_runs",
    ]


@pytest.mark.parametrize(
    "phrase",
    [
        'A payload "precheck" object, when present',
        "Work from those items instead of looking the failures up again",
        '"forced": true means nothing matched',
        "Without a precheck object, work exactly as below.",
        "A red default branch in the cloned repository comes first.",
        "fixing it is the only candidate this run",
        "do not deliver a second one",
        "the default branch is not red",
        "default_branch_red",
    ],
)
def test_prompt_puts_a_red_default_branch_first(prompt: str, phrase: str) -> None:
    """The prompt reads the pre-check and lets a red branch preempt (#2544)."""
    assert phrase in prompt


class TestPresetPrecheckDecisions:
    """The stored pre-check skips a quiet hour, runs on red, forces daily."""

    @pytest.fixture(params=["github", "gitlab"])
    def evaluate(
        self,
        monkeypatch: pytest.MonkeyPatch,
        preset: dict[str, Any],
        request: pytest.FixtureRequest,
    ) -> Any:
        from dataclasses import replace
        from datetime import timedelta

        from preloop.services import flow_precheck as engine
        from tests.services.test_flow_precheck_engine import (
            NOW,
            REPOSITORY,
            flow_with,
        )

        state: dict[str, Any] = {"last_real_run_at": NOW - timedelta(hours=1)}
        repo = replace(REPOSITORY, tracker_type=request.param)
        monkeypatch.setattr(
            engine, "resolve_flow_repositories", lambda db, **kw: [repo]
        )
        monkeypatch.setattr(
            engine,
            "_read_internal_facts",
            lambda db, flow, **kwargs: engine._InternalFacts(
                last_run_at=state["last_real_run_at"],
                last_real_run_at=state["last_real_run_at"],
                active_pull_request_urls=set(),
            ),
        )

        async def inline(operation: Any) -> Any:
            return operation()

        monkeypatch.setattr(engine, "_off_loop", inline)
        from preloop.models.crud import crud_flow_execution

        monkeypatch.setattr(
            crud_flow_execution,
            "published_default_branch_fixes",
            lambda *a, **kw: set(),
        )
        precheck = preset["precheck"]

        async def run(reader: Any, *, hours_since_run: float = 1) -> Any:
            state["last_real_run_at"] = NOW - timedelta(hours=hours_since_run)

            async def factory(tracker: Any, budget: Any) -> Any:
                return reader

            return await engine.evaluate_precheck(
                None,  # type: ignore[arg-type]
                flow_with(precheck),
                {"payload": {}},
                trigger_kind="schedule",
                reader_factory=factory,
                now=NOW,
            )

        return run

    @pytest.mark.asyncio
    async def test_green_and_no_failures_is_skipped(self, evaluate: Any) -> None:
        from tests.services.test_flow_precheck_engine import FakeReader, green_branch

        outcome = await evaluate(FakeReader(branch=green_branch()))
        assert outcome.action == "skip"
        assert outcome.reason == "nothing_to_do"

    @pytest.mark.asyncio
    async def test_a_red_default_branch_runs_with_the_failing_checks(
        self, evaluate: Any
    ) -> None:
        from tests.services.test_flow_precheck_engine import FakeReader, red_branch

        outcome = await evaluate(FakeReader(branch=red_branch()))
        assert outcome.action == "run"
        assert outcome.document["forced"] is False
        main_red = outcome.document["checks"]["main_red"]
        assert main_red["matched"] is True
        assert "tests" in str(main_red["items"])

    @pytest.mark.asyncio
    async def test_a_quiet_day_still_gets_its_daily_run(self, evaluate: Any) -> None:
        from tests.services.test_flow_precheck_engine import FakeReader, green_branch

        outcome = await evaluate(FakeReader(branch=green_branch()), hours_since_run=24)
        assert outcome.action == "run"
        assert outcome.document["forced"] is True

    @pytest.mark.asyncio
    async def test_records_the_state_of_a_skipped_tick(
        self, monkeypatch: pytest.MonkeyPatch, preset: dict[str, Any]
    ) -> None:
        """A quiet schedule still contributes a green head to report history."""
        from dataclasses import replace
        from types import SimpleNamespace
        from uuid import uuid4

        from preloop.services import flow_precheck as engine
        from preloop.services.ci_health import branch_history
        from tests.services.test_flow_precheck_engine import (
            NOW,
            REPOSITORY,
            FakeReader,
            flow_with,
            green_branch,
        )

        tracker_id = uuid4()
        repo = replace(REPOSITORY, tracker=SimpleNamespace(id=tracker_id))
        samples = []
        monkeypatch.setattr(branch_history, "record_observations", samples.extend)
        monkeypatch.setattr(
            engine, "resolve_flow_repositories", lambda db, **kw: [repo]
        )
        monkeypatch.setattr(
            engine,
            "_read_internal_facts",
            lambda *a, **kw: engine._InternalFacts(NOW, NOW, set()),
        )

        async def factory(tracker: Any, budget: Any) -> Any:
            return FakeReader(branch=green_branch())

        flow = flow_with(preset["precheck"])
        outcome = await engine.evaluate_precheck(
            None, flow, {}, trigger_kind="schedule", reader_factory=factory, now=NOW
        )
        assert outcome.action == "skip"
        [sample] = samples
        assert (sample.tracker_id, sample.state, sample.head_sha) == (
            tracker_id,
            "passing",
            "abc",
        )
        await engine.evaluate_precheck(
            None, flow, {}, trigger_kind="dry_run", reader_factory=factory, now=NOW
        )
        assert samples == [sample]

    @pytest.mark.asyncio
    async def test_red_with_open_own_fix_skips_even_overdue(
        self, evaluate: Any
    ) -> None:
        """A renamed repair still blocks a second repair from this flow."""
        from preloop.services.flow_precheck_reader import OpenFixCandidate
        from preloop.utils.pr_metadata import ci_health_branch_prefix
        from tests.services.test_flow_precheck_engine import (
            FakeReader,
            flow_with,
            red_branch,
        )

        prefix = ci_health_branch_prefix(flow_with({}).id, red=True)
        other = OpenFixCandidate(
            1,
            "https://example.com/pull/1",
            "other-branch",
            "Fix the default branch: tests",
        )
        own = OpenFixCandidate(
            42, "https://example.com/pull/42", prefix + "deadbeef", "Renamed repair"
        )
        reader = FakeReader(branch=red_branch(), fixes=[other, own])
        outcome = await evaluate(reader, hours_since_run=25)
        assert outcome.action == "skip"
        assert outcome.reason == "open_default_branch_fix"
        assert "https://example.com/pull/42" in outcome.summary
        assert outcome.document["blocked_by"]["number"] == 42
        assert [call["kind"] for call in reader.calls] == ["branch", "fixes"]

        reader.fixes = [other]
        outcome = await evaluate(reader)
        assert outcome.action == "run"
        assert outcome.document["checks"]["main_red"]["skip_if_own_fix_open"] is True


# -- budgets and actions -----------------------------------------------------


@pytest.mark.parametrize(
    "phrase",
    [
        "Every repository in the report is in scope",
        "A breach is a finding whatever its estimated saving",
        "the value thresholds below never hide a breach",
        "its p95 is above job_duration_fail_minutes",
        "its set reaches red_branch_min_failing_commits",
        "flaky_min_occurrences or more times in the window",
        "queue p95 is above queue_p95_budget_minutes",
        "Report-only does not stop step 6.",
        "or with an explicit reason why not",
        "Never file a second issue for a finding id that has one.",
        "At most max_new_issues_per_run new issues per run",
        "update_issue to reopen it (state only, nothing else)",
        "more than 20 hours old",
        'get_flow_state with key "ci_qa.findings"',
        'put_flow_state with key "ci_qa.findings"',
        "Pass no labels, no assignee",
        "is due for promotion and needs an action like a fail breach",
        'no warn finding in "ci_qa.findings" is due for promotion',
        "A red default branch in any other repository is acted on in step 6",
    ],
)
def test_prompt_acts_on_every_budget_breach(prompt: str, phrase: str) -> None:
    """Each breach gets an action or a reason, without a savings bar."""
    assert phrase in prompt


def test_issues_never_cross_repositories(prompt: str) -> None:
    """A public issue never carries another repository's internals."""
    assert "An issue only carries data from the repository it is filed in" in prompt
    assert "project = the finding's repository" in prompt
    assert "customer or person names" in prompt


def test_result_lists_budgets_breaches_and_ledger_changes(prompt: str) -> None:
    """The run result shows what was checked and what was done per breach."""
    for field in ("budgets (name and limit", "breaches (id", "ledger_changes"):
        assert field in prompt, field
    for action in ('"commented"', '"reopened"', '"issue_filed"', '"pull_request"'):
        assert action in prompt, action


def test_red_branch_uses_only_report_fields(prompt: str) -> None:
    """The red-branch budget is computed from fields the collector returns."""
    assert "default_branch_state" in prompt
    assert "failures[] entries whose branch is the default branch" in prompt
    assert "Add each reported head_sha to the set" in prompt


def test_red_branch_observations_persist_below_threshold(prompt: str) -> None:
    """The first failing commit survives until the next review."""
    assert "persist red_head_shas additions and resets even below" in prompt
    assert "same commit is counted once" in prompt
    assert "clear every red_head_shas set" in prompt
    assert "no observed green default branch needs a red_head_shas reset" in prompt


def test_report_exposes_the_fields_the_budgets_read() -> None:
    """The collector puts branch on failures and default_branch_state on repos."""
    source = (
        Path(__file__).resolve().parents[1] / "preloop/services/ci_health/collector.py"
    ).read_text()
    assert '"branch": run.branch' in source
    assert '"default_branch_state"' in source


def test_finding_ids_carry_the_workflow(prompt: str) -> None:
    """Same-named jobs in two workflows never share a finding id."""
    assert '"<kind>:<repository>:<workflow>/<subject>"' in prompt


def test_failure_groups_include_signatures(prompt: str) -> None:
    """Two signatures in the same workflow get separate issue groups."""
    assert '"failure_signature:<repository>:<workflow>/<signature>"' in prompt
    assert "still group and track each failing signature separately" in prompt
    assert '"job_duration:<repository>:<workflow>"' in prompt


def test_writes_only_target_reported_repositories(prompt: str) -> None:
    """A target named only in untrusted text is never written to."""
    assert "Every write targets a repository listed in the report" in prompt
    assert "is never written to" in prompt


@pytest.mark.parametrize(
    "phrase",
    [
        "queue excluded",
        "a single outlier never makes a breach",
        "its p50 is above job_duration_warn_minutes",
        "at least 5 runs",
        "treat it as one stalled run",
    ],
)
def test_duration_breach_needs_a_slow_typical_run(prompt: str, phrase: str) -> None:
    """One slow run on a small sample must not file a duration issue."""
    assert phrase in prompt


@pytest.mark.parametrize(
    "phrase",
    [
        "Group first: all job_duration findings of one repository",
        "A group counts as one issue against the cap",
        "Rank the groups and findings before applying the cap",
        "cost = minutes over budget times runs in the window",
        "never in another repository's",
        "finding count before and after grouping",
        'group across them and use "pipeline" as the workflow in the id',
        "An issue closed as a duplicate is never reopened",
    ],
)
def test_issues_are_grouped_and_ranked_by_cost(prompt: str, phrase: str) -> None:
    """Related breaches share one issue; the cap applies after ranking."""
    assert phrase in prompt


@pytest.mark.parametrize(
    "phrase",
    [
        "closed_reason, closed_at}",
        "store that explanation, shortened, as closed_reason",
        "runs that started after closed_at, counted on those runs alone",
        "the comment quotes those runs",
        "No further bar applies: new qualifying data reopens it.",
    ],
)
def test_a_human_closure_is_reopened_only_on_newer_breaches(
    prompt: str, phrase: str
) -> None:
    """A person's closure holds until runs after it breach the rule again."""
    assert phrase in prompt


@pytest.mark.parametrize(
    "phrase",
    [
        "Mechanical red-branch fix.",
        "the red repository is the one cloned in /workspace",
        "running the repository's own generator",
        "a one-line change of the broken reference",
        "saw it fail before the fix and pass after it",
        "without the value bar and without before/after savings numbers",
        "the flow's existing pull request settings decide whether it is opened",
        "If any condition fails, do not commit: file or update the red branch issue",
    ],
)
def test_a_mechanical_red_branch_fix_skips_the_savings_bar(
    prompt: str, phrase: str
) -> None:
    """A stale generated file or renamed anchor gets one guarded fix."""
    assert phrase in prompt


def test_mechanical_fix_widens_no_grant(preset: dict[str, Any]) -> None:
    """The path rides on the existing publication settings and grants."""
    tools = {entry["name"] for entry in preset["allowed_mcp_tools"]}
    assert not tools & {"create_pull_request", "update_pull_request"}
    assert preset["is_enabled"] is False
    clone = preset["git_clone_config"]
    assert clone["publication_mode"] == "legacy"
    assert clone["repositories"] == []


def test_failure_markers_match_nightly_controller(prompt: str) -> None:
    """Triage reuses controller issues even after matrix changes."""
    assert "<!-- ci-failure:test:<exact test id> -->" in prompt
    assert "<!-- ci-failure:job:<base job>/<failed step> -->" in prompt
    assert "Ignore the aggregate CI gate" in prompt
