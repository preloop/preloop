import { parseUTCDate, parseUtc } from './date';
import { isHarnessSideRequestEvent } from './harness-side-request';
import type { FlowGatewayEvent, RuntimeSessionActivityItem } from '../types';

export type ToolPhase =
  'requested' | 'running' | 'completed' | 'failed' | 'unknown';
export interface SessionTool {
  id: string;
  callId?: string;
  name: string;
  timestamp: string | null;
  phase: ToolPhase;
  arguments?: string;
  result?: string;
  redacted: boolean;
  truncated: boolean;
  durationMs?: number;
  repositoryArgs?: Record<string, unknown>;
  /**
   * The policy decision a native tool hook recorded for this call
   * (`allowed`, `denied`, `approved`, `declined`, `timed_out`). Set only on
   * the hook's row; the harness reports the call's execution separately.
   */
  decision?: NativeToolDecision;
}

export type NativeToolDecision =
  'allowed' | 'denied' | 'approved' | 'declined' | 'timed_out';
const NATIVE_DECISIONS: ReadonlySet<string> = new Set([
  'allowed',
  'denied',
  'approved',
  'declined',
  'timed_out',
]);
const record = (v: unknown): Record<string, unknown> | null =>
  v && typeof v === 'object' && !Array.isArray(v)
    ? (v as Record<string, unknown>)
    : null;
const text = (v: unknown): string =>
  typeof v === 'string' ? v : JSON.stringify(v ?? null);

/** Only captured structured evidence creates tools. Text equality is never identity. */
export function sessionTools(
  events: FlowGatewayEvent[],
  activity: RuntimeSessionActivityItem[] = [],
  options: { useArgumentSummary?: boolean } = {}
): SessionTool[] {
  const tools = new Map<string, SessionTool>();
  for (const event of [...events].sort(
    (a, b) => (parseUtc(a.timestamp) ?? NaN) - (parseUtc(b.timestamp) ?? NaN)
  )) {
    const entries: Record<string, unknown>[] = [];
    if (Array.isArray(event.payload?.tools)) {
      for (const item of event.payload.tools) {
        const r = record(item);
        if (r) entries.push(r);
      }
    } else if (
      event.payload?.capture_policy?.content_capture_enabled !== false
    ) {
      // Legacy bounded raw bodies are already capture-policy sanitized server side.
      const scan = (items: unknown): void => {
        if (!Array.isArray(items)) return;
        for (const item of items.slice(-256)) {
          const r = record(item);
          if (!r) continue;
          const kind =
            r.type === 'function_call' || r.type === 'tool_use'
              ? 'call'
              : r.type === 'function_call_output' ||
                  r.type === 'tool_result' ||
                  r.role === 'tool'
                ? 'result'
                : null;
          if (kind)
            entries.push({
              kind,
              call_id: r.call_id || r.tool_call_id || r.tool_use_id || r.id,
              name: r.name,
              text: text(
                kind === 'call'
                  ? (r.arguments ?? r.input)
                  : (r.output ?? r.content)
              ),
              is_error: r.is_error,
            });
          if (Array.isArray(r.tool_calls))
            for (const call of r.tool_calls) {
              const c = record(call),
                f = record(c?.function);
              if (c && f)
                entries.push({
                  kind: 'call',
                  call_id: c.id,
                  name: f.name,
                  text: text(f.arguments),
                });
            }
          scan(r.content);
        }
      };
      const req = record(event.payload?.request),
        res = record(event.payload?.response);
      scan(req?.messages);
      scan(req?.input);
      scan(res?.output);
      scan(res?.content);
      if (Array.isArray(res?.choices))
        for (const choice of res.choices) scan([record(choice)?.message]);
    }
    entries.forEach((entry, index) => {
      const callId =
        typeof entry.call_id === 'string' &&
        entry.call_id &&
        entry.call_id.length <= 256
          ? entry.call_id
          : undefined;
      const id = callId ? `tool:${callId}` : `tool:${event.id}:${index}`;
      const previous = tools.get(id);
      const tool: SessionTool = previous ?? {
        id,
        callId,
        name: 'Unknown tool',
        timestamp: event.timestamp,
        phase: 'unknown',
        redacted: false,
        truncated: false,
      };
      if (typeof entry.name === 'string' && entry.name) tool.name = entry.name;
      const content =
        typeof entry.text === 'string' ? entry.text.slice(0, 32768) : undefined;
      if (entry.kind === 'call') {
        tool.arguments = content;
        if (!previous?.result && tool.phase === 'unknown')
          tool.phase = 'requested';
      }
      if (entry.kind === 'result') {
        tool.result = content;
        tool.phase = entry.is_error === true ? 'failed' : 'completed';
      }
      tool.redacted ||= entry.redacted === true;
      tool.truncated ||=
        entry.truncated === true ||
        (typeof entry.text === 'string' && entry.text.length > 32768);
      tools.set(id, tool);
    });
  }
  // A native hook row carries no tool_use id, while the gateway saw the same
  // call as a tool_use in the model's response. Without pairing, one call
  // counted twice: once from the request, once from the hook (#2588).
  const claimed = new Set<string>();
  const pairNative = (name: string | undefined, at: string): string | null => {
    if (!name) return null;
    const when = parseUtc(at);
    let best: SessionTool | null = null;
    for (const tool of tools.values()) {
      if (!tool.callId || claimed.has(tool.id) || tool.name !== name) continue;
      const started = parseUtc(tool.timestamp);
      if (when !== null && started !== null && started > when) continue;
      if (
        !best ||
        (parseUtc(best.timestamp) ?? -Infinity) < (started ?? -Infinity)
      )
        best = tool;
    }
    return best?.id ?? null;
  };
  activity.forEach((item, index) => {
    if (item.activity_type !== 'tool_call') return;
    const m = record(item.metadata),
      callId = typeof m?.tool_call_id === 'string' ? m.tool_call_id : undefined;
    const paired =
      !callId && m?.origin === 'native_hook'
        ? pairNative(item.tool_name || undefined, item.timestamp)
        : null;
    const id = callId
      ? `tool:${callId}`
      : (paired ??
        `native:${item.activity_id || `${item.timestamp}:${index}`}`);
    claimed.add(id);
    const tool = tools.get(id) ?? {
      id,
      callId,
      name: item.tool_name || item.title || 'Unknown tool',
      timestamp: item.timestamp,
      phase: 'unknown' as ToolPhase,
      redacted: false,
      truncated: false,
    };
    const status = item.status?.toLowerCase();
    if (
      (status === 'running' || status === 'started') &&
      tool.phase !== 'completed' &&
      tool.phase !== 'failed'
    )
      tool.phase = 'running';
    else if (status === 'completed' || status === 'success')
      tool.phase = 'completed';
    else if (status === 'failed' || status === 'error') tool.phase = 'failed';
    else if (
      m?.origin === 'native_hook' &&
      status !== undefined &&
      NATIVE_DECISIONS.has(status)
    )
      // A hook row is a policy decision, not an execution lifecycle (#2561).
      tool.decision = status as NativeToolDecision;
    if (options.useArgumentSummary && m?.origin === 'native_hook') {
      // The activity summary describes the policy decision, not its inputs.
      if (typeof m.arguments_summary === 'string' && m.arguments_summary)
        tool.arguments ??= m.arguments_summary;
    } else {
      tool.arguments ??= item.summary || undefined;
    }
    tool.repositoryArgs = m ?? undefined;
    if (typeof m?.duration_ms === 'number') tool.durationMs = m.duration_ms;
    tools.set(id, tool);
  });
  return [...tools.values()];
}

export interface LiveWork {
  label: string;
  startedAt?: number;
  model?: string;
  count?: number;
}
/** Concurrent completion is correlated only by the producer's stable request id. */
export function sessionWork(
  events: FlowGatewayEvent[],
  ended: boolean,
  now = Date.now()
): LiveWork {
  if (ended) return { label: 'Ended' };
  const requests = new Map<string, FlowGatewayEvent>();
  const finished = new Set<string>();
  for (const event of events) {
    const id = event.payload?.request_id;
    if (typeof id !== 'string' || !id) continue;
    if (event.type === 'model_gateway_request_started') requests.set(id, event);
    else if (event.type.startsWith('model_gateway')) finished.add(id);
  }
  const active = [...requests].filter(
    ([id, event]) =>
      !finished.has(id) && now - (parseUtc(event.timestamp) ?? 0) < 120000
  );
  if (active.length)
    return {
      label: 'Model processing',
      count: active.length,
      model: String(active[0][1].payload?.model_alias || ''),
      startedAt: Math.min(
        ...active.map(([, event]) => parseUtc(event.timestamp) ?? 0)
      ),
    };
  if ([...requests].some(([id]) => !finished.has(id)))
    return { label: 'Activity unavailable' };
  // How the newest model call finished says whose turn it is: a reply that
  // ended the turn waits for the operator, a reply asking for tools means
  // the agent is running them. Older events without a reason keep the old
  // neutral label rather than guessing.
  const reason = lastFinishReason(events);
  if (reason === 'turn_end') return { label: 'Your turn' };
  if (reason === 'tool') return { label: 'Agent working' };
  return { label: events.length ? 'Waiting for agent' : 'Idle' };
}

const TURN_END_REASONS = new Set(['stop', 'end_turn', 'stop_sequence']);
const TOOL_REASONS = new Set(['tool_calls', 'tool_use', 'function_call']);

/**
 * `turn_end` or `tool` for the newest finished model call that stated a
 * finish reason, or null when none did.
 */
export function lastFinishReason(
  events: FlowGatewayEvent[]
): 'turn_end' | 'tool' | null {
  let newest: { at: number; reason: string } | null = null;
  for (const event of events) {
    const type = event.type || '';
    if (
      !type.startsWith('model_gateway') ||
      type === 'model_gateway_request_started'
    )
      continue;
    // A harness side request (title or status summariser) ends with "stop"
    // without the agent having finished anything.
    if (isHarnessSideRequestEvent(event)) continue;
    const reason = event.payload?.finish_reason;
    if (typeof reason !== 'string' || !reason) continue;
    const at = parseUtc(event.timestamp) ?? 0;
    if (!newest || at >= newest.at) newest = { at, reason };
  }
  if (!newest) return null;
  const reason = newest.reason.toLowerCase();
  if (TURN_END_REASONS.has(reason)) return 'turn_end';
  if (TOOL_REASONS.has(reason)) return 'tool';
  return null;
}

export function readablePayload(value: string | undefined): string {
  if (value === undefined) return 'No content captured.';
  try {
    return JSON.stringify(JSON.parse(value), null, 2);
  } catch {
    return value;
  }
}

/** The one argument that tells a call from the next, else the first three. */
export function argumentLine(args: Record<string, unknown>): string {
  for (const key of ['command', 'cmd', 'path', 'file_path', 'url', 'query'])
    if (typeof args[key] === 'string')
      return String(args[key]).replace(/\s+/g, ' ').slice(0, 180);
  return Object.entries(args)
    .slice(0, 3)
    .map(
      ([key, item]) =>
        `${key}: ${typeof item === 'string' ? item : JSON.stringify(item)}`
    )
    .join(' · ')
    .slice(0, 180);
}

/** Short, readable captured command/path/url; never interpreted as executable content. */
export function toolSummary(tool: SessionTool): string {
  const value = tool.arguments || tool.result || '';
  try {
    const parsed = JSON.parse(value);
    const args = record(parsed);
    if (args) return argumentLine(args);
  } catch {
    /* Malformed or plain multiline captures remain readable text. */
  }
  return value.replace(/\s+/g, ' ').slice(0, 180);
}

export function sessionTimelineTime(
  timestamp: string | null | undefined
): number {
  return timestamp ? parseUTCDate(timestamp).getTime() || 0 : 0;
}
