/**
 * Conversation reconstruction for the chat-style session transcript.
 *
 * Pure functions only: no Lit, no fetch. The builder turns stored gateway
 * events (each carrying the full accumulated message history as a
 * conversation preview, plus the capped raw request body) and activity rows
 * into chronological message and legacy step groups. Session views overlay
 * normalized named tools and approval cards, replacing provably identical
 * legacy tool steps while keeping uncorrelated historical content readable.
 *
 * Classification honesty rules (binding, see
 * factory/briefs/2026-08-06-transcript-redesign-spec.md section 2):
 * - Anthropic-style tool results arrive as role "user". They are detected
 *   EXACTLY from the raw request body's content-block structure
 *   (`type: "tool_result"` / role "tool" / Responses `function_call_output`)
 *   when that body was captured, and only heuristically (role substring)
 *   otherwise. Events without a usable raw body are counted in
 *   `stats.eventsWithoutRawBody` so the UI can say so instead of guessing.
 * - Injected pseudo-user segments (system reminders, [Preloop] question
 *   notices, local-command wrappers, compaction summaries) are matched by a
 *   deliberately conservative pattern list. When in doubt a user-role
 *   message STAYS a visible prompt: hiding a real prompt is worse than
 *   showing a misclassified reminder.
 */

import { REST_API_PREFIX } from '../api-path';
import type {
  FlowGatewayConversationPreviewMessage,
  FlowGatewayEvent,
  RuntimeSessionActivityItem,
} from '../types';
import type { LiveToolCall } from './live-session';
import { normalizeToolCalls } from './live-session';
import { isHarnessSideRequestEvent } from './harness-side-request';
import { hasTruncationMarker, isShortenedFormOf } from './event-details';

export {
  HARNESS_SIDE_REQUEST_PREFIXES,
  isHarnessSideRequest,
} from './harness-side-request';

export { TRUNCATION_MARKER_RE, hasTruncationMarker } from './event-details';

export type TranscriptStepKind =
  'tool_call' | 'tool_result' | 'system' | 'injected' | 'intermediate';

export interface TranscriptStep {
  activityId?: string | null;
  /** Gateway event the text came from, to read its full form. */
  eventId?: string;
  key: string;
  kind: TranscriptStepKind;
  label: string;
  text: string;
  timestamp: string | null;
  /** Which injection pattern matched (kind === 'injected' only). */
  injectedPatternId?: string;
  redacted?: boolean;
  truncated?: boolean;
  toolName?: string | null;
  serverName?: string | null;
  status?: string | null;
  /** Tool-call metadata, when it may carry `_preloop_repository`. */
  repositoryArgs?: Record<string, unknown> | null;
  toolCallIds?: string[];
  /** True when the classification came from exact structure, not a heuristic. */
  detectionExact: boolean;
}

export interface TranscriptMessageItem {
  type: 'message';
  key: string;
  kind: 'user_prompt' | 'agent_response' | 'operator' | 'tool_output';
  originLabel?: 'Tool output' | 'Skill output';
  role: string;
  text: string;
  timestamp: string | null;
  event: FlowGatewayEvent | null;
  activityId?: string | null;
  redacted?: boolean;
  truncated?: boolean;
  failed?: boolean;
  queued?: boolean;
  promptDelivery?: 'queued' | 'sent';
  /** Remote-control command behind an operator prompt (cancel while queued). */
  commandId?: string | null;
  /** Images attached to an operator prompt. */
  attachments?: TranscriptAttachment[];
  /** Set when the operator message is a delivered note. */
  note?: TranscriptNoteDelivery | null;
}

/** One file attached to a remote-control prompt. */
export interface TranscriptAttachment {
  filename: string;
  contentType: string;
  url: string;
}

/** Old summary rows ("Turn completed in 5515ms; tokens: 15") are status. */
const TURN_SUMMARY_RE = /^Turn completed in \d+ ?ms/;

function controlAttachments(value: unknown): TranscriptAttachment[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((entry) => {
    if (!entry || typeof entry !== 'object') return [];
    const item = entry as Record<string, unknown>;
    // The preview fetch uses the viewer's bearer token. Require a path
    // under this server's REST prefix.
    const url = item.preview_url;
    if (
      typeof url !== 'string' ||
      !url.startsWith(`${REST_API_PREFIX}/`) ||
      url.includes('\\')
    ) {
      return [];
    }
    return [
      {
        filename: typeof item.filename === 'string' ? item.filename : 'image',
        contentType:
          typeof item.content_type === 'string' ? item.content_type : '',
        url,
      },
    ];
  });
}

/** Who sent a delivered note, and where in the session it landed. */
export interface TranscriptNoteDelivery {
  noteId: string | null;
  authorDisplay: string | null;
  authorAuthMethod: string | null;
  turnIndex: number | null;
  /** Hook event that read the note (`pre_tool_use`, `stop`, ...), if any. */
  deliveryEvent?: string | null;
}

export interface TranscriptStepGroupItem {
  type: 'steps';
  key: string;
  steps: TranscriptStep[];
}

export interface TranscriptDividerItem {
  type: 'divider';
  key: string;
  label: string;
  timestamp: string | null;
}

/**
 * One `browser_step` activity, kept top level (never folded into a step
 * group) so browser actions and their screenshots stay visible between the
 * model and tool turns around them.
 */
export interface TranscriptBrowserStepItem {
  type: 'browser_step';
  key: string;
  timestamp: string | null;
  activity: RuntimeSessionActivityItem;
}

/**
 * One named tool invocation, rendered as its own card in chronological
 * context.
 *
 * Tool calls used to be folded into the anonymous step groups above, which is
 * exactly what made a session unreadable while it was running: "3 steps —
 * 2 tool calls, 1 tool result" says nothing about which tool is blocking. The
 * rows here keep the name, the lifecycle state and the deciding argument
 * visible without expanding anything.
 */
export interface TranscriptToolItem {
  type: 'tool';
  key: string;
  timestamp: string | null;
  call: LiveToolCall;
}

/**
 * One `artifact` activity (deposit API), kept top level like browser steps so
 * artifacts sit in time order between the turns around them.
 */
export interface TranscriptArtifactItem {
  type: 'artifact';
  key: string;
  timestamp: string | null;
  activity: RuntimeSessionActivityItem;
}

export type TranscriptItem =
  | TranscriptMessageItem
  | TranscriptStepGroupItem
  | TranscriptDividerItem
  | TranscriptBrowserStepItem
  | TranscriptToolItem
  | TranscriptArtifactItem;

export interface TranscriptStats {
  promptCount: number;
  responseCount: number;
  stepCount: number;
  toolResultCount: number;
  injectedCount: number;
  toolCallCount: number;
  /** `browser_step` activities kept as their own top-level rows. */
  browserStepCount: number;
  /** Gateway events whose raw request body was unavailable for exact
   *  tool-result detection. When > 0 the UI must disclose that some
   *  user-role bubbles may actually be tool results. */
  eventsWithoutRawBody: number;
  /** Gateway events whose raw body WAS captured but where one or more
   *  tool-result items yielded no matchable text — exact detection is only
   *  partial there, so those results may still render as user prompts. */
  eventsWithPartialToolResults: number;
  /** A gateway `tool_activity` collection dropped entries at its cap. */
  toolActivityTruncated: boolean;
  totalEvents: number;
}

export interface TranscriptBuildResult {
  items: TranscriptItem[];
  stats: TranscriptStats;
}

/**
 * Conservative harness-injection pattern list. Every entry is a known,
 * verifiable convention; anything not matched stays a visible prompt.
 */
export const INJECTED_SEGMENT_PATTERNS: Array<{
  id: string;
  label: string;
  test: (text: string) => boolean;
}> = [
  {
    // Preloop's own in-session question/approval notice
    // (backend services/ask_user_inband.py format_question_notice).
    id: 'preloop_notice',
    label: 'Preloop question notice',
    test: (text) => text.startsWith('[Preloop]'),
  },
  {
    id: 'system_reminder',
    label: 'System reminder',
    // A shortened text can have lost the opening tag.
    test: (text) =>
      text.includes('<system-reminder>') || text.includes('</system-reminder>'),
  },
  {
    id: 'caveat',
    label: 'Harness caveat',
    test: (text) => text.startsWith('Caveat: The messages below'),
  },
  {
    id: 'local_command',
    label: 'Local command',
    test: (text) =>
      text.includes('<command-name>') ||
      text.includes('<local-command-stdout>'),
  },
  {
    id: 'compaction',
    label: 'Compaction summary',
    test: (text) =>
      text.startsWith(
        'This session is being continued from a previous conversation'
      ),
  },
  {
    id: 'interrupted',
    label: 'Interrupt marker',
    test: (text) => text.startsWith('[Request interrupted'),
  },
];

/**
 * Exact-prefix gateway event-type check. The backend emits
 * `model_gateway_call` (services/model_gateway_events.py); prefix (not
 * substring) matching keeps hypothetical namespaced variants like
 * `model_gateway_call_v2` while excluding unrelated types that merely
 * contain the words somewhere inside.
 */
export function isModelGatewayEventType(type: string): boolean {
  return type.startsWith('model_gateway');
}

/** First-match injected pattern for a user-role text, or null. */
export function matchInjectedSegment(
  text: string
): { id: string; label: string } | null {
  const trimmed = text.trimStart();
  for (const pattern of INJECTED_SEGMENT_PATTERNS) {
    if (pattern.test(trimmed)) return { id: pattern.id, label: pattern.label };
  }
  return null;
}

// Prefix length used to match preview text against raw-body tool-result
// text. The two are capped at different lengths server-side (preview
// 32768/message, activity body strings 8192), so equality can only be
// asserted on a common prefix.
const TOOL_RESULT_MATCH_PREFIX = 400;

function normalizeForMatch(text: string): string {
  return text.replace(/\s+/g, ' ').trim().slice(0, TOOL_RESULT_MATCH_PREFIX);
}

/** Mirror of the backend's _content_to_preview_text flattening. */
function contentToText(content: unknown): string {
  if (content === null || content === undefined) return '';
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content
      .map((item) => contentToText(item))
      .filter(Boolean)
      .join('\n');
  }
  if (typeof content === 'object') {
    const record = content as Record<string, unknown>;
    if (typeof record.text === 'string') return record.text;
    if (record.content !== undefined) return contentToText(record.content);
    if (typeof record.output === 'string') return record.output;
    return '';
  }
  return String(content);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

/** Result of scanning a raw request body for exact tool-result texts. */
export interface RawToolResultScan {
  /** Normalized match prefixes, or null when exact detection is IMPOSSIBLE
   *  (no raw message array captured, or tool-result-shaped items present but
   *  NONE yielded usable text). An EMPTY set is a positive claim: the raw
   *  body was parsed and contains no tool results at all. */
  prefixes: Set<string> | null;
  /** Full user envelopes with structured tool output, including mixed blocks. */
  envelopes?: Set<string>;
  /** Tool-result-shaped items that yielded no matchable text. When
   *  `prefixes` is non-null and this is > 0, exact detection is PARTIAL for
   *  the event: the unextractable results cannot be matched and may be
   *  misclassified, so the UI must disclose the uncertainty. */
  unusableToolResults: number;
}

/**
 * Exact tool-result texts from the raw request body, as normalized match
 * prefixes. Detects OpenAI `role: "tool"` messages, Anthropic user messages
 * whose content array carries `type: "tool_result"` blocks, and Responses
 * API `function_call_output` items.
 *
 * `prefixes` is null when exact detection is IMPOSSIBLE, so callers can
 * degrade honestly: either no raw message array was captured (capture off,
 * older rows), or tool-result-shaped items were present but none yielded
 * usable text (unrecognized structure). When only SOME items yielded text,
 * the set is returned (exact matching still helps for those) and
 * `unusableToolResults` counts the rest so callers can disclose the gap.
 */
export function collectRawToolResultPrefixes(
  event: FlowGatewayEvent
): RawToolResultScan {
  const request = isRecord(event.payload?.request)
    ? (event.payload!.request as Record<string, unknown>)
    : null;
  if (!request) return { prefixes: null, unusableToolResults: 0 };
  const arrays: Array<readonly unknown[]> = [];
  if (Array.isArray(request.messages)) arrays.push(request.messages);
  if (Array.isArray(request.input)) arrays.push(request.input);
  if (!arrays.length) return { prefixes: null, unusableToolResults: 0 };

  const prefixes = new Set<string>();
  const envelopes = new Set<string>();
  let unusableToolResults = 0;
  let sawToolResultShape = false;
  for (const rawMessages of arrays) {
    for (const raw of rawMessages) {
      if (!isRecord(raw)) continue;
      const role = String(raw.role || '').toLowerCase();
      const itemType = String(raw.type || '').toLowerCase();
      if (role === 'tool' || itemType === 'function_call_output') {
        sawToolResultShape = true;
        const text = contentToText(raw.content ?? raw.output ?? raw);
        if (text.trim()) prefixes.add(normalizeForMatch(text));
        else unusableToolResults += 1;
        continue;
      }
      const content = raw.content;
      if (!Array.isArray(content)) continue;
      for (const block of content) {
        if (!isRecord(block)) continue;
        if (String(block.type || '').toLowerCase() === 'tool_result') {
          envelopes.add(normalizeForMatch(contentToText(content)));
          sawToolResultShape = true;
          const text = contentToText(block.content ?? block);
          if (text.trim()) prefixes.add(normalizeForMatch(text));
          else unusableToolResults += 1;
        }
      }
    }
  }
  // Tool-result items existed but none produced matchable text: exact
  // detection would silently misclassify every one of them as a prompt, so
  // report "no usable raw body" instead and let the heuristics (and the
  // stats disclosure) take over.
  if (sawToolResultShape && !prefixes.size) {
    return { prefixes: null, unusableToolResults };
  }
  return { prefixes, envelopes, unusableToolResults };
}

/** Preserve generated origin when a provider wraps output in a user message. */
function toolOutputOrigin(
  text: string,
  callIds?: readonly string[],
  toolEnvelopes?: Set<string> | null
): 'Tool output' | 'Skill output' | undefined {
  // Claude's generated skill envelope has a specific directory header. A
  // human mentioning skills in ordinary prose must remain a human prompt.
  if (
    /^(?:Launching skill:[^\n]+\n\s*)?Base directory for this skill:[^\n]+(?:\n|$)/i.test(
      text
    )
  ) {
    return 'Skill output';
  }
  if (callIds?.length || toolEnvelopes?.has(normalizeForMatch(text))) {
    return 'Tool output';
  }
  return undefined;
}

function previewMessages(
  event: FlowGatewayEvent
): FlowGatewayConversationPreviewMessage[] {
  const messages = event.payload?.conversation_preview?.messages;
  return Array.isArray(messages) ? messages : [];
}

function hasResponse(event: FlowGatewayEvent): boolean {
  return previewMessages(event).some(
    (message) =>
      (message.source || '').toLowerCase() === 'response' &&
      Boolean((message.text || '').trim())
  );
}

/** Readable error for a failed request, from what the gateway stored. */
function gatewayErrorText(event: FlowGatewayEvent): string {
  const detail: unknown = event.payload?.error_detail ?? event.payload?.error;
  const pick = (value: unknown): string | null => {
    if (typeof value === 'string' && value.trim()) return value.trim();
    if (value && typeof value === 'object') {
      const record = value as Record<string, unknown>;
      return pick(record.message) ?? pick(record.error) ?? pick(record.detail);
    }
    return null;
  };
  const text = pick(detail);
  const status = Number(event.payload?.status_code || 0);
  if (text)
    return status
      ? `Request failed (${status}): ${text}`
      : `Request failed: ${text}`;
  return status ? `Request failed (${status}).` : 'Request failed.';
}

function eventIsFailure(event: FlowGatewayEvent): boolean {
  const outcome = String(event.payload?.outcome || '').toLowerCase();
  if (['error', 'budget_denied', 'model_not_allowed'].includes(outcome))
    return true;
  const statusCode = Number(event.payload?.status_code || 0);
  return statusCode >= 400;
}

// Internal chronological atom before grouping.
type Atom =
  | { type: 'message'; item: TranscriptMessageItem; order: number }
  | { type: 'step'; step: TranscriptStep; order: number }
  | { type: 'divider'; item: TranscriptDividerItem; order: number }
  | { type: 'browser_step'; item: TranscriptBrowserStepItem; order: number }
  | { type: 'tool'; item: TranscriptToolItem; order: number }
  | { type: 'artifact'; item: TranscriptArtifactItem; order: number };

function atomTime(atom: Atom): number {
  const timestamp =
    atom.type === 'message'
      ? atom.item.timestamp
      : atom.type === 'step'
        ? atom.step.timestamp
        : atom.item.timestamp;
  const parsed = new Date(timestamp || 0).getTime();
  return Number.isNaN(parsed) ? 0 : parsed;
}

/**
 * Build the chat-shaped transcript. `events` may arrive in any order (the
 * observer stores them newest-first); `activity` rows supply tool calls,
 * operator messages and lifecycle markers.
 */
/** Stable source order for messages pushed with one batch timestamp. */
export function compareTranscriptActivity(
  left: RuntimeSessionActivityItem,
  right: RuntimeSessionActivityItem
): number {
  const time =
    new Date(left.timestamp || 0).getTime() -
    new Date(right.timestamp || 0).getTime();
  if (time) return time;
  const source = String(left.metadata?.external_id || '').localeCompare(
    String(right.metadata?.external_id || '')
  );
  if (source) return source;
  return (
    Number(left.metadata?.message_index || 0) -
    Number(right.metadata?.message_index || 0)
  );
}

/** Look up the fullest stored form of a message at one position. */
function fullTexts(
  events: FlowGatewayEvent[]
): (position: number, role: string, text: string) => string {
  const candidates = new Map<string, Set<string>>();
  for (const event of events) {
    previewMessages(event).forEach((message, index) => {
      const key = `${message.position ?? index}::${(message.role || 'message').toLowerCase()}`;
      const texts = candidates.get(key) ?? new Set<string>();
      texts.add((message.text || '').trim());
      candidates.set(key, texts);
    });
  }
  return (position, role, text) => {
    if (!hasTruncationMarker(text)) return text;
    let fullest = text;
    for (const candidate of candidates.get(`${position}::${role}`) ?? [])
      if (
        candidate.length > fullest.length &&
        isShortenedFormOf(text, candidate)
      )
        fullest = candidate;
    return fullest;
  };
}

export function buildConversation(
  events: FlowGatewayEvent[],
  activity: RuntimeSessionActivityItem[] = []
): TranscriptBuildResult {
  const stats: TranscriptStats = {
    promptCount: 0,
    responseCount: 0,
    stepCount: 0,
    toolResultCount: 0,
    injectedCount: 0,
    toolCallCount: 0,
    browserStepCount: 0,
    eventsWithoutRawBody: 0,
    eventsWithPartialToolResults: 0,
    toolActivityTruncated: false,
    totalEvents: 0,
  };

  const gatewayEvents = events
    .filter(
      (event) =>
        isModelGatewayEventType(event.type) || previewMessages(event).length
    )
    .sort(
      (left, right) =>
        new Date(left.timestamp || 0).getTime() -
        new Date(right.timestamp || 0).getTime()
    );
  stats.totalEvents = gatewayEvents.length;

  const atoms: Atom[] = [];
  let order = 0;
  const seenSignatures = new Set<string>();
  const fullTextOf = fullTexts(gatewayEvents);

  for (const event of gatewayEvents) {
    const scan = collectRawToolResultPrefixes(event);
    const toolResultPrefixes = scan.prefixes;
    if (
      toolResultPrefixes === null &&
      event.type !== 'model_gateway_request_started' &&
      // A hosted conversation turn is the durable user text and answer, not
      // a captured request, so it has no raw body to lose.
      event.type !== 'conversation_turn' &&
      !Array.isArray(event.payload?.tools)
    )
      stats.eventsWithoutRawBody += 1;
    else if (scan.unusableToolResults > 0) {
      stats.eventsWithPartialToolResults += 1;
    }
    const failed = eventIsFailure(event);
    const sideRequest = isHarnessSideRequestEvent(event);

    previewMessages(event).forEach((message, messageIndex) => {
      const role = (message.role || 'message').toLowerCase();
      // A delta page (history=delta) leaves replayed messages out, so the
      // array index is not the position; the server sends it explicitly.
      const position =
        typeof message.position === 'number' ? message.position : messageIndex;
      // One message can be stored whole in one call and shortened in the
      // next. The fullest form stands for all of them.
      const storedText = (message.text || '').trim();
      const text = fullTextOf(position, role, storedText);
      if (!text && !message.redacted) return;
      const source = (message.source || 'request').toLowerCase();
      // Growing-prefix delta: render a message only the first time it
      // appears across the session's accumulated request histories. The
      // position index is part of the signature so a genuinely repeated
      // identical text at a DIFFERENT conversation point (e.g. the user
      // sending "continue" twice) is not collapsed into one bubble, while
      // the same message replayed at the same position in later requests
      // still deduplicates — including an event's response, which the next
      // request replays as history at that same position. (An event-id
      // component would defeat the dedup outright: every request replays
      // the whole history.)
      const signature = `${position}::${role}::${text}`;
      if (text && seenSignatures.has(signature)) return;
      if (text) seenSignatures.add(signature);

      const key = `${event.id}:m:${messageIndex}`;
      const base = {
        key,
        eventId: event.id,
        text,
        timestamp: event.timestamp || null,
        redacted: Boolean(message.redacted),
        truncated:
          (text === storedText && Boolean(message.truncated)) ||
          hasTruncationMarker(text),
        toolCallIds: message.tool_call_ids,
      };

      if (sideRequest && (source === 'response' || role === 'user')) {
        stats.injectedCount += 1;
        atoms.push({
          type: 'step',
          order: order++,
          step: {
            kind: 'injected',
            label: 'Harness side request',
            injectedPatternId: 'harness_side_request',
            detectionExact: false,
            ...base,
          },
        });
        return;
      }

      if (source === 'response') {
        // Provisional agent response; the grouping pass demotes all but the
        // final response of each exchange to an 'intermediate' step.
        atoms.push({
          type: 'message',
          order: order++,
          item: {
            type: 'message',
            kind: 'agent_response',
            role: message.role || 'assistant',
            event,
            failed,
            ...base,
          },
        });
        return;
      }

      if (role === 'system') {
        atoms.push({
          type: 'step',
          order: order++,
          step: {
            kind: 'system',
            label: 'System prompt',
            detectionExact: true,
            ...base,
          },
        });
        return;
      }

      if (role.includes('tool') || role.includes('function')) {
        stats.toolResultCount += 1;
        atoms.push({
          type: 'step',
          order: order++,
          step: {
            kind: 'tool_result',
            label: 'Tool result',
            detectionExact: true,
            ...base,
          },
        });
        return;
      }

      if (role === 'assistant' || role.includes('agent')) {
        // Assistant text replayed inside a request body is conversation
        // history, not a new response: collapse it.
        atoms.push({
          type: 'step',
          order: order++,
          step: {
            kind: 'intermediate',
            label: 'Assistant (history)',
            detectionExact: true,
            ...base,
          },
        });
        return;
      }

      // User-role request message: exact tool-result check first.
      if (
        text &&
        toolResultPrefixes !== null &&
        toolResultPrefixes.has(normalizeForMatch(text))
      ) {
        stats.toolResultCount += 1;
        atoms.push({
          type: 'step',
          order: order++,
          step: {
            kind: 'tool_result',
            label: 'Tool result',
            detectionExact: true,
            ...base,
          },
        });
        return;
      }

      const injected = text
        ? matchInjectedSegment(
            // Set only on a shortened message that contained a reminder.
            message.typed_text ? `<system-reminder>${text}` : text
          )
        : null;
      if (injected) {
        stats.injectedCount += 1;
        atoms.push({
          type: 'step',
          order: order++,
          step: {
            kind: 'injected',
            label: injected.label,
            injectedPatternId: injected.id,
            detectionExact: false,
            ...base,
          },
        });
        return;
      }

      const originLabel = toolOutputOrigin(
        text,
        message.tool_call_ids,
        scan.envelopes
      );
      atoms.push({
        type: 'message',
        order: order++,
        item: {
          type: 'message',
          kind: originLabel ? 'tool_output' : 'user_prompt',
          originLabel,
          role: message.role || 'user',
          event,
          ...base,
        },
      });
    });
    // A failed request with no response (for example a model the key is not
    // authorized for) would otherwise leave no trace in the conversation;
    // the terminal prints the error, so the transcript shows a failed turn.
    if (failed && !hasResponse(event)) {
      atoms.push({
        type: 'message',
        order: order++,
        item: {
          type: 'message',
          key: `${event.id}:error`,
          kind: 'agent_response',
          role: 'assistant',
          text: gatewayErrorText(event),
          timestamp: event.timestamp || null,
          event,
          failed: true,
        },
      });
    }
  }

  // Named tool rows, from gateway `tool_activity` entries and native
  // `tool_call` rows. These are top level, never folded into a step group: a
  // generic "3 steps" count is what made a running session unreadable.
  const normalizedTools = normalizeToolCalls(gatewayEvents, activity);
  stats.toolActivityTruncated = normalizedTools.truncated;
  for (const call of normalizedTools) {
    stats.toolCallCount += 1;
    atoms.push({
      type: 'tool',
      order: order++,
      item: {
        type: 'tool',
        key: `tool:${call.key}`,
        timestamp: call.timestamp,
        call,
      },
    });
  }

  // Old rows: a result's streamed copy and an interrupt's echo were stored
  // alongside it. Index results and interrupts so both can be hidden.
  const controlResultTexts = new Map<string, Set<string>>();
  const interruptCommands = new Set<string>();
  for (const row of activity) {
    if ((row.activity_type || '').toLowerCase() !== 'agent_control_message') {
      continue;
    }
    const meta = (row.metadata || {}) as Record<string, unknown>;
    if (typeof meta.command_id !== 'string') continue;
    if (meta.kind === 'interrupt') interruptCommands.add(meta.command_id);
    if (meta.source === 'agent_control_result') {
      const texts = controlResultTexts.get(meta.command_id) ?? new Set();
      texts.add((row.summary || '').trim());
      controlResultTexts.set(meta.command_id, texts);
    }
  }

  for (const [index, item] of [...activity]
    .sort(compareTranscriptActivity)
    .entries()) {
    const activityType = (item.activity_type || '').toLowerCase();
    const key = `activity:${index}:${item.timestamp || ''}`;
    if (activityType === 'browser_step') {
      stats.browserStepCount += 1;
      atoms.push({
        type: 'browser_step',
        order: order++,
        item: {
          type: 'browser_step',
          key,
          timestamp: item.timestamp || null,
          activity: item,
        },
      });
      continue;
    }
    if (activityType === 'artifact') {
      atoms.push({
        type: 'artifact',
        order: order++,
        item: {
          type: 'artifact',
          key,
          timestamp: item.timestamp || null,
          activity: item,
        },
      });
      continue;
    }
    if (activityType === 'transcript_message') {
      const role = String(
        item.metadata?.role || item.status || 'assistant'
      ).toLowerCase();
      const text = item.summary || '';
      if (role === 'user' || role === 'assistant') {
        const originLabel =
          role === 'user'
            ? toolOutputOrigin(
                text,
                Array.isArray(item.metadata?.tool_call_ids)
                  ? item.metadata.tool_call_ids
                  : undefined
              )
            : undefined;
        atoms.push({
          type: 'message',
          order: order++,
          item: {
            type: 'message',
            key: `activity:${item.activity_id || key}`,
            kind: originLabel
              ? 'tool_output'
              : role === 'user'
                ? 'user_prompt'
                : 'agent_response',
            originLabel,
            role,
            text,
            timestamp: item.timestamp || null,
            event: null,
            activityId: item.activity_id,
          },
        });
      } else {
        atoms.push({
          type: 'step',
          order: order++,
          step: {
            key,
            activityId: item.activity_id,
            kind:
              role === 'tool'
                ? 'tool_result'
                : role === 'tool_use'
                  ? 'tool_call'
                  : 'system',
            label: item.title,
            text,
            timestamp: item.timestamp || null,
            detectionExact: true,
          },
        });
      }
      continue;
    }
    if (activityType === 'agent_control_message') {
      const metadata = (item.metadata || {}) as Record<string, unknown>;
      const role =
        typeof metadata.role === 'string' && metadata.role.trim()
          ? metadata.role
          : 'operator';
      const status = (item.status || '').toLowerCase();
      const text = item.summary || item.title || '';
      const commandId =
        typeof metadata.command_id === 'string' ? metadata.command_id : null;
      if (metadata.kind === 'interrupt') {
        atoms.push({
          type: 'divider',
          order: order++,
          item: {
            type: 'divider',
            key,
            label: 'Interrupted',
            timestamp: item.timestamp || null,
          },
        });
        continue;
      }
      if (role.toLowerCase() === 'assistant') {
        const source = metadata.source;
        if (source === 'agent_control_progress') {
          if (TURN_SUMMARY_RE.test(text.trim())) continue;
          if (
            commandId &&
            controlResultTexts.get(commandId)?.has(text.trim())
          ) {
            continue;
          }
        }
        if (
          source === 'agent_control_result' &&
          commandId &&
          interruptCommands.has(commandId) &&
          text.trim().toLowerCase() === 'interrupted'
        ) {
          continue;
        }
        atoms.push({
          type: 'message',
          order: order++,
          item: {
            type: 'message',
            key,
            kind: 'agent_response',
            activityId: item.activity_id,
            role: 'assistant',
            text,
            timestamp: item.timestamp || null,
            event: null,
          },
        });
        continue;
      }
      atoms.push({
        type: 'message',
        order: order++,
        item: {
          type: 'message',
          key,
          kind: 'operator',
          commandId,
          attachments: controlAttachments(metadata.attachments),
          activityId: item.activity_id,
          role,
          text: item.summary || item.title || '',
          timestamp: item.timestamp || null,
          event: null,
          queued: status === 'queued' || status === 'pending',
          promptDelivery:
            metadata.prompt_delivery === 'queued'
              ? 'queued'
              : metadata.prompt_delivery === 'sent'
                ? 'sent'
                : undefined,
          note: noteDelivery(metadata),
        },
      });
      continue;
    }
    if (
      activityType === 'session_started' ||
      activityType === 'session_ended'
    ) {
      atoms.push({
        type: 'divider',
        order: order++,
        item: {
          type: 'divider',
          key,
          label:
            activityType === 'session_started'
              ? 'Session started'
              : 'Session ended',
          timestamp: item.timestamp || null,
        },
      });
    }
  }

  atoms.sort((left, right) => {
    const delta = atomTime(left) - atomTime(right);
    return delta !== 0 ? delta : left.order - right.order;
  });

  // Demote every agent response except the LAST one of each exchange (the
  // stretch between consecutive user prompts) to a collapsed step.
  const responseIndexes: number[] = [];
  const finalResponses = new Set<number>();
  const flush = () => {
    const last = responseIndexes[responseIndexes.length - 1];
    if (last !== undefined) finalResponses.add(last);
    responseIndexes.length = 0;
  };
  atoms.forEach((atom, index) => {
    if (atom.type === 'message' && atom.item.kind === 'user_prompt') flush();
    if (atom.type === 'message' && atom.item.kind === 'agent_response') {
      responseIndexes.push(index);
    }
  });
  flush();

  const items: TranscriptItem[] = [];
  let currentSteps: TranscriptStep[] = [];
  const closeSteps = () => {
    if (!currentSteps.length) return;
    items.push({
      type: 'steps',
      key: `steps:${currentSteps[0].key}`,
      steps: currentSteps,
    });
    stats.stepCount += currentSteps.length;
    currentSteps = [];
  };

  atoms.forEach((atom, index) => {
    if (atom.type === 'step') {
      currentSteps.push(atom.step);
      return;
    }
    if (
      atom.type === 'divider' ||
      atom.type === 'browser_step' ||
      atom.type === 'tool' ||
      atom.type === 'artifact'
    ) {
      closeSteps();
      items.push(atom.item);
      return;
    }
    if (
      atom.item.kind === 'agent_response' &&
      !atom.item.activityId &&
      !finalResponses.has(index)
    ) {
      currentSteps.push({
        key: atom.item.key,
        kind: 'intermediate',
        label: 'Agent (working)',
        text: atom.item.text,
        timestamp: atom.item.timestamp,
        redacted: atom.item.redacted,
        truncated: atom.item.truncated,
        detectionExact: true,
      });
      return;
    }
    closeSteps();
    if (atom.item.kind === 'user_prompt') stats.promptCount += 1;
    if (atom.item.kind === 'agent_response') stats.responseCount += 1;
    items.push(atom.item);
  });
  closeSteps();

  return { items, stats };
}

/**
 * The note behind an operator message row, when it is one.
 *
 * Delivery writes `kind: operator_note` with the note id, author and turn on
 * the timeline row; a command or a talk message has none of them.
 */
function noteDelivery(
  metadata: Record<string, unknown>
): TranscriptNoteDelivery | null {
  if (metadata.kind !== 'operator_note') return null;
  const text = (value: unknown): string | null =>
    typeof value === 'string' && value.trim() ? value : null;
  return {
    noteId: text(metadata.operator_note_id) ?? text(metadata.note_id),
    authorDisplay: text(metadata.author_display),
    authorAuthMethod: text(metadata.author_auth_method),
    turnIndex:
      typeof metadata.turn_index === 'number' ? metadata.turn_index : null,
    deliveryEvent: text(metadata.delivery_event),
  };
}
