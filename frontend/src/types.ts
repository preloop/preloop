import type { PersonalDelivery } from './components/notification-receipts';
import type { PlatformReviewConfig } from './utils/platform-review';
export interface GitCloneRepository {
  /** Dedicated project binding returned by hosted restricted CI flows. */
  project_id?: string;
  tracker_id: string;
  repository_url?: string;
  clone_path: string;
  branch?: string;
}

export interface GitCloneConfig {
  review_publication?: {
    required: boolean;
    preserve_success_on_retry?: boolean;
  } | null;
  enabled: boolean;
  repositories?: GitCloneRepository[];
  repository_bindings?: RepositoryBinding[];
  git_user_name?: string;
  git_user_email?: string;
  /** Null or absent follows the trigger's branch; a value pins every run. */
  source_branch?: string | null;
  target_branch?: string;
  create_pull_request?: boolean;
  pull_request_title?: string;
  pull_request_description?: string;
  verification?: {
    mode: 'gate' | 'off';
    profile: import('./utils/verification-profile').VerificationProfile;
    gate_budget_seconds?: number;
    /** Chosen instead of checks: code changes stay blocked. */
    docs_only?: boolean;
    image?: string | null;
  } | null;
  publication_mode?: 'legacy' | 'isolated' | 'read_only';
  /**
   * Read-only review only: the flow is shared by the listed projects and a
   * restricted CI identity selects just its own project's repository.
   */
  ci_project_selection?: boolean;
  /**
   * Read-only review only: Preloop posts the validated result as a pull
   * request review and a commit status (see utils/platform-review.ts).
   */
  platform_review?: PlatformReviewConfig | null;
}

export interface FlowCustomCommands {
  enabled: boolean;
  commands?: string[];
}

/**
 * Failure-side keys.
 *
 * `alert_after_consecutive_failures` is consumed by the backend: it emails and
 * pushes the account's owners after that many failed runs in a row (default 3
 * when unset). This form has no control for it, but it must be carried forward
 * on save so editing an unrelated field does not silently reset the threshold.
 *
 * `comment_on_trigger_issue` used to post the failure comment and was removed;
 * `attention_item` never did anything (failed executions always become
 * attention items). Both are kept on the type so a flow saved before the
 * removal still deserializes. The console never renders or submits them.
 */
export interface FlowFailureNotifications {
  alert_after_consecutive_failures?: number;
  comment_on_trigger_issue?: boolean;
  attention_item?: boolean;
}

export interface FlowSuccessNotifications {
  comment_on_trigger_issue?: boolean;
}

export interface NotificationPolicy {
  delays?: Record<string, number>;
  alerts?: Record<string, boolean>;
}

/** Per-flow terminal notifications. Null means no comments. */
export interface FlowNotifications {
  notification_policy?: NotificationPolicy | null;
  on_failure?: FlowFailureNotifications;
  on_success?: FlowSuccessNotifications;
}

export function defaultFlowNotifications(): FlowNotifications {
  return {
    on_success: {
      comment_on_trigger_issue: false,
    },
  };
}

export interface FlowWebhookConfig {
  dedupe_path?: string | null;
  signature_header?: string;
  signature_algorithm?: 'sha256' | 'sha512';
  signature_scheme?: 'timestamp' | 'body';
  replay_window_seconds?: number;
  delivery_id_path?: string | null;
  inputs?: Record<string, { path: string; default?: string | null }>;
  pass_payload?: boolean;
  /**
   * Stop this flow's run on an older pull request head when a new head
   * arrives (#1032). Off unless the flow opts in.
   */
  supersede_on_update?: boolean;
  azure_review_label?: string | null;
  azure_review_comment_enabled?: boolean;
}

/** Server-computed schedule state; read-only for the console. */
export interface FlowScheduleState {
  active: boolean;
  type: string;
  description: string;
  timezone: string;
  next_run_at: string | null;
  cron?: string;
}

export interface FlowExecutionStats {
  total_execs?: number;
  first_execution_id?: string | null;
  has_ci_health?: boolean;
  /** When the account governor (#2542) began holding this flow; null if not held. */
  held_since?: string | null;
  /** The governor rule holding this flow; null if not held. */
  held_by?: string | null;
  /** What the hold measured (rule, count, limit); null if not held. */
  hold?: import('./utils/flow-governor').GovernorHoldDetail | null;
  running_execs?: number;
  /** Runs that started in the last `recent_days`, and how many failed. */
  recent_days?: number;
  recent_runs?: number;
  recent_failed?: number;
  last_seen_at?: string | null;
  /** All-time spend. Null on a windowed `/flows/summary` read, which skips it. */
  estimated_cost?: number | null;
  /** Lifetime requests without a USD price. A positive count qualifies a subtotal. */
  unpriced_requests?: number | null;
  /**
   * Tokens over the same period as the counts beside them: the window when
   * `stats_since` was asked for, all time otherwise. Null means "nothing
   * attributable in that period", which is not zero tokens.
   */
  token_usage?: GatewayTokenUsage | null;
  /**
   * The list measures these fields over its requested window. Detail gives
   * lifetime run and failure counts, excluding skipped triggers.
   */
  since?: string;
  runs?: number;
  failed?: number;
  cost?: number | null;
  /** Same coverage as above, for the requested window only. */
  window_unpriced_requests?: number | null;
  last_run_at?: string | null;
}

/**
 * Canonical console-side shape of a flow. Views must import this rather than
 * redeclaring a local copy, so filter and trigger fields cannot drift.
 *
 * `trigger_config` holds the tracker event filters. `null` means "clear the
 * saved filters" on update; absent means "leave them untouched".
 */
export interface Flow {
  chat_alias?: string | null;
  id?: string;
  /**
   * Configuration revision; increases on every configuration change. Sent
   * back as `If-Match` so a save never overwrites a change made since the
   * flow was loaded.
   */
  revision?: number;
  /** Set once retired; restoring clears it and leaves the flow paused. */
  retired_at?: string | null;
  name?: string;
  description?: string;
  icon?: string;
  account_id?: string;
  prompt_template?: string;
  /**
   * Blocking review rules for the Pull Request Reviewer. Same markdown as
   * `.preloop/review-policy.md`. Null or absent means the repository file
   * is the only source. The reviewer prompt keeps the first 16,384
   * characters. The API accepts up to 32,768.
   */
  review_instructions?: string | null;
  /**
   * Catalog identity for a built-in preset. Null on an account flow, whose
   * name can be edited and is not identity.
   */
  slug?: string | null;
  /** Preset this flow was created from, when it was created from one. */
  source_preset_id?: string | null;
  agent_type?: string;
  agent_config?: Record<string, unknown>;
  ai_model_id?: string;
  ai_model_name?: string | null;
  model_health?: FlowModelHealth | null;
  trigger_event_source?: string;
  trigger_event_types?: string[];
  trigger_organization_id?: string;
  trigger_project_ids?: string[];
  trigger_config?: Record<string, unknown> | null;
  schedule_config?: Record<string, unknown> | null;
  /** Flow pre-check (#2541); null means none. */
  precheck?: import('./utils/flow-precheck').FlowPrecheck | null;
  schedule_state?: FlowScheduleState | null;
  webhook_config?: FlowWebhookConfig;
  webhook_secret_set?: boolean;
  webhook_secret_hint?: string | null;
  signing_secret_set?: boolean;
  signing_secret_hint?: string | null;
  webhook_secret_rotated_at?: string | null;
  allowed_mcp_servers?: string[];
  allowed_mcp_tools?: Array<{ server_name: string; tool_name: string }>;
  /**
   * Delegation allowlist: the flows an execution of this flow may run, each
   * with optional per child ceilings. Unset and `[]` are the same permission,
   * "this flow may call nothing".
   */
  callable_flows?: Array<{
    flow: string;
    max_children?: number | null;
    max_usd_per_child?: number | null;
    allow_self?: boolean;
  }> | null;
  git_clone_config?: GitCloneConfig;
  effective_publication_policy?: {
    mode: 'disabled' | 'ungated' | 'sandbox_gated' | 'isolated' | 'blocked';
    reason: string;
    configured_check_ids: string[];
    blockers: string[];
    runtime_validation_required: boolean;
  };
  notifications?: FlowNotifications | null;
  custom_commands?: FlowCustomCommands;
  timeout_seconds?: number | null;
  max_iterations?: number | null;
  max_total_tokens?: number | null;
  max_budget?: number | null;
  /**
   * The ceilings a run of this flow is held to right now: the flow's own
   * agent_config.limits per key, else the instance default (no built-in default).
   * A ceiling the instance turned off is absent.
   */
  effective_limits?: Partial<
    Record<
      'max_total_tokens' | 'max_turns' | 'max_usd',
      { value: number; source: 'flow' | 'environment' | 'default' }
    >
  >;
  is_preset?: boolean;
  is_enabled?: boolean;
  runner_pool?: string | null;
  /** A null read withholds history. Older responses can omit the field. */
  execution_stats?: FlowExecutionStats | null;
  recent_commit_trigger_skips?: {
    timestamp: string;
    commit_sha: string;
    existing_execution_id: string;
  }[];
  [key: string]: unknown;
}

export interface ExecutorEligibility {
  eligible: boolean;
  reason?: string | null;
  message?: string | null;
}

export interface AIModel {
  route?: {
    requested_model: string;
    credential_source: 'managed' | 'account' | 'ambient' | 'missing';
    credential_reference?: string | null;
    endpoint_host?: string | null;
    openrouter: boolean;
    openrouter_preferences?: Record<string, unknown> | null;
  } | null;
  executor_eligibility?: Record<string, ExecutorEligibility>;
  model_parameters?: Record<string, unknown> | null;
  /** Recipient projections are owned and edited by the sharing account. */
  is_shared?: boolean;
  read_only?: boolean;
  owner_name?: string;

  is_built_in?: boolean;
  id: string;
  name: string;
  description?: string | null;
  provider_name: string;
  model_kind?: 'llm' | 'stt' | 'tts';
  /**
   * Hosted model with no verified operator tariff. Only platform admins
   * receive these rows; the models page shows an "unpriced" badge.
   */
  unpriced?: boolean;
  api_key?: string;
  has_api_key?: boolean;
  /**
   * Logical credential type, e.g. 'api_key', 'ambient_provider',
   * 'oauth_anthropic_claude_code', 'oauth_openai_codex'.
   */
  credential_type?: string | null;
  /**
   * False for principal-bound OAuth (Claude Code / Codex subscription)
   * credentials, which only authorize their owner's interactive traffic.
   * Never auto-select a model where this is false.
   */
  supports_server_side_generation?: boolean;
  credentials_secret_id?: string | null;
  credentials_backend_type?: string | null;
  credentials_status?: string | null;
  credentials_last_error?: string | null;
  credentials_last_error_code?: string | null;
  credentials_last_failed_at?: string | null;
  credentials_last_verified_at?: string | null;
  /** Subscription login expiry; admins and editors only, else null. */
  credentials_expires_at?: string | null;
  credentials_setup_token?: boolean | null;
  endpoint_type?: 'direct' | 'runner';
  runner_id?: string | null;
  api_endpoint?: string;
  model_identifier: string;
  alias?: string;
  meta_data?: Record<string, unknown> | null;
  is_default?: boolean;
  created_at: string;
  updated_at: string;
  account_id?: string | null;
}

export interface SpeechToTextResponse {
  text: string;
  ai_model_id: string;
  provider_name: string;
  model_identifier: string;
}

export interface TextToSpeechRequest {
  input: string;
  voice?: string;
  response_format?: 'mp3' | 'opus' | 'aac' | 'flac' | 'wav' | 'pcm';
  ai_model_id?: string | null;
}

export interface FlowGatewayConversationPreviewMessage {
  tool_call_ids?: string[];
  source?: string | null;
  role?: string | null;
  text?: string | null;
  redacted?: boolean;
  truncated?: boolean;
  original_length?: number | null;
  /**
   * What the person wrote, without harness reminders. Set only when a list
   * page shortened a message that contained one.
   */
  typed_text?: string;
  /**
   * Original index in the event's message list. Set when the page was read
   * with `history=delta`, which leaves out replayed messages, so the index
   * in the returned array is no longer the position.
   */
  position?: number;
}

export interface FlowGatewayConversationPreview {
  messages?: FlowGatewayConversationPreviewMessage[];
  metadata?: {
    message_count?: number | null;
    request_message_count?: number | null;
    response_message_count?: number | null;
    has_redacted_content?: boolean;
    has_truncated_content?: boolean;
    /** Position of the last user message of the request. */
    last_user_position?: number | null;
    /** Its start, when an earlier call carries the message itself. */
    last_user_excerpt?: string | null;
  } | null;
}

export interface FlowGatewayCapturePolicy {
  content_capture_enabled?: boolean;
  max_preview_chars?: number | null;
  sensitive_fields_redacted?: boolean;
  content_redacted?: boolean;
  content_truncated?: boolean;
  conversation_preview_available?: boolean;
}

/**
 * One tool invocation recovered from a captured gateway body.
 *
 * `id` is the provider's own call id (`tool_calls[].id`, `call_id`,
 * `tool_use.id`), which is the only identity that provably links a call to its
 * result across events and retries. It is null when the producer had none to
 * give; `stable_id` says so, and consumers must scope such a row to the event
 * that produced it rather than merging it with anything.
 *
 * `arguments` and `result` are CONTENT. They are null when the gateway's
 * capture policy withheld them, in which case `redacted` is true — the tool
 * NAME and ids survive, because a name is structure, not content.
 */
export interface GatewayToolActivityEntry {
  id?: string | null;
  stable_id?: boolean;
  direction?: 'call' | 'result' | string;
  name?: string | null;
  dialect?: string | null;
  arguments?: string | null;
  result?: string | null;
  is_error?: boolean | null;
  redacted?: boolean;
  truncated?: boolean;
}

export interface GatewayToolActivity {
  entries?: GatewayToolActivityEntry[];
  /** True when the producer's entry cap dropped older calls. */
  truncated?: boolean;
  dialect?: string | null;
}

export interface FlowGatewayEventPayload {
  api_usage_id?: string | null;
  endpoint?: string | null;
  endpoint_kind?: string | null;
  method?: string | null;
  status_code?: number | null;
  outcome?: string | null;
  duration_ms?: number | null;
  user_id?: string | null;
  auth_subject_type?: string | null;
  api_key_id?: string | null;
  ai_model_id?: string | null;
  model_alias?: string | null;
  provider_name?: string | null;
  gateway_provider?: string | null;
  requested_model?: string | null;
  upstream_request_id?: string | null;
  upstream_provider?: string | null;
  upstream_parameters?: Record<string, unknown> | null;
  request_fingerprint?: string | null;
  gateway_attempt?: number | null;
  is_retry?: boolean | null;
  retry_of_api_usage_id?: string | null;
  /**
   * Identity shared with the `model_gateway_request_started` event this call
   * announced. Consumers pair the two halves by this and never by arrival
   * order, which is wrong whenever two requests overlap. Absent on rows
   * recorded before the id existed, and on a start whose completion is not
   * (yet) observed — an unpaired start must stay unpaired rather than closing
   * whichever request happened to finish next.
   */
  gateway_request_id?: string | null;
  /** Named tool calls and results recovered from the captured wire bodies. */
  tool_activity?: GatewayToolActivity | null;
  finish_reason?: string | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
  estimated_cost?: number | null;
  runtime_principal?: {
    type?: string | null;
    id?: string | null;
    name?: string | null;
  } | null;
  budget?: Record<string, unknown> | null;
  error_detail?: string | null;
  capture_policy?: FlowGatewayCapturePolicy | null;
  conversation_preview?: FlowGatewayConversationPreview | null;
  request?: unknown;
  response?: unknown;
  message?: string | null;
  [key: string]: unknown;
}

export interface FlowGatewayEvent {
  id: string;
  execution_id: string;
  timestamp: string | null;
  type: string;
  payload: FlowGatewayEventPayload;
}

export interface FlowGatewayEventsResponse {
  cost_withheld?: boolean;
  logs: FlowGatewayEvent[];
  source: 'container' | 'database';
  pagination?: {
    limit: number;
    /** Null on a page read by `before` cursor. */
    offset: number | null;
    next_offset: number | null;
    /**
     * The oldest event id on this page, to pass as `before` for the next
     * older page. Null when there is none. Execution reads send it from
     * #1208 on; their `offset` and `next_offset` are always null.
     */
    next_cursor?: string | null;
    total: number;
    has_more: boolean;
  } | null;
  /** Execution reads only: rows older than the requested `tail` exist. */
  has_more?: boolean;
}

/**
 * Token totals, split by direction and by cache participation.
 *
 * `input_tokens` / `output_tokens` are the product-facing names for the
 * provider wire names `prompt_tokens` / `completion_tokens`; the backend
 * always sends both pairs in agreement, so a surface can read either.
 *
 * The cache fields describe the input side only: `cache_read_tokens` was
 * served from a prompt cache, `cache_write_tokens` was written into one and
 * `uncached_input_tokens` is the remainder the provider read afresh.
 * `cache_hit_ratio` is null when no request in the aggregate reported a
 * cache split: unknown, which is not "0% hit".
 */
export interface GatewayTokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  input_tokens?: number;
  output_tokens?: number;
  cache_read_tokens?: number;
  cache_write_tokens?: number;
  uncached_input_tokens?: number;
  cache_hit_ratio?: number | null;
}

export interface GatewayBudgetSummary {
  monthly_limit_usd: number | null;
  soft_limit_usd: number | null;
  current_spend_usd: number;
  soft_limit_exceeded: boolean;
  hard_limit_exceeded: boolean;
}

export interface GatewayUsageByDay {
  subscription_fees?: number;
  date: string;
  request_count: number;
  estimated_cost: number;
  total_tokens: number;
}

export interface GatewayUsageByModel {
  ai_model_id: string | null;
  model_alias: string | null;
  provider_name: string | null;
  request_count: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number;
  last_request_at?: string | null;
  /**
   * Requests this model served that carry no cost at all, and requests it
   * served at exactly $0. Optional: servers older than wave 8 omit both, and
   * the console falls back to `estimated_cost` alone there.
   */
  unpriced_request_count?: number;
  zero_priced_request_count?: number;
  /** Attention item that stores whether this model is free, when it has $0 requests. */
  zero_price_item_id?: string | null;
  /** Newest of the $0 requests. Later priced requests do not move it. */
  zero_priced_last_at?: string | null;
  /**
   * Requests covered by a subscription. Null or absent when the server did
   * not check price coverage, so the two counts above are not a claim.
   */
  subscription_request_count?: number | null;
  failed_request_count?: number;
}

export interface GatewayUsageByFlow {
  flow_id: string | null;
  flow_name: string | null;
  request_count: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number;
}

export interface GatewayUsageByExecution {
  flow_execution_id: string | null;
  request_count: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number;
  last_request_at: string | null;
}

export interface GatewayUsageBySession {
  ai_model_id?: string | null;
  runtime_session_id?: string | null;
  runtime_session_name?: string | null;
  session_source_type?: string | null;
  session_source_id?: string | null;
  title?: string | null;
  session_summary?: string | null;
  session_summary_updated_at?: string | null;
  runtime_principal_type?: string | null;
  runtime_principal_id?: string | null;
  runtime_principal_name?: string | null;
  agent_id?: string | null;
  agent_name?: string | null;
  flow_execution_id: string | null;
  flow_id: string | null;
  flow_name: string | null;
  session_reference: string | null;
  model_alias: string | null;
  provider_name: string | null;
  request_count: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number;
  started_at?: string | null;
  last_activity_at?: string | null;
  last_request_at: string | null;
  /**
   * Email of the Claude seat whose own subscription funded the session, when
   * it was routed through a connected Claude organization.
   */
  claude_seat_email?: string | null;
  ended_at?: string | null;
}

export interface GatewayToolUsageByAgent {
  runtime_principal_type?: string | null;
  runtime_principal_id?: string | null;
  runtime_principal_name?: string | null;
  agent_id?: string | null;
  invocation_count: number;
  estimated_schema_cost: number;
}

/** One agent's gateway usage in a summary period. */
export interface GatewayUsageByAgent {
  deferred_subscription_requests?: number | null;
  agent_id: string;
  session_count: number;
  request_count: number;
  successful_requests: number;
  failed_requests: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number;
  last_request_at?: string | null;
  subscription_usage?: SubscriptionUsageSummary | null;
}

export interface GatewayUsageByTool {
  tool_name: string;
  server_name?: string | null;
  invocation_count: number;
  successful_invocations: number;
  failed_invocations: number;
  schema_injections: number;
  schema_tokens_total: number;
  estimated_schema_cost: number;
  avg_cost_per_invocation: number;
  last_activity_at?: string | null;
  usage_by_agent: GatewayToolUsageByAgent[];
}

export interface ToolUsageStatsResponse {
  period_start: string;
  period_end: string;
  tools: GatewayUsageByTool[];
}

export interface GatewayUsageSearchResultItem {
  unpriced?: boolean;
  api_usage_id: string;
  timestamp: string;
  status_code: number;
  outcome: 'success' | 'error';
  error_class?: string | null;
  endpoint: string;
  method: string;
  provider_name: string | null;
  model_alias: string | null;
  flow_id: string | null;
  flow_name: string | null;
  flow_execution_id: string | null;
  runtime_session_id: string | null;
  session_source_type: string | null;
  session_source_id: string | null;
  session_reference: string | null;
  runtime_principal_type: string | null;
  runtime_principal_id: string | null;
  runtime_principal_name: string | null;
  auth_subject_type: string | null;
  api_key_id: string | null;
  api_key_name: string | null;
  estimated_cost: number;
  token_usage: GatewayTokenUsage;
  excerpt: string;
  meta_data: Record<string, unknown>;
}

export interface AccountGatewayUsageSearchResponse {
  period_start: string;
  period_end: string;
  query: string | null;
  /** Null when the request skipped the count (`include_total=false`). */
  total: number | null;
  /** Whether a later page has more rows; present on current servers. */
  has_more?: boolean;
  limit: number;
  offset: number;
  items: GatewayUsageSearchResultItem[];
}

/** Metadata only: terminal output is never collected. */
export interface TerminalLocation {
  multiplexer: 'herdr';
  device_id: string;
  workspace_id: string;
  workspace_label: string | null;
  tab_id: string;
  tab_label: string | null;
  pane_id: string;
  terminal_title: string | null;
  pane_label?: string | null;
  state: string;
  observed_at: string;
  pane_closed_at?: string | null;
}

export interface RuntimeSessionSummary {
  first_prompt?: string | null;
  parent_session_id?: string | null;
  subagent_role?: string | null;
  terminal_location?: TerminalLocation | null;
  harness_session_id?: string | null;
  start_directory?: string | null;
  resume_command?: string | null;
  alias?: string | null;
  supervision_state?: string | null;
  id: string;
  title?: string | null;
  summary?: string | null;
  session_source_type: string;
  session_source_id: string;
  session_reference: string | null;
  runtime_principal_type: string | null;
  runtime_principal_id: string | null;
  runtime_principal_name: string | null;
  started_at: string;
  last_activity_at: string | null;
  ended_at: string | null;
  flow_id: string | null;
  flow_name: string | null;
  flow_execution_id: string | null;
  /** The managed agent and flow behind the session, when known. */
  agent_id?: string | null;
  agent_name?: string | null;
  agent_href?: string | null;
  flow_href?: string | null;
  latest_model_alias: string | null;
  latest_provider_name: string | null;
  is_active_now: boolean;
  /**
   * What the agent is doing, derived by the server from hook rows:
   * `working`, `waiting_for_approval`, `your_turn` or `ended`; null when no
   * hook has reported a turn yet.
   */
  turn_state?: string | null;
  turn_started_at?: string | null;
  turn_ended_at?: string | null;
  turn_interrupted?: boolean | null;
  /** Working directory the agent's hook last reported (a label, not trusted). */
  cwd?: string | null;
  activity_status: 'active_now' | 'idle' | 'ended' | string;
  total_requests: number | null;
  usage_source?: string;
  cost_is_known?: boolean;
  cost_withheld?: boolean;
  successful_requests: number;
  failed_requests: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number | null;
  last_request_at: string | null;
  optimization_waste_score?: number | null;
  optimization_potential_savings_tokens?: number | null;
  optimization_potential_savings_usd?: number | null;
  /**
   * Notes on this session, carried on the row so the list can show who
   * steered it without a second request per row.
   */
  note_count?: number | null;
  latest_note_author_display?: string | null;
  latest_note_author_auth_method?: string | null;
  latest_note_at?: string | null;
  /** Available artifacts on the session by kind (#1084). */
  artifact_counts?: Record<string, number>;
  /** True while a legal hold freezes this session. */
  legal_hold?: boolean;
}

export interface AccountRuntimeSessionListResponse {
  cost_withheld?: boolean;
  period_start: string;
  period_end: string;
  query: string | null;
  session_source_type: string | null;
  status: 'all' | 'active' | 'ended';
  /** Null when another page exists and the exact count was not computed. */
  total: number | null;
  has_more?: boolean;
  limit: number;
  offset: number;
  items: RuntimeSessionSummary[];
  related_sessions?: RuntimeSessionSummary[];
  related_truncated?: boolean;
  matching_snippets?: Record<string, string>;
  matching_turns?: Record<string, string>;
  content_search?: SessionSearchResponse | null;
  search_warning?: string | null;
  next_offset?: number | null;
}

/** Session detail can retain a model's usage when its price is unavailable. */
export type RuntimeSessionModelUsage = Omit<
  GatewayUsageByModel,
  'estimated_cost'
> & {
  estimated_cost: number | null;
};

export interface AccountRuntimeSessionDetailResponse {
  period_start: string;
  period_end: string;
  session: RuntimeSessionSummary;
  related_sessions?: RuntimeSessionSummary[];
  related_truncated?: boolean;
  usage_by_model: RuntimeSessionModelUsage[];
  interactions: AccountGatewayUsageSearchResponse;
  activity_timeline: RuntimeSessionActivityItem[];
}

/**
 * Ranked content search over session transcripts (POST
 * /api/v1/runtime-sessions/search). The request is a body rather than a query
 * string so the operator's search text stays out of proxy access logs.
 */
export type SessionSearchMode = 'keyword' | 'semantic' | 'hybrid';

/** The artifact an `artifact` search chunk came from (#1082). */
export interface SessionSearchArtifactRef {
  artifact_id: string;
  activity_id: string | null;
  kind: string | null;
  name: string | null;
  content_type: string | null;
  tool_name?: string | null;
  labels: Record<string, unknown>;
  /** Start in seconds of the transcript cue the chunk begins in. */
  cue_start: number | null;
  text_truncated: boolean;
}

export interface SessionSearchSnippet {
  document_id: string;
  runtime_session_id: string;
  source_kind: string;
  source_id: string;
  chunk_index: number;
  occurred_at: string;
  role: string | null;
  rank: number;
  redaction_state: string;
  text: string | null;
  artifact?: SessionSearchArtifactRef | null;
}

export interface SessionSearchResult {
  runtime_session_id: string;
  session_source_type: string | null;
  session_source_id: string | null;
  session_reference: string | null;
  title: string | null;
  started_at: string | null;
  last_activity_at: string | null;
  score: number;
  best_chunk_rank: number;
  matched_chunk_count: number;
  first_match_at: string | null;
  last_match_at: string | null;
  snippets: SessionSearchSnippet[];
}

export interface SessionSearchDegraded {
  keyword: boolean;
  semantic: boolean;
  reasons: string[];
  detail: string | null;
}

export interface SessionSearchResponse {
  query: string;
  mode: SessionSearchMode;
  effective_mode: SessionSearchMode;
  degraded: SessionSearchDegraded;
  /** Newest content in the corpus: the head of the window searched. */
  indexed_through: string | null;
  /**
   * Oldest content in the corpus: the tail of the window searched.
   *
   * Indexing runs on write, so an account whose backfill has never run has a
   * corpus that starts on the day search was deployed. Everything older is
   * absent rather than unmatched, and the two look identical in a result
   * count of zero unless the interface says which it was.
   */
  indexed_from: string | null;
  /** Whether the backfill has walked this account's retained history. */
  backfill_complete: boolean;
  backfill_state: 'not_started' | 'in_progress' | 'complete';
  total: number;
  limit: number;
  offset: number;
  elapsed_ms: number;
  results: SessionSearchResult[];
}

export interface ManagedAgentSummary {
  tool_set_name?: string | null;
  /** Recipient projections are owned and edited by the sharing account. */
  is_shared?: boolean;
  read_only?: boolean;
  owner_name?: string;

  /** Subscription-routed requests: $0 spend, an API-equivalent estimate. */
  subscription_usage?: SubscriptionUsageSummary | null;
  subscription_usage_computed?: boolean;
  id: string;
  runtime_session_id: string | null;
  owner_user_id: string | null;
  /** Whether other account members need the owner's approval to start a session. */
  others_may_start_sessions?: 'ask_me' | 'allow' | 'deny';
  owner_username: string | null;
  /** The name to show. People edit it: match on `owner_user_id` instead. */
  owner_display_name?: string | null;
  owner_email: string | null;
  /** The owner comes from a Claude seat's unverified email claim. */
  owner_claimed?: boolean;
  agent_kind?: string | null;
  display_name: string;
  enrollment_hostname?: string | null;
  name_is_default?: boolean | null;
  session_source_type: string;
  session_source_id: string;
  session_reference: string | null;
  enrolled_via: string;
  tags?: Record<string, string>;
  managed_mcp_servers: string[];
  lifecycle_state: 'active' | 'suspended' | 'decommissioned' | string;
  lifecycle_reason: string | null;
  lifecycle_updated_at: string | null;
  is_active_now: boolean;
  /**
   * What the agent is doing, derived by the server from hook rows:
   * `working`, `waiting_for_approval`, `your_turn` or `ended`; null when no
   * hook has reported a turn yet.
   */
  turn_state?: string | null;
  turn_started_at?: string | null;
  turn_ended_at?: string | null;
  turn_interrupted?: boolean | null;
  activity_status:
    | 'active_now'
    | 'recently_active'
    | 'idle'
    | 'ended'
    | 'suspended'
    | 'decommissioned'
    | string;
  last_seen_at: string;
  started_at: string | null;
  last_activity_at: string | null;
  ended_at: string | null;
  /** False on identity reads; historical totals are unavailable. */
  usage_computed?: boolean;
  total_requests: number;
  successful_requests?: number;
  failed_requests?: number;
  /** Tokens the agent spent, stated before cost in the agents list. */
  token_usage?: GatewayTokenUsage;
  /**
   * Spend of the priced requests. Null when `cost_withheld`, when usage was
   * not read, or when every request with tokens is unpriced: unknown, not 0.
   */
  estimated_cost: number | null;
  /**
   * Requests with tokens and no price, left out of `estimated_cost` (a
   * partial figure when both are above 0). Null when coverage was not
   * counted yet or cost is withheld; absent from older servers.
   */
  cost_unpriced_requests?: number | null;
  /** The server withheld spend because the reader lacks view_cost here. */
  cost_withheld?: boolean;
  configured_model_alias: string | null;
  configured_model_id?: string | null;
  configured_models?: ManagedAgentModelBindingSummary[];
  latest_model_alias: string | null;
  latest_provider_name: string | null;
  last_request_at: string | null;
  mcp_proxy_configured: boolean;
  model_gateway_configured: boolean;
  /** Model routing was turned off at onboarding (own model login). */
  model_routing_disabled?: boolean;
  onboarding_state:
    | 'fully_onboarded'
    | 'organization_managed'
    | 'mcp_proxy_only'
    | 'gateway_only'
    | 'incomplete'
    | 'waiting_for_local_config'
    | string;
  live_validation_supported: boolean;
  live_validation_passed: boolean | null;
  live_validation_status:
    'unsupported' | 'not_run' | 'passed' | 'failed' | string;
  last_validated_at: string | null;
  control_feature_name?: string;
  control_capabilities?: string[];
  control_state?:
    | 'unsupported'
    | 'install_pending'
    | 'plugin_configured'
    | 'plugin_connected'
    | string;
  control_enabled?: boolean;
  control_online?: boolean;
  /** Why the control channel is down; null when online (remote-control-api §1). */
  control_offline_reason?: string | null;
  /** Models the plugin reports as selectable (needs `set_model`). */
  control_models?: { id: string; label: string }[];
  /** Modes the plugin reports (needs `set_mode`). */
  control_modes?: { id: string; label: string }[];
  supports_new_session?: boolean;
  supports_existing_session?: boolean;
  supports_voice?: boolean;
  supports_interrupt?: boolean;
  /** Loopback desktop advertised by the runtime plugin. Missing means none. */
  desktop?: 'vnc' | 'rdp' | 'none';
  desktop_display?: string | null;
  control_session_mode?: 'local' | 'remote' | 'queued' | 'offline' | string;
  /** Last Agent Control heartbeat, so the age of the presence signal is readable. */
  control_last_heartbeat_at?: string | null;
  supported_input_modes?: string[];
  supported_output_modes?: string[];
  /** False for an MCP-only agent: no gateway or hook can carry a note. */
  supports_operator_notes?: boolean;
}

export interface AgentControlCommandRequest {
  takeover_command_id?: string;
  working_directory?: string | null;
  message: string;
  metadata?: Record<string, unknown>;
  target_session_id?: string | null;
  session_mode?: 'new' | 'existing' | string;
  start_new_session?: boolean;
  interrupt?: boolean;
  spawn_worktree?: boolean;
  /** Uploaded attachment ids sent with this prompt. */
  attachment_ids?: string[];
  /** Chosen before sending; a retry under the same id is deduplicated. */
  client_request_id?: string;
}

export interface AgentControlVoiceTranscriptRequest {
  takeover_command_id?: string;
  working_directory?: string | null;
  transcript: string;
  client_request_id?: string;
  attachment_ids?: string[];
  metadata?: Record<string, unknown>;
  voice?: Record<string, unknown>;
  target_session_id?: string | null;
  start_new_session?: boolean;
}

export interface AgentControlReceipt {
  command_id: string;
  target_session_id: string | null;
  action: 'send_message' | 'request_takeover' | 'release';
  state:
    | 'pending'
    | 'queued'
    | 'confirmed'
    | 'failed'
    | 'cancelled'
    | 'expired'
    | 'uncertain';
}

export interface AgentControlCommandResponse {
  receipt?: AgentControlReceipt | null;
  /** The server answered a retry with the first receipt. */
  deduplicated?: boolean;
  id?: string;
  command_id?: string;
  status?: string;
  target_session_id?: string | null;
  runtime_session_id?: string | null;
  session_mode?: string | null;
  message?: string | null;
  metadata?: Record<string, unknown> | null;
  /** `/control/prompts`: started now, or held until the turn ends/reconnect. */
  delivery?: 'immediate' | 'queued';
  queue_position?: number | null;
  control_offline_reason?: string | null;
  [key: string]: unknown;
}

/**
 * An operator note: a short instruction an identified human sent to a running
 * agent, delivered at the agent's next turn boundary.
 */
export interface OperatorNote {
  command_id?: string | null;
  note_id: string;
  /**
   * Delivery is explicit because the failure mode of every push design is a
   * silent drop: the sender always learns whether the agent got it.
   */
  state:
    | 'pending'
    | 'claimed'
    | 'delivered'
    | 'acknowledged'
    | 'cancelled'
    | 'expired'
    | 'failed'
    | 'undeliverable';
  text: string;
  managed_agent_id?: string | null;
  runtime_session_id?: string | null;
  author: {
    user_id?: string | null;
    /** Set instead of `user_id` when another agent wrote the note. */
    agent_id?: string | null;
    display?: string | null;
    /** `agent`, or the human credential: `session`, `jwt`, `api_key`. */
    auth_method?: string | null;
  };
  created_at?: string | null;
  expires_at?: string | null;
  claimed_at?: string | null;
  expired_at?: string | null;
  undeliverable_at?: string | null;
  undeliverable_reason?: 'session_ended' | 'spool_dropped' | null;
  delivered_at?: string | null;
  /** Which transport carried it: gateway, hook, or a Claude Code channel. */
  delivery_channel?: string | null;
  /** Which harness lifecycle point pulled it: session_start, stop, pre_tool_use. */
  delivery_event?: string | null;
  delivered_turn_index?: number | null;
  /** Gateway only: main_conversation, subagent or unclassified. */
  delivery_request_kind?: string | null;
  /** Sent with "Next session": no session that existed then may claim it. */
  next_session?: boolean | null;
  acknowledged_turn_id?: string | null;
  cancelled_at?: string | null;
}

/** Exactly one target: an agent, one runtime session, or one execution. */
export interface OperatorNoteCreateRequest {
  text: string;
  agent_id?: string;
  runtime_session_id?: string;
  execution_id?: string;
  /** With `agent_id` only: hold the note for a session not yet started. */
  next_session?: boolean;
  expires_in_seconds?: number;
}

/** A live conversation a note can be aimed at. */
export interface OperatorNoteSessionTarget {
  id: string;
  alias?: string | null;
  session_source_type: string;
  started_at: string;
  session_reference?: string | null;
}

export interface OperatorNoteSessionTargets {
  sessions: OperatorNoteSessionTarget[];
  total: number;
}

export interface OperatorNoteList {
  notes: OperatorNote[];
  /** Every note matching the filter, across pages. */
  total?: number;
}

export interface ManagedAgentModelBindingSummary {
  id: string;
  ai_model_id: string | null;
  binding_type: string;
  config_key: string;
  gateway_alias: string;
  is_primary: boolean;
  status: string;
  provider_name?: string | null;
  model_identifier?: string | null;
  ai_model_name?: string | null;
  first_seen_at?: string | null;
  last_seen_at?: string | null;
}

export interface ManagedAgentUsageAggregate {
  session_count: number;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  token_usage: GatewayTokenUsage;
  /** Priced subtotal, or null when no price could be established. */
  estimated_cost: number | null;
  /** Older servers omit this count. Null means coverage was not checked. */
  unpriced_requests?: number | null;
  latest_model_alias: string | null;
  latest_provider_name: string | null;
  last_request_at: string | null;
  /** Subscription-routed requests: $0 spend, an API-equivalent estimate. */
  subscription_usage?: SubscriptionUsageSummary | null;
}

/** Agent detail can return model traffic without a priced subtotal. */
export interface ManagedAgentUsageByModel extends Omit<
  GatewayUsageByModel,
  'estimated_cost' | 'unpriced_request_count'
> {
  estimated_cost: number | null;
  unpriced_request_count?: number | null;
}

export interface ManagedAgentServerActivitySummary {
  server_name: string | null;
  call_count: number;
  successful_calls: number;
  failed_calls: number;
  last_activity_at: string | null;
}

export interface ManagedAgentToolActivitySummary {
  server_name: string | null;
  tool_name: string | null;
  call_count: number;
  successful_calls: number;
  failed_calls: number;
  last_activity_at: string | null;
}

export interface AccountManagedAgentListResponse {
  query: string | null;
  agent_kind: string | null;
  last_seen_after: string | null;
  status: 'all' | 'active' | 'ended';
  total: number;
  limit: number;
  offset: number;
  items: ManagedAgentSummary[];
}

/** How a tools-only agent connects. Never its key, which is shown once. */
export interface ManagedAgentToolSetup {
  /** Relative address; null once the agent left the tool set it came with. */
  endpoint: string | null;
  last_used_at: string | null;
  /** Only for the person who created the agent: reopens the setup check. */
  operation_id: string | null;
}

/** Attempts with an agent's keys since it was stopped. */
export interface RefusedAttempts {
  count: number;
  first_at: string;
  last_at: string;
}

/** A deleted key that something still tries. */
export interface DeletedKeyInUse {
  id: string;
  name: string;
  deleted_at: string;
  refused_count: number;
  first_refused_at: string;
  last_refused_at: string;
}

export interface ManagedAgentDetailResponse {
  agent: ManagedAgentSummary;
  /** Null when nothing was refused, or while the agent works. */
  refused_attempts?: RefusedAttempts | null;
  /** A runtime access refusal applies to previously loaded pages too. */
  sessions_withheld?: boolean;
  aggregate: ManagedAgentUsageAggregate | null;
  usage_by_model: ManagedAgentUsageByModel[];
  activity_by_server: ManagedAgentServerActivitySummary[];
  activity_by_tool: ManagedAgentToolActivitySummary[];
  sessions: RuntimeSessionSummary[];
  /** Sessions across pages; null or absent when not requested. */
  session_total?: number | null;
  /**
   * Machines the agent is explicitly reported on (runner harness inventory
   * or discovery candidates). Empty without the fleet plugin or without
   * fleet read access.
   */
  devices?: ManagedAgentDevice[];
  /** Only for a tools-only agent the reader may manage. */
  tool_setup?: ManagedAgentToolSetup | null;
  /** Only for the agent's owner, when they have a private server. */
  private_servers?: ManagedAgentPrivateServers | null;
}

export interface ManagedAgentPrivateServers {
  available: boolean;
  /** Why the agent cannot use them, in one sentence. */
  reason?: string | null;
  /** The owner can allow it by confirming the agent as theirs. */
  can_confirm?: boolean;
}

export interface ManagedAgentDevice {
  device_key: string;
  hostname: string | null;
  os: string | null;
  runner_state: string;
  last_seen_at: string | null;
}

export interface OffboardTarget {
  id: string;
  name: string;
}

export interface OffboardFlowPlan {
  flows: (OffboardTarget & {
    uses_agent: boolean;
    uses_model: boolean;
    is_enabled: boolean;
  })[];
  models: OffboardTarget[];
  agents: OffboardTarget[];
  next_agent_cursor?: string | null;
  can_edit: boolean;
  hidden_flows: number;
  handback_pending: boolean;
}

export interface OffboardFlowChoice {
  action: 'disable' | 'retarget';
  flow_ids: string[];
  agent_id?: string;
  model_id?: string;
}

export interface ManagedAgentUpdateRequest {
  offboard_flows?: OffboardFlowChoice;
  owner_user_id?: string | null;
  display_name?: string | null;
  tags?: Record<string, string> | null;
  lifecycle_action?:
    'suspend' | 'suspend_block' | 'resume' | 'decommission' | 'reenroll';
  reason?: string | null;
  /** Owner only: whether other members need approval to start a session. */
  others_may_start_sessions?: 'ask_me' | 'allow' | 'deny';
  /** The reviewed access revision, checked again when the owner changes. */
  access_revision?: string;
}

export interface SubjectGovernanceConfig {
  allowed_models: string[];
  /** Models refused even when the allowed models admit them. */
  denied_models?: string[];
  /** Whether allowed models admit newer releases; null inherits. */
  follow_new_releases?: boolean | null;
  model_budgets: Record<
    string,
    {
      monthly_usd_limit?: number | null;
      soft_limit_usd?: number | null;
    }
  >;
  tool_rules: Record<string, Array<Record<string, unknown>>>;
  tool_enabled_overrides?: Record<string, boolean>;
  /**
   * Approval route governing this subject's native tool-call approvals
   * (agents permission-check). Null falls back to the account default.
   */
  approval_workflow_id?: string | null;
  /**
   * Whether native tool-call approvals (agents permission-check) are
   * enforced for this subject. "off" makes the server auto-allow escalated
   * (ask) calls instead of asking a human; absent/null means "enforce".
   */
  native_tool_approvals?: 'enforce' | 'off' | null;
  /**
   * Where prompts Claude Code raises itself are answered. Independent of
   * native_tool_approvals; null inherits the account default.
   */
  claude_code_prompts?: ClaudeCodePrompts | null;
}

export type ClaudeCodePrompts = 'ask' | 'rules' | 'auto' | 'terminal';

export interface SubjectGovernanceResponse {
  subject_type: string;
  subject_id: string;
  config: SubjectGovernanceConfig;
  /** Names this stored config. Send it back with a change. */
  revision?: string | null;
  tool_limit?: AgentToolLimit | null;
  /** A limit may exist, but this reader or this read could not see it. */
  tool_limit_unknown?: boolean;
}

/** The tool sets that limit an agent and every tool they still allow. */
export interface AgentToolLimit {
  sets: string[];
  tools: {
    server_id: string | null;
    name: string;
    decision: 'allow' | 'require_approval';
  }[];
}

/**
 * Account-wide governance defaults inherited by every managed agent that
 * carries no explicit per-agent value. Final fallback is "enforce".
 */
export interface AccountGovernanceDefaults {
  wake_after_approval?: boolean;
  question_window_seconds?: number | null;
  approval_window_seconds?: number | null;
  notification_policy?: NotificationPolicy | null;
  prefix_builtin_tools?: boolean;
  justification_mode?: 'off' | 'optional' | 'required';
  native_tool_approvals?: 'enforce' | 'off' | null;
  /** Null means "ask". */
  claude_code_prompts?: ClaudeCodePrompts | null;
  approval_workflow_id?: string | null;
  /** An unanswered question may end with the default its agent named. */
  question_defaults_on_timeout?: boolean | null;
}

/** The account note every MCP client receives when it connects. */
export interface ConnectionNoteResponse {
  note: string;
  max_length: number;
}

/**
 * Per-flow governance override (subject type "flows") plus the account
 * defaults it inherits. has_override is false when the flow stores none.
 */
export interface FlowGovernanceResponse extends SubjectGovernanceResponse {
  has_override: boolean;
  account_defaults: AccountGovernanceDefaults;
}

export type McpDefault =
  'allow' | 'deny' | 'require_approval' | 'approve_first_use';

export interface AccountGovernanceDefaultsResponse {
  window_cap_seconds?: number;
  default_approval_seconds?: number;
  mcp_default?: McpDefault | null;
  defaults: AccountGovernanceDefaults;
  /** Managed agent ids carrying an explicit per-agent override. */
  override_agent_ids: string[];
}

/** What ending a session would leave running. */
export interface RuntimeSessionEndEffect {
  /** Null when no agent is known. */
  key_keeps_working: boolean | null;
  agent: { id: string; name: string; can_pause: boolean } | null;
}

export interface RuntimeSessionUpdateRequest {
  action: 'end';
  reason?: string | null;
}

export interface RuntimeSessionActivityItem {
  activity_id?: string | null;
  activity_type:
    | 'model_interaction'
    | 'tool_call'
    | 'session_started'
    | 'session_ended'
    | 'agent_control_message'
    | 'browser_step'
    | 'artifact'
    | string;
  timestamp: string;
  title: string;
  summary: string | null;
  status: string | null;
  api_usage_id: string | null;
  tool_name: string | null;
  server_name: string | null;
  auth_subject_type: string | null;
  api_key_id: string | null;
  api_key_name: string | null;
  estimated_cost: number | null;
  total_tokens: number | null;
  request_fingerprint?: string | null;
  gateway_attempt?: number | null;
  is_retry?: boolean;
  retry_of_api_usage_id?: string | null;
  metadata?: Record<string, unknown>;
  /** What a tool call was asked to do, for readers of the audit log. */
  arguments?: Record<string, unknown> | null;
  arguments_state?:
    'recorded' | 'cut' | 'names_only' | 'withheld' | 'absent' | null;
  audit_event_id?: string | null;
}

/**
 * Availability of a stored session artifact. `evicted` means the per-session
 * or account bound dropped the bytes; `expired` means retention did.
 */
export type SessionArtifactAvailability = 'available' | 'evicted' | 'expired';

/** Pointer to a browser step's screenshot artifact (bytes fetched separately). */
export interface BrowserStepScreenshotRef {
  artifact_id: string;
  availability: SessionArtifactAvailability | string;
  content_type?: string | null;
  size_bytes?: number | null;
}

/**
 * `metadata` of a `browser_step` activity item, as stored by the browser-step
 * ingestion API and the Playwright MCP derivation. A step is an observation of
 * what the agent says it did, never an approval or proof of page state.
 */
export interface BrowserStepMetadata {
  occurred_at?: string | null;
  recorded_at?: string | null;
  source?: 'api' | 'browser_use' | 'skyvern' | 'playwright_mcp' | string;
  source_step_id?: string | null;
  step_index?: number | null;
  action?:
    | 'navigate'
    | 'click'
    | 'type'
    | 'select'
    | 'scroll'
    | 'screenshot'
    | 'extract'
    | 'wait'
    | 'done'
    | 'other'
    | string;
  url?: string | null;
  target?: string | null;
  reasoning?: string | null;
  extra?: Record<string, unknown> | null;
  screenshot?: BrowserStepScreenshotRef | null;
}

/**
 * `metadata.artifact` of an `artifact` activity item, written by the deposit
 * API (#1080) when the artifact is stored.
 */
export interface ArtifactRowMetadata {
  id: string;
  kind: string;
  name?: string | null;
  content_type?: string | null;
  size_bytes?: number | null;
  labels?: Record<string, unknown> | null;
  producer?: string | null;
}

/**
 * MCP `ResourceLink` (spec 2026-07-28) pointing at the artifact byte route.
 * Preloop fields with no MCP slot travel in `_meta["preloop.dev/artifact"]`.
 */
export interface McpResourceLink {
  type: 'resource_link';
  uri: string;
  name: string;
  mimeType: string;
  size: number;
  _meta?: Record<string, unknown>;
}

/** One item of `GET /runtime-sessions/{id}/artifacts`. */
export interface RuntimeSessionArtifactDescriptor {
  media_timing?: MediaTiming | null;
  id: string;
  runtime_session_id: string;
  activity_id?: string | null;
  kind: string;
  name?: string | null;
  content_type: string;
  size_bytes: number;
  sha256: string;
  labels: Record<string, unknown>;
  producer?: string | null;
  agent_id?: string | null;
  tool_name?: string | null;
  parent_artifact_id?: string | null;
  text_status?: string | null;
  availability: SessionArtifactAvailability | string;
  legal_hold: boolean;
  created_at: string;
  content_block: McpResourceLink;
}

/** One item of `GET /api/v1/artifacts` (account-wide search, #1086). */
export interface ArtifactSearchItem extends RuntimeSessionArtifactDescriptor {
  session_title?: string | null;
  agent_name?: string | null;
  /** Redacted text of the best matching chunk; set only with `q`. */
  excerpt?: { text: string; highlights: Array<[number, number]> } | null;
  /** Transcript only: start in seconds of the cue the excerpt is in. */
  cue_start?: number | null;
}

export interface ArtifactSearchResponse {
  items: ArtifactSearchItem[];
  next_cursor?: string | null;
  facets: { kind: Record<string, number>; site: Record<string, number> };
  facets_truncated: boolean;
}

export interface RuntimeSessionArtifactListResponse {
  items: RuntimeSessionArtifactDescriptor[];
  next_cursor?: string | null;
}

export interface RuntimeSessionActivityListResponse {
  has_more?: boolean;
  next_before?: string | null;
  has_newer?: boolean;
  next_after?: string | null;
  partial_turn?: boolean;
  items: RuntimeSessionActivityItem[];
}

export interface RuntimeSessionRequestTool {
  name: string | null;
  source: string | null;
  schema_tokens_estimate: number;
  stripped: boolean;
}

/**
 * Prompt-cache accounting for one gateway request.
 *
 * `null` on any token field means the provider did NOT report that number.
 * It must be rendered as "not reported", never as zero — a `0` here is a real
 * provider-reported zero and carries the opposite meaning.
 */
export interface RuntimeSessionRequestCache {
  cache_read_tokens: number | null;
  cache_creation_tokens: number | null;
  cache_miss_tokens: number | null;
  /** 'reported' = provider sent a miss count; 'derived' = prompt - read - write. */
  cache_miss_source: 'reported' | 'derived' | null;
  has_cache_data: boolean;
  usage_source: string | null;
}

export interface RuntimeSessionRequestItem {
  id: string;
  timestamp: string | null;
  model_alias: string | null;
  provider_name: string | null;
  status_code: number;
  is_error: boolean;
  error_class?: string | null;
  finish_reason: string | null;
  is_retry: boolean;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated_cost: number | null;
  /** Subscription request only: estimate at API prices, not billed (#2592). */
  api_equivalent_cost?: number | null;
  endpoint: string | null;
  auth_subject_type?: string | null;
  tools: RuntimeSessionRequestTool[];
  tools_total_schema_tokens: number;
  cache?: RuntimeSessionRequestCache;
}

/**
 * Whole-session prompt-cache rollup.
 *
 * The hit ratio covers only requests whose provider reported a cache split;
 * `uncovered_prompt_tokens` is the traffic excluded from that denominator.
 * `cache_write_tokens` is null when no provider in the session has a billable
 * cache-write concept at all. `estimated_cache_savings_usd` is null unless the
 * price catalog supports an exact figure, with `savings_omitted_reason` set.
 */
export interface RuntimeSessionCacheModelGroup {
  model_alias: string | null;
  provider_name: string | null;
  requests: number;
  cache_read_tokens: number;
  cache_creation_tokens: number;
  prompt_tokens: number;
  /** Rows whose provider reported no prompt total; excluded from
   *  `prompt_tokens` rather than counted as zero. */
  requests_with_unknown_prompt_tokens?: number;
  write_reported: boolean;
}

export interface RuntimeSessionCacheSummary {
  requests_total: number;
  requests_with_cache_data: number;
  requests_without_cache_data: number;
  covered_prompt_tokens: number;
  uncovered_prompt_tokens: number;
  cached_prompt_tokens: number;
  uncached_prompt_tokens: number;
  cache_write_tokens: number | null;
  cache_hit_ratio: number | null;
  estimated_cache_savings_usd: number | null;
  /** 'catalog_exact' | 'catalog_exact_partial' (lower bound) | null. */
  savings_basis: string | null;
  savings_omitted_reason: string | null;
  /** Covered requests whose provider reported no prompt total at all. */
  requests_with_unknown_prompt_tokens?: number;
  models?: RuntimeSessionCacheModelGroup[];
}

export interface RuntimeSessionRequestListResponse {
  items: RuntimeSessionRequestItem[];
  total: number;
  failed_count: number;
  limit: number;
  offset: number;
  next_offset: number | null;
  has_more: boolean;
  cache_summary?: RuntimeSessionCacheSummary;
  /** Whole-session subscription workload and its estimate (#2592). */
  subscription_usage?: SubscriptionUsageSummary | null;
}

/**
 * Sessions similar to the one being viewed.
 *
 * The shapes mirror `GET /api/v1/runtime-sessions/{id}/similar`. Two fields
 * are there for honesty rather than for display: `degraded` names everything
 * the comparison could not do, and `probe_chunks` against `embedded_chunks`
 * says how much of the session was actually compared.
 */
export type SimilarityBand = 'close' | 'related' | 'loose';

export interface SimilarSessionProbe {
  document_id: string;
  source_kind: string;
  source_id: string;
  chunk_index: number;
  occurred_at: string;
  role: string | null;
}

export interface SimilarSessionMatch {
  document_id: string;
  source_kind: string;
  source_id: string;
  chunk_index: number;
  occurred_at: string;
  role: string | null;
  similarity: number;
  band: SimilarityBand;
  redaction_state: string;
  text: string | null;
  probe: SimilarSessionProbe;
}

export interface SimilarSessionResult {
  runtime_session_id: string;
  session_source_type: string | null;
  session_source_id: string | null;
  session_reference: string | null;
  title: string | null;
  started_at: string | null;
  last_activity_at: string | null;
  score: number;
  similarity: number;
  band: SimilarityBand;
  matched_chunk_count: number;
  matches: SimilarSessionMatch[];
}

export interface SimilarSessionsDegraded {
  semantic: boolean;
  reasons: string[];
  detail: string | null;
}

export interface SimilarSessionsResponse {
  runtime_session_id: string;
  model_identity: string | null;
  embedded_chunks: number;
  probe_chunks: number;
  pending_chunks: number;
  window_days: number | null;
  limit: number;
  max_matches_per_session: number;
  degraded: SimilarSessionsDegraded;
  elapsed_ms: number;
  results: SimilarSessionResult[];
}

export interface SimilarSessionsParams {
  limit?: number;
  maxMatchesPerSession?: number;
  windowDays?: number;
  includeMatchText?: boolean;
}

export interface RuntimeSessionSummaryInsight {
  title: string;
  description: string;
  risk_level: 'low' | 'medium' | 'high' | string;
  highlights: string[];
  next_action: string | null;
  generated_by: 'local' | 'model' | string;
  fast_model_name: string | null;
  estimated_summary_cost: number;
}

export interface RuntimeSessionInteractionSummary {
  event_id: string;
  title: string;
  summary: string;
  key_points: string[];
  risk_level: 'low' | 'medium' | 'high' | string;
  next_action: string | null;
  generated_by: 'local' | 'model' | string;
  model_name: string | null;
  estimated_summary_cost: number;
}

export interface RuntimeSessionOptimizationActionSpec {
  type:
    | 'scope_tools'
    | 'set_budget'
    | 'open_events'
    | 'manage_output_filter'
    | string;
  params: Record<string, unknown>;
}

export interface ToolOutputFilter {
  id: string;
  account_id: string;
  server_name: string | null;
  tool_name: string;
  managed_agent_id: string | null;
  dropped_fields: string[];
  enabled: boolean;
  created_at: string;
}

export interface ToolOutputFilterListResponse {
  items: ToolOutputFilter[];
}

export interface ToolOutputFilterCreateRequest {
  server_name: string | null;
  tool_name: string;
  dropped_fields: string[];
  managed_agent_id: string | null;
}

export interface RuntimeSessionOptimizationSuggestion {
  id: string;
  title: string;
  description: string;
  expected_savings_tokens: number;
  expected_savings_usd: number;
  confidence: 'low' | 'medium' | 'high' | string;
  action_label: string;
  evidence: string[];
  evidence_event_ids?: string[];
  action?: RuntimeSessionOptimizationActionSpec | null;
}

export interface SessionContextProfileSegment {
  kind: string;
  estimated_tokens: number;
  share: number;
  event_ids?: string[];
  sample_excerpt?: string | null;
}

/** One measured idle-TTL prompt-cache expiry from context analysis. */
export interface SessionCacheIdleExpiryEvent {
  event_id: string;
  previous_event_id: string;
  api_usage_id?: string | null;
  idle_seconds: number;
  provider_ttl_seconds?: number;
  provider_name?: string | null;
  rewritten_tokens?: number;
  previous_cache_read_tokens?: number;
  current_cache_read_tokens?: number;
  measured_extra_cost_usd?: number | null;
}

export interface SessionCacheProfile {
  avg_repeated_prefix_tokens?: number;
  repeated_prefix_share?: number;
  prefix_stability?: string;
  cache_breaking_events?: Array<Record<string, unknown>>;
  measured_cache_read_tokens?: number;
  idle_expiry_events?: SessionCacheIdleExpiryEvent[];
  measured_idle_expiry_tokens?: number;
  measured_idle_expiry_extra_cost_usd?: number;
}

export interface SessionContextProfileData {
  session_id: string;
  analyzed_event_count: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  segments?: SessionContextProfileSegment[];
  cache_profile?: SessionCacheProfile | null;
  retry_profile?: Record<string, unknown> | null;
  tool_bloat?: Record<string, unknown> | null;
  tool_schema_overhead?: Record<string, unknown> | null;
}

export interface RuntimeSessionOptimizationResponse {
  generated_by: 'local' | 'model' | string;
  fast_model_name: string | null;
  model_id?: string | null;
  model_name?: string | null;
  token_usage?: GatewayTokenUsage;
  estimated_optimization_cost?: number;
  generated_at?: string | null;
  from_cache?: boolean;
  cache_miss?: boolean;
  llm_skipped_reason?: string | null;
  waste_score?: number | null;
  potential_savings_tokens?: number;
  potential_savings_usd?: number;
  analyzed_scope_total_tokens?: number;
  analyzed_scope_estimated_cost?: number;
  context_profile?: SessionContextProfileData | null;
  suggestions: RuntimeSessionOptimizationSuggestion[];
  /**
   * True only for the bundled example session. Never set for a real session.
   * When true the UI MUST label the result as sample data and MUST NOT treat
   * its figures as belonging to the account.
   */
  is_example?: boolean;
  example_notice?: string | null;
  example_provenance?: string | null;
  example_title?: string | null;
  example_pricing_note?: string | null;
}

/** Acknowledgement for an accepted async optimization analysis job. */
export interface RuntimeSessionOptimizationJobSubmitResponse {
  job_id: string;
  status: 'pending' | 'running' | 'succeeded' | 'failed' | string;
}

/** Poll response for one async optimization analysis job. */
export interface RuntimeSessionOptimizationJobStatusResponse {
  job_id: string;
  status: 'pending' | 'running' | 'succeeded' | 'failed' | string;
  /** Shaped exactly like the inline response; set only on success. */
  result: RuntimeSessionOptimizationResponse | null;
  /** User-facing failure message; set only on failure. */
  error: string | null;
}

export interface RuntimeSessionReplayResponse {
  id: string;
  runtime_session_id: string;
  status: 'completed' | 'aborted_budget' | 'no_payload' | string;
  input_delta_tokens: number;
  input_pct_saved: number;
  end_to_end_delta_median: number | null;
  end_to_end_delta_low: number | null;
  end_to_end_delta_high: number | null;
  inconclusive: boolean;
  cost_spent: number | null;
  n_runs: number;
}

export interface RuntimeSessionOptimizationAppliedAction {
  id: string;
  runtime_session_id: string;
  suggestion_id: string;
  suggestion_title: string | null;
  action_type: string;
  params: Record<string, unknown>;
  status: string;
  applied_by: string | null;
  applied_by_display_name?: string | null;
  applied_at: string;
  result: Record<string, unknown>;
  baseline?: Record<string, unknown> | null;
  outcome?: Record<string, unknown> | null;
}

export interface RuntimeSessionOptimizationActionListResponse {
  items: RuntimeSessionOptimizationAppliedAction[];
}

/**
 * Session artifact bytes against the account storage budget. ``by_kind``
 * always has screenshot and recording; newer servers add screencast, audio,
 * transcript, document, generated_file and trace, and may add more later.
 */
export interface SessionArtifactUsage {
  used_bytes: number;
  budget_bytes: number;
  by_kind: {
    screenshot: number;
    recording: number;
    [kind: string]: number;
  };
  evicted_count_30d: number;
}

/** Raw audio storage opt-in (#1102). Off by default; admin only to change. */
export interface SessionArtifactSettings {
  audio_storage_enabled: boolean;
  audio_retention_days: number;
  audio_retention_max_days: number;
  updated_by_user_id?: string | null;
  updated_at?: string | null;
}

export interface AccountGatewayUsageSummaryResponse {
  period_start: string;
  period_end: string;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number;
  unpriced_requests?: number;
  unpriced_tokens?: number;
  price_catalog?: PriceCatalogInfo | null;
  budget: GatewayBudgetSummary;
  requests_by_day: GatewayUsageByDay[];
  usage_by_model: GatewayUsageByModel[];
  usage_by_flow: GatewayUsageByFlow[];
  usage_by_session: GatewayUsageBySession[];
  /**
   * Sessions in the period, on the first page of a paged session breakdown
   * (`session_limit`); absent otherwise.
   */
  total_sessions?: number | null;
  usage_by_tool?: GatewayUsageByTool[];
  tool_invocations_truncated?: boolean | null;
  /**
   * Per-agent totals in the period (`breakdown=agents`), by the attribution
   * the agents list and agent detail use, so the three agree.
   */
  usage_by_agent?: GatewayUsageByAgent[];
  /**
   * Set when the server answered from a pre-aggregated rollup rather than the
   * raw request rows, which is how a year of usage comes back in a second.
   * A rollup is coarser than the rows behind it, so the card says where the
   * number came from instead of implying it counted every request.
   *
   * Both spellings are read because neither is universal across deployments;
   * absent on servers that do not roll up, and the label is then not shown.
   */
  from_rollup?: boolean | null;
  source?: string | null;
}

export interface RateLimitTotals {
  rate_limited_requests: number;
  // Sum of provider-advised Retry-After values observed on 429 responses:
  // a lower bound on wall-clock stall, read from real provider headers.
  blocked_ms: number;
  last_rate_limited_at: string | null;
  quota_exhausted_count: number;
  transient_count: number;
}

export interface RateLimitByModel {
  model_alias: string | null;
  provider_name: string | null;
  rate_limited_requests: number;
  blocked_ms: number;
  last_rate_limited_at: string | null;
}

export interface RateLimitBySession {
  runtime_session_id: string | null;
  runtime_principal_name: string | null;
  rate_limited_requests: number;
  blocked_ms: number;
  last_rate_limited_at: string | null;
}

export interface RateLimitSnapshotData {
  retry_after_ms?: number;
  requests_limit?: number;
  requests_remaining?: number;
  requests_reset_at?: string;
  requests_reset_after_ms?: number;
  tokens_limit?: number;
  tokens_remaining?: number;
  tokens_reset_at?: string;
  tokens_reset_after_ms?: number;
  subtype?: string;
  subtype_source?: string;
  headers?: Record<string, string>;
}

export interface RateLimitSnapshotItem {
  provider_name: string | null;
  model_alias: string | null;
  observed_at: string;
  status_code: number;
  upstream_credential_type: string | null;
  rate_limit: RateLimitSnapshotData;
}

export interface AccountRateLimitReportResponse {
  period_start: string;
  period_end: string;
  totals: RateLimitTotals;
  by_model: RateLimitByModel[];
  by_session: RateLimitBySession[];
  latest_snapshots: RateLimitSnapshotItem[];
}

export interface PriceCatalogInfo {
  source_url?: string | null;
  fetched_at?: string | null;
  model_count?: number | null;
}

/** One price in USD per million tokens, as providers publish them. */
export interface AIModelPrice {
  input_per_1m?: number | null;
  output_per_1m?: number | null;
  cached_input_per_1m?: number | null;
  blended_per_1m?: number | null;
  request_price?: number | null;
}

export type AIModelPricingSource =
  'override' | 'model_config' | 'catalog' | 'none';

/** What one model actually costs this account, and where that came from. */
export interface AIModelPricingResponse {
  ai_model_id: string;
  model_alias?: string | null;
  provider_name?: string | null;
  source: AIModelPricingSource;
  price: AIModelPrice;
  currency: string;
  override_id?: string | null;
  effective_from?: string | null;
  effective_until?: string | null;
  catalog_key?: string | null;
  /** True when the provider publishes a price list Preloop can read. */
  fetch_supported: boolean;
  fetch_provider_label?: string | null;
}

/** A price read from the provider for confirmation. Nothing is saved. */
export interface AIModelPriceQuote {
  ai_model_id: string;
  provider_name?: string | null;
  source_url: string;
  model_key: string;
  price: AIModelPrice;
  currency: string;
  fetched_at: string;
}

export interface ModelPriceOverride {
  id: string;
  account_id: string;
  ai_model_id: string | null;
  provider_name: string | null;
  model_alias: string;
  currency: string;
  fx_rate_to_usd?: number | null;
  input_price_per_1k: number | null;
  output_price_per_1k: number | null;
  cache_read_input_price_per_1k: number | null;
  cache_creation_input_price_per_1k: number | null;
  price_per_1k: number | null;
  request_price: number | null;
  discount_percent: number | null;
  prepaid_token_balance: number | null;
  prepaid_credit_balance_usd: number | null;
  effective_from: string | null;
  effective_until: string | null;
  is_active: boolean;
  notes: string | null;
  created_at: string;
  updated_at: string;
}

export type ModelPriceOverrideCreate = Omit<
  ModelPriceOverride,
  'id' | 'account_id' | 'created_at' | 'updated_at'
>;

export type ModelPriceOverrideUpdate = Partial<ModelPriceOverrideCreate>;

// Usage ingested from outside the gateway (e.g. a Cursor CSV/JSON export).
// Reported as its own block so imported spend is never mixed into
// `estimated_cost` or any budget figure (issue #123).
export interface ImportedUsageByModel {
  model_alias: string | null;
  source: string | null;
  request_count: number;
  total_tokens: number;
  imported_cost: number;
  last_event_at: string | null;
}

// One source-side conversation (thread) of imported usage. `estimated_cost`
// (hook/transcript-derived) and `reconciled_cost` (billing export) are kept
// as SEPARATE fields and must never be summed into one number. `null` means
// the source reported nothing ("not reported") — it is not zero. Entries
// whose parent_conversation_id matches another entry's conversation_id are
// subagent workers of that parent thread.
export interface ImportedUsageByConversation {
  conversation_id: string;
  /** The same id; the console calls these sessions. Absent on older servers. */
  session_id?: string | null;
  parent_conversation_id: string | null;
  source: string | null;
  /** Runtime session for the Sessions page link; absent on older servers. */
  runtime_session_id?: string | null;
  /** Stored title, else one derived from source, model and start time. */
  session_title?: string | null;
  session_title_generated?: boolean;
  /** Managed agent the session is attributed to, for the agent page link. */
  agent_id?: string | null;
  agent_name?: string | null;
  model?: string | null;
  first_event_at?: string | null;
  event_count: number;
  total_tokens: number | null;
  estimated_cost: number | null;
  reconciled_cost: number | null;
  last_event_at: string | null;
}

export interface ImportedUsageSummary {
  event_count: number;
  total_tokens: number;
  imported_cost: number;
  usage_by_model: ImportedUsageByModel[];
  // Absent on older servers; the console treats missing as "no rollup".
  usage_by_conversation?: ImportedUsageByConversation[];
}

// One model's share of the window's unpriced gateway usage. Names the models
// behind `unpriced_requests`/`unpriced_tokens` so the banner can point at a
// fix instead of only counting the damage.
export interface UnpricedModelUsage {
  model: string;
  requests: number;
  tokens: number;
}

/**
 * Subscription-covered gateway workload (#1401). Marginal API spend for these
 * requests is $0; `api_equivalent_cost` is an ESTIMATE of pay-per-use cost,
 * never a bill. Billed subscription dollars are not tracked: `billed` is
 * always null and `billed_available` false.
 */
export interface SubscriptionUsageSummary {
  request_count: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  api_equivalent_cost: number;
  api_equivalent_cost_is_estimate: true;
  covered_requests: number;
  coverage: number | null;
  billed: null;
  billed_available: false;
}

export type CostHealthStatus = 'pass' | 'warn' | 'fail' | 'skip';

export interface CostHealthCheck {
  key: string;
  status: CostHealthStatus;
  detail: string;
}

export interface CostHealthResponse {
  window_hours: number;
  checks: CostHealthCheck[];
  status: CostHealthStatus;
}

export interface SubscriptionFees {
  total: number;
  currency: string;
  other_currencies: { currency: string; amount: number }[];
  by_subscription: {
    subscription_id: string;
    provider: string;
    plan_label: string | null;
    amount: number;
    currency: string;
    price_source: string;
    seats: number;
  }[];
  by_user: { user_id: string; name: string | null; amount: number }[];
  unassigned: number;
  unpriced: { subscription_id: string; reason: string }[];
}

export interface CostAnalyticsSummaryResponse extends AccountGatewayUsageSummaryResponse {
  subscription_fees?: SubscriptionFees | null;
  total_cost?: number;
  has_imported_usage?: boolean | null;
  attribution?:
    | {
        key: string;
        name: string;
        agent_id: string | null;
        flow_id: string | null;
        request_count: number;
        token_usage: GatewayTokenUsage;
        estimated_cost: number;
      }[]
    | null;
  /** Client-side: when this answer was read from the server (cache-aware). */
  fetched_at?: string;
  // Absent (null) when the window contains no imported usage.
  imported_usage?: ImportedUsageSummary | null;
  // Absent (null) when the window contains no subscription-covered requests.
  subscription_usage?: SubscriptionUsageSummary | null;
  // Absent on older servers; the console treats missing as "none named".
  unpriced_models?: UnpricedModelUsage[];
  // Totals of the comparison window, when one was asked for.
  previous?: CostAnalyticsSummaryResponse | null;
}

export interface ProviderBillingConnection {
  id: string;
  provider: string;
  is_active: boolean;
  last_synced_at: string | null;
  last_error: string | null;
  created_at: string;
}

export interface CostReconciliationRow {
  provider: string;
  date: string;
  preloop_cost: number;
  provider_cost: number;
  drift_abs: number;
  drift_pct: number | null;
  preloop_tokens: number;
  provider_tokens: number;
}

export interface CostReconciliationResponse {
  rows: CostReconciliationRow[];
  total_preloop_cost: number;
  total_provider_cost: number;
  total_drift_abs: number;
  total_drift_pct: number | null;
}

// GitHub Copilot usage import (Cost page, Copilot tab). Every figure is
// imported from GitHub and is never gateway usage.
export interface CopilotConnection {
  id: string;
  organization: string;
  enterprise: string | null;
  has_enterprise_token: boolean;
  seat_price_monthly: number | null;
  currency: string;
  is_active: boolean;
  last_synced_at: string | null;
  last_synced_day: string | null;
  last_error: string | null;
  per_user_billing_status: string | null;
  per_user_billing_reason: string | null;
  metrics_status: string | null;
  metrics_reason: string | null;
  // Non-fatal problem from the last successful import.
  last_warning: string | null;
}

export interface CopilotConnectionUpsert {
  organization: string;
  enterprise?: string | null;
  token?: string | null;
  enterprise_token?: string | null;
  clear_enterprise_token?: boolean;
  seat_price_monthly: number | null;
  is_active?: boolean;
}

export interface CopilotSeat {
  login: string;
  last_activity_at: string | null;
  last_activity_editor: string | null;
}

export interface CopilotUsageSummary {
  metered_by_gateway: false;
  marker: string;
  period_start: string;
  period_end: string;
  connection: CopilotConnection | null;
  seats: {
    total_seats: number | null;
    plan_type: string | null;
    as_of: string | null;
    seat_price_monthly: number | null;
    currency: string;
    // Null when no seat price was entered: render no dollar line, not $0.
    monthly_seat_estimate: number | null;
    counted_under_subscription_fees?: boolean;
    assigned: CopilotSeat[];
  };
  premium_requests: {
    total_net_amount: number | null;
    currency: string;
    per_user_status: 'available' | 'unavailable' | 'no_data' | string;
    per_user_unavailable_reason: string | null;
    org_aggregate_net_amount: number | null;
    // Spend on per-developer days that no current seat holder explains.
    unattributed_net_amount: number | null;
    aggregate_days: number;
    by_developer: {
      login: string;
      net_amount: number | null;
      net_quantity: number | null;
    }[];
    by_model: {
      model: string;
      net_amount: number | null;
      net_quantity: number | null;
    }[];
  };
  model_mix: {
    login: string;
    basis: 'net_amount' | 'requests';
    models: { model: string; value: number; share: number }[];
  }[];
}

export interface RepriceResponse {
  provider_lookup?: Record<string, number> | null;
  job_id?: string | null;
  status_url?: string | null;
  submitted_async: boolean;
  // Null when submitted_async: nothing was scanned in-request, which is
  // different from "the window contained 0 rows".
  rows_examined: number | null;
  rows_updated: number | null;
  rows_skipped: number | null;
  cost_before: number | null;
  cost_after: number | null;
  dry_run: boolean;
}

export interface FlowGatewayUsageSummaryResponse {
  flow_id: string;
  flow_name: string | null;
  period_start: string;
  period_end: string;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number;
  budget: GatewayBudgetSummary;
  usage_by_model: GatewayUsageByModel[];
  usage_by_execution: GatewayUsageByExecution[];
}

type ModelUsage<T> = Omit<T, 'estimated_cost'> & {
  estimated_cost: number | null;
  cost_withheld?: boolean;
};

export interface AIModelGatewayUsageSummaryResponse {
  unpriced_requests?: number;
  review_runs?: number | null;
  cost_per_review?: number | null;
  ai_model_id: string;
  model_name: string;
  provider_name: string;
  model_identifier: string;
  period_start: string;
  period_end: string;
  /** What a zero stands for: covered use, or too much use to check. */
  zero_cost?: 'covered' | 'unclear' | null;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  /** Newest failed request in the window; a dismissal is fingerprinted with it. */
  last_failure_at?: string | null;
  /** Alias that failure carried, which is how the console groups failures. */
  last_failure_alias?: string | null;
  /** Failures newer than the requested `failed_since`, null when unasked. */
  failed_requests_since?: number | null;
  /**
   * Per-alias failure groups, one inbox item each. The page is Attention
   * if any of these is still unacknowledged.
   */
  alias_failures?: AIModelAliasFailure[];
  token_usage: GatewayTokenUsage;
  estimated_cost: number | null;
  cost_withheld?: boolean;
  unpriced_request_count?: number;
  requests_by_day: ModelUsage<GatewayUsageByDay>[];
  usage_by_session: ModelUsage<GatewayUsageBySession>[];
}

export interface AIModelAliasFailure {
  /** Alias the failing calls carried, which is how the console groups failures. */
  alias: string;
  /** Newest failed request for this alias; a dismissal is fingerprinted with it. */
  last_failure_at: string;
  failed_requests: number;
  /** Failures newer than this model's `failed_since` pair, null when unasked. */
  failed_requests_since?: number | null;
}

export interface AIModelUsageOverviewItem {
  ai_model_id: string;
  total_requests: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number | null;
  cost_withheld?: boolean;
}

export interface AIModelsUsageOverviewResponse {
  period_start: string;
  period_end: string;
  cost_withheld?: boolean;
  models: AIModelUsageOverviewItem[];
}

export interface AIModelOverviewItem {
  ai_model_id: string;
  model_name: string;
  provider_name: string;
  model_identifier: string;
  model_alias: string | null;
  is_default: boolean;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number | null;
  cost_withheld?: boolean;
  unpriced_request_count: number;
  active_session_count: number;
  last_request_at: string | null;
  /** Newest failed request in the window; a dismissal is fingerprinted with it. */
  last_failure_at?: string | null;
  /** Alias that failure carried, which is how the console groups failures. */
  last_failure_alias?: string | null;
  /** Failures newer than this model's `failed_since` pair, null when unasked. */
  failed_requests_since?: number | null;
  /**
   * Per-alias failure groups, one inbox item each. The Models row is
   * Attention if any of these is still unacknowledged.
   */
  alias_failures?: AIModelAliasFailure[];
  pricing_source: 'override' | 'model_config' | 'catalog' | 'none';
}

export interface AIModelsOverviewResponse {
  period_start: string;
  period_end: string;
  cost_withheld?: boolean;
  models: AIModelOverviewItem[];
  /** Spend of the equal window just before; only with include_prior_period. */
  prior_period_estimated_cost?: number | null;
}

export interface ApiKeyGatewayUsageSummaryResponse {
  api_key_id: string;
  period_start: string;
  period_end: string;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  token_usage: GatewayTokenUsage;
  estimated_cost: number;
  requests_by_day: GatewayUsageByDay[];
  usage_by_model: GatewayUsageByModel[];
  usage_by_session: GatewayUsageBySession[];
}

/** Agents and flows configured to use a model; not observed traffic. */
/** A flow that selects a model, with its state and most recent run. */
export interface AIModelFlowLink {
  id: string;
  name: string;
  is_enabled?: boolean | null;
  last_execution_at?: string | null;
  last_execution_status?: string | null;
}

export interface AIModelUsedByResponse {
  agents: { id: string; name: string; agent_kind: string | null }[];
  flows: AIModelFlowLink[];
  /** CI identities bound to the listed flows; metadata only. */
  ci_identities: {
    id: string;
    name: string;
    flow_id: string;
    is_active: boolean;
    retired: boolean;
    active_key_count: number;
    key_expires_at: string | null;
  }[];
  /** Other models of the account that use the same stored credential. */
  shared_credential_models: {
    id: string;
    name: string;
    credentials_status: string | null;
  }[];
  /** Listed flows that can run, and those that are disabled. */
  enabled_flow_count?: number;
  disabled_flow_count?: number;
  truncated: boolean;
}

/** Whether a flow's own model can serve a run (null: no model selected). */
export interface FlowModelHealth {
  status: 'ok' | 'error' | 'missing';
  code: string | null;
  model_id: string | null;
}

export type AIModelRuntimeSessionListResponse =
  AccountRuntimeSessionListResponse;

export type AIModelGatewayUsageSearchResponse = Omit<
  AccountGatewayUsageSearchResponse,
  'items'
> & {
  cost_withheld?: boolean;
  items: ModelUsage<GatewayUsageSearchResultItem>[];
};

export interface FetchIssuesListParams {
  query?: string;
  project_ids?: string[];
  status?: 'opened' | 'closed' | 'all';
  limit?: number;
  skip?: number;
  sort_by?: string;
  sort_order?: string;
}

export interface SearchIssuesParams {
  query: string;
  search_type: 'similarity' | 'fulltext';
  embedding_type: 'issue' | 'comment';
  project_ids?: string[];
  limit?: number;
}

export interface SearchResultItem {
  item_type: 'issue' | 'comment';
  item: any; // Using 'any' for comment for now
  similarity: number;
}

export interface SearchIssuesResponse {
  results: SearchResultItem[];
}

export type IssueStatus = 'opened' | 'closed' | 'all';

export interface ApiKey {
  tool_set_id?: string | null;
  scopes?: string[];
  id: string;
  name: string;
  /** The first characters of the key itself. */
  key_prefix?: string | null;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  key?: string;
  managed_agent_id?: string | null;
  runtime_principal_type?: string | null;
  runtime_principal_id?: string | null;
  runtime_principal_name?: string | null;
  last_activity_at?: string | null;
  activity_status?:
    'active_now' | 'recently_active' | 'idle' | 'revoked' | string;
  recent_model_calls?: number;
  recent_tool_calls?: number;
}

/** A repository on a code tracker that an issue project's flows work on. */
export interface RepositoryBinding {
  tracker_id: string;
  repository: string;
  base_branch?: string | null;
  default?: boolean;
}

export interface Project {
  id: string;
  name: string;
  key?: string;
  identifier?: string;
  description?: string;
  url?: string;
  organization_id: string;
  tracker_id?: string;
  /** Grouping inside the organization, e.g. the Bitbucket project. */
  group?: string | null;
  settings?: {
    repository_bindings?: RepositoryBinding[] | null;
    [key: string]: unknown;
  } | null;
}

export interface Organization {
  id: string;
  name: string;
  key?: string;
  identifier?: string;
  tracker_id: string;
}

export interface Issue {
  id: string;
  title: string;
  description: string;
  status: string;
  status_id: string;
  priority: string;
  priority_id: string;
  project_id: string;
  project_name: string;
  organization_id: string;
  organization_name: string;
  created_at: string;
  updated_at: string;
  key: string;
  source: string;
  url: string;
  labels?: string[] | null;
  assignee?: string | null;
  meta_data?: { url?: string } | Record<string, unknown> | null;
}

export interface IssueListItem {
  id: string;
  external_id: string;
  key: string;
  title: string;
  description?: string | null;
  status?: string | null;
  priority?: string | null;
  assignee?: string | null;
  labels?: string[] | null;
  organization: string;
  project: string;
  project_id: string;
  project_identifier?: string | null;
  url: string;
  created_at: string;
  updated_at: string;
}

export interface IssueListResponse {
  items: IssueListItem[];
  total: number;
  skip: number;
  limit: number;
}

export interface PullRequestListItem {
  number: number;
  iid: number;
  title: string;
  description?: string | null;
  url: string;
  author?: string | null;
  source_branch?: string | null;
  target_branch?: string | null;
  state: string;
  draft: boolean;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface PullRequestListResponse {
  items: PullRequestListItem[];
  page: number;
  limit: number;
  has_more: boolean;
  supported: boolean;
  fetched_at: string;
  /** Present when the tracker reports how many open rows exist in total. */
  total?: number | null;
}

export type VerdictStatus =
  'checking' | 'done' | 'failed' | 'timeout' | 'no_model';

export interface VerdictState {
  state: VerdictStatus;
  verdict?: {
    decision?: string;
    reason?: string;
    suggestion?: string;
    resolution?: string;
  };
}

export interface DuplicatePair {
  issue1: Issue;
  issue2: Issue;
  similarity: number;
  verified_as_duplicate: boolean | null;
}

export interface DuplicatesResponse {
  duplicates: DuplicatePair[];
}

export interface IssueComplianceResult {
  id: string;
  prompt_id: string;
  name: string;
  short_name: string;
  compliance_factor: number;
  reason: string;
  suggestion: string;
  annotated_description?: string;
  issue_id: string;
  created_at: string;
  updated_at: string;
}

export interface CompliancePromptMetadata {
  id: string;
  name: string;
  short_name: string;
}

export interface IssueEmbedding {
  issue_id: string;
  project_id: string;
  issue_key: string;
  issue_title: string;
  issue_created_at: string;
  embedding: number[];
}

export interface ComplianceSuggestion {
  title: string;
  description: string;
  changes: string;
}

export interface DependencyPair {
  source_issue_id: string;
  dependent_issue_id: string;
  reason: string;
  confidence_score: number;
  issue_key?: string;
  dependency_key?: string;
  is_committed: boolean;
  comes_from_tracker: boolean;
}

export interface DependencyResponse {
  dependencies: DependencyPair[];
}

// User Management Types
export interface User {
  display_name?: string | null;
  tool_set_name?: string | null;
  /** Account membership id, including for roles and audit attribution. */
  id: string;
  person_id?: string | null;
  identity_status?: string;
  avatar_url?: string | null;
  account_id: string;
  username: string | null;
  email: string | null;
  email_verified: boolean;
  full_name: string | null;
  is_active: boolean;
  user_source: string;
  oauth_provider: string | null;
  last_login: string | null;
  created_at: string;
  updated_at: string;
}

export interface UserCreate {
  username: string;
  email: string;
  full_name?: string;
  password: string;
  user_source?: string;
  is_active?: boolean;
  /** Neither is set: everything the account allows. */
  tool_set_id?: string;
  no_tools?: boolean;
  /** The pending invitation that was reviewed, null when there was none. */
  invitation_id?: string | null;
}

export interface UserUpdate {
  email?: string;
  full_name?: string;
  is_active?: boolean;
}

export interface UserListResponse {
  users: User[];
  total: number;
  skip: number;
  limit: number;
}

// Team Management Types
export interface Team {
  tool_set_name?: string | null;
  id: string;
  account_id: string;
  name: string;
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface TeamMember {
  id: string;
  team_id: string;
  user_id: string;
  role_id: string | null;
  joined_at: string;
  user?: User;
}

export interface TeamCreate {
  name: string;
  description?: string;
}

export interface TeamUpdate {
  name?: string;
  description?: string;
}

export interface TeamListResponse {
  teams: Team[];
  total: number;
  skip: number;
  limit: number;
}

// Invitation Management Types
export interface UserInvitation {
  id: string;
  account_id: string;
  email: string;
  invited_by: string | null;
  role_ids: string | null;
  team_ids?: string | null;
  tool_set_id?: string | null;
  workflow_id?: string | null;
  scope_digest?: string | null;
  no_tools?: boolean;
  status: 'pending' | 'accepted' | 'expired' | 'cancelled';
  expires_at: string;
  accepted_at: string | null;
  created_at: string;
  updated_at: string;
  /** Present on create: false when the invitation email did not go out. */
  email_sent?: boolean;
  /** One secret-free sentence saying why the email was not sent. */
  email_error?: string | null;
}

/** Outcome of an invitation email (create and resend). */
export interface InvitationEmailDelivery {
  email_sent: boolean;
  email_error: string | null;
}

export interface InvitationCreate {
  seat_confirmation?: string;
  tool_set_id?: string;
  workflow_id?: string;
  no_tools?: boolean;
  email: string;
  role_ids?: string[];
  team_ids?: string[];
}

export interface InvitationListResponse {
  invitations: UserInvitation[];
  total: number;
  skip: number;
  limit: number;
}

// Role Management Types
export interface RolePermission {
  id: string;
  name: string;
  description?: string | null;
}

export interface Role {
  id: string;
  name: string;
  description: string | null;
  is_system_role: boolean;
  /** ``GET /roles`` returns permission objects; older callers used names. */
  permissions: Array<string | RolePermission>;
}

export interface RoleListResponse {
  can_manage?: boolean;
  permissions?: { name: string; category: string; description?: string }[];
  roles: Role[];
  total: number;
}

export interface DashboardTelemetryResponse {
  active_agents: number;
  total_tool_calls: number;
  daily_cost: number;
  success_rate: number;
}

export type ApprovalRequestStatus =
  'pending' | 'approved' | 'declined' | 'expired' | 'cancelled';

/**
 * Attribution: who asked for an approval, resolved by the server.
 *
 * The ids alone rendered as truncated UUIDs, or worse, as the generic label
 * "AI agent" when the name column happened to be empty. The server now
 * resolves each id it holds into a name, and omits the part when the row it
 * points at is gone, so the console never has to guess.
 */
export interface ApprovalAgentSummary {
  id: string;
  name: string;
  /** `claude_code`, `cursor`, and so on. Absent on older agents. */
  kind?: string | null;
}

export interface ApprovalApiKeySummary {
  id: string;
  name: string;
}

export interface ApprovalSessionSummary {
  id: string;
  /** What the session is about; null when it has no title or reference. */
  subject?: string | null;
}

export interface ApprovalFlowExecutionSummary {
  id: string;
  flow_id?: string | null;
  flow_name?: string | null;
}

/**
 * One row a question is about: a finding, a file, a host.
 *
 * `id` is the value an answer refers to; everything else exists so the person
 * deciding reads the finding instead of matching an opaque id against prose.
 */
export interface QuestionItem {
  id: string;
  title?: string;
  description?: string;
  /**
   * Optional chip. Known values are lowercased
   * (critical | high | medium | low | info | unknown). Anything else is
   * passed through and rendered as a neutral chip.
   */
  severity?: string;
  badges?: string[];
  /** http(s) source link. The server refuses anything else. */
  href?: string;
  /**
   * Extra string keys the agent put on the row (linkedin, lead_file), kept
   * by the server for display. Plain text: http(s) URLs render as links.
   */
  fields?: Record<string, string>;
}

/**
 * One field of an answer form, in the JSON Schema subset the platform accepts
 * (backend/preloop/services/question_schema.py is the authoritative grammar).
 *
 * The subset is deliberately small because every field here has to be drawable:
 * a schema the console cannot render is refused when the agent asks, not
 * shown to a person as a blank page.
 */
export interface QuestionField {
  type?: 'string' | 'number' | 'integer' | 'boolean' | 'array' | 'object';
  title?: string;
  description?: string;
  enum?: Array<string | number>;
  /** date | date-time | textarea | email | uri */
  format?: string;
  minLength?: number;
  maxLength?: number;
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
  minItems?: number;
  maxItems?: number;
  items?: QuestionField;
  properties?: Record<string, QuestionField>;
  required?: string[];
  default?: unknown;
  /**
   * Filled by the platform from the deciding identity and the decision time.
   * Rendered read-only: an identity a person can type is not an identity.
   */
  'x-autofill'?: 'author' | 'date';
}

/** The shape of an answer. Always an object at the root. */
export interface QuestionSchema {
  type?: 'object';
  title?: string;
  description?: string;
  properties: Record<string, QuestionField>;
  required?: string[];
}

/** One field-level complaint, as the server reports it on a 422. */
export interface AnswerFieldError {
  path: string;
  message: string;
}

/**
 * A pending human decision surfaced by the approvals API.
 *
 * Three flavours share this shape:
 *  - tool approvals (approve / decline, optional comment)
 *  - agent questions (`is_question`, tool_name `ask_user`): the operator picks
 *    one of `question_options` or types free text when `allow_free_text`.
 *  - either of those carrying a form (`question_schema`, optionally with
 *    `question_items`): the operator fills the form and the answer is
 *    submitted as validated JSON.
 *
 * The question fields are optional so older backends that omit them degrade to
 * the plain approve/decline UI.
 */
export interface ApprovalRequest extends ChangedArguments, PersonalDelivery {
  if_decided?: import('./utils/continuation').IfDecided | null;
  continuation?: import('./utils/continuation').ContinuationReceipt | null;
  require_reason?: boolean;
  /** An approver can change the arguments before approving. */
  can_edit_arguments?: boolean;
  /** Why the arguments cannot be changed. */
  edit_refusal?: string | null;
  chat_delivery_status?: 'sent' | 'failed' | 'late' | null;
  /** The signed-in user's own vote, when they cast one. With several
      approvers a Deny or a dismissed question can be one vote of many, so
      the request stays pending for the others but no longer waits on this
      user. */
  decline_count?: number;
  remaining_approver?: string | null;
  my_decision?: 'approved' | 'declined' | null;
  /** Widest scope the approvals so far allow, while more are needed. */
  scope_limit?: 'once' | 'session' | 'always' | null;
  external_url?: string | null;
  external_reference?: string | null;
  external_result?: Record<string, unknown> | null;
  external_handoff_state?: string | null;
  id: string;
  account_id: string;
  tool_configuration_id: string | null;
  tool_source?: string | null;
  /**
   * The tool's own name, when `tool_name` is written differently: a tool that
   * is itself named `ask_user` arrives as `mcp/ask_user` or `agent/ask_user`.
   */
  called_name?: string | null;
  approval_workflow_id: string;
  execution_id: string | null;
  tool_name: string;
  requester_name?: string | null;
  server_name?: string | null;
  summary?: string | null;
  tool_args: Record<string, any>;
  agent_reasoning: string | null;
  status: ApprovalRequestStatus;
  requested_at: string;
  resolved_at: string | null;
  expires_at: string | null;
  approver_comment: string | null;
  /** Why it ended without a decision: `dismissed` or `session_ended`. */
  closed_reason?: string | null;
  /** Who dismissed it, when this person may know. */
  dismissed_by?: string | null;
  /** Set when an onboarded agent asked; links the request to its agent page. */
  managed_agent_id?: string | null;
  /** The runtime session the call came from, when the agent had one. */
  runtime_session_id?: string | null;
  managed_agent_name?: string | null;
  /** The credential the caller authenticated with. Known for every API call. */
  api_key_id?: string | null;
  /**
   * The same four facts, named. Absent on older servers, in which case the
   * ids above still carry the links.
   */
  agent?: ApprovalAgentSummary | null;
  api_key?: ApprovalApiKeySummary | null;
  session?: ApprovalSessionSummary | null;
  flow_execution?: ApprovalFlowExecutionSummary | null;
  webhook_posted_at?: string | null;
  webhook_error?: string | null;
  is_question?: boolean;
  question?: string | null;
  question_options?: string[] | null;
  allow_free_text?: boolean;
  /** Rows the question is about, rendered as a table with a checkbox each. */
  question_items?: QuestionItem[] | null;
  /** Shape of the answer. Present turns the answer box into a form. */
  question_schema?: QuestionSchema | null;
  /** Convenience mirror of `question_schema !== null`. */
  has_answer_form?: boolean;
  /** The validated form answer, once somebody filled it in. */
  structured_answer?: Record<string, unknown> | null;
  /** True when an AI judged this request rather than a person. */
  decided_by_ai?: boolean;
  /**
   * Recorded automatic cause: bypass, native_tool_approvals_off,
   * claude_code_prompts_auto, flow_approval_policy, or question_default. Unknown future values must not imply a bypass.
   */
  auto_approved_reason?: string | null;
  timeout_decision?: 'decline' | 'approve';
  timeout_approval_notice?: string | null;
  /** Surface of the answer; "default" when nobody answered. */
  answered_via?: string | null;
  /** When the default was applied. Stays set after a person overrules it. */
  defaulted_at?: string | null;
  auto_approval_bypass_id?: string | null;
  /** Whether a bypass granted approval without review. */
  was_bypassed?: boolean;
  /**
   * True only when a person actually made this decision. Every approval
   * statistic must filter on this — counting bypassed calls as approvals
   * would overstate how much human oversight actually happened.
   */
  decided_by_human?: boolean;
  /** A stored vote response or event supports this human decision. */
  human_decision_recorded?: boolean;
  /**
   * Why this request exists: the policy rule that gated the call, captured
   * when the request was created. Absent on rows created before this field
   * existed and on approvals raised without rule evaluation (the
   * `request_approval` builtin). Surfaces must omit the explanation rather
   * than guess at one.
   */
  /**
   * The agent already has the answer "pending", so an approved call runs only
   * when the agent asks again. False once it has run or cannot run any more.
   */
  awaiting_poll?: boolean;
  execution_notice?: string | null;
  picked_up_at?: string | null;
  /** Token responses omit arguments and report draft eligibility separately. */
  rule_draft_eligible?: boolean;
  rule_context?: ApprovalRuleContext | null;
}

/**
 * Where an approval's gating came from.
 *
 * `tool_access_rule` and `subject_scoped_rule` name an actual rule with an
 * expression. The rest describe gating that no rule produced, and carry an
 * `explanation` instead.
 */
export type ApprovalRuleContextSource =
  | 'tool_access_rule'
  | 'subject_scoped_rule'
  | 'tool_default_workflow'
  | 'rule_evaluation_error'
  | 'agent_permission_hook'
  | 'sensitive_data_rule'
  | 'model_io_rule'
  | 'unknown_tools_default'
  | 'registry';

/**
 * Snapshot of the policy rule that required an approval.
 *
 * Recorded at request creation, not recomputed at read time, so editing or
 * deleting a rule later cannot rewrite the reason a past approval was asked
 * for. It states WHAT matched. It is not a risk assessment: nobody scored
 * this call, an expression simply evaluated true.
 */
export interface ApprovalRuleContext {
  answer_window_seconds?: number;
  answer_window_source?: string;
  answer_window_reason?: string;
  connection_note_review?: boolean;
  approval_behavior?: 'every_call' | 'attended_only';
  /** The asking program puts the question to its own user when this expires. */
  asked_locally_on_expiry?: boolean;
  /** Set when a held call goes to its agent's own prompt once it expired. */
  asked_locally_by?: string | null;
  /** Such a prompt nobody answered here, whose call is known to have ended. */
  local_run?: { at: string; status: 'executed' | 'failed' };
  upstream_identity?: {
    mode: string;
    credential_kind?: string;
    user_id?: string;
    connection_id?: string;
  };
  sql_inspection?: {
    language?: string;
    argument?: string;
    complete: boolean;
    statements: { kind: string; relations: string[] }[];
  };
  code_inspection?: {
    reason?: string;
    language?: string;
    argument?: string;
    complete: boolean;
    requests: { method: string; path: string; resolved: boolean }[];
  };
  tool_args_redacted?: boolean;
  restorations?: string[];
  approver_view?: 'redacted' | 'original_until_decided';
  has_held_content?: boolean;
  reference_only?: boolean;
  held_spans?: Record<string, [number, number][]>;
  target?: string;
  caller_stopped_at?: string;
  previous_expired_request_id?: string;
  mcp_execution?: 'inline' | 'poll';
  source: ApprovalRuleContextSource;
  /** The policy action taken. In practice always `'require_approval'`. */
  decision: string;
  /** Rule description, falling back to its expression, then a generic label. */
  rule_name: string;
  /** Plain statement used when no named rule fired. */
  explanation?: string;
  rule_id?: string;
  /** The condition as the operator wrote it, e.g. `args.amount > 1000`. */
  expression?: string;
  expression_type?: string;
  /** Evaluation order; lower runs first. */
  priority?: number;
  /** Argument names the expression mentions. Presentational hint only. */
  referenced_args?: string[];
  /** Tool config the rule belongs to, for linking to where it is edited. */
  tool_configuration_id?: string;
  /** Lower-priority rules that would also have matched. Informational. */
  also_matched_rule_ids?: string[];
  /** Detector attributes for model I/O holds (never a full prompt). */
  detector_summary?: Record<string, unknown>;
  /** Runner owner consent: what the owner is asked to let run. */
  runner_flow?: RunnerFlowApprovalContext;
}

/**
 * Snapshot behind "Allow this flow to run on your runner?", built by
 * `services/runner_flow_consent_context.py`. Every field is optional:
 * missing facts are omitted, never guessed.
 */
export interface RunnerFlowApprovalContext {
  runner?: {
    name?: string;
    device?: { hostname?: string; os?: string; arch?: string };
  };
  harness?: string;
  model?: string;
  flow?: { id?: string; name?: string; href?: string };
  trigger?: {
    kind?: string;
    label?: string;
    actor?: string;
    source?: string;
    event?: string;
  };
  repositories?: Array<{ repository: string; branch?: string }>;
  directory?: string;
  publication?: { can_push?: boolean; label?: string };
  limits?: { timeout_seconds?: number };
  /** `this_run` today: one approval admits one execution. */
  scope?: string;
  scope_label?: string;
}

/** Mode of a time-boxed approval bypass. */
export type ApprovalBypassMode = 'mute_notifications' | 'auto_approve';

/**
 * A deliberate, expiring relaxation of approval gating.
 *
 * `mute_notifications` silences alerts while approvals still block the agent;
 * `auto_approve` also approves automatically and is a governance bypass.
 */
export interface ApprovalBypass {
  id: string;
  account_id: string;
  user_id: string;
  managed_agent_id: string | null;
  mode: ApprovalBypassMode;
  reason: string | null;
  created_by_user_id: string;
  created_via: string | null;
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  revoked_by_user_id: string | null;
  auto_approved_count: number;
  is_account_wide?: boolean;
  suppresses_approvals?: boolean;
}

/** Aggregate bypass state used to drive the console warning banner. */
export interface ApprovalBypassStatus {
  active: boolean;
  auto_approve_active: boolean;
  bypasses: ApprovalBypass[];
  soonest_expiry?: string | null;
}

/** Traffic classes the account kill switch can halt independently. */
export type KillSwitchScope = 'gateway' | 'tools' | 'flows';

/** One currently-halted scope with its activation audit data. */
export interface KillSwitchScopeState {
  operation_id?: string | null;
  checked_at?: string | null;
  stop_requested?: number | null;
  stop_confirmed?: number | null;
  scope: KillSwitchScope;
  activated_by_user_id: string | null;
  activated_by_username: string | null;
  activated_by_display_name?: string | null;
  activated_at: string | null;
  reason: string | null;
}

/**
 * Aggregate kill-switch state used to drive the halted-state banner.
 *
 * `active` is true when any scope is halted; each halted scope carries who
 * activated it, when, and why, so the banner can attribute the halt.
 */
export interface KillSwitchStatus {
  account_id?: string;
  account_name?: string | null;
  checked_at?: string;
  active: boolean;
  scopes: KillSwitchScopeState[];
}

/**
 * Optional payload carried on an approve/decline decision.
 *
 * Server-side precedence: `answer_text` > `selected_option` > `comment`.
 * `answer` is separate from all three: it is the filled-in form, validated
 * against the request's `question_schema`, and it is stored as data rather
 * than folded into the comment sentence.
 */
export interface ApprovalDecisionOptions {
  comment?: string | null;
  selected_option?: string | null;
  answer_text?: string | null;
  answer?: Record<string, unknown> | null;
  /** How far an approval reaches (remote-control-api §5); default `once`. */
  scope?: 'once' | 'session' | 'always' | null;
  /**
   * One of the ways the item lists in `if_decided`. Omitted for the default,
   * which is also what a server without continuation plans expects.
   */
  continue_with?: { action: string; session_id?: string | null } | null;
  /** The version of the arguments on screen, so no unseen change is approved. */
  arguments_version?: number | null;
  /** Approve with changes: the new values, and the arguments to leave out. */
  edited_arguments?: Record<string, unknown> | null;
  removed_arguments?: string[] | null;
}

/** One argument a person changed before approving a call. */
export interface ArgumentChange {
  name: string;
  before?: unknown;
  after?: unknown;
  added?: boolean;
  removed?: boolean;
}

/** One correction of a held call. */
export interface ArgumentEdit {
  version: number;
  at?: string | null;
  by?: string | null;
  by_name?: string | null;
  channel?: string | null;
  /** The rules ask other people about the changed call. */
  sent_to_other_approvers?: boolean;
  changes: ArgumentChange[];
}

/** How a call differs from the one its agent sent. */
export interface ChangedArguments {
  arguments_version?: number;
  argument_changes?: ArgumentChange[];
  argument_history?: ArgumentEdit[];
}

/** The arguments of a waiting call, as an approver can change them. */
export interface ApprovalEditForm {
  request_id: string;
  arguments_version: number;
  arguments: Record<string, unknown>;
  schema: Record<string, unknown>;
  /** Arguments that stay as they are, with the reason. */
  fixed?: Record<string, string>;
  changes?: ArgumentChange[];
}

/**
 * An outbound webhook endpoint as the API returns it.
 *
 * The signing secret is never in here: it is returned once by the create
 * call and afterwards only `secret_hint` (its last characters) is readable.
 * `source` is `account` for endpoints an operator registered and
 * `approval_workflow` for the compatibility rows mirroring a workflow's
 * `webhook_url`, which are listed but not editable here.
 */
export interface WebhookEndpoint {
  id: string;
  url: string;
  description: string | null;
  event_types: string[];
  active: boolean;
  source: string;
  restricted_ci?: boolean;
  secret_hint: string | null;
  created_by_user_id: string | null;
  consecutive_failures: number;
  circuit_open: boolean;
  last_delivery_status: string | null;
  last_delivery_at: string | null;
  last_response_code: number | null;
  last_error: string | null;
  created_at: string | null;
}

/** Create response, the only time the signing secret is readable. */
export interface WebhookEndpointCreated extends WebhookEndpoint {
  secret: string;
  secret_note: string;
}

/** One outbox row: what was queued, how it went and how many tries it took. */
export interface WebhookDelivery {
  id: string;
  endpoint_id: string;
  event_id: string;
  event_type: string;
  status: string;
  attempt_count: number;
  generation: number;
  occurred_at: string;
  next_attempt_at: string | null;
  delivered_at: string | null;
  response_status: number | null;
  last_error: string | null;
  created_at: string | null;
}

/**
 * The subscribable events plus this deployment's delivery contract.
 *
 * The console renders the create form from this rather than from a hard-coded
 * list, so a new event type or a retuned retry schedule shows up without a
 * frontend change.
 */
export interface WebhookCatalogue {
  version: string;
  event_types: { name: string; description: string }[];
  signature_header: string;
  tolerance_seconds: number;
  max_attempts: number;
  retry_delays_seconds: number[];
}

export interface RepriceJobStatus {
  provider_lookup?: Record<string, number> | null;
  id: string;
  status: 'queued' | 'running' | 'succeeded' | 'failed';
  attempts?: number;
  stalled?: boolean;
  heartbeat_at?: string | null;
  rows_examined: number | null;
  rows_updated: number | null;
  rows_skipped: number | null;
  cost_before: number | null;
  cost_after: number | null;
  dry_run: boolean;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

/** Anthropic usage import connection (#1413). The Admin key is never returned. */
export interface AnthropicConnection {
  id: string;
  has_key: boolean;
  key_hint: string | null;
  gateway_key_names: string[];
  is_active: boolean;
  last_synced_at: string | null;
  last_synced_day: string | null;
  last_error: string | null;
  last_warning: string | null;
}

export interface AnthropicConnectionUpsert {
  admin_key?: string;
  gateway_key_names?: string[];
  is_active?: boolean;
}

export interface AnthropicActorUsage {
  actor: string;
  actor_type: string | null;
  estimated_cost: number;
  tokens: number;
  num_sessions: number;
  lines_added: number;
  lines_removed: number;
  commits: number;
  pull_requests: number;
  days: number;
  user_id: string | null;
  mapping_source: 'mapping' | 'member_email' | null;
  gateway_subject_id: string | null;
}

export interface AnthropicUsageSummary {
  metered_by_gateway: false;
  marker: string;
  period_start: string;
  period_end: string;
  connection: AnthropicConnection | null;
  total_estimated_cost: number | null;
  total_tokens: number;
  currency: string;
  excluded_metered_by_gateway: {
    estimated_cost: number;
    tokens: number;
    actors: string[];
  };
  by_actor: AnthropicActorUsage[];
  by_model: { model: string; estimated_cost: number; tokens: number }[];
  not_attributable: string[];
}

/** Timing is a separate typed field, independent of user labels. */
export interface MediaTiming {
  started_at: string;
  duration_ms?: number | null;
  clock: 'agent' | 'server';
  step_offsets?: { source_step_id: string; offset_ms: number }[] | null;
}
export interface MediaSyncMapping {
  activity_id: string;
  activity_type: string;
  api_usage_id?: string | null;
  offset_ms: number;
  rule: 'exact' | 'occurred_at' | 'server_skew';
  approximate: boolean;
}
export interface RecordingSync {
  artifact_id: string;
  skew_ms: number;
  mappings: MediaSyncMapping[];
  unmapped_activity_ids: string[];
}
export interface MediaSyncResponse {
  recordings: RecordingSync[];
}
