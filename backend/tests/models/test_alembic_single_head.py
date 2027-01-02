"""Guard: the Alembic revision graph must always have exactly one head.

This is a pure graph test. It reads the migration scripts off disk with
``alembic.script.ScriptDirectory`` and never opens a database connection, so it
runs in a plain ``pytest`` invocation with no Postgres available.

Why it exists: multiple feature branches each parented a new revision on the
same main head, then a later branch added a merge revision while another branch
turned its own DDL revision into a merge over the same parents. Both branches
passed CI in isolation; merging them produced two heads and
``alembic upgrade head`` failed with "Multiple head revisions are present",
which broke database init on main. A per-branch head count catches that at the
merge commit instead of after it lands.
"""

from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

# backend/tests/models/ -> backend/preloop/models/
ALEMBIC_ROOT = Path(__file__).resolve().parents[2] / "preloop" / "models"


def _script_directory() -> ScriptDirectory:
    """Load the migration graph from disk without touching a database."""
    config = Config(str(ALEMBIC_ROOT / "alembic.ini"))
    # script_location in alembic.ini is relative to the models package.
    config.set_main_option("script_location", str(ALEMBIC_ROOT / "alembic"))
    return ScriptDirectory.from_config(config)


def test_alembic_has_exactly_one_head() -> None:
    """Fail loudly, naming the heads, if the revision graph forked."""
    script = _script_directory()
    heads = script.get_heads()

    if len(heads) != 1:
        details = []
        for head in heads:
            revision = script.get_revision(head)
            down = revision.down_revision or "<base>"
            details.append(
                f"  - {head} ({Path(revision.path).name}, down_revision={down!r})"
            )
        raise AssertionError(
            f"Expected exactly 1 Alembic head, found {len(heads)}:\n"
            + "\n".join(details)
            + "\n\nTwo or more branches added revisions on the same parent, or "
            "two merge revisions were created for the same fork. "
            "`alembic upgrade head` cannot run in this state. Re-parent the "
            "newest revision onto the current head, or keep a single merge "
            "revision, so the graph converges again."
        )


def test_alembic_head_is_reachable_from_base() -> None:
    """Every revision must be walkable base -> head (no orphan branches)."""
    script = _script_directory()
    heads = script.get_heads()
    # A forked graph is already reported by test_alembic_has_exactly_one_head;
    # don't stack a second, more confusing failure on top of it.
    if len(heads) != 1:
        pytest.skip(f"graph has {len(heads)} heads; see the single-head test")
    head = heads[0]

    walked = {revision.revision for revision in script.walk_revisions("base", head)}
    all_revisions = {revision.revision for revision in script.walk_revisions()}

    orphans = sorted(all_revisions - walked)
    assert not orphans, (
        "Revisions are not reachable from the single head "
        f"{head!r}: {orphans}. They are detached from the migration graph."
    )


def test_rolling_upgrade_path_is_linear() -> None:
    """Rolling upgrades follow one parent at a time back to the supported floor."""
    script = _script_directory()
    baseline = "20270216_tool_sets"
    revision = script.get_current_head()
    assert revision is not None
    while revision != baseline:
        step = script.get_revision(revision)
        assert step is not None, f"Missing rollout revision {revision}"
        assert not step.dependencies, f"Unexpected dependency at {step.revision}"
        assert isinstance(step.down_revision, str), (
            f"Expected a single parent for {step.revision} down to {baseline}"
        )
        revision = step.down_revision


def test_flow_runners_revision_chains_onto_approval_rule_context() -> None:
    """Preserve published chains and converge on one migration head."""
    script = _script_directory()
    runners = script.get_revision("20260817_add_flow_runners")
    assert runners.down_revision == "20260806_approval_rule_ctx"
    ingest = script.get_revision("20260818_usage_ingest_conv")
    assert ingest.down_revision == "20260817_add_flow_runners"
    toggles = script.get_revision("20260818_notify_toggles")
    assert toggles.down_revision == "20260818_usage_ingest_conv"
    evidence = script.get_revision("20260821_flow_exec_evidence")
    assert evidence.down_revision == "20260818_notify_toggles"
    alias_audit = script.get_revision("20260822_alias_collision_audit")
    assert alias_audit.down_revision == "20260821_flow_exec_evidence"
    user_avatar = script.get_revision("20260830_user_avatar")
    assert user_avatar.down_revision == "20260822_alias_collision_audit"
    dismissals = script.get_revision("20260902_attention_dismiss")
    assert dismissals.down_revision == "20260830_user_avatar"
    failure_category = script.get_revision("20260903_failure_category")
    assert failure_category.down_revision == "20260902_attention_dismiss"
    flow_timeout = script.get_revision("20260903_flow_timeout")
    assert flow_timeout.down_revision == "20260903_failure_category"
    account_runner_pool = script.get_revision("20260904_acct_runner_pool")
    assert account_runner_pool.down_revision == "20260903_flow_timeout"
    workspace = script.get_revision("20260904_flow_exec_workspace")
    assert workspace.down_revision == "20260904_acct_runner_pool"
    notifications = script.get_revision("20260904_flow_notifications")
    assert notifications.down_revision == "20260904_flow_exec_workspace"
    cli_session = script.get_revision("20260905_flow_cli_session")
    assert cli_session.down_revision == "20260904_flow_notifications"
    heartbeat = script.get_revision("20260905_control_heartbeat")
    assert heartbeat.down_revision == "20260905_flow_cli_session"
    viewed_uniq = script.get_revision("20260906_ae_viewed_uniq")
    assert viewed_uniq.down_revision == "20260905_control_heartbeat"
    feedback = script.get_revision("20260906_flow_feedback")
    assert feedback.down_revision == "20260906_ae_viewed_uniq"
    halt = script.get_revision("20260906_account_halt")
    assert halt.down_revision == "20260906_flow_feedback"
    durability = script.get_revision("20260906_halt_durability")
    assert durability.down_revision == "20260906_account_halt"
    runner_caps = script.get_revision("20260906_runner_caps")
    assert runner_caps.down_revision == "20260906_flow_feedback"
    artifacts = script.get_revision("20260906_flow_artifacts")
    assert artifacts.down_revision == "20260906_flow_feedback"
    runner_merged = script.get_revision("20260906_runner_artifact_merge")
    assert set(runner_merged.down_revision) == {
        "20260906_runner_caps",
        "20260906_flow_artifacts",
    }
    halt_merged = script.get_revision("20260906_halt_artifact_merge")
    assert set(halt_merged.down_revision) == {
        "20260906_halt_durability",
        "20260906_flow_artifacts",
    }
    launch_intent = script.get_revision("20260906_halt_launch_intent")
    assert launch_intent.down_revision == "20260906_halt_artifact_merge"
    joined = script.get_revision("20260906_halt_runner_merge")
    assert set(joined.down_revision) == {
        "20260906_halt_launch_intent",
        "20260906_runner_artifact_merge",
    }
    approval_api_key = script.get_revision("20260906_approval_api_key")
    assert approval_api_key.down_revision == "20260906_halt_runner_merge"
    capabilities = script.get_revision("20260906_publication_caps")
    assert capabilities.down_revision == "20260906_flow_artifacts"
    publication = script.get_revision("20260906_pub_caps_merge")
    assert set(publication.down_revision) == {
        "20260906_approval_api_key",
        "20260906_publication_caps",
    }
    lifecycle = script.get_revision("20260906_issue_lifecycle")
    assert lifecycle.down_revision == "20260906_flow_artifacts"
    lifecycle_joined = script.get_revision("20260906_lifecycle_key_merge")
    assert set(lifecycle_joined.down_revision) == {
        "20260906_pub_caps_merge",
        "20260906_issue_lifecycle",
    }
    receipt = script.get_revision("20260907_evidence_receipt")
    assert receipt.down_revision == "20260906_lifecycle_key_merge"
    maintenance = script.get_revision("20260907_security_maintenance")
    assert maintenance.down_revision == "20260906_lifecycle_key_merge"
    joined = script.get_revision("20260907_sm_evidence_merge")
    assert set(joined.down_revision) == {
        "20260907_security_maintenance",
        "20260907_evidence_receipt",
    }
    pending_item = script.get_revision("20260907_sm_pending_item")
    assert pending_item.down_revision == "20260907_sm_evidence_merge"
    sweep_cursor = script.get_revision("20260907_sm_sweep_cursor")
    assert sweep_cursor.down_revision == "20260907_sm_pending_item"
    structured_answer = script.get_revision("20260908_structured_answer")
    assert structured_answer.down_revision == "20260907_sm_sweep_cursor"
    approval_park = script.get_revision("20260908_approval_park")
    assert approval_park.down_revision == "20260908_structured_answer"
    event_webhooks = script.get_revision("20260908_event_webhooks")
    assert event_webhooks.down_revision == "20260908_approval_park"
    delivery_key = script.get_revision("20260908_webhook_delivery_key")
    assert delivery_key.down_revision == "20260908_event_webhooks"
    retention = script.get_revision("20260910_retention_hold")
    assert retention.down_revision == "20260908_webhook_delivery_key"
    audit_chain = script.get_revision("20260910_audit_chain")
    assert audit_chain.down_revision == "20260910_retention_hold"
    operator_notes = script.get_revision("20260910_operator_notes")
    assert operator_notes.down_revision == "20260910_audit_chain"
    control_connection = script.get_revision("20260912_control_connection")
    assert control_connection.down_revision == "20260910_operator_notes"
    repricing_job = script.get_revision("20260913_repricing_job")
    assert repricing_job.down_revision == "20260912_control_connection"
    billing = script.get_revision("20260912_billing_ops")
    assert billing.down_revision == "20260910_operator_notes"
    durable = script.get_revision("20260912_history_floor")
    assert durable.down_revision == "20260912_billing_ops"
    hosted = script.get_revision("20260912_hosted_spend")
    assert hosted.down_revision == "20260912_history_floor"
    pricing_merge = script.get_revision("20260914_pricing_merge")
    assert set(pricing_merge.down_revision) == {
        "20260913_repricing_job",
        "20260912_hosted_spend",
    }
    queued_reason = script.get_revision("20260915_queued_reason")
    assert queued_reason.down_revision == "20260914_pricing_merge"
    lineage = script.get_revision("20260915_execution_lineage")
    assert lineage.down_revision == "20260914_pricing_merge"
    queued_lineage = script.get_revision("20260915_queued_lineage_merge")
    assert set(queued_lineage.down_revision) == {
        "20260915_queued_reason",
        "20260915_execution_lineage",
    }
    callable_flows = script.get_revision("20260915_flow_callable_flows")
    assert callable_flows.down_revision == "20260915_queued_lineage_merge"
    session_hold = script.get_revision("20260915_session_hold")
    assert session_hold.down_revision == "20260915_flow_callable_flows"
    note_author = script.get_revision("20260915_agent_note_author")
    assert note_author.down_revision == "20260915_session_hold"
    child_park = script.get_revision("20260915_child_park")
    assert child_park.down_revision == "20260915_agent_note_author"
    redispatch_backoff = script.get_revision("20260915_redispatch_backoff")
    assert redispatch_backoff.down_revision == "20260915_child_park"
    session_search = script.get_revision("20260915_session_search")
    assert session_search.down_revision == "20260915_redispatch_backoff"
    session_embedding = script.get_revision("20260915_session_embedding")
    assert session_embedding.down_revision == "20260915_session_search"
    session_parent = script.get_revision("20260915_session_parent")
    assert session_parent.down_revision == "20260915_session_embedding"
    session_backfill = script.get_revision("20260915_session_backfill")
    assert session_backfill.down_revision == "20260915_session_parent"
    ephemeral_runner = script.get_revision("20260916_ephemeral_runner")
    assert ephemeral_runner.down_revision == "20260915_session_backfill"
    session_saved_search = script.get_revision("20260916_session_saved_search")
    assert session_saved_search.down_revision == "20260916_ephemeral_runner"
    embedding_scope = script.get_revision("20260916_embedding_scope")
    assert embedding_scope.down_revision == "20260916_session_saved_search"
    runner_concurrency = script.get_revision("20260916_runner_concurrency")
    assert runner_concurrency.down_revision == "20260916_embedding_scope"
    trial_prompt = script.get_revision("20260916_trial_prompt")
    assert trial_prompt.down_revision == "20260916_runner_concurrency"
    onboarding_claim = script.get_revision("20260917_onboarding_claim")
    assert onboarding_claim.down_revision == "20260916_trial_prompt"
    plan_choice = script.get_revision("20260917_plan_choice")
    assert plan_choice.down_revision == "20260917_onboarding_claim"
    auth_generation = script.get_revision("20260921_auth_generation")
    assert auth_generation.down_revision == "20260917_plan_choice"
    session_artifact = script.get_revision("20260924_session_artifact")
    assert session_artifact.down_revision == "20260921_auth_generation"
    browser_step_idx = script.get_revision("20260924_browser_step_idx")
    assert browser_step_idx.down_revision == "20260924_session_artifact"
    usage_principal_ts = script.get_revision("20260924_usage_principal_ts")
    assert usage_principal_ts.down_revision == "20260924_browser_step_idx"
    exec_log_type_ts = script.get_revision("20260927_exec_log_type_ts")
    assert exec_log_type_ts.down_revision == "20260924_usage_principal_ts"
    review_instructions = script.get_revision("20260927_review_instructions")
    assert review_instructions.down_revision == "20260927_exec_log_type_ts"
    copilot_import = script.get_revision("20260927_copilot_import")
    assert copilot_import.down_revision == "20260927_review_instructions"
    spend_outliers = script.get_revision("20260927_spend_outliers")
    assert spend_outliers.down_revision == "20260927_copilot_import"
    issue_cost_rollup = script.get_revision("20260927_issue_cost_rollup")
    assert issue_cost_rollup.down_revision == "20260927_spend_outliers"
    policy_notice_hit = script.get_revision("20260927_policy_notice_hit")
    assert policy_notice_hit.down_revision == "20260927_issue_cost_rollup"
    cli_login_session = script.get_revision("20260928_cli_session")
    assert cli_login_session.down_revision == "20260927_policy_notice_hit"
    account_hierarchy = script.get_revision("20260928_account_hierarchy")
    assert account_hierarchy.down_revision == "20260928_cli_session"
    access_grants = script.get_revision("20260928_access_grants")
    assert access_grants.down_revision == "20260928_account_hierarchy"
    person_membership = script.get_revision("20260928_person_membership")
    assert person_membership.down_revision == "20260928_access_grants"
    person_backfill = script.get_revision("20260928_person_backfill")
    assert person_backfill.down_revision == "20260928_person_membership"
    person_constraints = script.get_revision("20260928_person_constraints")
    assert person_constraints.down_revision == "20260928_person_backfill"
    share_tag_rule = script.get_revision("20260928_share_tag_rule")
    assert share_tag_rule.down_revision == "20260928_person_constraints"
    issue_cost_accuracy = script.get_revision("20260927_issue_cost_accuracy")
    assert issue_cost_accuracy.down_revision == "20260928_share_tag_rule"
    artifact_kinds = script.get_revision("20261001_artifact_kinds_labels")
    assert artifact_kinds.down_revision == "20260927_issue_cost_accuracy"
    session_cwd = script.get_revision("20261002_runtime_session_cwd")
    assert session_cwd.down_revision == "20261001_artifact_kinds_labels"
    resume_root_idx = script.get_revision("20261003_resume_root_idx")
    assert resume_root_idx.down_revision == "20261002_runtime_session_cwd"
    managed_oauth = script.get_revision("20261002_managed_oauth")
    assert managed_oauth.down_revision == "20261003_resume_root_idx"
    chat_connections = script.get_revision("20261002_chat_connections")
    assert chat_connections.down_revision == "20261002_managed_oauth"
    issue_extid = script.get_revision("20261003_issue_extid_unique")
    assert issue_extid.down_revision == "20261002_chat_connections"
    artifact_created = script.get_revision("20261004_artifact_created_idx")
    assert artifact_created.down_revision == "20261003_issue_extid_unique"
    audit_lookup = script.get_revision("20261004_audit_lookup_idx")
    assert audit_lookup.down_revision == "20261004_artifact_created_idx"
    copilot_user_mapping = script.get_revision("20261004_copilot_user_mapping")
    assert copilot_user_mapping.down_revision == "20261004_audit_lookup_idx"
    ci_principal = script.get_revision("20261004_ci_principal")
    assert ci_principal.down_revision == "20261004_audit_lookup_idx"
    ci_merge = script.get_revision("20261004_ci_copilot_merge")
    assert set(ci_merge.down_revision) == {
        "20261004_ci_principal",
        "20261004_copilot_user_mapping",
    }
    discovery = script.get_revision("20261003_discovery_candidates")
    assert discovery.down_revision == "20261004_ci_copilot_merge"
    artifact_avail = script.get_revision("20261004_artifact_avail_idx")
    assert artifact_avail.down_revision == "20261003_discovery_candidates"
    ci_execution = script.get_revision("20261004_ci_execution_binding")
    assert ci_execution.down_revision == "20261003_discovery_candidates"
    ci_execution_merge = script.get_revision("20261004_ci_exec_artifact_merge")
    assert set(ci_execution_merge.down_revision) == {
        "20261004_ci_execution_binding",
        "20261004_artifact_avail_idx",
    }
    ci_subscription = script.get_revision("20261004_ci_subscription_binding")
    assert ci_subscription is not None
    assert ci_subscription.down_revision == "20261004_ci_exec_artifact_merge"
    receipt = script.get_revision("20261009_oauth_receipt_anchor")
    assert receipt.down_revision == "20261004_ci_subscription_binding"
    collisions = script.get_revision("20261009_mcp_tool_shadow_prefix")
    assert collisions is not None
    assert collisions.down_revision == "20261009_oauth_receipt_anchor"
    access = script.get_revision("20261009_access_rule_generation")
    assert access.down_revision == "20261009_mcp_tool_shadow_prefix"
    gateway_subject = script.get_revision("20261009_gateway_subject")
    assert gateway_subject.down_revision == "20261009_access_rule_generation"
    grant = script.get_revision("20261009_grant_consent_index")
    assert grant.down_revision == "20261009_gateway_subject"
    observation = script.get_revision("20261009_discovery_observation")
    assert observation.down_revision == "20261009_grant_consent_index"
    sharing = script.get_revision("20261009_resource_sharing_intent")
    assert sharing.down_revision == "20261009_discovery_observation"
    callback = script.get_revision("20261010_callback_receipt")
    assert callback.down_revision == "20261009_resource_sharing_intent"
    readiness = script.get_revision("20261010_ticket_readiness")
    assert readiness is not None
    assert readiness.down_revision == "20261010_callback_receipt"
    gateway_idp = script.get_revision("20261010_gateway_idp")
    assert gateway_idp.down_revision == "20261010_ticket_readiness"
    anthropic_import = script.get_revision("20261010_anthropic_import")
    assert anthropic_import.down_revision == "20261010_gateway_idp"
    otlp_ingest = script.get_revision("20261010_otlp_telemetry_ingest")
    assert otlp_ingest.down_revision == "20261010_anthropic_import"
    harness_inventory = script.get_revision("20261011_harness_inventory")
    assert harness_inventory.down_revision == "20261010_otlp_telemetry_ingest"
    harness_routing = script.get_revision("20261011_harness_routing")
    assert harness_routing.down_revision == "20261011_harness_inventory"
    runner_sessions = script.get_revision("20261011_runner_remote_sessions")
    assert runner_sessions.down_revision == "20261011_harness_routing"
    runner_presence = script.get_revision("20261011_runner_presence")
    assert runner_presence.down_revision == "20261011_runner_remote_sessions"
    result_schema = script.get_revision("20261011_flow_result_schema")
    assert result_schema.down_revision == "20261011_runner_presence"
    audit_outbox = script.get_revision("20261011_audit_outbox")
    assert audit_outbox.down_revision == "20261011_flow_result_schema"
    identity_schema = script.get_revision("20261012_identity_schema")
    assert identity_schema.down_revision == "20261011_audit_outbox"
    identity_backfill = script.get_revision("20261012_identity_backfill")
    assert identity_backfill.down_revision == "20261012_identity_schema"
    # The notes chain is re-parented onto the identity head so both features
    # share one linear history and the tree keeps a single head.
    note_delivery_event = script.get_revision("20261012_note_delivery_event")
    assert note_delivery_event.down_revision == "20261012_identity_backfill"
    note_receipts = script.get_revision("20261013_note_receipts")
    assert note_receipts.down_revision == "20261012_note_delivery_event"
    runner_scheduling = script.get_revision("20261011_runner_scheduling")
    assert runner_scheduling.down_revision == "20261013_note_receipts"
    desktop_views = script.get_revision("20261011_desktop_views")
    assert desktop_views.down_revision == "20261011_runner_scheduling"
    admin_activity = script.get_revision("20261013_admin_activity_idx")
    assert admin_activity.down_revision == "20261011_desktop_views"
    session_alias = script.get_revision("20261011_session_alias")
    assert session_alias.down_revision == "20261013_admin_activity_idx"
    gateway_agg = script.get_revision("20261014_gateway_agg_idx")
    assert gateway_agg.down_revision == "20261011_session_alias"
    execution_end = script.get_revision("20261014_execution_end_idx")
    assert execution_end.down_revision == "20261014_gateway_agg_idx"
    api_usage_autovacuum = script.get_revision("20261015_api_usage_autovacuum")
    assert api_usage_autovacuum.down_revision == "20261014_execution_end_idx"
    scope_nulls = script.get_revision("20261014_tool_config_scope_nulls")
    assert scope_nulls.down_revision == "20261015_api_usage_autovacuum"
    expected_devices = script.get_revision("20261014_expected_devices")
    assert expected_devices.down_revision == "20261014_tool_config_scope_nulls"
    policy_match = script.get_revision("20261014_policy_notice_match")
    assert policy_match.down_revision == "20261014_expected_devices"
    governance_review = script.get_revision("20261016_governance_review")
    assert governance_review.down_revision == "20261014_policy_notice_match"
    model_detail = script.get_revision("20261014_model_detail_idx")
    assert model_detail.down_revision == "20261016_governance_review"
    candidate = script.get_revision("20261017_gov_candidate_idx")
    assert candidate.down_revision == "20261014_model_detail_idx"
    hosted_credit = script.get_revision("20261018_hosted_credit")
    assert hosted_credit.down_revision == "20261017_gov_candidate_idx"
    thresholds = script.get_revision("20261019_gov_thresholds")
    assert thresholds.down_revision == "20261018_hosted_credit"
    jira_callback = script.get_revision("20261020_jira_callback")
    assert jira_callback.down_revision == "20261019_gov_thresholds"
    mcp_inventory = script.get_revision("20261021_mcp_inventory")
    assert mcp_inventory.down_revision == "20261020_jira_callback"
    runner_models = script.get_revision("20261021_runner_models")
    assert runner_models.down_revision == "20261020_jira_callback"
    device_fleet = script.get_revision("20261021_device_fleet")
    assert device_fleet.down_revision == "20261020_jira_callback"
    fleet_models_merge = script.get_revision("20261021_fleet_models_merge")
    assert set(fleet_models_merge.down_revision) == {
        "20261021_runner_models",
        "20261021_device_fleet",
    }
    inventory_merge = script.get_revision("20261021_mcp_fleet_merge")
    assert set(inventory_merge.down_revision) == {
        "20261021_mcp_inventory",
        "20261021_fleet_models_merge",
    }
    weekly_email = script.get_revision("20261022_weekly_report_email")
    assert weekly_email.down_revision == "20261021_mcp_fleet_merge"
    retry_index = script.get_revision("20261023_gov_retry_idx")
    assert retry_index.down_revision == "20261022_weekly_report_email"
    value_cache = script.get_revision("20261023_weekly_value_cache")
    assert value_cache.down_revision == "20261023_gov_retry_idx"
    member_reports = script.get_revision("20261024_weekly_members")
    assert member_reports.down_revision == "20261022_weekly_report_email"
    report_merge = script.get_revision("20261024_weekly_report_merge")
    assert set(report_merge.down_revision) == {
        "20261023_gov_retry_idx",
        "20261024_weekly_members",
    }
    value_merge = script.get_revision("20261025_weekly_value_merge")
    assert set(value_merge.down_revision) == {
        "20261023_weekly_value_cache",
        "20261024_weekly_report_merge",
    }
    owner_consent = script.get_revision("20261022_owner_consent")
    assert owner_consent.down_revision == "20261024_weekly_report_merge"
    consent_value_merge = script.get_revision("20261026_value_consent_merge")
    assert set(consent_value_merge.down_revision) == {
        "20261025_weekly_value_merge",
        "20261022_owner_consent",
    }
    chat_support = script.get_revision("20261027_chat_support")
    assert chat_support.down_revision == "20261026_value_consent_merge"
    admin_analytics = script.get_revision("20261027_admin_analytics")
    assert admin_analytics.down_revision == "20261026_value_consent_merge"
    chat_admin_merge = script.get_revision("20261028_chat_admin_merge")
    assert set(chat_admin_merge.down_revision) == {
        "20261027_chat_support",
        "20261027_admin_analytics",
    }
    verification = script.get_revision("20261028_obs_verification")
    assert verification.down_revision == "20261028_chat_admin_merge"
    governance_spend = script.get_revision("20261018_gov_spend_idx")
    assert governance_spend.down_revision == "20261028_obs_verification"
    unsealed = script.get_revision("20261029_audit_unsealed_idx")
    assert unsealed.down_revision == "20261018_gov_spend_idx"
    model_totals = script.get_revision("20261030_gateway_model_idx")
    assert model_totals.down_revision == "20261029_audit_unsealed_idx"
    live_activity = script.get_revision("20261031_live_activity")
    assert live_activity.down_revision == "20261030_gateway_model_idx"
    code_tools = script.get_revision("20261031_code_tool_idx")
    assert code_tools.down_revision == "20261030_gateway_model_idx"
    activity_merge = script.get_revision("20261031_activity_merge")
    assert set(activity_merge.down_revision) == {
        "20261031_live_activity",
        "20261031_code_tool_idx",
    }
    customer_usage = script.get_revision("20261101_customer_usage_idx")
    assert customer_usage.down_revision == "20261031_activity_merge"
    agent_usage = script.get_revision("20261102_agent_usage_idx")
    assert agent_usage.down_revision == "20261101_customer_usage_idx"
    restore_usage = script.get_revision("20261102_restore_usage_action")
    assert restore_usage.down_revision == "20261102_agent_usage_idx"
    parse_retry = script.get_revision("20261103_gov_parse_retry")
    assert parse_retry.down_revision == "20261102_restore_usage_action"
    session_permissions = script.get_revision("20261104_session_write_perms")
    assert session_permissions.down_revision == "20261103_gov_parse_retry"
    work_tools = script.get_revision("20261105_fleet_work_tools")
    assert work_tools.down_revision == "20261104_session_write_perms"
    cache_input = script.get_revision("20261106_anthropic_cache_input")
    assert cache_input.down_revision == "20261105_fleet_work_tools"
    command_lookup = script.get_revision("20261106_control_command_idx")
    assert command_lookup.down_revision == "20261106_anthropic_cache_input"
    work_ref = script.get_revision("20261106_fleet_work_ref_idx")
    assert work_ref.down_revision == "20261106_control_command_idx"
    annotations = script.get_revision("20261107_mcp_tool_annotations")
    assert annotations.down_revision == "20261106_fleet_work_ref_idx"
    capture_retry = script.get_revision("20261107_gov_capture_retry")
    assert capture_retry.down_revision == "20261107_mcp_tool_annotations"
    subscription_principal = script.get_revision("20261108_agent_sub_principal")
    assert subscription_principal.down_revision == "20261107_gov_capture_retry"
    turn_state = script.get_revision("20261107_session_turn_state")
    assert turn_state.down_revision == "20261108_agent_sub_principal"
    reachable = script.get_revision("20261108_control_reachable")
    assert reachable.down_revision == "20261107_session_turn_state"
    totals = script.get_revision("20261109_agent_usage_totals")
    assert totals.down_revision == "20261108_control_reachable"
    assessment = script.get_revision("20261110_assessment_pr_identity")
    assert assessment.down_revision == "20261109_agent_usage_totals"
    prune = script.get_revision("20261110_prune_api_usage_idx")
    assert prune.down_revision == "20261110_assessment_pr_identity"
    credential_backfill = script.get_revision("20261110_credential_backfill")
    assert credential_backfill.down_revision == "20261110_prune_api_usage_idx"
    credential_columns = script.get_revision("20261111_credential_columns")
    assert credential_columns.down_revision == "20261110_credential_backfill"
    media_timing = script.get_revision("20261110_media_timing")
    assert media_timing.down_revision == "20261111_credential_columns"
    flow_log_gateway_idx = script.get_revision("20261112_flow_log_gateway_idx")
    assert flow_log_gateway_idx.down_revision == "20261110_media_timing"
    delivery_report_policy = script.get_revision("20261112_delivery_report_policy")
    assert delivery_report_policy.down_revision == "20261112_flow_log_gateway_idx"
    activity_meta_bytes = script.get_revision("20261112_activity_meta_bytes")
    assert activity_meta_bytes.down_revision == "20261112_delivery_report_policy"
    agent_usage_replan = script.get_revision("20261112_agent_usage_replan")
    assert agent_usage_replan.down_revision == "20261112_activity_meta_bytes"
    upstream_mcp_oauth = script.get_revision("20261110_upstream_mcp_oauth")
    assert upstream_mcp_oauth.down_revision == "20261112_agent_usage_replan"
    forge_reconciliation = script.get_revision("20261112_forge_reconciliation")
    assert forge_reconciliation.down_revision == "20261110_upstream_mcp_oauth"
    enterprise_sso = script.get_revision("20261112_enterprise_sso")
    assert enterprise_sso.down_revision == "20261112_forge_reconciliation"
    pull_request_details = script.get_revision("20261113_pull_request_details")
    assert pull_request_details.down_revision == "20261112_enterprise_sso"
    owner_flow_subscription = script.get_revision("20261114_owner_flow_subscription")
    assert owner_flow_subscription.down_revision == "20261113_pull_request_details"
    startup_receipt = script.get_revision("20261115_startup_receipt")
    assert startup_receipt.down_revision == "20261114_owner_flow_subscription"
    group_grants = script.get_revision("20261114_sso_group_grants")
    assert group_grants.down_revision == "20261115_startup_receipt"
    enforcement = script.get_revision("20261115_sso_enforcement")
    assert enforcement.down_revision == "20261114_sso_group_grants"
    saml_certificate = script.get_revision("20261116_saml_sp_certificate")
    assert saml_certificate.down_revision == "20261115_sso_enforcement"
    realtime = script.get_revision("20261120_execution_realtime_seq")
    assert realtime.down_revision == "20261116_saml_sp_certificate"
    result_export = script.get_revision("20261122_execution_result_grant")
    assert result_export.down_revision == "20261120_execution_realtime_seq"
    offboarding = script.get_revision("20261117_membership_offboarding")
    assert offboarding.down_revision == "20261122_execution_result_grant"
    scim = script.get_revision("20261118_scim_provisioning")
    assert scim.down_revision == "20261117_membership_offboarding"
    at_rest = script.get_revision("20261119_credentials_at_rest")
    assert at_rest.down_revision == "20261118_scim_provisioning"
    exception_digest = script.get_revision("20261121_exception_digest")
    assert exception_digest.down_revision == "20261119_credentials_at_rest"
    rotation = script.get_revision("20261123_secret_rotation")
    assert rotation.down_revision == "20261121_exception_digest"
    redaction = script.get_revision("20261124_audit_row_redaction")
    assert redaction.down_revision == "20261123_secret_rotation"
    runner_share = script.get_revision("20261125_runner_share_grant")
    assert runner_share.down_revision == "20261124_audit_row_redaction"
    review_receipt = script.get_revision("20261126_review_receipt")
    assert review_receipt.down_revision == "20261125_runner_share_grant"
    rate_limit = script.get_revision("20261127_rate_limit_bucket")
    assert rate_limit.down_revision == "20261126_review_receipt"
    desktop_link = script.get_revision("20261128_session_desktop_link")
    assert desktop_link.down_revision == "20261127_rate_limit_bucket"
    retention_exec = script.get_revision("20261129_retention_exec_idx")
    assert retention_exec.down_revision == "20261128_session_desktop_link"
    report = script.get_revision("20261130_report_analysis_flag")
    assert report.down_revision == "20261129_retention_exec_idx"
    enforcement = script.get_revision("20261130_entitlement_enforcement")
    assert enforcement.down_revision == "20261129_retention_exec_idx"
    runner_approval = script.get_revision("20261130_runner_share_approval")
    assert runner_approval.down_revision == "20261129_retention_exec_idx"
    report_join = script.get_revision("20261201_report_runner_merge")
    assert set(report_join.down_revision) == {
        "20261130_report_analysis_flag",
        "20261130_runner_share_approval",
    }
    policy_join = script.get_revision("20261201_policy_runner_merge")
    assert set(policy_join.down_revision) == {
        "20261130_entitlement_enforcement",
        "20261130_runner_share_approval",
    }
    joined = script.get_revision("20261202_report_policy_merge")
    assert set(joined.down_revision) == {
        "20261201_report_runner_merge",
        "20261201_policy_runner_merge",
    }
    session_keys = script.get_revision("20261203_session_keys_idx")
    assert session_keys.down_revision == "20261202_report_policy_merge"
    retire = script.get_revision("20261204_ci_principal_retire")
    assert retire.down_revision == "20261203_session_keys_idx"
    dispatch_sink = script.get_revision("20261205_ci_dispatch_sink")
    assert dispatch_sink.down_revision == "20261204_ci_principal_retire"
    away_since = script.get_revision("20261206_session_away_since")
    assert away_since.down_revision == "20261205_ci_dispatch_sink"
    passkey_only = script.get_revision("20261207_user_passkey_only")
    assert passkey_only.down_revision == "20261206_session_away_since"
    assert (
        script.get_revision("20261208_user_mfa").down_revision == passkey_only.revision
    )
    platform_review = script.get_revision("20261208_platform_review")
    assert platform_review.down_revision == passkey_only.revision
    joined = script.get_revision("20261209_mfa_review_merge")
    assert set(joined.down_revision) == {
        "20261208_user_mfa",
        "20261208_platform_review",
    }
    bundle_registry = script.get_revision("20261113_bundle_registry")
    assert bundle_registry.down_revision == joined.revision
    rotation = script.get_revision("20261210_flow_webhook_rotation")
    assert rotation.down_revision == bundle_registry.revision
    external_approval = script.get_revision("20261210_external_approval")
    assert external_approval.down_revision == bundle_registry.revision
    external_grant_indexes = script.get_revision("20261211_external_grant_idx")
    assert external_grant_indexes.down_revision == external_approval.revision
    merged = script.get_revision("20261212_flow_approval_merge")
    assert set(merged.down_revision) == {
        rotation.revision,
        external_grant_indexes.revision,
    }
    registry = script.get_revision("20261116_tool_registry")
    assert registry.down_revision == merged.revision
    sign_in_policy = script.get_revision("20261116_sign_in_policy")
    assert sign_in_policy.down_revision == bundle_registry.revision
    joined_policy = script.get_revision("20261213_flow_signin_merge")
    assert set(joined_policy.down_revision) == {
        merged.revision,
        sign_in_policy.revision,
    }
    joined_registry = script.get_revision("20261214_mcp_registry_merge")
    assert set(joined_registry.down_revision) == {
        registry.revision,
        joined_policy.revision,
    }
    sign_in_approval = script.get_revision("20261212_sign_in_approval_merge")
    assert set(sign_in_approval.down_revision) == {
        sign_in_policy.revision,
        external_grant_indexes.revision,
    }
    flow_policy = script.get_revision("20261215_flow_policy_merge")
    assert set(flow_policy.down_revision) == {
        joined_policy.revision,
        sign_in_approval.revision,
    }
    tool_policy = script.get_revision("20261216_tool_policy_merge")
    assert set(tool_policy.down_revision) == {
        joined_registry.revision,
        flow_policy.revision,
    }
    # protects=one stack head; fails_when=extension and policy chains fork;
    # no_claim=graph only, PostgreSQL DDL is exercised separately.
    extensions = script.get_revision("20261212_extensions")
    assert extensions.down_revision == external_grant_indexes.revision
    extension_merge = script.get_revision("20261215_extensions_merge")
    assert set(extension_merge.down_revision) == {
        extensions.revision,
        joined_registry.revision,
    }
    stack = script.get_revision("20261217_extensions_stack")
    assert set(stack.down_revision) == {extension_merge.revision, tool_policy.revision}
    indexes = script.get_revision("20261218_extension_obs_idx")
    assert indexes.down_revision == stack.revision
    grant_evidence = script.get_revision("20261217_grant_evidence_idx")
    assert grant_evidence.down_revision == tool_policy.revision
    joined_evidence = script.get_revision("20261219_ext_grant_merge")
    assert set(joined_evidence.down_revision) == {
        indexes.revision,
        grant_evidence.revision,
    }
    failure_category = script.get_revision("20261220_execution_failure")
    assert failure_category.down_revision == joined_evidence.revision
    denial_index = script.get_revision("20261220_denial_reason_idx")
    credentials = script.get_revision("20261220_exec_credentials")
    assert denial_index.down_revision == joined_evidence.revision
    assert credentials.down_revision == joined_evidence.revision
    records = script.get_revision("20261221_records_merge")
    assert set(records.down_revision) == {
        failure_category.revision,
        denial_index.revision,
        credentials.revision,
    }
    revisions = script.get_revision("20261222_flow_config_revision")
    assert revisions.down_revision == records.revision
    traffic = script.get_revision("20261223_api_traffic")
    assert traffic.down_revision == revisions.revision
    fingerprints = script.get_revision("20261224_seal_exec_fp")
    assert fingerprints.down_revision == traffic.revision
    readback = script.get_revision("20261225_review_readback")
    assert readback.down_revision == fingerprints.revision
    pins = script.get_revision("20261226_ext_approval_pin")
    assert pins.down_revision == readback.revision
    chat_flows = script.get_revision("20261227_chat_flows")
    assert chat_flows.down_revision == pins.revision
    conversations = script.get_revision("20261228_flow_conversations")
    assert conversations.down_revision == chat_flows.revision
    azure_vote = script.get_revision("20261229_azure_review_vote")
    assert azure_vote.down_revision == conversations.revision
    teams_delivery = script.get_revision("20261229_teams_delivery")
    assert teams_delivery.down_revision == azure_vote.revision
    azure_requests = script.get_revision("20261229_azure_reviews")
    assert azure_requests.down_revision == teams_delivery.revision
    extension_policy = script.get_revision("20261230_ext_enforcement")
    assert extension_policy.down_revision == azure_requests.revision
    chat_conversations = script.get_revision("20261229_chat_conversations")
    assert chat_conversations.down_revision == extension_policy.revision
    session_start_dir = script.get_revision("20261231_session_start_dir")
    assert session_start_dir.down_revision == chat_conversations.revision
    terminal_location = script.get_revision("20261230_terminal_location")
    assert terminal_location.down_revision == session_start_dir.revision
    subagent_role = script.get_revision("20261231_subagent_role")
    assert subagent_role.down_revision == terminal_location.revision
    extension_details = script.get_revision("20270101_extension_details")
    assert extension_details.down_revision == subagent_role.revision
    opening_prompt = script.get_revision("20270101_session_prompt")
    assert opening_prompt.down_revision == extension_details.revision
    extension_content = script.get_revision("20270102_extension_content")
    assert extension_content.down_revision == opening_prompt.revision
    extension_search = script.get_revision("20270103_extension_search")
    assert extension_search.down_revision == extension_content.revision
    native_approval_session = script.get_revision("20270103_native_approval_session")
    assert native_approval_session.down_revision == extension_search.revision
    mcp_extensions = script.get_revision("20270102_mcp_extensions")
    assert mcp_extensions.down_revision == native_approval_session.revision
    runner_flow_grant = script.get_revision("20270102_runner_flow_grant")
    assert runner_flow_grant.down_revision == mcp_extensions.revision
    flow_proposal = script.get_revision("20270104_flow_change_proposal")
    assert flow_proposal.down_revision == runner_flow_grant.revision
    definition = script.get_revision("20270104_execution_definition")
    assert definition.down_revision == flow_proposal.revision
    flow_state = script.get_revision("20270105_flow_state")
    assert flow_state.down_revision == definition.revision
    precheck = script.get_revision("20270105_flow_precheck")
    assert precheck.down_revision == flow_state.revision
    decisions = script.get_revision("20270106_extension_decisions")
    assert decisions.down_revision == precheck.revision
    capabilities = script.get_revision("20270106_extension_capabilities")
    assert capabilities.down_revision == decisions.revision
    quota = script.get_revision("20270106_subscription_quota")
    assert quota.down_revision == capabilities.revision
    delivery = script.get_revision("20270107_ext_policy_delivery")
    assert delivery.down_revision == quota.revision
    guide = script.get_revision("20270108_user_guide_preference")
    assert guide.down_revision == delivery.revision
    claude_org = script.get_revision("20270108_claude_org_connection")
    assert claude_org.down_revision == guide.revision
    outcomes = script.get_revision("20270109_outcomes")
    assert outcomes.down_revision == claude_org.revision
    tool_call_index = script.get_revision("20270110_audit_tool_call_ts_idx")
    assert tool_call_index.down_revision == outcomes.revision
    approval_history = script.get_revision("20270111_keep_approval_history")
    assert approval_history.down_revision == tool_call_index.revision
    approval_session_digest = script.get_revision("20270111_approval_session_digest")
    assert approval_session_digest.down_revision == tool_call_index.revision
    joined = script.get_revision("20270112_approval_merge")
    assert set(joined.down_revision) == {
        approval_history.revision,
        approval_session_digest.revision,
    }
    runtime_attempt = script.get_revision("20270111_flow_runtime_attempt")
    assert runtime_attempt.down_revision == approval_session_digest.revision
    final = script.get_revision("20270113_approval_runtime_merge")
    assert set(final.down_revision) == {joined.revision, runtime_attempt.revision}
    slack = script.get_revision("20270114_slack_app_workspace")
    assert slack.down_revision == final.revision
    personal = script.get_revision("20270115_chat_approval_prefs")
    assert personal.down_revision == slack.revision
    agent_approval = script.get_revision("20270116_agent_approval")
    assert agent_approval.down_revision == personal.revision
    timeout_decision = script.get_revision("20270117_approval_timeout")
    assert timeout_decision.down_revision == agent_approval.revision
    permission_pool = script.get_revision("20270118_permission_pool_idx")
    assert permission_pool.down_revision == timeout_decision.revision
    device = script.get_revision("20270118_discovery_device")
    assert device.down_revision == permission_pool.revision
    slack_app_id = script.get_revision("20270118_slack_app_id")
    assert slack_app_id.down_revision == device.revision
    agent_extensions = script.get_revision("20270119_subagent_extensions")
    assert agent_extensions.down_revision == slack_app_id.revision
    account_delete = script.get_revision("20270120_account_delete_fks")
    assert account_delete.down_revision == agent_extensions.revision
    approval_scope = script.get_revision("20270120_approval_scope")
    assert approval_scope.down_revision == account_delete.revision
    surviving_rows = script.get_revision("20270121_surviving_row_fks")
    assert surviving_rows.down_revision == approval_scope.revision
    classifier_verdict = script.get_revision("20270122_classifier_verdict")
    assert classifier_verdict.down_revision == surviving_rows.revision
    credit_indexes = script.get_revision("20270123_credit_expiry_index")
    assert credit_indexes.down_revision == classifier_verdict.revision
    flow_review = script.get_revision("20270123_flow_review")
    assert flow_review.down_revision == credit_indexes.revision
    summary_failure = script.get_revision("20270124_session_summary_failure")
    assert summary_failure.down_revision == flow_review.revision
    keep_warm = script.get_revision("20270124_local_model_keep_warm")
    assert keep_warm.down_revision == summary_failure.revision
    talk_turn_push = script.get_revision("20270125_talk_turn_push")
    assert talk_turn_push.down_revision == keep_warm.revision
    scope_grant = script.get_revision("20270125_approval_scope_grant")
    assert scope_grant.down_revision == talk_turn_push.revision
    attachment = script.get_revision("20270125_control_attachment")
    assert attachment.down_revision == scope_grant.revision
    branch_history = script.get_revision("20270125_default_branch_ci")
    assert branch_history.down_revision == attachment.revision
    human_items = script.get_revision("20270125_human_items")
    assert human_items.down_revision == branch_history.revision
    org_device = script.get_revision("20270126_claude_org_device")
    assert org_device.down_revision == human_items.revision
    org_policy = script.get_revision("20270127_claude_org_policy")
    assert org_policy.down_revision == org_device.revision
    runner_org_source = script.get_revision("20270127_runner_org_source")
    assert runner_org_source.down_revision == org_policy.revision
    org_block = script.get_revision("20270128_claude_org_block")
    assert org_block.down_revision == runner_org_source.revision
    seat_ownership = script.get_revision("20270128_claude_seat_ownership")
    assert seat_ownership.down_revision == org_block.revision
    execution_notes = script.get_revision("20270129_flow_execution_notes")
    assert execution_notes.down_revision == seat_ownership.revision
    device_stateless = script.get_revision("20270129_claude_device_stateless")
    assert device_stateless.down_revision == execution_notes.revision
    load_evidence = script.get_revision("20270129_extension_load_evidence")
    assert load_evidence.down_revision == execution_notes.revision
    merged = script.get_revision("20270130_org_evidence_merge")
    assert set(merged.down_revision) == {
        device_stateless.revision,
        load_evidence.revision,
    }
    supervision = script.get_revision("20270129_session_supervision")
    assert supervision.down_revision == merged.revision
    developer_scope = script.get_revision("20270207_developer_scope")
    assert developer_scope.down_revision == supervision.revision
    plugin_missing = script.get_revision("20270130_org_plugin_missing")
    assert plugin_missing.down_revision == developer_scope.revision
    runner_owner = script.get_revision("20270131_org_runner_owner")
    assert runner_owner.down_revision == plugin_missing.revision
    retained_login = script.get_revision("20270208_retained_subscription")
    assert retained_login.down_revision == runner_owner.revision
    agent_default_names = script.get_revision("20270201_agent_default_names")
    assert agent_default_names.down_revision == runner_owner.revision
    provider_subscriptions = script.get_revision("20270208_provider_subscriptions")
    assert provider_subscriptions.down_revision == runner_owner.revision
    provider_seats_merge = script.get_revision("20270209_provider_seats_merge")
    assert set(provider_seats_merge.down_revision) == {
        agent_default_names.revision,
        provider_subscriptions.revision,
    }
    agent_state_merge = script.get_revision("20270208_agent_state_merge")
    assert set(agent_state_merge.down_revision) == {
        retained_login.revision,
        agent_default_names.revision,
    }
    final_merge = script.get_revision("20270210_sub_agent_merge")
    assert set(final_merge.down_revision) == {
        provider_seats_merge.revision,
        agent_state_merge.revision,
    }
    device_hint = script.get_revision("20270211_login_identity_hint")
    assert device_hint.down_revision == final_merge.revision
    merge_identity = script.get_revision("20270212_login_merge_identity")
    assert merge_identity.down_revision == device_hint.revision
    seat_quota = script.get_revision("20270211_seat_quota_windows")
    assert seat_quota.down_revision == final_merge.revision
    subscription_merge = script.get_revision("20270213_sub_id_quota_merge")
    assert set(subscription_merge.down_revision) == {
        merge_identity.revision,
        seat_quota.revision,
    }
    blocking_wait = script.get_revision("20270214_blocking_wait")
    assert blocking_wait.down_revision == subscription_merge.revision
    client_usage = script.get_revision("20270214_oauth_mcp_usage")
    assert client_usage.down_revision == blocking_wait.revision
    tool_identity = script.get_revision("20270215_mcp_tool_identity")
    assert tool_identity.down_revision == client_usage.revision
    tool_sets = script.get_revision("20270216_tool_sets")
    assert tool_sets.down_revision == tool_identity.revision
    run_monitor = script.get_revision("20270217_run_monitor")
    assert run_monitor.down_revision == tool_sets.revision
    notice_classifier = script.get_revision("20270218_notice_hit_classifier")
    assert notice_classifier.down_revision == run_monitor.revision
    governor_policy = script.get_revision("20270217_flow_governor_policy")
    assert governor_policy.down_revision == notice_classifier.revision
    login_reason = script.get_revision("20270217_login_identity_reason")
    assert login_reason.down_revision == governor_policy.revision
    connections = script.get_revision("20270218_member_connections")
    assert connections.down_revision == login_reason.revision
    zero_priced = script.get_revision("20270217_zero_priced_idx")
    assert zero_priced.down_revision == connections.revision
    # protects=Codex scope extends the published migration chain;
    # fails_when=the new revision forks the graph or has the wrong parent;
    # no_claim=revision graph only, PostgreSQL DDL is tested separately.
    codex_managed_scope = script.get_revision("20270217_codex_managed_scope")
    assert codex_managed_scope.down_revision == zero_priced.revision
    set_rules = script.get_revision("20270217_tool_set_rules")
    assert set_rules.down_revision == codex_managed_scope.revision
    proposals = script.get_revision("20270218_policy_proposals")
    assert proposals.down_revision == set_rules.revision
    set_presets = script.get_revision("20270219_set_presets")
    assert set_presets.down_revision == proposals.revision
    # protects=main's browser observations stay on main's published parent;
    # fails_when=the observation revision is rewritten or re-parented.
    browser_observation = script.get_revision("20270220_browser_observation")
    assert browser_observation.down_revision == set_presets.revision
    sign_in_error = script.get_revision("20270221_sign_in_error")
    assert sign_in_error.down_revision == browser_observation.revision
    server_owners = script.get_revision("20270221_server_owners")
    assert server_owners.down_revision == sign_in_error.revision
    agent_key_header = script.get_revision("20270222_agent_key_header")
    assert agent_key_header.down_revision == server_owners.revision
    zero_status = script.get_revision("20270223_zero_status")
    assert zero_status.down_revision == agent_key_header.revision
    # protects=per-person console preferences extend the published chain;
    # fails_when=the new revision forks the graph or has the wrong parent;
    # no_claim=revision graph only, PostgreSQL DDL is tested separately.
    console_preference = script.get_revision("20270218_console_preference")
    assert console_preference.down_revision == zero_status.revision
    repair = script.get_revision("20270218_console_policy_repair")
    assert repair.down_revision == console_preference.revision
    set_repair = script.get_revision("20270219_console_set_repair")
    assert set_repair.down_revision == repair.revision
    # protects=databases already past the console chain gain the observation
    # table; fails_when=the forward repair is dropped or a second head appears.
    observation_repair = script.get_revision("20270220_console_obs_repair")
    assert observation_repair.down_revision == set_repair.revision
    sign_in_repair = script.get_revision("20270221_console_sign_in_repair")
    assert sign_in_repair.down_revision == observation_repair.revision
    flow_index = script.get_revision("20270222_console_flow_index")
    assert flow_index.down_revision == sign_in_repair.revision
    owner_repair = script.get_revision("20270222_console_owner_repair")
    assert owner_repair.down_revision == flow_index.revision
    key_repair = script.get_revision("20270222_console_key_repair")
    assert key_repair.down_revision == owner_repair.revision
    zero_repair = script.get_revision("20270223_console_zero_repair")
    assert zero_repair.down_revision == key_repair.revision
    holds = script.get_revision("agent_holds")
    assert holds.down_revision == zero_repair.revision
    sessions = script.get_revision("work_16")
    assert sessions.down_revision == holds.revision
    console_merge = script.get_revision("20270218_console_merge")
    assert console_merge.down_revision == sessions.revision
    reader_revisions = script.get_revision("20270219_reader_revisions")
    assert reader_revisions.down_revision == console_merge.revision
    invitation_exact_scope = script.get_revision("20270219_invitation_exact_scope")
    assert invitation_exact_scope.down_revision == reader_revisions.revision
    work_07 = script.get_revision("work_07")
    assert work_07.down_revision == invitation_exact_scope.revision
    work_28 = script.get_revision("work_28")
    assert work_28.down_revision == work_07.revision
    action_receipts = script.get_revision("action_receipts")
    assert action_receipts.down_revision == work_28.revision
    evidence_job = script.get_revision("evidence_job")
    assert evidence_job.down_revision == action_receipts.revision
    parent = evidence_job.revision
    for name in (
        "work_09",
        "work_36",
        "work_37",
        "work_39",
        "agent_settings",
        "agent_reservation",
        "20270219_console_outcome",
        "20270219_console_plan",
        "20270220_access_request",
        "work_13",
        "work_31",
        "budget_notice",
        "compliance_check",
        "console_views",
        "briefing_snapshot",
        "work_08",
        "account_delete_scope_fks",
        "message_source",
        "agent_access_request",
        "console_proposal_backfill",
        "extension_load_link",
        "extension_decision_revision",
        "flow_creation",
        "action_plan",
        "extension_receipt",
        "discovery_rule",
        "discovery_review",
        "contribution",
        "contribution_quota",
        "agent_access",
        # protects=databases already at agent_access gain the observation table.
        "20270220_console_obs_forward",
        "delivery_definition",
        "price_gap_dismissal",
        # Nullable unpriced counter on stored agent totals; no history scan.
        "agent_usage_unpriced",
        "price_gap_item_id_width",
        "20270221_console_sign_in_forward",
        "20270222_flow_index_forward",
        "20270222_console_owner_forward",
        "20270222_console_key_forward",
        "20270223_console_zero_forward",
        "20270224_briefing_traffic",
        "20270225_session_visibility",
        "20270226_activity_visibility",
        "20270227_fleet_principal",
        "20270228_inbox_sparse",
        "20270301_fleet_linked",
        "20270302_case_reads",
        "20270303_pull_cost",
        # Constant JSONB default on the per-person preference; no rewrite.
        "20270303_console_hidden",
        "20270303_audit_spend_reads",
        "20270304_builtin_prefix",
        "20270305_approval_routes",
        # One new table; no existing row changes.
        "20270305_server_request",
        # One new table and a unique index built without blocking writes.
        "20270219_signed_delivery",
        # Nullable columns and one constant-default counter; no rewrite.
        "20270306_mcp_sign_in_recovery",
        # Two new tables, two nullable columns and a wider source check.
        "20270306_sso_directory",
        # Constant defaults; updates only people who had switched pushes off.
        "20270307_notification_switches",
        # One new, empty queue table; no existing row changes.
        "20270306_pushed_branch",
        # One constant-default flag, set from a few audit rows; no rewrite.
        "20270307_timeout_choice",
        # Two new tables, one partitioned; no existing row changes.
        "20270307_gateway_call_body",
        # One new table; an account without a row keeps today's behaviour.
        "20270307_session_summary_setting",
        # Four price and date checks and a partial index on manual seats.
        "20270308_provider_prices",
        # One daily observation, with no backfill.
        "20270308_database_size",
        # Two partial audit log indexes built without blocking writes.
        "20270309_activity_feed_idx",
        # One nullable column, one relaxed NOT NULL and an index on the
        # per-person journal of agent changes; no existing row changes.
        "20270308_agent_acts_as_person",
        # Two new tables and one more allowed source of a message.
        "20270309_agent_guides",
        # One nullable self-reference on session_spawn, with its index.
        "20270310_spawn_continued",
        # Two partial audit log indexes built without blocking writes, again.
        "20270311_audit_identity",
        # One new table and an index on the small monthly ledger.
        "20270312_allowance_notice",
        # One constant-default switch on the agent settings, and two nullable
        # moments with three partial indexes on the small table of
        # contributions; no existing row changes and nothing is dropped.
        "20270313_publish_as_person",
        "20270310_mcp_code_execution",
        # Two new tables for REST API services; no existing row changes.
        "20270314_rest_api_services",
        "20270311_mcp_code_reviews",
        "20270312_mcp_code_policy",
        # One nullable column on the settings of a REST API.
        "20270315_rest_api_base_urls",
        # Two empty tables for owner approvals and execution receipts.
        "review_context_grant",
        "20270313_mcp_code_flows",
        # One new, empty table that counts attempts with stopped keys.
        "20270311_refused_credential",
        # One nullable column on the extension inventory.
        "20270314_ext_changed_at",
        # Two nullable columns on the approval request for corrected calls.
        "20270316_argument_edits",
        # One new, empty table for risk checks of extension text.
        "20270316_ext_risk_check",
        # One nullable column on the account for the note agents receive.
        "20270317_connection_note",
        # New encrypted mappings and nullable token family ids with concurrent indexes.
        "20270318_tool_placeholder",
        # One small partial index on receipts, built without blocking writes.
        "20270318_run_principal_idx",
        "20270319_proposal_notices",
        "20270320_note_revision",
        "20270319_runner_mcp",
        "20270319_notification_delivery",
        "20270319_answer_windows",
        "20270321_hosted_window",
        # Small indexes on the keys that name a run, built without blocking writes.
        "20270321_run_reference_idx",
        # One nullable counter on the rollups; existing buckets stay unknown.
        "20270322_rollup_cached",
        # An account switch and a concurrent index for the issue lookback.
        "20270322_velocity",
        # Nullable local name and settings revision for runner MCP updates.
        "20270323_runner_settings",
        # One encrypted subscription per approval, with partial queue indexes.
        "20270323_approval_wake",
        "20270323_private_mcp",
        "20270324_risk_destination",
        "discovery_start",
        # One new, empty table for console sign-ins; their refresh fills it.
        "20270323_console_session",
        # Two facts per stored hook; existing text is read after the deploy.
        "20270325_hook_ownership",
    ):
        assert script.get_revision(name).down_revision == parent
        parent = name
    assert script.get_heads() == [parent]
