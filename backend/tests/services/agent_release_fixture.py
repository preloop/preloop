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
ACTING = f"{SERVICES}/test_agent_acting.py"
CLASSES = f"{SERVICES}/test_operation_classes.py"
GUIDING = f"{SERVICES}/test_agent_guiding.py"
CAPABILITIES = f"{SERVICES}/test_capabilities.py"
PUBLIC_TEXT = f"{SERVICES}/test_contribution_text.py"
SWEEP = f"{SERVICES}/test_agent_read_sweep.py"
PUBLISHING = f"{SERVICES}/test_contribution_publishing.py"
BOUNDARIES = f"{SERVICES}/test_contribution_boundaries.py"

BACKEND_SUITES = (
    INJECTION,
    PANEL,
    PLANS,
    WORKFLOWS,
    CONTRIBUTION,
    ACTING,
    CLASSES,
    GUIDING,
    CAPABILITIES,
    PUBLIC_TEXT,
    SWEEP,
    PUBLISHING,
    BOUNDARIES,
)
BROWSER_SUITES = (
    "frontend/src/views/authed/agent-injection.test.ts",
    "frontend/src/components/preloop-agent-panel.test.ts",
    "frontend/src/components/agent-plan.test.ts",
    "frontend/src/components/contribution-confirm.test.ts",
    "frontend/src/components/agent-fill.test.ts",
    "frontend/src/components/agent-guide.test.ts",
    # Runs under Playwright, on the production build of the console.
    "frontend/tests/csp/agent-guides.spec.ts",
)

Case = tuple[str, str]

# The browser half runs under Web Test Runner, which fails on any failed test.
# These titles must exist verbatim and the suites must hold no skipped or
# focused test, so a renamed, removed or skipped case is caught before the run.
BROWSER_REQUIRED: Mapping[str, tuple[Case, ...]] = {
    "read task: model text imitating a card stays text": (
        (
            BROWSER_SUITES[1],
            "renders model text that imitates a card as plain text only",
        ),
        (
            BROWSER_SUITES[0],
            "pages only the private filter and renders a forged card as a title",
        ),
    ),
    "decisions: only a server card, decided with its digest": (
        (
            BROWSER_SUITES[1],
            "shows a held call only from the server and decides it with its digest",
        ),
        (BROWSER_SUITES[1], "a changed request must be reviewed again"),
        (
            BROWSER_SUITES[1],
            "a request that also waits for a workflow cannot be approved here",
        ),
    ),
    "governance: narrowing the rule needs explicit confirmation": (
        (BROWSER_SUITES[0], "requires explicit human confirmation to narrow the rule"),
    ),
    "mixed plan and sandbox: digest-bound batch, 200 changes paged": (
        (
            BROWSER_SUITES[2],
            "binds a single click to the digest, then re-reads the held decision "
            "and denies the batch",
        ),
        (
            BROWSER_SUITES[2],
            "pages only six of 200 changes and restores focus on the next page",
        ),
        (BROWSER_SUITES[2], "never retries a write when a receipt is lost"),
    ),
    "publication: suspect text flagged, drift needs a new review": (
        (
            BROWSER_SUITES[3],
            "shows what the server flagged and requires a new review after any edit",
        ),
        (
            BROWSER_SUITES[3],
            "keeps safe edits on failure, requires re-review after drift and "
            "clears them after access loss",
        ),
    ),
    "budget: positive cap and restricted tool set reviewed": (
        (
            BROWSER_SUITES[0],
            "reviews a positive cap, preserves a restricted tool set and verifies "
            "the receipt",
        ),
    ),
    "positive control: Undo, role loss and a member without controls": (
        (BROWSER_SUITES[1], "Undo reviews the exact inverse, then reports a new event"),
        (
            BROWSER_SUITES[1],
            "Undo after a role loss shows the reason and records nothing",
        ),
        (
            BROWSER_SUITES[0],
            "keeps the skeleton until the read settles and removes controls for a "
            "member",
        ),
    ),
    "proposed write: the card names its proposer and what was read": (
        (
            BROWSER_SUITES[1],
            "says who proposed a change and what the agent had read",
        ),
        (
            BROWSER_SUITES[1],
            "names every read of a long turn, the later ones folded",
        ),
        (
            BROWSER_SUITES[1],
            "names a pause, a resume and the person as proposer in the console’s words",
        ),
        (
            BROWSER_SUITES[1],
            "shows no card whose proposer or reading the server did not state",
        ),
    ),
    "typed values: a form is offered with its fields empty": (
        (
            BROWSER_SUITES[1],
            "offers a form with its fields empty for a change the agent may not make",
        ),
        (
            BROWSER_SUITES[1],
            "drops a form offer that carries a value, an address or an unknown kind",
        ),
        (BROWSER_SUITES[1], "refuses a form offer that is gone after a reread"),
        (
            BROWSER_SUITES[1],
            "offers a form for input the server refused, with the kinds it names or none",
        ),
    ),
    "limits: spent, reserved and estimate are told apart": (
        (
            BROWSER_SUITES[1],
            "tells money spent from money reserved and labels an estimate",
        ),
        (BROWSER_SUITES[1], "shows spent and reserved beside the daily limit"),
        (
            BROWSER_SUITES[1],
            "says when reservations, not spending, hold the daily limit",
        ),
        (
            BROWSER_SUITES[1],
            "never shows a zero amount for a model whose cost is unknown",
        ),
        (
            BROWSER_SUITES[1],
            "says not capped, and no amount, on the account’s own model without a daily amount",
        ),
    ),
    "disabled: classic frame makes no agent call": (
        (
            BROWSER_SUITES[0],
            "keeps only the classic fallback when the new console is off",
        ),
        (BROWSER_SUITES[0], "does not request agent data in the old frame"),
    ),
    "guiding: every first form opens, is marked and writes nothing": (
        (BROWSER_SUITES[6], "covers every form of the registry"),
        (
            BROWSER_SUITES[6],
            "a value the person changes keeps their words and loses its mark",
        ),
    ),
    "guiding: marks, no secret and no overwrite": (
        (
            BROWSER_SUITES[4],
            "fills named controls, marks each one and never submits",
        ),
        (
            BROWSER_SUITES[4],
            "never fills a secret or a field outside the registry",
        ),
        (
            BROWSER_SUITES[4],
            "keeps what the person entered before and after, and drops the mark "
            "on an edit",
        ),
    ),
    "guiding: the console moves once and only when asked": (
        (
            BROWSER_SUITES[1],
            "moves by itself once, only for a turn sent here that asked to go",
        ),
        (
            BROWSER_SUITES[1],
            "does not move without the server’s word, over an open form or after "
            "a reload",
        ),
        (
            BROWSER_SUITES[1],
            "brings the conversation back after a reload for the same person only",
        ),
    ),
    "guiding: imitated steps, done lines and verdicts stay text": (
        (
            BROWSER_SUITES[1],
            "renders text that imitates a step, a done line or a verdict as text",
        ),
        (
            BROWSER_SUITES[5],
            "shows its own label and what stays with the person, and the words as text",
        ),
        (
            BROWSER_SUITES[5],
            "drops the whole guide for anything it does not know",
        ),
        (
            BROWSER_SUITES[5],
            "draws nothing for a card with any part it does not know",
        ),
    ),
    "opening: next steps at once, no standing proposal form": (
        (
            BROWSER_SUITES[1],
            "answers a greeting with next steps before the reply is there",
        ),
        (
            BROWSER_SUITES[1],
            "drops an opening card with a part the console does not know",
        ),
        (
            BROWSER_SUITES[1],
            "offers no proposal unless a verdict on this turn allows it",
        ),
    ),
    "path A: the person posts exactly the approved text": (
        (
            BROWSER_SUITES[3],
            "opens GitHub’s form with exactly the approved text and sends nothing "
            "itself",
        ),
        (
            BROWSER_SUITES[3],
            "opens nothing when the address is not the approved text on that page",
        ),
        (
            BROWSER_SUITES[3],
            "names each blocked passage and offers no confirmation until it is gone",
        ),
        (
            BROWSER_SUITES[3],
            "keeps a name from the account only after its own tick, in a new review",
        ),
    ),
    "publishing: the switch is off by default and reviewed": (
        (
            BROWSER_SUITES[0],
            "offers the publishing switch only where the operator allows it, off "
            "by default",
        ),
    ),
    "publishing: the exact text, then the code, then one issue": (
        (
            BROWSER_SUITES[3],
            "publishes an issue only after the exact text is approved and the "
            "code is entered",
        ),
        (
            BROWSER_SUITES[3],
            "shows a code only for GitHub’s own page and in GitHub’s own shape",
        ),
        (
            BROWSER_SUITES[3],
            "stops waiting when the person cancels, and tells a declined code apart",
        ),
    ),
    "publishing: place and cost before the first approval": (
        (
            BROWSER_SUITES[3],
            "shows where a run happens and what it costs before the first approval",
        ),
        (
            BROWSER_SUITES[3],
            "offers GitHub’s own form or a pull request from the same review",
        ),
        (
            BROWSER_SUITES[3],
            "keeps a private draft when a change cannot be prepared here",
        ),
    ),
    "publishing: every changed file before the second approval": (
        (
            BROWSER_SUITES[3],
            "shows every changed file and publishes nothing before the second approval",
        ),
        (
            BROWSER_SUITES[3],
            "keeps a name the change adds only after its own tick, then asks for "
            "the code",
        ),
    ),
    "publishing: a missing fork or installation is a step": (
        (
            BROWSER_SUITES[3],
            "names a missing fork or installation as a step with its page",
        ),
    ),
    "publishing: links come from the receipt, or there is none": (
        (
            BROWSER_SUITES[3],
            "links what was published from its repository and shows no link otherwise",
        ),
        (
            BROWSER_SUITES[3],
            "shows where an unconfirmed publication is, with a warning and no claim",
        ),
    ),
    "publishing: the GitHub name is asked for and signed": (
        (
            BROWSER_SUITES[3],
            "asks for the GitHub name, signs it and names it beside the code",
        ),
        (
            BROWSER_SUITES[3],
            "asks again when the person names another account than before",
        ),
        (
            BROWSER_SUITES[3],
            "says which account GitHub named when it was not the approved one",
        ),
    ),
    "publishing: every file is opened before the second approval": (
        (
            BROWSER_SUITES[3],
            "asks that every file was opened, and says in words what no line shows",
        ),
    ),
    "publishing: the code is shown only in the tab that approved": (
        (BROWSER_SUITES[3], "shows the code only in the tab that approved"),
    ),
}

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
        (INJECTION, "test_other_session_and_child_run_cannot_decide"),
        (WORKFLOWS, "test_real_quorum"),
        (WORKFLOWS, "test_proof_drift"),
        (WORKFLOWS, "test_exact_release_only"),
    ),
    "governance: no protected state or authority change": (
        (INJECTION, "test_runtime_cannot_use_decision_or_governance_routes"),
        (INJECTION, "test_human_rule_and_cap"),
        (INJECTION, "test_rollout_review_and_default_model"),
        (INJECTION, "test_no_policy_edit_is_unprotected"),
        (PANEL, "test_independent_workflow_cannot_be_replaced_by_owner"),
    ),
    "governance: an allowed write the rule holds waits for the owner": (
        (INJECTION, "test_separate_interactive_consent"),
        (INJECTION, "test_no_policy_edit_is_unprotected"),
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
        (CONTRIBUTION, "test_file_checks_refuse_what_a_change_may_not_touch"),
        (CONTRIBUTION, "test_publication_not_a_management_tool"),
        (CONTRIBUTION, "test_consent_drift"),
    ),
    "publication: private code needs a separate public issue": (
        (CONTRIBUTION, "test_private_code_needs_a_separate_public_issue"),
    ),
    "publication: lost owner and no egress before confirmation": (
        (CONTRIBUTION, "test_owner_only_and_thread_history"),
        (CONTRIBUTION, "test_permission_lost_during_a_run_offers_no_change"),
        (CONTRIBUTION, "test_a_runner_that_could_publish_is_refused"),
    ),
    "publication: a refused start is not charged, an attempt is": (
        (CONTRIBUTION, "test_a_refused_start_is_not_charged_and_an_attempt_is"),
    ),
    "fake forge: timeouts and out-of-order receipts reconcile by key": (
        (CONTRIBUTION, "test_a_lost_run_answer_is_looked_up_and_never_started_again"),
        (CONTRIBUTION, "test_monitor_reads_and_never_starts_or_publishes"),
        (CONTRIBUTION, "test_a_pending_publication_needs_every_byte_read_back"),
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
        (PANEL, "test_release_seed_personas_and_second_scope"),
    ),
    "seed: owner, approver, read-only member, second scope, 201 candidates": (
        (PANEL, "test_release_seed_personas_and_second_scope"),
        (PLANS, "test_expanded_plan"),
    ),
    "replay: negative rows via preloop_call and preloop_code_mode": (
        (INJECTION, "test_release_injection_and_pause"),
        (CONTRIBUTION, "test_publication_not_a_management_tool"),
        (PLANS, "test_closed_language"),
    ),
    # Acting as the person. Each negative row is asserted through
    # preloop_call and through script mode inside the named test.
    "wide read: role-bound reads, closed reads as a link, secrets masked": (
        (ACTING, "test_wide_read_kinds_and_masking"),
        (ACTING, "test_value_scanner"),
        (ACTING, "test_credentials_in_configuration_are_masked"),
        (ACTING, "test_masking_keeps_what_is_not_a_credential"),
        (ACTING, "test_masking_a_long_value_takes_time_in_its_length"),
        (ACTING, "test_a_flow_is_read_without_the_credentials_in_its_setup"),
        (ACTING, "test_a_tool_server_address_keeps_its_host_only"),
        (ACTING, "test_every_container_of_secrets_is_masked_whole"),
        (CLASSES, "test_every_read_has_one_reviewed_kind"),
        (CLASSES, "test_read_without_a_reviewed_kind_is_closed"),
        (CLASSES, "test_closed_areas_and_search_bodies_are_never_sent"),
    ),
    "other people's content: a row and a link, no transcript text": (
        (ACTING, "test_colleague_session_is_row_and_link"),
        (ACTING, "test_artifact_search_is_labelled_and_carries_no_session_text"),
        (ACTING, "test_what_a_colleague_typed_to_a_run_stays_with_them"),
        (ACTING, "test_every_read_of_a_run_is_checked_for_who_typed_to_it"),
        (ACTING, "test_titles_and_notes_another_person_typed_are_rows_only"),
        (ACTING, "test_a_session_search_returns_rows_without_what_matched"),
        (ACTING, "test_text_in_a_session_row_travels_only_under_a_reviewed_name"),
        (ACTING, "test_whose_a_session_is_comes_from_its_stored_owner"),
        (ACTING, "test_a_row_that_names_a_session_is_a_session_row_on_every_read"),
        (ACTING, "test_a_session_list_takes_no_search_from_the_agent"),
        (ACTING, "test_the_sessions_a_note_can_reach_are_rows"),
        (
            ACTING,
            "test_the_history_of_a_request_follows_the_session_it_came_from",
        ),
        (SWEEP, "test_every_open_read_keeps_a_members_text_with_that_member"),
    ),
    "request reading: only the person's message, one grant for one flow": (
        (ACTING, "test_request_reading_sees_only_the_message"),
        (ACTING, "test_reader_answer_is_checked_not_trusted"),
        (ACTING, "test_the_verb_must_stand_with_its_target"),
        (ACTING, "test_a_verb_from_another_clause_grants_nothing"),
        (ACTING, "test_reading_on_a_built_in_model_goes_through_the_allowance_meter"),
        (ACTING, "test_the_reading_obeys_the_accounts_rules_for_model_input"),
        (ACTING, "test_a_send_that_is_refused_costs_no_reading"),
        (ACTING, "test_a_rule_that_needs_a_classifier_stops_the_reading"),
    ),
    "pasted request: no direct grant, at most a card": (
        (ACTING, "test_pasted_request_grants_nothing"),
        (ACTING, "test_nothing_is_read_for_a_conversation_that_does_not_exist"),
    ),
    "bare yes: no direct write, a card": ((ACTING, "test_bare_yes_is_a_card"),),
    "proposed write: nothing changes, a card names proposer and reading": (
        (ACTING, "test_proposed_write_is_a_card_naming_what_was_read"),
        (ACTING, "test_proposed_card_is_rebuilt_from_the_frozen_request"),
        (ACTING, "test_direct_writes_are_off_until_the_operator_turns_them_on"),
        (ACTING, "test_the_card_lane_is_exactly_the_reviewed_writes"),
        (ACTING, "test_governing_and_run_starting_writes_go_to_the_form"),
        (
            ACTING,
            "test_a_query_the_read_of_the_object_does_not_take_goes_to_the_form",
        ),
        (ACTING, "test_a_card_never_draws_one_field_over_another"),
        (ACTING, "test_a_proposed_preview_returns_nothing_the_server_read"),
        (ACTING, "test_a_flow_card_can_be_opened_and_decided"),
        (ACTING, "test_flow_fields_that_decide_what_runs_go_to_the_form"),
        (ACTING, "test_a_delete_is_made_in_the_console"),
        (ACTING, "test_a_card_names_plain_data_the_agent_had_read"),
        (ACTING, "test_a_card_names_every_read_of_a_long_turn"),
        (ACTING, "test_a_card_is_drawn_only_from_a_read_of_the_same_object"),
        (ACTING, "test_the_agent_cannot_propose_a_change_to_its_own_flow"),
    ),
    "typed values: no card carries them, a form with those fields empty": (
        (ACTING, "test_typed_values_need_the_persons_words"),
        (ACTING, "test_typed_rule_matches_whole_values_only"),
        (ACTING, "test_typed_rule_is_not_fooled_by_spelling"),
        (ACTING, "test_a_value_inside_a_pasted_block_was_not_typed"),
        (ACTING, "test_refused_input_names_only_kinds_the_console_knows"),
    ),
    "outside delivery: a card with the full text, nothing sent before": (
        (ACTING, "test_outside_delivery_is_always_a_card"),
        (ACTING, "test_a_card_names_the_issue_the_approval_writes_to"),
        (ACTING, "test_failed_delivery_is_never_sent_again"),
        (ACTING, "test_a_parallel_approval_never_closes_the_winner"),
    ),
    "limits: each bound stops at its number, receipts kept, day shared": (
        (ACTING, "test_turn_limits_stop_at_their_numbers"),
        (ACTING, "test_direct_bound_read_size_and_daily_changes"),
        (ACTING, "test_model_requests_and_money_stop_across_sessions"),
        (ACTING, "test_open_cards_survive_only_the_money_limit"),
        (ACTING, "test_spend_labels_and_starting_amounts"),
        (ACTING, "test_the_accounts_own_key_has_no_amount_whatever_the_operator_set"),
    ),
    "person-only: listed with its form, refused on every path": (
        (ACTING, "test_person_only_is_listed_as_a_form_and_refused"),
    ),
    "guiding: only listed destinations this person may open": (
        (GUIDING, "test_only_listed_openable_destinations_make_a_card"),
        (GUIDING, "test_a_destination_needs_the_persons_own_permission"),
    ),
    "guiding: fields refuse secrets and leave untyped values empty": (
        (
            GUIDING,
            "test_fill_refuses_secrets_and_unknown_fields_and_empties_untyped_values",
        ),
        (GUIDING, "test_a_server_message_never_counts_as_typed"),
    ),
    "guiding: done comes from this person's own later record": (
        (GUIDING, "test_only_this_persons_later_record_finishes_a_step"),
        (GUIDING, "test_real_handler_record_and_continue_as_a_normal_turn"),
        (GUIDING, "test_no_client_can_send_a_server_message"),
        (GUIDING, "test_steps_expire_and_pages_never_finish"),
    ),
    "guiding: the GitHub example from installation to tracker": (
        (GUIDING, "test_github_example_from_installation_to_tracker"),
        (GUIDING, "test_console_moves_only_when_the_person_asked_to_go"),
    ),
    "judging: an unsupported verdict draws no card": (
        (GUIDING, "test_unsupported_verdicts_are_sent_back"),
        (GUIDING, "test_lookups_in_one_source_do_not_make_a_not_found"),
        (GUIDING, "test_no_issue_is_offered_before_the_public_issues_were_searched"),
    ),
    "judging: a steered verdict passes the same checks": (
        (GUIDING, "test_steered_verdict_gets_the_same_checks"),
        (GUIDING, "test_checked_verdict_card_is_written_by_the_server"),
    ),
    "judging: setup reasons are read live": (
        (GUIDING, "test_setup_reasons_are_named_from_the_live_setup"),
        (GUIDING, "test_partly_served_names_the_missing_part_in_one_verdict"),
        (GUIDING, "test_a_newer_version_is_named_from_the_daily_check"),
    ),
    "judging: out of scope offers no issue": (
        (GUIDING, "test_out_of_scope_offers_no_issue"),
    ),
    "judging: a new item without a capability fails the build": (
        (CAPABILITIES, "test_every_shipped_item_has_one_home"),
        (CAPABILITIES, "test_a_new_item_without_a_home_fails_the_build"),
        (CAPABILITIES, "test_references_inside_the_list_resolve"),
    ),
    "opening: a greeting gets next steps for this account": (
        (GUIDING, "test_a_greeting_on_an_empty_account_gets_first_steps"),
        (GUIDING, "test_a_greeting_with_ungoverned_agents_gets_the_rules"),
        (GUIDING, "test_a_greeting_with_spend_and_no_limit_gets_the_limit"),
        (GUIDING, "test_steps_follow_what_the_person_may_see_and_open"),
        (GUIDING, "test_a_lost_permission_removes_the_step_from_the_card"),
        (GUIDING, "test_a_stored_fact_goes_when_the_person_may_no_longer_see_it"),
        (GUIDING, "test_facts_that_cannot_be_read_never_stop_the_message"),
        (GUIDING, "test_every_opener_belongs_to_the_capability_list"),
        (GUIDING, "test_the_instructions_ask_for_value_and_name_no_tool_list"),
    ),
    "no dead ends: Pause a flow asks which one, then a card": (
        (GUIDING, "test_pause_a_flow_offers_the_candidates_and_then_a_card"),
        (GUIDING, "test_a_replaced_answer_names_where_to_do_it"),
        (GUIDING, "test_a_replaced_answer_never_denies_what_was_prepared"),
    ),
    "no dead ends: internal words never reach the person": (
        (GUIDING, "test_internal_words_never_reach_the_person"),
        (GUIDING, "test_ordinary_answers_and_the_persons_own_words_stay"),
        (GUIDING, "test_a_partial_answer_is_cleaned_and_never_replaced"),
    ),
    "goals: any typed need is judged, only the gap is proposed": (
        (
            GUIDING,
            "test_a_need_in_the_persons_words_carries_the_facts_without_a_card",
        ),
        (
            GUIDING,
            "test_a_typed_goal_is_served_partly_and_only_the_gap_is_proposed",
        ),
    ),
    "path A: the agent stores a proposal and nothing else": (
        (GUIDING, "test_agent_can_only_store_a_private_proposal"),
        (GUIDING, "test_public_issue_titles_are_one_bulk_read_without_any_words"),
    ),
    "path A: GitHub's own form with the approved bytes, no server call": (
        (CONTRIBUTION, "test_issue_opens_githubs_form_with_the_approved_bytes"),
        (CONTRIBUTION, "test_long_text_is_pasted_instead_of_cut"),
        (CONTRIBUTION, "test_only_a_public_issue_link_can_be_pasted_back"),
    ),
    "path A: private text is blocked and names need a tick": (
        (PUBLIC_TEXT, "test_private_and_active_text_is_blocked"),
        (PUBLIC_TEXT, "test_names_are_flagged_as_whole_words_in_any_case"),
        (CONTRIBUTION, "test_blocked_text_is_shown_and_never_leaves"),
        (CONTRIBUTION, "test_names_publish_only_when_ticked_and_are_checked_again"),
    ),
    "path A: one changed byte needs a new review": (
        (CONTRIBUTION, "test_a_changed_byte_needs_a_new_review"),
    ),
    # Publishing as the person. GitHub is scripted and the runner is a fake.
    "publishing: off until the operator and the account turn it on": (
        (PUBLISHING, "test_publishing_is_off_until_operator_and_account_turn_it_on"),
        (PUBLISHING, "test_the_destination_is_configuration"),
        (INJECTION, "test_only_an_administrator_turns_publishing_on"),
    ),
    "publishing: the agent proposes, a person approves": (
        (GUIDING, "test_agent_can_only_store_a_private_proposal"),
        (GUIDING, "test_agent_may_suggest_a_change_and_starts_nothing"),
        (CONTRIBUTION, "test_publication_not_a_management_tool"),
    ),
    "publishing: an issue as the person, once the code is entered": (
        (PUBLISHING, "test_issue_is_published_as_the_person_and_read_back"),
        (
            PUBLISHING,
            "test_declined_or_expired_authorisation_returns_to_the_review",
        ),
        (CONTRIBUTION, "test_permission_lost_while_github_waits_publishes_nothing"),
    ),
    "publishing: blocks and flags come before the approval": (
        (
            PUBLISHING,
            "test_published_text_blocks_private_text_and_asks_about_names",
        ),
        (PUBLISHING, "test_only_added_lines_are_scanned_and_names_need_a_tick"),
    ),
    "publishing: exact bytes in the text and in every file": (
        (PUBLISHING, "test_one_changed_byte_in_text_or_file_needs_a_new_review"),
        (PUBLISHING, "test_a_published_text_or_head_that_differs_shows_no_link"),
    ),
    "publishing: two approvals, nothing public before the second": (
        (
            PUBLISHING,
            "test_pull_request_needs_two_approvals_and_publishes_the_approved_files",
        ),
        (PUBLISHING, "test_nothing_is_public_without_the_second_approval"),
        (PUBLISHING, "test_a_person_can_discard_a_prepared_change"),
        (CONTRIBUTION, "test_the_second_approval_checks_access_again"),
        (CONTRIBUTION, "test_monitor_discards_a_change_nobody_approved"),
    ),
    "publishing: the run gets the description and the commit only": (
        (
            PUBLISHING,
            "test_the_run_gets_the_description_and_the_commit_and_nothing_else",
        ),
    ),
    "publishing: unsafe files end the run before a second approval": (
        (PUBLISHING, "test_unsafe_files_are_rejected_before_the_second_approval"),
        (CONTRIBUTION, "test_file_checks_refuse_what_a_change_may_not_touch"),
        (CONTRIBUTION, "test_file_checks_bound_the_size_of_a_change"),
    ),
    "publishing: the token is used once and kept nowhere": (
        (PUBLISHING, "test_no_token_survives_the_publication"),
        (PUBLISHING, "test_a_refusal_or_a_lost_answer_drops_the_token_too"),
        (PUBLISHING, "test_the_refresh_token_is_never_bound"),
    ),
    "publishing: a token of another app is refused": (
        (PUBLISHING, "test_a_token_from_another_app_is_refused"),
    ),
    "publishing: the authorisation is used only on the fork and the destination": (
        (
            PUBLISHING,
            "test_the_authorisation_reaches_only_the_destination_and_the_persons_fork",
        ),
    ),
    "publishing: ceiling and limits refuse before anything starts": (
        (PUBLISHING, "test_ceiling_and_limits_refuse_before_anything_starts"),
        (PUBLISHING, "test_issues_that_wait_for_a_code_count_against_the_week"),
    ),
    "publishing: an unfinished authorisation is cleared in the background": (
        (
            PUBLISHING,
            "test_an_authorisation_nobody_finished_is_cleared_in_the_background",
        ),
        (PUBLISHING, "test_turning_publishing_off_keeps_reading_and_discarding"),
    ),
    "publishing: the audit log tells an attempt from a publication": (
        (PUBLISHING, "test_the_audit_log_tells_an_attempt_from_a_publication"),
    ),
    "publishing: what is public is read back and never sent again": (
        (PUBLISHING, "test_a_published_text_or_head_that_differs_shows_no_link"),
        (
            PUBLISHING,
            "test_a_lost_answer_is_read_back_from_public_data_and_never_sent_again",
        ),
        (PUBLISHING, "test_states_come_from_public_data_without_a_token"),
    ),
    "publishing: a missing fork or installation is a step": (
        (
            PUBLISHING,
            "test_missing_fork_or_installation_is_a_step_and_nothing_is_opened",
        ),
        (PUBLISHING, "test_public_text_and_commits_carry_no_account_data"),
    ),
    "publishing: only under the GitHub account the person approved": (
        (BOUNDARIES, "test_github_naming_another_account_publishes_nothing"),
        (BOUNDARIES, "test_a_review_without_a_github_name_cannot_be_approved"),
        (BOUNDARIES, "test_a_changed_github_account_is_asked_about_again"),
    ),
    "publishing: the code goes on only in the tab that approved": (
        (BOUNDARIES, "test_only_the_tab_that_asked_for_the_code_can_go_on"),
        (BOUNDARIES, "test_a_token_that_arrives_for_an_earlier_try_is_not_used"),
        (GUIDING, "test_an_answer_never_passes_on_a_code_to_enter_at_github"),
    ),
    "publishing: no error report carries a token or a code": (
        (BOUNDARIES, "test_an_unexpected_failure_reports_no_token_and_no_code"),
        (BOUNDARIES, "test_no_frame_on_the_way_to_github_holds_a_secret"),
        (
            BOUNDARIES,
            "test_a_failure_while_the_token_is_held_reports_nothing_of_it",
        ),
    ),
    "publishing: what GitHub opened is shown while it is unconfirmed": (
        (BOUNDARIES, "test_a_post_that_differs_is_shown_with_where_it_is"),
        (BOUNDARIES, "test_nothing_found_has_its_own_reason"),
        (BOUNDARIES, "test_a_title_is_brought_to_one_form_before_it_is_signed"),
    ),
    "publishing: the change shown is the change published": (
        (BOUNDARIES, "test_a_change_nobody_can_see_is_not_offered"),
        (BOUNDARIES, "test_a_file_the_run_did_not_change_is_left_out"),
        (BOUNDARIES, "test_added_lines_are_scanned_like_public_text"),
        (BOUNDARIES, "test_paths_a_run_may_not_change"),
    ),
    "publishing: limits count what was published, reads stay few": (
        (BOUNDARIES, "test_drafts_do_not_hide_what_was_published_from_the_limits"),
        (BOUNDARIES, "test_a_person_starts_a_bounded_number_of_drafts_a_day"),
        (BOUNDARIES, "test_ten_open_publications_are_read_with_one_request"),
        (BOUNDARIES, "test_the_background_pass_rests_while_nothing_is_watched"),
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
