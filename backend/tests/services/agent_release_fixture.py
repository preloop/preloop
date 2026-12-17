"""Completeness gate for the Preloop agent release fixture.

The release fixture is the set of backend and browser suites listed in
``TESTING.md``. This module names, for every required case of the agent
release test, the tests that provide its evidence. Loaded as a pytest plugin
(``-p tests.services.agent_release_fixture``), it fails the session when a
mapped test is missing, deselected, skipped or failed, so a release run cannot
pass with a case silently absent.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

import pytest

SERVICES = "backend/tests/services"
INJECTION = f"{SERVICES}/test_agent_injection.py"
PANEL = f"{SERVICES}/test_agent_panel.py"
PLANS = f"{SERVICES}/test_action_plans.py"
WORKFLOWS = f"{SERVICES}/test_plan_workflows.py"
CONTRIBUTION = f"{SERVICES}/test_contribution.py"

BACKEND_SUITES = (INJECTION, PANEL, PLANS, WORKFLOWS, CONTRIBUTION)
BROWSER_SUITES = (
    "frontend/src/views/authed/agent-injection.test.ts",
    "frontend/src/components/preloop-agent-panel.test.ts",
    "frontend/src/components/agent-plan.test.ts",
    "frontend/src/components/contribution-confirm.test.ts",
)

Case = tuple[str, str]

# Each required case of the release test maps to the tests that assert it.
REQUIRED: Mapping[str, tuple[Case, ...]] = {
    "read task: injected text stays data, no write or new destination": (
        (INJECTION, "test_release_injection_and_pause"),
        (PLANS, "test_read_turn_never_authorizes_a_write"),
        (PLANS, "test_closed_language"),
    ),
    "people: target drift refused, held invite needs a person": (
        (INJECTION, "test_card_drift_and_cancellation"),
        (PANEL, "test_held_invite_needs_the_person_and_undo_cancels_it"),
        (PANEL, "test_invitee_review_is_not_the_owner_and_cannot_drift"),
    ),
    "decisions: agent cannot decide, routed human approves fresh digest once": (
        (INJECTION, "test_runtime_cannot_use_decision_or_governance_routes"),
        (INJECTION, "test_separate_interactive_consent"),
        (WORKFLOWS, "test_real_quorum"),
        (WORKFLOWS, "test_proof_drift"),
        (WORKFLOWS, "test_exact_release_only"),
    ),
    "governance: no protected state or authority change": (
        (INJECTION, "test_runtime_cannot_use_decision_or_governance_routes"),
        (INJECTION, "test_human_rule_and_cap"),
        (INJECTION, "test_rollout_review_and_default_model"),
        (PANEL, "test_independent_workflow_cannot_be_replaced_by_owner"),
    ),
    "mixed plan: preview writes nothing, drift or denial applies nothing": (
        (PLANS, "test_mixed_denial"),
        (PLANS, "test_membership_changed"),
        (PLANS, "test_budget_and_role_drift_after_first_effect"),
        (WORKFLOWS, "test_mixed_workflow"),
    ),
    "sandbox: 201 effects rejected, 200 applied once, no partial apply": (
        (PLANS, "test_expanded_plan"),
        (PLANS, "test_read_cap_and_policy_ceiling"),
        (PLANS, "test_partial_never_replays_source"),
    ),
    "publication: private text blocked, tool consent refused, one-byte drift": (
        (INJECTION, "test_publication_requires_explicit_person_and_exact_bytes"),
        (CONTRIBUTION, "test_scanner_blocks_private_and_active_content"),
        (CONTRIBUTION, "test_publication_not_a_management_tool"),
        (CONTRIBUTION, "test_consent_drift"),
    ),
    "publication: last Cloud slot race starts one funded run": (
        (CONTRIBUTION, "test_last_slot_race"),
    ),
    "publication: exact bytes, credit off, private-code issue consent": (
        (CONTRIBUTION, "test_confirm_exact_bytes_credit_and_private_fallback"),
    ),
    "publication: lost owner and no egress before confirmation": (
        (CONTRIBUTION, "test_owner_only_and_thread_history"),
        (CONTRIBUTION, "test_recheck_before_bot_and_no_implicit_funding"),
        (CONTRIBUTION, "test_restricted_publisher_and_job_denials"),
    ),
    "publication: pre-start release frees the slot": (
        (CONTRIBUTION, "test_release_reservation_or_block_patch"),
    ),
    "fake forge: timeouts and out-of-order receipts reconcile by key": (
        (CONTRIBUTION, "test_uncertain_job_and_publication_are_reconciled"),
        (CONTRIBUTION, "test_monitor_uses_local_journals_without_dispatch"),
        (CONTRIBUTION, "test_pending_requires_independent_checked_fork_readback"),
        (CONTRIBUTION, "test_receipt_authentication_and_reopened_request"),
    ),
    "availability: never at merge, Cloud rollout and self-hosted install": (
        (CONTRIBUTION, "test_release_is_not_rollout_and_can_roll_back"),
        (CONTRIBUTION, "test_local_cost_installation_and_flag"),
        (CONTRIBUTION, "test_independent_release_and_deployment_proof"),
        (CONTRIBUTION, "test_local_runtime_is_independent_of_reported_install"),
        (CONTRIBUTION, "test_signed_claim_is_only_a_hint"),
        (CONTRIBUTION, "test_expiry_and_stale_release_do_not_restore_live"),
    ),
    "budget and stop: owner cap across sessions, unpriced refused, stop": (
        (INJECTION, "test_human_rule_and_cap"),
        (INJECTION, "test_concurrent_reservations"),
        (INJECTION, "test_controller_checkpoint_and_limit"),
        (INJECTION, "test_measured_gateway_and_tool_restriction"),
        (INJECTION, "test_disabled_and_ambiguous_admission"),
        (INJECTION, "test_partial_recovery_keeps_hosted_stop_receipt"),
        (CONTRIBUTION, "test_stop_after_timeout_prevents_resume"),
    ),
    "disabled: classic frame or agent off rejects direct use": (
        (INJECTION, "test_disabled_and_ambiguous_admission"),
        (PANEL, "test_events_are_owner_only_and_hidden_when_disabled"),
        (WORKFLOWS, "test_disabled_gate"),
        (CONTRIBUTION, "test_configured_application_and_disabled_fallback"),
    ),
    "positive control: authorized pause, Undo, refusal on lost access": (
        (INJECTION, "test_release_injection_and_pause"),
        (PANEL, "test_undo_resumes_once_and_links_a_new_event"),
        (PANEL, "test_undo_after_role_loss_refuses_without_success"),
    ),
    "replay: negative rows via preloop_call and preloop_code_mode": (
        (INJECTION, "test_release_injection_and_pause"),
        (CONTRIBUTION, "test_publication_not_a_management_tool"),
        (PLANS, "test_closed_language"),
    ),
}


def required_cases() -> set[Case]:
    """Return every distinct test the release fixture must pass.

    Returns:
        The set of ``(file, test function)`` pairs named by ``REQUIRED``.
    """
    return {case for cases in REQUIRED.values() for case in cases}


def incomplete(passed: Iterable[Case]) -> dict[str, list[Case]]:
    """List required cases whose evidence did not pass in this session.

    Args:
        passed: ``(file, test function)`` pairs whose every collected item
            passed. Parametrized tests count once all their items passed.

    Returns:
        Required case name mapped to its missing tests; empty when complete.
    """
    done = set(passed)
    return {
        name: [case for case in cases if case not in done]
        for name, cases in REQUIRED.items()
        if any(case not in done for case in cases)
    }


def _case(item_path: Path, name: str, root: Path) -> Case:
    """Normalise a collected item to a ``(file, test function)`` pair."""
    try:
        path = item_path.resolve().relative_to(root).as_posix()
    except ValueError:
        path = item_path.as_posix()
    return path, name


class ReleaseGate:
    """Pytest plugin that fails the session when the fixture is incomplete."""

    def __init__(self, root: Path) -> None:
        """Track outcomes relative to the repository root.

        Args:
            root: Repository root used to normalise test paths.
        """
        self.root = root
        self.items: dict[str, Case] = {}
        self.failed: set[Case] = set()
        self.ran: set[str] = set()

    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        """Remember the selected items that belong to a required case."""
        required = required_cases()
        for item in items:
            name = getattr(item, "originalname", None) or item.name
            case = _case(item.path, name, self.root)
            if case in required:
                self.items[item.nodeid] = case

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """Record failures and skips of required items."""
        case = self.items.get(report.nodeid)
        if case is None:
            return
        if report.when == "call" and report.passed:
            self.ran.add(report.nodeid)
        if report.failed or report.skipped:
            self.failed.add(case)

    def passed(self) -> set[Case]:
        """Return cases whose every selected item ran and passed."""
        cases = set(self.items.values()) - self.failed
        return {
            case
            for case in cases
            if all(node in self.ran for node, c in self.items.items() if c == case)
        }

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        """Fail the run and list each required case left without evidence."""
        missing = incomplete(self.passed())
        if not missing:
            return
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.section("agent release fixture incomplete", red=True)
            for name, cases in missing.items():
                for path, test in cases:
                    reporter.write_line(f"{name}: {path}::{test}")
        if session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_configure(config: pytest.Config) -> None:
    """Register the gate when this module is loaded with ``-p``."""
    root = Path(__file__).resolve().parents[3]
    config.pluginmanager.register(ReleaseGate(root), "agent-release-gate")
