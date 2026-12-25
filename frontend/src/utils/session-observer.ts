import { paneClosed, terminalLocation } from './terminal-location';
import { cleanSessionSubject } from './session-subject';
import type {
  FlowGatewayConversationPreviewMessage,
  FlowGatewayEvent,
  GatewayTokenUsage,
  GatewayUsageBySession,
  RuntimeSessionActivityItem,
  RuntimeSessionSummary,
} from '../types';
import { sumTokenUsage } from '../components/token-figures';

export type SessionObserverScope =
  | 'account'
  | 'runtime_session'
  | 'managed_agent'
  | 'api_key'
  | 'ai_model'
  | 'audit';

// 'conversation' is the chat-style transcript (<session-chat-view>): only
// top-level prompts/responses expanded, everything else collapsed.
// 'timeline' is the original turn/delta transcript, 'chat' its talk-dialog
// variant; both keep rendering through <session-replay-panel>.
export type SessionReplayMode =
  'conversation' | 'timeline' | 'chat' | 'replay' | 'optimize';

/**
 * Event dispatched by transcript views to ask <preloop-session-observer> for
 * the next (earlier) page of gateway events. Dispatch sites use this constant;
 * Lit template `@event=` listener bindings must stay literal, so the observer's
 * templates repeat the string — keep them in sync with this.
 */
export const SESSION_EVENTS_PAGE_REQUESTED_EVENT =
  'session-events-page-requested';

export interface ObservedSession {
  id: string;
  sourceId: string | null;
  parentSessionId?: string | null;
  supervisionState?: string | null;
  firstPrompt?: string | null;
  cwd?: string | null;
  agentId?: string | null;
  subagentRole?: string | null;
  spawnLabel?: string | null;
  sourceType: string | null;
  title: string;
  subtitle: string | null;
  sessionReference: string | null;
  runtimePrincipalName: string | null;
  flowName: string | null;
  flowExecutionId: string | null;
  /** The agent or flow the session belongs to, linked in the console. */
  agentName?: string | null;
  agentHref?: string | null;
  flowHref?: string | null;
  status: string;
  startedAt: string | null;
  lastActivityAt: string | null;
  endedAt: string | null;
  totalRequests: number;
  successfulRequests: number;
  failedRequests: number;
  tokenUsage: GatewayTokenUsage;
  estimatedCost: number | null;
  latestModelAlias: string | null;
  latestProviderName: string | null;
  canLoadEvents: boolean;
  optimizationWasteScore: number | null;
  optimizationPotentialSavingsTokens: number | null;
  optimizationPotentialSavingsUsd: number | null;
  /** How many notes this session received; 0 for a session nobody steered. */
  noteCount: number;
  latestNoteAuthorDisplay: string | null;
  latestNoteAuthorAuthMethod: string | null;
  latestNoteAt: string | null;
  /**
   * Available artifacts by kind (`screenshot`, `transcript`, ...), from the
   * list row. Empty for a session without artifacts.
   */
  artifactCounts?: Record<string, number>;
  raw: unknown;
}

export interface SessionObserverFeatures {
  /** Dock finished recordings and resolve seeks through media-sync. */
  syncedRecordingPlayer?: boolean;
  summaries?: boolean;
  optimization?: boolean;
  auditLinks?: boolean;
  liveFollow?: boolean;
  replayModes?: boolean;
  rawPayloads?: boolean;
  endSession?: boolean;
  /**
   * Shows the "Similar sessions" panel under the replay.
   *
   * Off by default because it only answers where the account has opted into
   * session embedding; a host that turns it on gets a panel that says so
   * rather than an empty box.
   */
  similarSessions?: boolean;
  /**
   * Offers "Live desktop" in the toolbar when the live session's host has an
   * online desktop endpoint (#870), opening the viewer next to the timeline.
   * The button only appears once the server lists an endpoint, so a server
   * without desktop views leaves the toolbar unchanged.
   */
  liveDesktop?: boolean;
}

export interface SessionSummaryInsight {
  title: string;
  description: string;
  riskLevel: 'low' | 'medium' | 'high';
  highlights: string[];
  nextAction: string | null;
  generatedBy: 'local' | 'model';
  estimatedSummaryCost: number;
}

export interface SessionOptimizationSuggestion {
  id: string;
  title: string;
  description: string;
  expectedSavingsTokens: number;
  expectedSavingsUsd: number;
  confidence: 'low' | 'medium' | 'high';
  actionLabel: string;
  evidence: string[];
  evidenceEventIds?: string[];
  action?: {
    type: string;
    params: Record<string, unknown>;
  } | null;
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object'
    ? (value as Record<string, unknown>)
    : {};
}

function asString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

function asNumber(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0;
}

/**
 * Token totals as the observer keeps them, direction and cache included.
 *
 * The server answers input/output as well as prompt/completion; either pair
 * is read here so a session's figures survive whichever endpoint filled
 * them. `cache_hit_ratio` stays null when the server sent none: unknown is
 * not a measured zero.
 */
function getTokenUsage(value: unknown): GatewayTokenUsage {
  const tokenUsage = asRecord(value);
  const input =
    asNumber(tokenUsage.input_tokens) || asNumber(tokenUsage.prompt_tokens);
  const output =
    asNumber(tokenUsage.output_tokens) ||
    asNumber(tokenUsage.completion_tokens);
  return {
    prompt_tokens: input,
    completion_tokens: output,
    total_tokens: asNumber(tokenUsage.total_tokens),
    input_tokens: input,
    output_tokens: output,
    cache_read_tokens: asNumber(tokenUsage.cache_read_tokens),
    cache_write_tokens: asNumber(tokenUsage.cache_write_tokens),
    uncached_input_tokens: asNumber(tokenUsage.uncached_input_tokens),
    cache_hit_ratio:
      typeof tokenUsage.cache_hit_ratio === 'number'
        ? tokenUsage.cache_hit_ratio
        : null,
  };
}

export function formatSessionSourceLabel(sourceType: string | null): string {
  if (!sourceType) return 'Session';
  if (sourceType === 'flow_execution') return 'Flow execution';
  if (sourceType === 'claude_code') return 'Claude Code';
  if (sourceType === 'claude_desktop') return 'Claude Desktop';
  if (sourceType === 'gemini_cli') return 'Gemini CLI';
  if (sourceType === 'pi') return 'Pi';
  if (sourceType === 'deepseek') return 'DeepSeek Harness';
  if (sourceType === 'opencode') return 'OpenCode';
  return sourceType
    .split(/[_-]+/g)
    .filter(Boolean)
    .map((segment) => segment.charAt(0).toUpperCase() + segment.slice(1))
    .join(' ');
}

function getStatus(row: Record<string, unknown>): string {
  if (paneClosed(terminalLocation(row))) return 'ended';
  const explicit = asString(row.activity_status);
  if (explicit) return explicit;
  if (row.ended_at) return 'ended';
  if (row.is_active_now === true) return 'active_now';
  return 'idle';
}

export function looksLikeFilePath(value: string): boolean {
  const trimmed = value.trim();
  if (!trimmed) {
    return false;
  }
  if (trimmed.startsWith('/') || trimmed.startsWith('~')) {
    return true;
  }
  if (/^[A-Za-z]:[\\/]/.test(trimmed)) {
    return true;
  }
  return (
    (trimmed.includes('/') || trimmed.includes('\\')) &&
    /\.(json|ya?ml|toml|config|ini|env)$/i.test(trimmed)
  );
}

export function formatSessionIdLabel(id: string | null | undefined): string {
  if (!id) {
    return 'Session';
  }
  return id.length > 8 ? id.substring(0, 8) : id;
}

function getMeaningfulSessionReference(value: unknown): string | null {
  const reference = asString(value);
  if (!reference || looksLikeFilePath(reference)) {
    return null;
  }
  return reference;
}

function buildSessionTitleFallback(row: Record<string, unknown>): string {
  const sourceType = asString(row.session_source_type);
  const sourceLabel = formatSessionSourceLabel(sourceType);
  const sessionId = asString(row.id) || asString(row.runtime_session_id);
  const sourceId = asString(row.session_source_id);
  if (sessionId) {
    return `${sourceLabel} ${formatSessionIdLabel(sessionId)}`.trim();
  }
  if (sourceId) {
    return `${sourceLabel} ${sourceId}`.trim();
  }
  return 'Standalone API calls';
}

/** A subject field with harness plumbing stripped, or null when empty. */
function asSubject(value: unknown): string | null {
  return cleanSessionSubject(asString(value));
}

function buildTitle(row: Record<string, unknown>): string {
  return (
    asSubject(row.alias) ||
    asSubject(row.title) ||
    asSubject(row.first_prompt) ||
    asSubject(row.summary) ||
    asSubject(row.session_summary) ||
    asSubject(row.session_alias) ||
    asString(row.runtime_session_name) ||
    asString(row.runtime_principal_name) ||
    asString(row.flow_name) ||
    getMeaningfulSessionReference(row.session_reference) ||
    asString(row.model_alias) ||
    buildSessionTitleFallback(row)
  );
}

// Redact metering fields only. Request/response bodies and transcript text
// are user content, even when they mention a price.
export function withoutCostMetadata<T extends Record<string, unknown>>(
  metadata: T
): T {
  const copy = { ...metadata };
  for (const key of [
    'estimated_cost',
    'api_equivalent_cost',
    'pricing_snapshot',
    'budget',
    'estimated_cache_savings_usd',
  ])
    delete copy[key];
  return copy;
}

export function sessionCostWithheld(value: unknown): boolean {
  return asRecord(value).cost_withheld === true;
}

/** Older summaries omit coverage flags. Never coerce missing money to zero. */
export function sessionCost(value: unknown): number | null {
  const row = asRecord(value);
  const amount = row.estimated_cost;
  if (
    sessionCostWithheld(row) ||
    row.usage_source === 'none' ||
    (row.cost_is_known !== undefined && row.cost_is_known !== true) ||
    typeof amount !== 'number' ||
    !Number.isFinite(amount)
  )
    return null;
  if (
    row.unpriced_request_count === null ||
    (amount === 0 && Number(row.unpriced_request_count) > 0)
  )
    return null;
  return amount;
}

export const WITHHELD_SESSION_COST = {
  estimated_cost: null,
  cost_is_known: false,
  cost_withheld: true,
  optimization_potential_savings_usd: null,
} as const;

export function withoutSessionCost(session: ObservedSession): ObservedSession {
  return {
    ...session,
    estimatedCost: null,
    optimizationPotentialSavingsUsd: null,
    raw: {
      ...asRecord(session.raw),
      ...WITHHELD_SESSION_COST,
    },
  };
}

export function normalizeObservedSession(
  session:
    RuntimeSessionSummary | GatewayUsageBySession | Record<string, unknown>
): ObservedSession {
  const row = asRecord(session);
  const runtimeSessionId =
    asString(row.id) || asString(row.runtime_session_id) || null;
  const sourceType = asString(row.session_source_type);
  const sourceId = asString(row.session_source_id);
  const id =
    runtimeSessionId ||
    `standalone:${sourceType || 'unknown'}:${sourceId || 'api'}`;
  const requestCount =
    asNumber(row.total_requests) || asNumber(row.request_count);
  const tokenUsage = getTokenUsage(row.token_usage);
  const title = buildTitle(row);
  const sourceLabel = formatSessionSourceLabel(sourceType);
  const model = asString(row.latest_model_alias) || asString(row.model_alias);
  const provider =
    asString(row.latest_provider_name) || asString(row.provider_name);

  const observed: ObservedSession = {
    id,
    sourceId,
    parentSessionId: asString(row.parent_session_id),
    supervisionState: asString(row.supervision_state),
    firstPrompt: asString(row.first_prompt),
    cwd: asString(row.cwd),
    agentId: asString(row.agent_id) || asString(row.managed_agent_id),
    subagentRole: asString(row.subagent_role),
    spawnLabel: asString(row.alias),
    sourceType,
    title,
    subtitle:
      [sourceLabel, model, provider].filter(Boolean).join(' · ') || null,
    sessionReference: asString(row.session_reference),
    runtimePrincipalName: asString(row.runtime_principal_name),
    flowName: asString(row.flow_name),
    flowExecutionId: asString(row.flow_execution_id),
    agentName: asString(row.agent_name) || asString(row.managed_agent_name),
    agentHref:
      asString(row.agent_href) ||
      (asString(row.managed_agent_id)
        ? `/console/agents/${encodeURIComponent(asString(row.managed_agent_id)!)}`
        : null),
    flowHref:
      asString(row.flow_href) ||
      (asString(row.flow_id)
        ? `/console/flows/${encodeURIComponent(asString(row.flow_id)!)}`
        : null),
    status: getStatus(row),
    startedAt: asString(row.started_at),
    lastActivityAt:
      asString(row.last_activity_at) || asString(row.last_request_at),
    endedAt: asString(row.ended_at),
    totalRequests: requestCount,
    successfulRequests: asNumber(row.successful_requests),
    failedRequests: asNumber(row.failed_requests),
    tokenUsage,
    estimatedCost: sessionCost(row),
    latestModelAlias: model,
    latestProviderName: provider,
    canLoadEvents: Boolean(runtimeSessionId),
    optimizationWasteScore:
      typeof row.optimization_waste_score === 'number'
        ? row.optimization_waste_score
        : null,
    optimizationPotentialSavingsTokens:
      typeof row.optimization_potential_savings_tokens === 'number'
        ? row.optimization_potential_savings_tokens
        : null,
    optimizationPotentialSavingsUsd:
      typeof row.optimization_potential_savings_usd === 'number' &&
      Number.isFinite(row.optimization_potential_savings_usd)
        ? row.optimization_potential_savings_usd
        : null,
    noteCount:
      typeof row.note_count === 'number' && row.note_count > 0
        ? row.note_count
        : 0,
    latestNoteAuthorDisplay: asString(row.latest_note_author_display),
    latestNoteAuthorAuthMethod: asString(row.latest_note_author_auth_method),
    latestNoteAt: asString(row.latest_note_at),
    artifactCounts: artifactCountsFrom(row.artifact_counts),
    raw: session,
  };
  return sessionCostWithheld(row) ? withoutSessionCost(observed) : observed;
}

function artifactCountsFrom(value: unknown): Record<string, number> {
  const counts: Record<string, number> = {};
  if (!value || typeof value !== 'object') return counts;
  for (const [kind, count] of Object.entries(
    value as Record<string, unknown>
  )) {
    if (typeof count === 'number' && count > 0) counts[kind] = count;
  }
  return counts;
}

export function normalizeObservedSessions(
  sessions: Array<
    RuntimeSessionSummary | GatewayUsageBySession | Record<string, unknown>
  >,
  { preserveOrder = false }: { preserveOrder?: boolean } = {}
): ObservedSession[] {
  const byId = new Map<string, ObservedSession>();
  for (const row of sessions || []) {
    const session = normalizeObservedSession(row);
    const existing = byId.get(session.id);
    if (!existing) {
      byId.set(session.id, session);
      continue;
    }
    existing.totalRequests += session.totalRequests;
    existing.successfulRequests += session.successfulRequests;
    existing.failedRequests += session.failedRequests;
    if (sessionCostWithheld(session.raw)) {
      Object.assign(existing, withoutSessionCost(existing));
    } else {
      existing.estimatedCost =
        existing.estimatedCost === null || session.estimatedCost === null
          ? null
          : existing.estimatedCost + session.estimatedCost;
    }
    // Counts add and rates do not, which is exactly what sumTokenUsage
    // states. Repeating the arithmetic here gave the console a second
    // definition of the hit rate that nothing kept in step with the first.
    // Two real aggregates never sum to nothing, so the fallback is only for
    // the type.
    existing.tokenUsage =
      sumTokenUsage([existing.tokenUsage, session.tokenUsage]) ??
      existing.tokenUsage;
    if (
      session.lastActivityAt &&
      (!existing.lastActivityAt ||
        new Date(session.lastActivityAt).getTime() >
          new Date(existing.lastActivityAt).getTime())
    ) {
      existing.lastActivityAt = session.lastActivityAt;
    }
    // Note counts are per session, already counted by the server, so two rows
    // for one session carry the same figure: take it rather than add it.
    if (!existing.noteCount && session.noteCount) {
      existing.noteCount = session.noteCount;
      existing.latestNoteAuthorDisplay = session.latestNoteAuthorDisplay;
      existing.latestNoteAuthorAuthMethod = session.latestNoteAuthorAuthMethod;
      existing.latestNoteAt = session.latestNoteAt;
    }
    if (
      !Object.keys(existing.artifactCounts ?? {}).length &&
      Object.keys(session.artifactCounts ?? {}).length
    ) {
      existing.artifactCounts = session.artifactCounts;
    }
  }
  const rows = Array.from(byId.values());
  if (preserveOrder) return rows;
  return rows.sort((left, right) => {
    const leftTime = new Date(
      left.lastActivityAt || left.startedAt || 0
    ).getTime();
    const rightTime = new Date(
      right.lastActivityAt || right.startedAt || 0
    ).getTime();
    return rightTime - leftTime;
  });
}

export function getGatewayEventPreviewMessages(
  event: FlowGatewayEvent
): FlowGatewayConversationPreviewMessage[] {
  return Array.isArray(event.payload?.conversation_preview?.messages)
    ? event.payload.conversation_preview.messages
    : [];
}

export function getGatewayEventUserRequest(
  event: FlowGatewayEvent
): string | null {
  const messages = getGatewayEventPreviewMessages(event);
  const directUserMessage = [...messages]
    .reverse()
    .find((message) => message.role === 'user' && message.text);
  return (
    directUserMessage?.text?.trim() ||
    event.payload?.conversation_preview?.metadata?.last_user_excerpt?.trim() ||
    null
  );
}

export function formatCost(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'Unknown';
  if (value === 0) return '$0.00';
  return value >= 0.01 ? `$${value.toFixed(2)}` : `$${value.toFixed(4)}`;
}

export function formatNumber(value: number | null | undefined): string {
  return typeof value === 'number' ? value.toLocaleString() : '0';
}

export function summarizeSessionLocally(
  session: ObservedSession,
  events: FlowGatewayEvent[],
  activity: RuntimeSessionActivityItem[] = []
): SessionSummaryInsight {
  const errors = events.filter(
    (event) =>
      event.payload?.outcome === 'error' ||
      event.payload?.status_code === 429 ||
      Number(event.payload?.status_code || 0) >= 400
  );
  const toolCalls = activity.filter(
    (item) => item.activity_type === 'tool_call'
  );
  const firstRequest = events.map(getGatewayEventUserRequest).find(Boolean);
  const model =
    session.latestModelAlias ||
    events.find((event) => event.payload?.model_alias)?.payload.model_alias ||
    'the configured model';

  const highlights = [
    `${formatNumber(session.totalRequests || events.length)} model request${
      (session.totalRequests || events.length) === 1 ? '' : 's'
    }`,
    `${formatNumber(session.tokenUsage.total_tokens)} tokens`,
    ...(session.estimatedCost === null
      ? []
      : [`${formatCost(session.estimatedCost)} estimated spend`]),
  ];
  if (toolCalls.length) {
    highlights.push(`${formatNumber(toolCalls.length)} tool call events`);
  }
  if (firstRequest) {
    highlights.push(`User request: ${firstRequest.slice(0, 140)}`);
  }

  return {
    title: `${session.title} used ${model}`,
    description: errors.length
      ? `This session has ${errors.length} failed or denied gateway event${
          errors.length === 1 ? '' : 's'
        }. Start with the failed request details before optimizing spend.`
      : `This session completed without captured gateway errors. Expand requests to inspect prompts, context, tool usage, and raw payloads.`,
    riskLevel: errors.length
      ? 'high'
      : session.estimatedCost !== null && session.estimatedCost > 1
        ? 'medium'
        : 'low',
    highlights,
    nextAction: errors.length
      ? 'Review failed requests and related audit events.'
      : session.tokenUsage.total_tokens > 100_000
        ? 'Inspect large prompt segments for context that can be removed.'
        : null,
    generatedBy: 'local',
    estimatedSummaryCost: 0,
  };
}

/**
 * Minimal offline fallback used only when no backend-generated
 * suggestions are available. The backend response (grounded in the
 * session context profile) is the source of truth; this fallback makes
 * no savings claims of its own.
 */
export function suggestSessionOptimizations(
  session: ObservedSession
): SessionOptimizationSuggestion[] {
  const promptTokens = session.tokenUsage.prompt_tokens;
  const totalTokens = session.tokenUsage.total_tokens;

  if (promptTokens > 0 && promptTokens / Math.max(totalTokens, 1) > 0.75) {
    return [
      {
        id: 'trim-context',
        title: 'Trim prompt context',
        description:
          'Most tokens are prompt tokens. Generate suggestions for a measured breakdown of where they went.',
        expectedSavingsTokens: 0,
        expectedSavingsUsd: 0,
        confidence: 'medium',
        actionLabel: 'Review context segments',
        evidence: [
          `${formatNumber(promptTokens)} prompt tokens`,
          `${Math.round((promptTokens / Math.max(totalTokens, 1)) * 100)}% of session tokens were prompt-side`,
        ],
      },
    ];
  }

  return [
    {
      id: 'budget-guardrail',
      title: 'Add a scoped budget guardrail',
      description:
        'No obvious waste pattern was detected. A scoped budget still protects future sessions from unexpected spend spikes.',
      expectedSavingsTokens: 0,
      expectedSavingsUsd: 0,
      confidence: 'medium',
      actionLabel: 'Review budget policy',
      evidence:
        session.estimatedCost === null
          ? []
          : [`Current spend: ${formatCost(session.estimatedCost)}`],
    },
  ];
}
