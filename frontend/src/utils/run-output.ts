/**
 * What a run said, out of what its process printed.
 *
 * `model_output_summary` is the tail of the agent's output. Several harnesses
 * print one JSON event per line, so the stored text is mostly machine events
 * around one final message.
 */

const EVENT_TYPES = new Set([
  'assistant',
  'error',
  'result',
  'step_finish',
  'step_start',
  'stream_event',
  'system',
  'text',
  'tool_use',
  'user',
]);

const object = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;

const words = (value: unknown): string =>
  typeof value === 'string' ? value.trim() : '';

/** The event on this line, `{}` for one that was cut, or null for prose. */
function eventLine(line: string): Record<string, unknown> | null {
  const text = line.trim();
  if (!text.startsWith('{')) return null;
  try {
    const event = object(JSON.parse(text));
    const type = event?.type;
    if (event && 'codex_diagnostic' in event) return event;
    return typeof type === 'string' &&
      (EVENT_TYPES.has(type) || /^(?:thread|turn|item)\./.test(type))
      ? event
      : null;
  } catch {
    return /^\{\s*"type"\s*:\s*"/.test(text) ? {} : null;
  }
}

/** The assistant's message in one event, for the harnesses Preloop runs. */
function messageIn(event: Record<string, unknown>): string {
  if (event.type === 'item.completed') {
    const item = object(event.item);
    return item?.type === 'agent_message' ? words(item.text) : '';
  }
  if (event.type === 'result') return event.is_error ? '' : words(event.result);
  if (event.type === 'text') return words(object(event.part)?.text);
  if (event.type === 'assistant') {
    const content = object(event.message)?.content;
    if (!Array.isArray(content)) return words(content);
    return content
      .map((block) => object(block))
      .filter((block) => block?.type === 'text')
      .map((block) => words(block?.text))
      .filter(Boolean)
      .join('\n\n');
  }
  return '';
}

export interface RunOutput {
  /** The readable part. Empty when only machine events were kept. */
  text: string;
  /** Lines of machine events left out of `text`. */
  events: number;
}

export function readRunOutput(source: string | null | undefined): RunOutput {
  const raw = (source ?? '').trim();
  const prose: string[] = [];
  let message = '';
  let events = 0;
  let fenced = false;
  for (const line of raw.split('\n')) {
    // An event printed inside a code block is an example, not the log.
    if (/^\s*(?:```|~~~)/.test(line)) fenced = !fenced;
    const event = fenced ? null : eventLine(line);
    if (!event) {
      prose.push(line);
      continue;
    }
    events++;
    message = messageIn(event) || message;
  }
  if (!events) return { text: raw, events };
  const rest = prose
    .join('\n')
    // The token count a harness prints after its last message.
    .replace(/(?:^|\n)tokens used\n[\d,.]+\s*$/, '')
    .trim();
  return { text: message || rest, events };
}
