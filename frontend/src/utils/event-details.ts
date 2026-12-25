/**
 * Full text for shortened transcript rows.
 *
 * List pages carry a capped preview of each gateway call: a long message or
 * tool result keeps its start and end around a truncation marker. The event
 * detail endpoint has the whole text. The functions here find what a page
 * shortened and put the full text back, so transcript builders do not need to
 * know where a text came from.
 */
import type { ReactiveController, ReactiveControllerHost } from 'lit';
import type { FlowGatewayEvent } from '../types';

/**
 * Markers the server writes when it shortens stored text: the middle cut of
 * a gateway call row ("[... truncated 1234 chars ...]") and the older tail
 * cut ("... [truncated 1234 bytes]").
 */
export const TRUNCATION_MARKER_RE =
  /\[\.\.\. truncated \d+ chars \.\.\.\]|\.\.\. \[truncated \d+ bytes\]/;

/** True when stored text carries a server truncation marker. */
export function hasTruncationMarker(text: unknown): boolean {
  return typeof text === 'string' && TRUNCATION_MARKER_RE.test(text);
}

const MIDDLE_CUT_RE = /\[\.\.\. truncated (\d+) chars \.\.\.\]/g;

/** Length before a middle cut, or null when the text does not tell. */
function originalLength(text: string): number | null {
  const cuts = [...text.matchAll(MIDDLE_CUT_RE)];
  if (cuts.length !== 1) return hasTruncationMarker(text) ? null : text.length;
  const [head, tail] = text.split(cuts[0][0]);
  return head.trimEnd().length + Number(cuts[0][1]) + tail.trimStart().length;
}

/** Whether `cut` can be a shortened form of the longer `text`. */
export function isShortenedFormOf(cut: string, text: string): boolean {
  const marker = TRUNCATION_MARKER_RE.exec(cut);
  if (!marker || text.length <= cut.length) return false;
  const head = cut.slice(0, marker.index).trimEnd();
  const tail = cut.slice(marker.index + marker[0].length).trim();
  if (!text.startsWith(head) || !text.trimEnd().endsWith(tail)) return false;
  // The server counts code points and may trim around the marker, so allow
  // some slack. A different text of the same shape is off by more than this.
  const [before, after] = [originalLength(cut), originalLength(text)];
  if (before === null || after === null) return true;
  const surrogates = (text.match(/[\uD800-\uDBFF]/g) || []).length;
  return Math.abs(before - after) <= 16 + surrogates;
}

type Entry = Record<string, unknown>;

const isEntry = (value: unknown): value is Entry =>
  Boolean(value) && typeof value === 'object' && !Array.isArray(value);
const entriesOf = (value: unknown): Entry[] =>
  Array.isArray(value) ? value.filter(isEntry) : [];

/** Return `entries` with cut texts replaced by those of the same `full` entry. */
function restore(
  entries: unknown,
  full: unknown,
  texts: string[],
  identity: (entry: Entry, index: number) => string | null
): unknown {
  if (!Array.isArray(entries)) return entries;
  const byIdentity = new Map(
    entriesOf(full).map((entry, index) => [identity(entry, index), entry])
  );
  return entries.map((entry, index) => {
    if (
      !isEntry(entry) ||
      !texts.some((key) => hasTruncationMarker(entry[key]))
    )
      return entry;
    const id = identity(entry, index);
    const source = id === null ? undefined : byIdentity.get(id);
    if (!source) return entry;
    const result: Entry = { ...entry };
    let changed = false;
    for (const key of texts) {
      const [cut, whole] = [entry[key], source[key]];
      if (
        typeof cut !== 'string' ||
        typeof whole !== 'string' ||
        whole.length <= cut.length
      )
        continue;
      result[key] = whole;
      changed = true;
    }
    if (changed) result.truncated = Boolean(source.truncated);
    return result;
  });
}

/** Return `events` with the full text of every call whose detail was read. */
export function withFullContent(
  events: FlowGatewayEvent[],
  details: Record<string, FlowGatewayEvent>
): FlowGatewayEvent[] {
  if (!events.some((event) => details[event.id])) return events;
  const callIdentity =
    (kind: string, id: string) =>
    (entry: Entry): string | null =>
      typeof entry[id] === 'string' && entry[id]
        ? `${String(entry[kind])}:${entry[id]}`
        : null;
  return events.map((event) => {
    const full = details[event.id]?.payload;
    if (!full) return event;
    const payload = { ...event.payload };
    const preview = payload.conversation_preview;
    if (preview)
      payload.conversation_preview = {
        ...preview,
        messages: restore(
          preview.messages,
          full.conversation_preview?.messages,
          ['text'],
          (entry, index) => `${entry.position ?? index}:${String(entry.role)}`
        ) as typeof preview.messages,
      };
    payload.tools = restore(
      payload.tools,
      full.tools,
      ['text'],
      callIdentity('kind', 'call_id')
    );
    const activity = payload.tool_activity;
    if (isEntry(activity))
      payload.tool_activity = {
        ...activity,
        entries: restore(
          activity.entries,
          isEntry(full.tool_activity) ? full.tool_activity.entries : null,
          ['arguments', 'result'],
          callIdentity('direction', 'id')
        ),
      } as typeof payload.tool_activity;
    return { ...event, payload };
  });
}

/** Events that carry a shortened argument or result of the tool call. */
export function eventsWithShortenedTool(
  events: FlowGatewayEvent[],
  callId: string
): string[] {
  return events
    .filter((event) => {
      const activity = event.payload?.tool_activity;
      return (
        entriesOf(event.payload?.tools).some(
          (entry) => entry.call_id === callId && hasTruncationMarker(entry.text)
        ) ||
        entriesOf(isEntry(activity) ? activity.entries : null).some(
          (entry) =>
            entry.id === callId &&
            (hasTruncationMarker(entry.arguments) ||
              hasTruncationMarker(entry.result))
        )
      );
    })
    .map((event) => event.id);
}

/** Asks the page for the full content of one gateway event. */
export const EVENT_DETAIL_REQUESTED = 'session-event-detail-requested';
/** A tool card with shortened content was opened. */
export const TOOL_DETAIL_REQUESTED = 'session-tool-detail-requested';

export function requestEventDetail(host: EventTarget, eventId: string): void {
  host.dispatchEvent(
    new CustomEvent(EVENT_DETAIL_REQUESTED, {
      detail: { eventId },
      bubbles: true,
      composed: true,
    })
  );
}

/** Handler that turns an opened tool card into requests for its events. */
export function requestToolDetails(
  host: EventTarget,
  events: () => FlowGatewayEvent[]
): (event: Event) => void {
  return (event) => {
    event.stopPropagation();
    const { callId } = (event as CustomEvent<{ callId: string }>).detail;
    for (const id of eventsWithShortenedTool(events(), callId))
      requestEventDetail(host, id);
  };
}

/** Reads and keeps event details for a page that shows a transcript. */
export class EventDetails implements ReactiveController {
  byId: Record<string, FlowGatewayEvent> = {};
  private loading = new Set<string>();
  private generation = 0;

  constructor(
    private host: ReactiveControllerHost,
    private read: (eventId: string) => Promise<FlowGatewayEvent>,
    private loaded: () => void = () => {}
  ) {
    host.addController(this);
  }

  hostDisconnected(): void {
    this.clear();
  }

  /** Forget everything, for another session or run. */
  clear(): void {
    this.generation += 1;
    this.byId = {};
    this.loading.clear();
  }

  readonly onRequest = (event: Event): void => {
    const id = (event as CustomEvent<{ eventId?: string }>).detail?.eventId;
    if (id) void this.load(id);
  };

  async load(eventId: string): Promise<void> {
    if (this.byId[eventId] || this.loading.has(eventId)) return;
    const generation = this.generation;
    this.loading.add(eventId);
    try {
      const detail = await this.read(eventId);
      if (generation !== this.generation) return;
      this.byId = { ...this.byId, [eventId]: detail };
      this.loaded();
      this.host.requestUpdate();
    } catch (error) {
      // The shortened text stays, marked as such; opening it again retries.
      console.error('Failed to load event detail:', error);
    } finally {
      if (generation === this.generation) this.loading.delete(eventId);
    }
  }
}
