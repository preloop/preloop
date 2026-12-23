import type { CallerScope } from './rule-journey';
import { getConsoleReaderIdentity } from './console-auth-identity';

export type CallerIntent = {
  caller: CallerScope['kind'] | 'me';
  action: 'allow' | 'deny' | 'require_approval';
  prompt: string;
  hint: string;
  server?: string;
  tool?: string;
};

/** Caller identity is a separate rule field and cannot be expressed in policy YAML. */
export function callerIntent(prompt: string): CallerIntent | undefined {
  const match =
    /\b(?:for|from|by|as|to|only|allow|permit|block|deny|when|if)\s+(?:only\s+)?(?:(me|myself|my\s+(?:user|account))\b|(?:the\s+|a\s+|my\s+|specific\s+)?(?:connected\s+)?(?:mcp\s+)?(member|user|client|agent)\b)|\b(only me|my user only)\b/i.exec(
      prompt
    );
  if (!match) return;
  const kind = match[2]?.toLowerCase();
  const caller =
    kind === 'client' || kind === 'agent' ? kind : kind ? 'member' : 'me';
  const hint = prompt
    .slice(match.index + match[0].length)
    .split(/[,;.!?]|\s+(?:only|when|if|on|to|for|and|or)\b/i)[0]
    .trim()
    .replace(/^["'`]|["'`]$/g, '');
  const action = /\b(?:deny|block|forbid|never allow|do not allow)\b/i.test(
    prompt
  )
    ? 'deny'
    : /\b(?:ask|require approval)\b/i.test(prompt)
      ? 'require_approval'
      : /\b(?:allow|permit)\b/i.test(prompt)
        ? 'allow'
        : 'require_approval';
  return { caller, hint: caller === 'me' ? '' : hint, action, prompt };
}

// Keep names and free text out of URLs. A reload without this hint still
// requires a caller of the requested kind before it can create a rule.
let pending:
  { id: string; reader: string | null; intent: CallerIntent } | undefined;

export function rememberIntent(id: string, intent: CallerIntent): void {
  pending = { id, reader: getConsoleReaderIdentity(), intent };
}

export function takeIntent(id: string | null): CallerIntent | undefined {
  if (
    !pending ||
    pending.id !== id ||
    pending.reader !== getConsoleReaderIdentity()
  )
    return;
  const { intent } = pending;
  pending = undefined;
  return intent;
}
