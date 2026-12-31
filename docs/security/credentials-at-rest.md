# Credentials at rest

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in the open source Preloop. Some listed tables (for example single sign-on and SCIM) are created by the shared schema but only used by Preloop Enterprise or Preloop Cloud features.

Every credential Preloop stores in its database is either encrypted with the
server's key or kept only as a one-way hash. This page lists each stored column
that could hold a credential, how it is protected, and the database migration
that added that protection.

A test (`backend/tests/models/test_credentials_at_rest_doc.py`) fails when a
model gains a column whose name contains `secret`, `token`, `key`, `password`
or `credential` and this page has no row for it. Credentials inside JSON
documents are listed separately below. The test does not catch a JSON column
with a neutral name, so review new configuration documents by hand.

## Manage the encryption key

All encryption goes through `preloop.utils.encryption`, which uses Fernet
(symmetric authenticated encryption from the Python `cryptography` package).
The key is `SECURITY__ENCRYPTION_KEY`. If that is not set, Preloop derives a key
from `SECRET_KEY`. Set a dedicated `SECURITY__ENCRYPTION_KEY` for new
deployments.

There is one key for the whole deployment. Changing it makes stored
credentials unreadable, so rotate it only with a plan to re-encrypt them.

Three forms of protection appear in the tables below:

- **Fernet**: the column holds a Fernet token written by the service that owns
  it.
- **Reference**: the column points to a `secret_reference` row whose
  `encrypted_value` is a Fernet token (or a reference to an external secret
  manager).
- **Sealed**: the column type (`EncryptedText` or `SecretFieldsJSON` in
  `preloop.models.db.encrypted_types`) stores `enc:v1:<fernet token>` and
  decrypts on read, so application code sees plain text.

## Seal existing rows after an upgrade

Revision `20261119_credentials_at_rest` changes no data inside the migration
itself. It registers one backfill per sealed column in `agent_usage_backfill`.
After the deploy, the sync scheduler seals existing rows in committed batches
of 200, keeping a cursor per column. Rows that are already sealed are skipped,
so you can stop and rerun the backfill safely. Until it finishes, the
application reads both sealed and plain text values.

To run it by hand and see counts per column (never values):

```bash
python -m preloop.models.credential_encryption --dry-run   # count plain text values
python -m preloop.models.credential_encryption             # seal everything
```

The manual run scans every row, so it also seals values that an older release
wrote during a rolling upgrade.

Before you roll back to a release without encryption at rest, run
`python -m preloop.models.credential_encryption --decrypt`. That older release
cannot read sealed values.

### Turn on protected execution fingerprints

Flow executions keep *credential fingerprints* so Preloop can mask issued
credentials in captured output. Revision `20261224_seal_exec_fp` registers a
backfill that protects them with a keyed HMAC.

- New databases turn on protected writes right away.
- Existing installations stay in compatibility mode during a rolling upgrade.
  Old and new workers can both read the masking data of newly issued
  credentials, and the old unkeyed digests stay readable in storage.

Once every API, worker and scheduler runs the new release, run this from an
upgraded server that has the deployment key. It switches all writers together
and lets the scheduler seal the old prefixes and digests in batches:

```bash
python -m preloop.models.credential_encryption --enable-execution-fingerprints
```

New records keep the old reader's digest and prefix, Fernet-encrypted, next to
the deployment-keyed HMAC.

Before you start older workers again, run this on the new release and let it
finish. It switches writers back to compatibility mode, pauses the background
backfill and unseals the legacy digest. Old readers ignore the extra HMAC
field.

```bash
python -m preloop.models.credential_encryption --restore-execution-fingerprints
```

The global `--decrypt` command does the same switch and also unseals the other
credential columns. Both commands need the original deployment key.

## Credentials inside JSON documents

| Column | Fields sealed | Since |
| --- | --- | --- |
| `mcp_server.auth_config` | Every string under a secret key (`token`, `api_key`, `client_secret`, header values such as `Authorization`); endpoints, `client_id` and scopes stay readable | `20261119_credentials_at_rest` |
| `flow.webhook_config` | `webhook_secret`, `employee_secret`, `signing_secret`, `api_key` | `20261119_credentials_at_rest` |
| `approval_workflow.approval_config` | `webhook_secret`, `employee_secret`, `signing_secret`, `api_key` (AI approval provider key) | `20261119_credentials_at_rest` |
| `policy_snapshot.snapshot_data` | `mcp_servers[].auth_config` secrets, and `webhook_secret`, `employee_secret`, `signing_secret`, `api_key` anywhere else, kept for rollback | `20261119_credentials_at_rest` |
| `managed_agent_enrollment.discovered_config` | Every string under a key the redaction layer treats as sensitive (`apiKey`, `api_key`, `*_TOKEN`, `*_SECRET`, `authorization`, ...) | `20261119_credentials_at_rest` |
| `managed_agent_enrollment.managed_config` | Same as `discovered_config` | `20261119_credentials_at_rest` |
| `managed_agent_enrollment.backup_metadata` | Same as `discovered_config` | `20261119_credentials_at_rest` |

Other encrypted columns whose names do not match the test's name pattern:
`secret_reference.encrypted_value`, `support_conversation.contact_encrypted`,
`support_message.content_encrypted`,
`upstream_connection.encrypted_config` (member and service credentials),
`upstream_mcp_oauth_connection.replacement_encrypted` (a client registered again),
`upstream_mcp_oauth_transaction.context_encrypted` and
`oauth_connection_transaction.pkce_verifier_encrypted` (all Fernet).

## Legacy columns not mapped by the application

`ai_model.api_key`, `api_key.key` and `tracker.jira_webhook_secret` stay in
the database for rolling upgrades, but the application models no longer map
them. Revision
`20261110_credential_backfill` moved their values to `secret_reference` rows
or hashes; the release that drops them reruns that backfill first.

## Known plain text tokens (deferred)

`approval_request.approval_token`, `user_invitation.token` and
`registration_token.token` are random link tokens stored in plaintext. They
are looked up by equality and re-sent in reminders, so encrypting them needs a
lookup hash next to a sealed copy rather than a column type change. They are
tracked as follow-up work.

## Column audit

| Column | Protection | Since |
| --- | --- | --- |
| `account_signing_key.key_id` | Not a secret: identifier, dedupe or lookup key | `20260910_audit_chain_signing` |
| `account_signing_key.public_key` | Not a secret: public key | `20260910_audit_chain_signing` |
| `account_signing_key.private_key_encrypted` | Fernet | `20260910_audit_chain_signing` |
| `account_sso_connection.oidc_client_secret_ref_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20261112_enterprise_sso` |
| `account_sso_connection.saml_sp_signing_key_ref_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20261112_enterprise_sso` |
| `account_verified_domain.challenge_token` | Not a secret: published in DNS for domain verification | `20261112_enterprise_sso` |
| `activity_rollup.prompt_tokens` | Not a secret: count, type or timestamp | `20261031_live_activity` |
| `activity_rollup.completion_tokens` | Not a secret: count, type or timestamp | `20261031_live_activity` |
| `activity_rollup.cached_tokens` | Not a secret: count, type or timestamp | `20270322_rollup_cached` |
| `agent_access.credential_id` | UUID identifying the current managed credential for verification and revocation | `agent_access` |
| `agent_access.previous_credential_id` | UUID identifying the replaced credential for duplicate replacement detection | `agent_access` |
| `agent_control_command.repo_key` | Not a secret: identifier, dedupe or lookup key | `20270125_human_items` |
| `agent_usage_total.prompt_tokens` | Not a secret: count, type or timestamp | - |
| `agent_usage_total.completion_tokens` | Not a secret: count, type or timestamp | - |
| `agent_usage_total.total_tokens` | Not a secret: count, type or timestamp | - |
| `agent_usage_total.cache_read_tokens` | Not a secret: count, type or timestamp | - |
| `agent_usage_total.cache_write_tokens` | Not a secret: count, type or timestamp | - |
| `agent_usage_total.covered_prompt_tokens` | Not a secret: count, type or timestamp | - |
| `ai_model.credentials_secret_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20260308_add_secret_references_for_ai_models` |
| `anthropic_import_connection.secret_reference_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20261010_anthropic_import` |
| `anthropic_import_connection.key_hint` | Not a secret: last four characters | `20261010_anthropic_import` |
| `anthropic_import_connection.gateway_key_names` | Not a secret: key names | `20261010_anthropic_import` |
| `api_key.key_hash` | SHA-256 hash; plaintext column removed from the mapping by `20261110_credential_backfill` | `20260307_add_hashed_api_key_support` |
| `api_key.key_prefix` | Not a secret: display prefix | `20260307_add_hashed_api_key_support` |
| `api_key.credential_type` | Not a secret: metadata | `20261004_ci_principal` |
| `api_key.credential_version` | Not a secret: metadata | `20261004_ci_principal` |
| `refused_credential.key_hash` | SHA-256 hash of a stopped or deleted key, the same as `api_key.key_hash`. Used only to count refused attempts | `20270311_refused_credential` |
| `refused_credential.api_key_id` | Not a secret: identifier | `20270311_refused_credential` |
| `refused_credential.key_name` | Not a secret: the name its owner gave the key | `20270311_refused_credential` |
| `api_usage.api_key_id` | Not a secret: foreign key | `20260309_add_gateway_usage_fields` |
| `api_usage.prompt_tokens` | Not a secret: count, type or timestamp | `20260309_add_gateway_usage_fields` |
| `api_usage.completion_tokens` | Not a secret: count, type or timestamp | `20260309_add_gateway_usage_fields` |
| `api_usage.total_tokens` | Not a secret: count, type or timestamp | `20260309_add_gateway_usage_fields` |
| `api_usage.cache_read_tokens` | Not a secret: count, type or timestamp | `20260712_add_api_usage_accuracy_columns` |
| `api_usage.cache_creation_tokens` | Not a secret: count, type or timestamp | `20260712_add_api_usage_accuracy_columns` |
| `api_usage.reasoning_tokens` | Not a secret: count, type or timestamp | `20260712_add_api_usage_accuracy_columns` |
| `approval_request.api_key_id` | Not a secret: foreign key | `20260906_approval_api_key` |
| `approval_request.approval_token` | **Plaintext, deferred**: bearer token for approval links; looked up by equality and re-sent in reminders, so it needs a lookup hash plus a sealed copy | `20251105_initial_schema` |
| `approval_request.repo_key` | Not a secret: identifier, dedupe or lookup key | `20270125_human_items` |
| `approval_request.terminal_token_hash` | One-way hash (SHA-256) of the per-item terminal-answer token | `20270125_human_items` |
| `audit_chain_checkpoint.signing_key_id` | Not a secret: identifier, dedupe or lookup key | `20260910_audit_chain_signing` |
| `billing_operation.operation_key` | Not a secret: identifier, dedupe or lookup key | `20260912_billing_ops` |
| `browser_observation.browser_key` | HMAC-SHA256 pseudonym of a random browser nonce. The cookie and signing secret remain outside the table. | `20270220_browser_observation` |
| `browser_observation.session_key` | Domain-separated HMAC-SHA256 of the login session ID, empty for a signup without a session. No bearer token is stored. | `20270220_browser_observation` |
| `callback_key_binding.signing_key_digest` | Not a secret: identifier, dedupe or lookup key | `20261010_callback_receipt` |
| `claude_org_connection.enrollment_key_sealed` | Fernet | `20270128_claude_org_block` |
| `claude_org_connection.telemetry_key_sealed` | Fernet | `20270129_extension_load_evidence` |
| `chat_connection.credentials_encrypted` | Fernet | `20261002_chat_connections` |
| `chat_listener.lease_token` | Not a secret: lease ownership marker | `20261027_chat_support` |
| `chat_work.lease_token` | Not a secret: lease ownership marker | `20261002_chat_connections` |
| `ci_principal.credential_version` | Not a secret: metadata | `20261004_ci_principal` |
| `classifier_segment_state.segment_key` | One-way keyed hash (HMAC-SHA256 under a key derived from the account's encrypted sensitive-data salt); not a secret, a lookup key that reveals nothing about the text | `20270122_classifier_verdict` |
| `classifier_verdict.segment_key` | One-way keyed hash (HMAC-SHA256 under a key derived from the account's encrypted sensitive-data salt); not a secret, a lookup key that reveals nothing about the text | `20270122_classifier_verdict` |
| `claude_org_device.api_key_id` | Not a secret: foreign key | `20270126_claude_org_device` |
| `cli_clients.token_fingerprint` | One-way hash (fingerprint) | `20260710_add_cli_clients` |
| `console_plan_step.step_key` | Plaintext identifier from a fixed set of plan steps, unique within an account | `20270219_console_plan` |
| `copilot_import_connection.secret_reference_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20260927_copilot_import` |
| `copilot_import_connection.enterprise_secret_reference_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20260927_copilot_import` |
| `desktop_endpoint.created_by_api_key_id` | Not a secret: foreign key | `20261011_desktop_views` |
| `desktop_view.view_token_hash` | One-way hash | `20261011_desktop_views` |
| `desktop_view.token_expires_at` | Not a secret: count, type or timestamp | `20261011_desktop_views` |
| `discovery_review.event_key` | Digest used to deduplicate discovery events within an account | `discovery_review` |
| `exception_digest_state.exception_key` | Not a secret: identifier, dedupe or lookup key | `20261121_exception_digest` |
| `exception_digest_week.synthesis_tokens` | Not a secret: count, type or timestamp | `20261121_exception_digest` |
| `extension_decision_event.request_key` | Plaintext retry UUID scoped to the account and reviewer. The request digest must match before the original receipt can be returned. | `extension_decision_revision` |
| `fleet_finding.subject_key` | Not a secret: identifier, dedupe or lookup key | `20261021_device_fleet` |
| `fleet_finding.device_key` | Not a secret: identifier, dedupe or lookup key | `20261021_device_fleet` |
| `flow.webhook_secret_rotated_at` | Not a secret: rotation timestamp | `20261210_flow_webhook_rotation` |
| `flow_execution.initiating_ci_key_id` | Not a secret: foreign key | `20261004_ci_principal` |
| `flow_execution.credential_fingerprints` | HMAC-SHA256 with a deployment-derived key, Fernet-encrypted matching prefixes and byte lengths. Rollback and legacy SHA-256 digests and prefixes are Fernet-sealed. | `20261220_exec_credentials`, `20261224_seal_exec_fp` |
| `flow_execution.webhook_delivery_key` | Not a secret: identifier, dedupe or lookup key | `20260908_webhook_delivery_key` |
| `flow_execution.total_tokens` | Not a secret: count, type or timestamp | `20251118_add_execution_metrics_to_flow_execution` |
| `flow_feedback.event_key` | Not a secret: identifier, dedupe or lookup key | `20260906_flow_feedback` |
| `flow_runner.token_hash` | One-way hash | `20260817_add_flow_runners` |
| `flow_state.key` | Not a secret: the name of a flow state value | `20270105_flow_state` |
| `flow_thread.lease_token` | Not a secret: lease ownership marker | `20260906_flow_feedback` |
| `claude_org_connection.api_key_id` | Not a secret: foreign key | `20270108_claude_org_connection` |
| `claude_org_device.api_key_id` | Not a secret: foreign key | `20270126_claude_org_device` |
| `gateway_identity_provider.api_key_id` | Not a secret: foreign key | `20261010_gateway_idp` |
| `gateway_identity_provider.max_token_lifetime_seconds` | Not a secret: count, type or timestamp | `20261010_gateway_idp` |
| `gateway_subject.api_key_id` | Not a secret: foreign key | `20261009_gateway_subject` |
| `governance_session_digest.input_tokens` | Not a secret: count, type or timestamp | `20261016_governance_review` |
| `governance_session_digest.output_tokens` | Not a secret: count, type or timestamp | `20261016_governance_review` |
| `hosted_credit_ledger.operation_key` | Not a secret: identifier, dedupe or lookup key | `20261018_hosted_credit` |
| `hosted_spend_reservation.operation_key` | Not a secret: identifier, dedupe or lookup key | `20260912_hosted_spend` |
| `issue.key` | Not a secret: identifier, dedupe or lookup key | `20251105_initial_schema` |
| `issue_cost_execution.pr_key` | Not a secret: identifier, dedupe or lookup key | `20260927_issue_cost_rollup` |
| `issue_cost_execution.total_tokens` | Not a secret: count, type or timestamp | `20260927_issue_cost_rollup` |
| `issue_cost_pull_request.pr_key` | Not a secret: identifier, dedupe or lookup key | `20260927_issue_cost_rollup` |
| `issue_cost_rollup.issue_key` | Not a secret: identifier, dedupe or lookup key | `20260927_issue_cost_rollup` |
| `issue_cost_rollup.total_tokens` | Not a secret: count, type or timestamp | `20260927_issue_cost_rollup` |
| `managed_agent_ai_model_binding.config_key` | Not a secret: identifier, dedupe or lookup key | `20260406_managed_agent_model_bindings` |
| `managed_agent_credential.api_key_id` | Not a secret: foreign key | `20260311_managed_agent_identity` |
| `managed_agent_credential.credential_type` | Not a secret: metadata | `20260311_managed_agent_identity` |
| `managed_agent_credential.key_prefix` | Not a secret: identifier, dedupe or lookup key | `20260311_managed_agent_identity` |
| `managed_agent_enrollment.adapter_key` | Not a secret: identifier, dedupe or lookup key | `20260311_managed_agent_identity` |
| `mcp_server.agent_key_header` | Public HTTP header name used for dedicated keys on OAuth servers | `20270222_agent_key_header` |
| `model_price_overrides.prepaid_token_balance` | Not a secret: count, type or timestamp | `20260408_add_model_price_override_terms` |
| `notification_preferences.mobile_device_tokens` | Not a secret: push routing tokens, useful only with the server push credentials | `20251105_initial_schema` |
| `oauth_mcp_access_token.token_hash` | One-way hash | `20260213_add_oauth_mcp_tables` |
| `oauth_mcp_client.client_secret_hash` | One-way hash | `20260213_add_oauth_mcp_tables` |
| `oauth_mcp_client.client_secret_expires_at` | Not a secret: identifier, dedupe or lookup key | `20260213_add_oauth_mcp_tables` |
| `oauth_mcp_client.token_endpoint_auth_method` | Not a secret: count, type or timestamp | `20260213_add_oauth_mcp_tables` |
| `oauth_mcp_refresh_token.token_hash` | One-way hash | `20260213_add_oauth_mcp_tables` |
| `oauth_provider_configuration.client_secret_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20261002_managed_oauth` |
| `oauth_token.access_token_encrypted` | Fernet | `20260113_add_github_app_oauth_tables` |
| `oauth_token.refresh_token_encrypted` | Fernet | `20260113_add_github_app_oauth_tables` |
| `oauth_token.token_type` | Not a secret: count, type or timestamp | - |
| `oauth_token.refresh_token_expires_at` | Not a secret: count, type or timestamp | `20261002_managed_oauth` |
| `observation_verification.subject_key` | Not a secret: identifier, dedupe or lookup key | `20261028_observation_verification` |
| `optimization_job.scope_key` | SHA-256 fingerprint of the account, session, frozen turn selection, evidence digest and model identity. Legacy jobs use an empty string. | `work_08` |
| `optimization_job.viewer_key` | SHA-256 fingerprint of the account, member and permitted agent and flow scope. Access is checked again on read. Legacy jobs use an empty string. | `work_08` |
| `organization.webhook_secret` | Sealed (`EncryptedText`) | `20261119_credentials_at_rest` |
| `outcome_definition.dedupe_key` | Not a secret: names which call, run or reference field dedupes an outcome | `20270109_outcomes` |
| `outcome_event.object_key` | Not a secret: dedupe key; argument and result values are stored only as a sha256 (`h:`), references after storage redaction | `20270109_outcomes` |
| `owner_consent.request_key` | Not a secret: identifier, dedupe or lookup key | `20261022_owner_consent` |
| `person.hashed_password` | Password hash | `20261012_identity_backfill` |
| `person_password_credential.hashed_password` | Password hash | `20261012_identity_backfill` |
| `presence_state.device_key` | Not a secret: identifier, dedupe or lookup key | `20261031_live_activity` |
| `provider_billing_connection.secret_reference_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20260712_add_provider_billing` |
| `provider_billing_snapshot.provider_api_key_id` | Not a secret: identifier, dedupe or lookup key | `20260712_add_provider_billing` |
| `provider_billing_snapshot.uncached_input_tokens` | Not a secret: count, type or timestamp | `20260712_add_provider_billing` |
| `provider_billing_snapshot.cached_input_tokens` | Not a secret: count, type or timestamp | `20260712_add_provider_billing` |
| `provider_seat_quota_window.window_key` | Provider quota window identifier, such as `5h` or `primary` | `20270211_seat_quota_windows` |
| `provider_subscription.plan_key` | Plan catalog identifier | `20270208_provider_subscriptions` |
| `provider_subscription_login.secret_reference_id` | Reference to the stored login in `secret_reference.encrypted_value` (Fernet) | `20270208_provider_subscriptions` |
| `provider_subscription_login.secret_version` | Credential rotation counter used to refresh identity metadata | `20270208_provider_subscriptions` |
| `provider_billing_snapshot.cache_creation_tokens` | Not a secret: count, type or timestamp | `20260712_add_provider_billing` |
| `provider_billing_snapshot.output_tokens` | Not a secret: count, type or timestamp | `20260712_add_provider_billing` |
| `provider_billing_snapshot.dedup_key` | Not a secret: identifier, dedupe or lookup key | `20260712_add_provider_billing` |
| `rate_limit_bucket.key` | Not a secret: rule name plus a SHA-256 of the limited identity (client address, account id) | `20261127_rate_limit_bucket` |
| `readiness_job.lease_token` | Not a secret: lease ownership marker | `20261010_ticket_readiness` |
| `record_signature.signing_key_id` | Not a secret: identifier, dedupe or lookup key | `20260910_audit_chain_signing` |
| `registration_token.token` | **Plaintext, deferred**: one-time registration token looked up by equality; needs a lookup hash | `20251116_add_registration_token_table` |
| `resource_tag.key` | Not a secret: identifier, dedupe or lookup key | `20260928_share_tag_rule` |
| `runtime_session_activity.api_key_id` | Not a secret: foreign key | `20260310_runtime_session_activity` |
| `runtime_session_replay_run.input_delta_tokens` | Not a secret: count, type or timestamp | `20260705_add_runtime_session_replay_run` |
| `scim_token.token_hash` | One-way hash | `20261112_enterprise_sso` |
| `secret_reference.secret_kind` | Not a secret: metadata | `20260308_add_secret_references_for_ai_models` |
| `security_maintenance_item.identity_key` | Not a secret: identifier, dedupe or lookup key | `20260907_security_maintenance` |
| `security_maintenance_item.product_key` | Not a secret: identifier, dedupe or lookup key | `20260907_security_maintenance` |
| `security_maintenance_item.release_key` | Not a secret: identifier, dedupe or lookup key | `20260907_security_maintenance` |
| `security_maintenance_release.product_key` | Not a secret: identifier, dedupe or lookup key | `20260907_security_maintenance` |
| `security_maintenance_release.release_key` | Not a secret: identifier, dedupe or lookup key | `20260907_security_maintenance` |
| `server_request.server_key` | Not a secret: identifier, dedupe or lookup key | `20270305_server_request` |
| `service_cursor.lease_token` | Not a secret: lease ownership marker | `20261027_chat_support` |
| `session_search_document.api_key_id` | Not a secret: identifier, dedupe or lookup key | `20260915_session_search_document` |
| `session_spawn.supervisor_key_id` | Foreign key to the enrolled supervisor's API key record. It contains no bearer value. | `20270129_session_supervision` |
| `session_spawn.ticket_hash` | SHA-256 digest of a random, account-scoped child claim ticket with a 15-minute claim window. | `20270129_session_supervision` |
| `session_spawn.supervisor_handoff_hash` | SHA-256 digest of a random, account-scoped transfer token with a 15-minute window. The exchange clears the digest. | `20270129_session_supervision` |
| `provider_subscription.plan_key` | Plaintext catalog identifier for the subscription plan | `20270208_provider_subscriptions` |
| `provider_subscription_login.secret_reference_id` | Account-scoped reference to the encrypted login in `secret_reference.encrypted_value` | `20270208_provider_subscriptions` |
| `provider_subscription_login.secret_version` | Plaintext integer used to tie identity resolution to the current credential version | `20270208_provider_subscriptions` |
| `signed_webhook_delivery.delivery_key` | Not a secret: identifier, dedupe or lookup key | `20270219_signed_delivery` |
| `sso_directory_sync.credential_ref_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20270306_sso_directory` |
| `sso_directory_sync.service_account_key_id` | Not a secret: public id of the uploaded key | `20270306_sso_directory` |
| `subscription_quota.secret_reference_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20270106_subscription_quota` |
| `support_outbox.lease_token` | Not a secret: lease ownership marker | `20261027_chat_support` |
| `tag_key_policy.key` | Not a secret: identifier, dedupe or lookup key | `20260928_share_tag_rule` |
| `telemetry_ingest_dedup.dedup_key` | Not a secret: identifier, dedupe or lookup key | `20261010_otlp_telemetry_ingest` |
| `telemetry_metric_series.series_key` | Not a secret: identifier, dedupe or lookup key | `20261010_otlp_telemetry_ingest` |
| `tool_placeholder.api_key_id` | Foreign key identifying the issuing API credential | `20270318_tool_placeholder` |
| `tool_placeholder.token` | Random 128-bit handle, usable only within the authenticated scope and allowed paths | `20270318_tool_placeholder` |
| `tool_placeholder.fingerprint` | Purpose-separated HMAC of the scope, type and value | `20270318_tool_placeholder` |
| `tool_placeholder.ciphertext` | Encrypted before insertion with the credential Fernet key | `20270318_tool_placeholder` |
| `tracker.api_key` | Sealed (`EncryptedText`); legacy column, new writes use `credentials_secret_id` | `20261119_credentials_at_rest` |
| `tracker.credentials_secret_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20260712_tracker_credentials_secret` |
| `tracker.webhook_secret_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20260712_tracker_credentials_secret` |
| `upstream_assignment.api_key_id` | Foreign key identifying the assigned machine key | `20270218_member_connections` |
| `upstream_connection.api_key_id` | Foreign key identifying the owner of a dedicated service credential | `20270218_member_connections` |
| `upstream_connection.is_service_key` | Boolean identifying a dedicated key on an OAuth server. The key is encrypted in `upstream_connection.encrypted_config`. | `20270222_agent_key_header` |
| `upstream_mcp_oauth_connection.secret_id` | Reference: value lives in `secret_reference.encrypted_value` (Fernet) | `20261110_upstream_mcp_oauth` |
| `user_mfa_factor.secret_encrypted` | Fernet, encrypted by the MFA service before persistence | `20261208_user_mfa` |
| `user_mfa_recovery_code.code_hash` | bcrypt hash; plaintext is shown only when generated | `20261208_user_mfa` |
| `user.hashed_password` | Password hash | `20251105_initial_schema` |
| `user.passkey_only` | Not a secret: boolean sign-in policy flag | `20261207_user_passkey_only` |
| `user_invitation.token` | **Plaintext, deferred**: invitation link token; looked up by equality and re-sent, same redesign as `approval_token` | `20251105_initial_schema` |
| `webauthn_credential.credential_id` | Not a secret: public credential identifier | `20260730_add_webauthn_credentials` |
| `webauthn_credential.public_key` | Not a secret: public key | `20260730_add_webauthn_credentials` |
| `webhook.secret` | Sealed (`EncryptedText`) | `20261119_credentials_at_rest` |
| `webhook_endpoint.initiating_ci_key_id` | Not a secret: foreign key | `20261004_ci_principal` |
| `webhook_endpoint.secret_encrypted` | Fernet | `20260908_event_webhooks` |
| `webhook_endpoint.dispatch_token_encrypted` | Fernet; never returned by any read, used only by the delivery worker | `20261205_ci_dispatch_sink` |
| `webhook_endpoint.secret_hint` | Not a secret: last characters shown in the console | `20260908_event_webhooks` |
| `work_selection.idempotency_key` | Plaintext retry identifier supplied on first apply. The account and previewing member determine access. Reusing the identifier resumes the selection or returns its stored receipts. | `work_36` |
