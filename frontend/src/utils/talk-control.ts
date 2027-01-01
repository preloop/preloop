/**
 * Pure helpers for remote control in Talk (docs/remote-control-api.md):
 * capability checks, offline reasons, queued-prompt labels, unified diff
 * parsing and the per-session `seq` tracker used to resume a live stream.
 */
import type { ManagedAgentSummary } from '../types';

/** One selectable model or mode reported by the agent's plugin. */
export interface ControlOption {
  id: string;
  label: string;
}

/** Whether the agent reported one capability id. */
export function hasControlCapability(
  agent: ManagedAgentSummary | null | undefined,
  capability: string
): boolean {
  return Boolean(agent?.control_capabilities?.includes(capability));
}

/** The models or modes to offer, empty unless the capability is reported. */
export function controlOptions(
  agent: ManagedAgentSummary | null | undefined,
  kind: 'model' | 'mode'
): ControlOption[] {
  if (!hasControlCapability(agent, kind === 'model' ? 'set_model' : 'set_mode'))
    return [];
  const raw = kind === 'model' ? agent?.control_models : agent?.control_modes;
  return Array.isArray(raw)
    ? raw.filter(
        (item): item is ControlOption =>
          Boolean(item) &&
          typeof item.id === 'string' &&
          typeof item.label === 'string'
      )
    : [];
}

/** File types the attach button accepts, empty when attachments are off. */
export function attachmentAccept(
  agent: ManagedAgentSummary | null | undefined
): string {
  if (hasControlCapability(agent, 'attachments_file')) return '*/*';
  if (hasControlCapability(agent, 'attachments_image'))
    return 'image/png,image/jpeg,image/gif,image/webp';
  return '';
}

/** Per the contract: 10 MB per file, 5 files per prompt. */
export const ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024;
export const ATTACHMENT_MAX_COUNT = 5;

/** Why a file cannot be attached, or null when it can. */
export function attachmentRejection(
  file: { name: string; size: number; type: string },
  accept: string,
  alreadyAttached: number
): string | null {
  if (!accept) return 'This agent does not take attachments.';
  if (alreadyAttached >= ATTACHMENT_MAX_COUNT)
    return `Up to ${ATTACHMENT_MAX_COUNT} files per prompt.`;
  if (file.size > ATTACHMENT_MAX_BYTES)
    return `${file.name} is larger than 10 MB.`;
  if (accept !== '*/*' && !accept.split(',').includes(file.type))
    return `${file.name}: this agent takes images only.`;
  return null;
}

const OFFLINE_REASONS: Record<string, string> = {
  not_installed: 'The Agent Control plugin is not installed.',
  plugin_outdated: 'The Agent Control plugin needs an update.',
  sidecar_stopped: 'The sidecar on the host is not running.',
  agent_window_closed: 'The agent window on the host is closed.',
  never_connected: 'The agent has not connected yet.',
  disconnected: 'The agent disconnected.',
};

/** Human text for `control_offline_reason`, or null when online. */
export function offlineReasonText(
  reason: string | null | undefined
): string | null {
  if (!reason) return null;
  return OFFLINE_REASONS[reason] ?? 'The agent is offline.';
}

/** What a queued prompt's bubble says. */
export function queuedLabel(
  position: number | null | undefined,
  offline: boolean
): string {
  const where =
    typeof position === 'number' && position > 0 ? ` (#${position})` : '';
  return offline
    ? `Queued${where}. Sends when the agent reconnects.`
    : `Queued${where}. Runs when the current turn ends.`;
}

/** One line of a unified diff. */
export interface DiffLine {
  kind: 'add' | 'del' | 'ctx' | 'hunk';
  text: string;
}

/** One file of a unified diff. */
export interface DiffFile {
  path: string;
  added: number;
  removed: number;
  lines: DiffLine[];
}

function stripPrefix(path: string): string {
  const clean = path.split('\t')[0].trim();
  return clean.replace(/^[ab]\//, '');
}

/**
 * Split a unified diff into files. A diff with no `---`/`+++` headers is one
 * file named by `fallbackPath`.
 */
export function parseUnifiedDiff(diff: string, fallbackPath = ''): DiffFile[] {
  const files: DiffFile[] = [];
  let current: DiffFile | null = null;
  const open = (path: string): DiffFile => {
    current = { path, added: 0, removed: 0, lines: [] };
    files.push(current);
    return current;
  };
  const lines = diff.replace(/\r\n/g, '\n').split('\n');
  if (lines.length && lines[lines.length - 1] === '') lines.pop();
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    if (line.startsWith('diff --git ')) {
      current = null;
      continue;
    }
    if (line.startsWith('--- ') && lines[index + 1]?.startsWith('+++ ')) {
      const next = lines[index + 1].slice(4);
      const prev = line.slice(4);
      open(stripPrefix(next === '/dev/null' ? prev : next));
      index += 1;
      continue;
    }
    if (
      /^(index |new file mode|deleted file mode|similarity |rename )/.test(line)
    )
      continue;
    const file: DiffFile = current ?? open(fallbackPath || 'file');
    if (line.startsWith('@@')) file.lines.push({ kind: 'hunk', text: line });
    else if (line.startsWith('+')) {
      file.added += 1;
      file.lines.push({ kind: 'add', text: line.slice(1) });
    } else if (line.startsWith('-')) {
      file.removed += 1;
      file.lines.push({ kind: 'del', text: line.slice(1) });
    } else if (line.startsWith('\\')) continue;
    else
      file.lines.push({
        kind: 'ctx',
        text: line.startsWith(' ') ? line.slice(1) : line,
      });
  }
  return files;
}

/** What the tracker says about one incoming event. */
export type SeqVerdict = 'first' | 'next' | 'gap' | 'stale';

/**
 * Tracks the last `seq` seen per runtime session. A gap or a reconnect means
 * the client resumes with `GET /runtime-sessions/{id}/progress?after_seq=`.
 */
export class SessionSeqTracker {
  private last = new Map<string, number>();

  /** The last seq applied for a session, or null. */
  lastSeq(sessionId: string): number | null {
    return this.last.get(sessionId) ?? null;
  }

  /** Classify one event; `next`/`first` advance, `gap` does not. */
  observe(sessionId: string, seq: unknown): SeqVerdict {
    if (typeof seq !== 'number' || !Number.isInteger(seq)) return 'next';
    const previous = this.last.get(sessionId);
    if (previous === undefined) {
      this.last.set(sessionId, seq);
      return 'first';
    }
    if (seq <= previous) return 'stale';
    if (seq === previous + 1) {
      this.last.set(sessionId, seq);
      return 'next';
    }
    return 'gap';
  }

  /** Record events replayed by a resume call. */
  advance(sessionId: string, seq: number): void {
    const previous = this.last.get(sessionId);
    if (previous === undefined || seq > previous) this.last.set(sessionId, seq);
  }

  /** Forget a session (a `reset: true` resume reloads the thread). */
  reset(sessionId: string): void {
    this.last.delete(sessionId);
  }
}

/** An edit tool call turned into a unified diff for `talk-diff-view`. */
export interface ToolEditDiff {
  path: string;
  diff: string;
}

const EDIT_TOOLS = new Set([
  'edit',
  'multiedit',
  'multi_edit',
  'str_replace',
  'str_replace_editor',
  'str_replace_based_edit_tool',
  'replace',
]);
const WRITE_TOOLS = new Set(['write', 'create', 'write_file', 'create_file']);
const PATCH_TOOLS = new Set(['apply_patch', 'patch', 'applypatch']);

function parseArgs(text: string | null | undefined): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

function asLines(text: string): string[] {
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop();
  return lines;
}

function replacementHunk(oldText: string, newText: string): string[] {
  const removed = oldText ? asLines(oldText) : [];
  const added = newText ? asLines(newText) : [];
  return [
    `@@ -1,${removed.length} +1,${added.length} @@`,
    ...removed.map((line) => `-${line}`),
    ...added.map((line) => `+${line}`),
  ];
}

/** Convert a Codex `*** Begin Patch` envelope to a unified diff. */
export function codexPatchToUnified(patch: string): string {
  const out: string[] = [];
  for (const line of asLines(patch)) {
    const update = /^\*\*\* Update File: (.+)$/.exec(line);
    const add = /^\*\*\* Add File: (.+)$/.exec(line);
    const remove = /^\*\*\* Delete File: (.+)$/.exec(line);
    if (update) out.push(`--- a/${update[1]}`, `+++ b/${update[1]}`);
    else if (add) out.push('--- /dev/null', `+++ b/${add[1]}`);
    else if (remove) out.push(`--- a/${remove[1]}`, '+++ /dev/null');
    else if (/^\*\*\* (Begin Patch|End Patch|End of File|Move to:)/.test(line))
      continue;
    else out.push(line);
  }
  return out.join('\n');
}

function patchText(text: string): string {
  if (text.includes('*** Begin Patch')) return codexPatchToUnified(text);
  return text;
}

/**
 * A diff for an Edit/MultiEdit/Write/apply_patch tool call stored in the
 * thread, from its arguments (old_string/new_string, content or patch text).
 * Null for any other tool or when the arguments carry no edit.
 */
export function editDiffFromTool(
  name: string | null | undefined,
  argumentsText: string | null | undefined
): ToolEditDiff | null {
  const tool = (name || '').toLowerCase().split(/[.:/]/).pop() || '';
  const args = parseArgs(argumentsText);
  if (PATCH_TOOLS.has(tool)) {
    const raw =
      typeof args === 'string'
        ? args
        : args && typeof args === 'object'
          ? ['patch', 'input', 'diff']
              .map((key) => (args as Record<string, unknown>)[key])
              .find((value): value is string => typeof value === 'string')
          : undefined;
    if (!raw) return null;
    const diff = patchText(raw);
    const [first] = parseUnifiedDiff(diff);
    return first ? { path: first.path, diff } : null;
  }
  if (!args || typeof args !== 'object') return null;
  const record = args as Record<string, unknown>;
  const path = String(record.file_path ?? record.path ?? record.filename ?? '');
  const header = path ? [`--- a/${path}`, `+++ b/${path}`] : [];
  if (EDIT_TOOLS.has(tool)) {
    const edits = Array.isArray(record.edits)
      ? (record.edits as Record<string, unknown>[])
      : [record];
    const hunks = edits.flatMap((edit) => {
      const oldText = edit.old_string ?? edit.old_str ?? edit.oldText;
      const newText = edit.new_string ?? edit.new_str ?? edit.newText;
      return typeof oldText === 'string' || typeof newText === 'string'
        ? replacementHunk(
            typeof oldText === 'string' ? oldText : '',
            typeof newText === 'string' ? newText : ''
          )
        : [];
    });
    return hunks.length
      ? { path, diff: [...header, ...hunks].join('\n') }
      : null;
  }
  if (WRITE_TOOLS.has(tool)) {
    const content = record.content ?? record.file_text ?? record.text;
    if (typeof content !== 'string') return null;
    return {
      path,
      diff: [
        ...(path ? ['--- /dev/null', `+++ b/${path}`] : []),
        ...replacementHunk('', content),
      ].join('\n'),
    };
  }
  return null;
}

/** Approval scopes beyond `once` that this agent supports. */
export function approvalScopes(
  agent: ManagedAgentSummary | null | undefined
): Array<'session' | 'always'> {
  const scopes: Array<'session' | 'always'> = [];
  if (hasControlCapability(agent, 'approval_scope_session'))
    scopes.push('session');
  if (hasControlCapability(agent, 'approval_scope_always'))
    scopes.push('always');
  return scopes;
}

/**
 * True when an argument-level rule raised the request.
 *
 * "Always allow <tool>" writes an allow for the whole tool. Behind a rule
 * that only asks about some calls (refunds on a generic Stripe write tool),
 * that allow would wave through every other operation the tool can do, so
 * the option is offered only when the rule asked about the tool as a whole.
 */
export function askedByArgumentRule(request: {
  rule_context?: {
    expression?: string;
    approval_behavior?: string;
    referenced_args?: string[];
  } | null;
}): boolean {
  const context = request.rule_context;
  if (!context) return false;
  if (context.approval_behavior === 'every_call') return true;
  if ((context.referenced_args ?? []).length > 0) return true;
  const expression = (context.expression ?? '').trim().toLowerCase();
  // Older approvals can lack referenced_args. Keep inspection decisions
  // single-use even for negated, grouped and indexed expressions.
  return /\b(?:args|code|sql)\b/.test(expression);
}

/** Tools the server decides one call at a time (it refuses any scope). */
const UNSCOPABLE_TOOLS = new Set([
  'ask_user',
  'send_note',
  'desktop_control',
  'security_maintenance',
]);

/**
 * Scopes beyond `once` this approval request can carry.
 *
 * Mirrors the server's refusal rules so a card never offers a choice that
 * would be refused: questions and unscopable tools take no scope, a scope
 * needs a managed agent, `session` needs a session, and a request raised by
 * an argument rule is never widened to the whole tool. With several approvers,
 * a scope needs every one of them, so an earlier vote can rule it out.
 */
export function scopesForRequest(
  request: {
    tool_name?: string | null;
    called_name?: string | null;
    is_question?: boolean;
    managed_agent_id?: string | null;
    runtime_session_id?: string | null;
    scope_limit?: 'once' | 'session' | 'always' | null;
    rule_context?: {
      expression?: string;
      approval_behavior?: string;
      referenced_args?: string[];
    } | null;
  },
  supported: Array<'session' | 'always'>
): Array<'session' | 'always'> {
  if (request.is_question) return [];
  if (UNSCOPABLE_TOOLS.has(request.called_name ?? request.tool_name ?? ''))
    return [];
  if (!request.managed_agent_id) return [];
  if (askedByArgumentRule(request)) return [];
  const limit = request.scope_limit ?? 'always';
  if (limit === 'once') return [];
  return supported.filter(
    (scope) =>
      (scope !== 'session' || Boolean(request.runtime_session_id)) &&
      (scope !== 'always' || limit === 'always')
  );
}

/**
 * A client request id for one prompt, chosen before the first await. The
 * server answers a retry under the same id with the first receipt.
 */
export function newRequestId(): string {
  const source: Crypto = globalThis.crypto;
  if (typeof source.randomUUID === 'function') return source.randomUUID();
  const bytes = new Uint8Array(16);
  source.getRandomValues(bytes);
  bytes[6] = (bytes[6]! & 0x0f) | 0x40;
  bytes[8] = (bytes[8]! & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0'));
  return [
    hex.slice(0, 4).join(''),
    hex.slice(4, 6).join(''),
    hex.slice(6, 8).join(''),
    hex.slice(8, 10).join(''),
    hex.slice(10).join(''),
  ].join('-');
}
