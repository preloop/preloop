import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/menu-label/menu-label.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import {
  DISMISSALS_UNSUPPORTED,
  dismissAttentionItem,
  getAttentionDismissals,
  restoreAttentionItem,
} from '../api';
import {
  INBOX_CHANGED_EVENT,
  INBOX_COUNT_EVENT,
  INBOX_KINDS,
  InboxCountEvent,
  routedInboxBadge,
  inboxCountKey,
  readInboxCounts,
  readInboxPage,
  refreshInboxCount,
  type InboxRow,
  type InboxCounts,
} from '../console-inbox-item';
import consoleStyles from '../styles/console-styles.css?inline';
import type { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { Router } from '../router';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import { InboxPolicyReview, policyReviewStyles } from './inbox-policy-review';
import './inbox-access';
import { timeLeft } from './inbox-decision';
import './inbox-discovery';
import { isOld } from './inbox-notice';

/** Home shows this many items open; above it, the first ones and the total. */
export const NEEDS_YOU_LIMIT = 3;

const SHAPES = ['agent', 'decision', 'ruled', 'discovery', 'notice'];

/**
 * Where the shapes of the last visit's rows are kept, per person, account
 * and scope. Only the shape names are stored: no titles, ids or facts.
 */
function shapesKey(cache: ConsoleReadCache | undefined): string | undefined {
  const scope = cache?.scope;
  if (!scope) return;
  return `preloop.console.home.needs-you:${scope.effectivePerson ?? ''}:${scope.account ?? ''}:${scope.scope ?? ''}`;
}

/** The saved shapes of the last visit, or undefined when none are usable. */
export function savedShapes(
  cache: ConsoleReadCache | undefined
): string[] | undefined {
  const key = shapesKey(cache);
  if (!key) return;
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(key) ?? 'null');
    if (
      Array.isArray(raw) &&
      raw.length <= NEEDS_YOU_LIMIT &&
      raw.every((s) => SHAPES.includes(s))
    )
      return raw as string[];
  } catch {
    /* A broken entry is the same as none. */
  }
  return;
}

/**
 * The measured rows of the last visit: the strip's width and each row's
 * shape and height to a tenth of a pixel. No titles, ids or facts.
 */
export interface SavedSizes {
  w: number;
  rows: [string, number][];
}

/** The saved row heights of the last visit, or undefined when unusable. */
export function savedSizes(
  cache: ConsoleReadCache | undefined
): SavedSizes | undefined {
  const key = shapesKey(cache);
  if (!key) return;
  try {
    const raw = JSON.parse(
      localStorage.getItem(`${key}:size`) ?? 'null'
    ) as SavedSizes | null;
    if (
      raw &&
      Number.isInteger(raw.w) &&
      raw.w > 0 &&
      Array.isArray(raw.rows) &&
      raw.rows.length <= NEEDS_YOU_LIMIT &&
      raw.rows.every(
        (r) =>
          Array.isArray(r) &&
          SHAPES.includes(r[0]) &&
          Number.isFinite(r[1]) &&
          r[1] > 0 &&
          r[1] < 2000
      )
    )
      return raw;
  } catch {
    /* A broken entry is the same as none. */
  }
  return;
}

function saveSizes(cache: ConsoleReadCache | undefined, sizes: SavedSizes) {
  const key = shapesKey(cache);
  if (!key) return;
  try {
    localStorage.setItem(`${key}:size`, JSON.stringify(sizes));
  } catch {
    /* Storage full or refused: the next visit falls back to the shapes. */
  }
}

function saveShapes(cache: ConsoleReadCache | undefined, shapes: string[]) {
  const key = shapesKey(cache);
  if (!key) return;
  try {
    // Nothing waiting or access ended: no measurement outlives the rows.
    if (!shapes.length) localStorage.removeItem(`${key}:size`);
    localStorage.setItem(key, JSON.stringify(shapes));
  } catch {
    /* Storage full or refused: the next visit falls back to the count. */
  }
}

/** Most hides kept per person and scope; the oldest are forgotten first. */
const HIDDEN_LIMIT = 200;

/**
 * Items this person hid from Home: row id to the revision they hid. A row
 * whose revision changed (a new failure, request or pin) shows again. Only
 * ids and revisions are stored, never titles or facts.
 */
export function hiddenFromHome(
  cache: ConsoleReadCache | undefined
): Record<string, string> {
  const key = shapesKey(cache);
  if (!key) return {};
  try {
    const raw: unknown = JSON.parse(
      localStorage.getItem(`${key}:hidden`) ?? 'null'
    );
    if (raw && typeof raw === 'object' && !Array.isArray(raw))
      return Object.fromEntries(
        Object.entries(raw).filter(([, v]) => typeof v === 'string')
      ) as Record<string, string>;
  } catch {
    /* A broken entry hides nothing. */
  }
  return {};
}

function saveHidden(
  cache: ConsoleReadCache | undefined,
  hidden: Record<string, string>
): void {
  const key = shapesKey(cache);
  if (!key) return;
  const entries = Object.entries(hidden).slice(-HIDDEN_LIMIT);
  try {
    if (entries.length)
      localStorage.setItem(
        `${key}:hidden`,
        JSON.stringify(Object.fromEntries(entries))
      );
    else localStorage.removeItem(`${key}:hidden`);
  } catch {
    /* Storage refused: the hide lasts for this visit only. */
  }
}

/** Kinds whose dismissal would read as a decision: they are only hidden. */
const DECISION_KINDS = ['approvals', 'questions', 'access', 'discoveries'];

/** Rows read for Home, so hidden items can be backfilled in place. */
const PAGE = 10;

type Reason = 'expected' | 'snoozed' | 'fixed';
const REASON_RECEIPT: Record<Reason, string> = {
  expected: 'Marked expected for everyone in this account',
  snoozed: 'Snoozed for 7 days for everyone in this account',
  fixed: 'Marked fixed for everyone in this account',
};

/** Said in the menu before anything is chosen, on every width. */
export const ACCOUNT_SCOPE_NOTE =
  'Removes it from Home and Inbox for every member until it changes.';

/** The write may or may not have landed: say so, never guess. */
const UNKNOWN_DISMISS =
  'Could not confirm the dismissal. It may already be gone for everyone; ' +
  'the list below is read again. Check Inbox before trying again.';

/** What the last hide or dismissal did, with its Undo. */
type Receipt =
  | { kind: 'hidden'; row: InboxRow }
  | { kind: 'dismissed'; row: InboxRow; reason: Reason }
  | { kind: 'error'; row: InboxRow; text: string };

/** "3 waiting" or "3 of 7 waiting", as the strip heads its items. */
export function needsYouLabel(shown: number, total: number): string {
  return shown < total ? `${shown} of ${total} waiting` : `${total} waiting`;
}

/** Placeholder rows while the routed count is still unknown. */
const UNKNOWN_SHAPES = ['agent', 'agent', 'agent'];

/**
 * Needs you on Home: one amber strip with up to three routed items open.
 *
 * Reads the same routed queue and count as Inbox and the badge, so a
 * decision here updates all three. Nothing renders at zero: no strip and
 * no counter saying zero.
 */
@customElement('inbox-needs-you')
export class InboxNeedsYou extends LitElement {
  /** The rows on show: the eligible pool minus hidden and dismissed ones. */
  @state() private rows: InboxRow[] = [];
  /** Every eligible row read, in Inbox order, to backfill from. */
  private pool: InboxRow[] = [];
  /** The routed queue continues beyond the rows read. */
  private more = false;
  /** This person's hides in this scope: row id to revision. */
  private hiddenIds: Record<string, string> = {};
  /** Rows dismissed here while the write and the next read settle. */
  private gone = new Set<string>();
  /** Waiting rows read that this person hid from Home. */
  @state() private hiddenSeen = 0;
  @state() private receipt?: Receipt;
  private busy = new Set<string>();
  @state() private shapes: string[] | undefined;
  @state() private total = 0;
  @state() private partial = false;
  @state() private loaded = false;
  @state() private failed = false;
  /** The last visit's measured rows, used only at the same strip width. */
  private sizes?: SavedSizes;
  private fit = false;
  private announcedSize = false;
  private reportedHidden?: HTMLElement['hidden'];
  private observer?: ResizeObserver;
  private abort?: AbortController;
  /** The shapes came from the ordered page, not a guess. */
  private pageShapes = false;
  private cache?: ConsoleReadCache;
  private policies = new InboxPolicyReview(this, () => this.cache);
  private unbind?: () => void;
  private clear = (): void => {
    this.abort?.abort();
    this.rows = [];
    this.pool = [];
    this.hiddenSeen = 0;
    this.receipt = undefined;
    // Nothing to reserve once the session or access ends: hide, rather
    // than hold a placeholder no read will fill.
    this.shapes = [];
    this.sizes = undefined;
    this.pageShapes = false;
    this.total = 0;
    this.loaded = false;
  };
  private readonly reload = () => {
    if (this.cache?.disposed) return;
    this.cache?.invalidate('console.home.inbox');
    void this.load();
  };
  private readonly onCount = (event: Event) => {
    const count = (event as CustomEvent<number>).detail;
    if (typeof count === 'number' && this.loaded) {
      const routed =
        event instanceof InboxCountEvent && routedInboxBadge(this.cache);
      this.total = routed ? routed.waiting : count;
      this.partial = routed
        ? !!routed.partial
        : event instanceof InboxCountEvent && event.partial;
    }
  };

  static styles = [
    unsafeCSS(consoleStyles),
    policyReviewStyles,
    css`
      :host {
        display: block;
        container-type: inline-size;
      }
      :host([hidden]) {
        display: none;
      }
      /* The slim header is the only amber on Home: a small dot, the name,
         the routed count inline and View all. The rows below are neutral. */
      header {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        min-height: 2.125rem;
        box-sizing: border-box;
        padding: 0 var(--sl-spacing-medium);
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 8%,
          var(--console-surface)
        );
        border: 1px solid
          color-mix(in srgb, var(--sl-color-warning-500) 35%, transparent);
        border-radius: var(--sl-border-radius-large);
        font-size: var(--console-text-meta);
      }
      .dot {
        flex: none;
        width: 6px;
        height: 6px;
        border-radius: 50%;
        background: var(--sl-color-warning-500);
      }
      h2 {
        margin: 0;
        white-space: nowrap;
        font-size: var(--console-text-meta);
        font-weight: 600;
      }
      .count {
        color: var(--console-meta-color);
        font-variant-numeric: tabular-nums;
        /* Shrinks and wraps before the links do. */
        min-inline-size: 0;
      }
      header a {
        margin-inline-start: auto;
      }
      header .show {
        margin-inline-start: auto;
      }
      /* The links keep one line each; the count wraps instead. */
      header .show,
      header a {
        flex: none;
        white-space: nowrap;
      }
      header .show + a {
        margin-inline-start: 0;
      }
      button.link {
        font: inherit;
        padding: 0;
        border: 0;
        background: none;
        color: var(--console-link-color);
        cursor: pointer;
      }
      button.link:focus-visible,
      article:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      article:focus {
        outline: none;
      }
      article:focus-visible {
        outline-offset: -2px;
        border-radius: var(--sl-border-radius-large);
      }
      /* The personal control ends the title line, quiet until wanted. */
      .title .own,
      .title .dismiss {
        margin-inline-start: auto;
        font-size: var(--console-text-meta);
        line-height: 1;
        white-space: nowrap;
      }
      .title .dismiss .own {
        margin: 0;
      }
      .own sl-icon {
        display: none;
      }
      /* In a phone column the control is a 44 px corner target, so it adds
         no line to the row; its name stays for assistive technology. */
      @container (max-width: 35.99rem) {
        .where {
          display: none;
        }
        article {
          position: relative;
        }
        .title {
          padding-inline-end: 1rem;
        }
        .title .own,
        .title .dismiss {
          position: absolute;
          inset-block-start: 0;
          inset-inline-end: 0;
          margin: 0;
        }
        .title .own {
          display: inline-flex;
          align-items: center;
          justify-content: center;
          width: 44px;
          height: 44px;
          color: var(--console-meta-color);
        }
        .own sl-icon {
          display: block;
          font-size: 1rem;
        }
        .own .label {
          position: absolute;
          width: 1px;
          height: 1px;
          overflow: hidden;
          clip-path: inset(50%);
          white-space: nowrap;
        }
      }
      /* Wide enough for the scope note on two lines, never past a phone. */
      .dismiss sl-menu {
        inline-size: min(20rem, calc(100vw - 2rem));
      }
      .scope-note {
        margin: 0 var(--sl-spacing-medium) var(--sl-spacing-x-small);
        white-space: normal;
        overflow-wrap: anywhere;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .rest,
      .receipt {
        margin: 6px 0 0;
        padding: 0 var(--sl-spacing-medium);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      a {
        color: var(--console-link-color);
      }
      .rows {
        margin-top: 6px;
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      article {
        padding: var(--sl-spacing-small) var(--sl-spacing-large);
      }
      article + article {
        border-top: 1px solid var(--console-hairline);
      }
      article.notice {
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        align-items: center;
        gap: 0 var(--sl-spacing-medium);
        min-height: 44px;
        box-sizing: border-box;
      }
      .notice .title {
        margin: 0;
      }
      .reserved .notice span.act {
        height: 1em;
        margin: 0;
      }
      @media (min-width: 768px) {
        .reserved article.notice {
          grid-template-columns: minmax(0, 1fr) auto;
          min-height: 44px;
        }
        .reserved .notice span.short {
          margin: 0;
        }
        .reserved .notice span.act {
          grid-column: 2;
          grid-row: 1;
        }
      }
      /* Allow for the rule explanation when it accompanies a request. */
      .reserved article.ruled {
        padding-block-end: calc(
          var(--sl-spacing-small) + 2 * var(--console-text-meta) * 1.45
        );
      }
      /* An agent notice: title and links on one line, one meta sentence. */
      .reserved article.agent span.line {
        width: 70%;
        height: calc(var(--console-text-meta) * 1.25);
      }
      @container (min-width: 36rem) {
        .reserved article.agent {
          grid-template-columns: minmax(0, 1fr) auto;
          column-gap: var(--sl-spacing-medium);
        }
        .reserved article.agent span.act {
          grid-column: 2;
          grid-row: 1;
          height: calc(var(--console-text-body) * 1.4);
          border-block: 0.3em solid transparent;
          margin-top: 0;
        }
      }
      @media (max-width: 767px) {
        .reserved article.ruled {
          padding-block-end: calc(
            var(--sl-spacing-small) + 5 * var(--console-text-meta) * 1.45
          );
        }
        /* A discovery: title, three lines of facts, then its 44 px links. */
        article.discovery {
          padding-bottom: 0;
        }
        .reserved article.discovery span.act {
          margin-top: 0;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        button.link {
          min-height: 44px;
          min-width: 44px;
        }
        a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
          min-width: 44px;
        }
        header {
          min-height: 46px;
        }
      }
      @media (max-width: 767px) {
        article.notice {
          grid-template-columns: minmax(0, 1fr);
          padding-bottom: 0;
        }
        /* The 44 px link line already carries the space below the row. */
        article.agent {
          padding-bottom: 0;
        }
        .reserved article.agent span.act {
          margin-top: 0;
        }
        .reserved .notice span.short {
          margin-bottom: 0;
        }
        /* Keep the count or time on its own line in the phone column. */
        @container (max-width: 24rem) {
          .notice .title time {
            flex-basis: 100%;
          }
          .reserved .notice span.short {
            margin-bottom: var(--console-text-meta);
          }
        }
        .reserved .notice span.act {
          height: 44px;
          border-block: 16px solid transparent;
        }
      }
      .title {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        column-gap: var(--sl-spacing-small);
        margin: 0 0 2px;
        overflow-wrap: anywhere;
        font-size: var(--console-text-body);
        line-height: 1.4;
      }
      .title strong {
        font-weight: 600;
        min-width: 0;
      }
      .title time {
        font-size: var(--console-text-meta);
        line-height: 1;
        color: var(--console-meta-color);
        white-space: nowrap;
      }
      /* Loading rows take the shape of a decision: a title, two lines of
         facts and, on wide, the actions on the right. */
      .reserved article {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
      }
      /* Each bar fills the line box of the text it stands for, so a row
         keeps its height when the facts arrive. */
      .reserved span {
        display: block;
        box-sizing: border-box;
        border-block: 0.3em solid transparent;
        background: var(--sl-color-neutral-100) padding-box;
        border-radius: var(--sl-border-radius-medium);
      }
      .reserved span.short {
        width: 55%;
        height: calc(var(--console-text-body) * 1.4);
        margin-bottom: 2px;
      }
      .reserved span.line {
        width: 85%;
        height: calc(var(--console-text-meta) * 1.45);
      }
      .reserved span.line + span.line {
        margin-top: 2px;
      }
      /* A discovery's facts are one wrapping paragraph: no space between
         its lines, so none between the bars that stand for them. */
      .reserved article.discovery span.line + span.line {
        margin-top: 0;
      }
      /* Below the wide row a discovery's facts wrap onto a third line. */
      @container (min-width: 52rem) {
        .reserved span.wrap {
          display: none;
        }
      }
      .reserved span.act {
        border: 0;
        height: var(--sl-input-height-small);
        width: 9rem;
        margin-top: var(--sl-spacing-x-small);
      }
      @container (min-width: 52rem) {
        .reserved article {
          grid-template-columns: minmax(0, 1fr) auto;
          column-gap: var(--sl-spacing-large);
        }
        .reserved span.act {
          grid-column: 2;
          grid-row: 1 / span 3;
          align-self: center;
          margin-top: 0;
        }
      }
      /* Discovery links move beside the facts earlier than decisions. */
      @container (min-width: 40rem) {
        .reserved article.discovery {
          grid-template-columns: minmax(0, 1fr) auto;
          column-gap: var(--sl-spacing-large);
        }
        .reserved article.discovery span.act {
          grid-column: 2;
          grid-row: 1 / span 3;
          align-self: center;
          margin-top: 0;
        }
      }
      @media (max-width: 767px) {
        article {
          padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        }
        .reserved span.act {
          height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.cache = currentConsoleSession()?.cache;
    this.unbind = this.cache?.onDispose(this.clear);
    window.addEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.addEventListener(INBOX_COUNT_EVENT, this.onCount);
    this.shapes = this.cache?.disposed ? [] : savedShapes(this.cache);
    this.sizes = this.cache?.disposed ? undefined : savedSizes(this.cache);
    this.observer = new ResizeObserver(() => this.measure());
    this.observer.observe(this);
    this.pageShapes = false;
    this.hiddenIds = hiddenFromHome(this.cache);
    const counts = this.cache?.peek<InboxCounts>(inboxCountKey({}))?.value;
    if (counts) this.reserve(counts);
    void this.load();
  }

  // Use only sizes for the first paint. The ordered page supplies actual rows.
  private reserve(counts: InboxCounts): void {
    if (this.loaded || counts.partial) return;
    const n = Math.min(NEEDS_YOU_LIMIT, Math.max(0, counts.waiting));
    if (this.shapes) {
      // The last visit's shapes, fitted to the number now waiting.
      if (this.shapes.length !== n && !this.pageShapes)
        this.shapes = Array.from(
          { length: n },
          (_, i) =>
            this.shapes?.[i] ??
            this.shapes?.[this.shapes.length - 1] ??
            'decision'
        );
      return;
    }
    // Failures include setup, agent and flow notices. Reserve two lines
    // until the ordered page tells us the exact type of each advisory.
    const sizes: Record<string, string> = {
      approvals: 'ruled',
      limits: 'notice',
      failures: 'agent',
      discoveries: 'discovery',
    };
    const estimate: string[] = [];
    for (const [kind] of INBOX_KINDS) {
      const count = counts.by_kind?.[kind] ?? 0;
      for (let i = 0; i < count && estimate.length < n; i++)
        estimate.push(sizes[kind] ?? 'decision');
    }
    while (estimate.length < n) estimate.push('decision');
    this.shapes = estimate;
  }

  private shape(row: InboxRow): string {
    if (row.kind === 'approvals' && row.evidence.rule) return 'ruled';
    if (row.kind === 'discoveries') return 'discovery';
    if (row.evidence.source === 'agent') return 'agent';
    return ['approvals', 'questions', 'access'].includes(row.kind) ||
      row.evidence.source === 'mcp'
      ? 'decision'
      : 'notice';
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unbind?.();
    this.observer?.disconnect();
    this.clear();
    window.removeEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.removeEventListener(INBOX_COUNT_EVENT, this.onCount);
    this.abort?.abort();
  }

  /** Read the first routed items in Inbox order and the routed count. */
  async load(): Promise<void> {
    this.abort?.abort();
    const controller = new AbortController();
    this.abort = controller;
    try {
      const cache = this.cache;
      if (cache?.disposed) return;
      const read = async (signal: AbortSignal) => {
        try {
          return await readBoth(signal);
        } catch (error) {
          // Refused access ends the cache before this catch returns: forget
          // the saved shapes so a person who lost access gets no placeholder.
          const status = (error as { status?: number }).status;
          if (status === 401 || status === 403) saveShapes(cache, []);
          throw error;
        }
      };
      const readBoth = async (signal: AbortSignal) => {
        const [page, counts] = await Promise.all([
          this.readPool(signal).then((page) => {
            if (!controller.signal.aborted && !this.loaded) {
              const badge = routedInboxBadge(cache);
              // With nothing known, a shape guessed from the rows alone is a
              // stop the rows then correct: keep the placeholder until the
              // rows can show. Known shapes still follow the page.
              if (this.shapes !== undefined || badge) {
                this.shapes = this.visible(page.rows)
                  .slice(0, NEEDS_YOU_LIMIT)
                  .map((row) => this.shape(row));
                this.pageShapes = true;
              }
              // The shell usually holds the routed count already: show the
              // rows now instead of waiting for a second count read.
              if (badge && !cache?.disposed)
                this.show(page.rows, badge, page.more);
            }
            return page;
          }),
          readInboxCounts({}, signal, cache).then((counts) => {
            if (controller.signal.aborted) return counts;
            // On a first visit a count says how many rows, not how tall
            // they are: a reshape from it is a middle stop the rows then
            // correct. Hold the placeholder and move once, to the rows. A
            // zero count still clears at once.
            if (this.shapes !== undefined || counts.waiting <= 0)
              this.reserve(counts);
            return counts;
          }),
        ]);
        return {
          rows: page.rows,
          more: page.more,
          waiting: counts.waiting,
          partial: !!counts.partial,
        };
      };
      const show = (value: Awaited<ReturnType<typeof read>>) => {
        if (controller.signal.aborted || cache?.disposed) return;
        this.show(value.rows, routedInboxBadge(cache) ?? value, value.more);
      };
      const result = cache?.read(
        { resource: 'console.home.inbox' },
        read,
        controller.signal
      );
      if (result?.hit) show(result.hit.value);
      show(await (result?.refresh ?? read(controller.signal)));
    } catch (error) {
      // A write elsewhere invalidated the read: the next read replaces it.
      if (controller.signal.aborted || (error as Error)?.name === 'AbortError')
        return;
      this.failed = true;
      const status = (error as { status?: number }).status;
      if (!controller.signal.aborted && (status === 401 || status === 403))
        this.clear();
    }
  }

  /**
   * The eligible waiting rows in Inbox order. When hidden items leave fewer
   * than three to show, read on (a few pages at most) to backfill them.
   */
  private async readPool(
    signal: AbortSignal
  ): Promise<{ rows: InboxRow[]; more: boolean }> {
    const rows: InboxRow[] = [];
    let cursor: string | null = null;
    for (let pages = 0; pages < 3; pages++) {
      const page = await readInboxPage(
        { state: 'waiting' },
        cursor,
        PAGE,
        signal
      );
      rows.push(...page.items.filter((row) => row.eligible));
      cursor = page.next_cursor;
      if (!cursor || this.visible(rows).length >= NEEDS_YOU_LIMIT) break;
    }
    return { rows, more: !!cursor };
  }

  private isHidden(row: InboxRow): boolean {
    return this.hiddenIds[row.id] === row.revision;
  }

  /** Rows that may show on Home, in order, before the limit. */
  private visible(rows: InboxRow[]): InboxRow[] {
    return rows.filter((row) => !this.isHidden(row) && !this.gone.has(row.id));
  }

  /**
   * Every waiting item is one this person hid. Only claimed when the whole
   * queue was read: rows past the bounded read are unknown, not hidden.
   */
  private allHidden(): boolean {
    return (
      !this.rows.length &&
      !this.more &&
      !this.partial &&
      this.hiddenSeen >= this.total
    );
  }

  /** Recompute the rows on show from the pool. */
  private refilter(): void {
    this.rows = this.visible(this.pool).slice(0, NEEDS_YOU_LIMIT);
    this.hiddenSeen = this.pool.filter(
      (row) => this.isHidden(row) && !this.gone.has(row.id)
    ).length;
  }

  private show(
    rows: InboxRow[],
    badge: { waiting: number; partial?: boolean },
    more = false
  ): void {
    this.pool = rows;
    this.more = more;
    // A hide outlives a change only when the revision is the same: forget
    // the stale ones among the rows read.
    let pruned = false;
    for (const row of rows)
      if (row.id in this.hiddenIds && !this.isHidden(row)) {
        delete this.hiddenIds[row.id];
        pruned = true;
      }
    if (pruned) saveHidden(this.cache, this.hiddenIds);
    this.refilter();
    rows = this.rows;
    this.total = badge.waiting;
    this.partial = !!badge.partial;
    this.failed = false;
    this.loaded = true;
    saveShapes(
      this.cache,
      badge.waiting > 0 ? rows.map((row) => this.shape(row)) : []
    );
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    if (
      (this.reportedHidden !== this.hidden ||
        changed.has('loaded') ||
        changed.has('failed') ||
        changed.has('total') ||
        changed.has('rows')) &&
      (this.loaded || this.failed)
    ) {
      this.reportedHidden = this.hidden;
      this.dispatchEvent(new Event('inbox-ready'));
    }
    if (changed.has('rows') && this.loaded) this.measure();
    if (this.sized && !this.announcedSize) {
      this.announcedSize = true;
      this.dispatchEvent(new Event('inbox-sized'));
    }
  }

  /**
   * Whether the strip already stands at its real height: rows, nothing, an
   * error, or a placeholder drawn from this width's measured rows. Only an
   * estimated placeholder may still move what sits below it.
   */
  get sized(): boolean {
    if (this.loaded || this.failed || this.hidden) return true;
    const shapes = this.shapes;
    const saved = this.sizes?.rows;
    return (
      !!shapes &&
      !!saved &&
      this.fit &&
      shapes.length === saved.length &&
      shapes.every((shape, i) => saved[i][0] === shape)
    );
  }

  private body(row: InboxRow): unknown {
    switch (row.kind) {
      case 'approvals':
      case 'questions':
        return html`<inbox-decision compact .row=${row}></inbox-decision>`;
      case 'access':
        return html`<inbox-access
          .row=${row}
          @inbox-access-decide=${(
            event: CustomEvent<{ requestId: string; approved: boolean }>
          ) => {
            Router.go(
              '/console/people/access?request=' +
                encodeURIComponent(event.detail.requestId) +
                (event.detail.approved ? '' : '&decline=1')
            );
          }}
        ></inbox-access>`;
      case 'discoveries':
        return html`<inbox-discovery compact .row=${row}></inbox-discovery>`;
      default:
        if (row.evidence.source === 'mcp')
          return html`<inbox-notice
            compact
            .row=${row}
            .permissions=${currentConsoleSession()?.permissions}
          ></inbox-notice>`;
        return html`<a
          href=${`/console/inbox?item=${encodeURIComponent(row.id)}`}
          >${row.detail || 'Open in Inbox'}</a
        >`;
    }
  }

  /** Time left before a deadline, or how long the item has waited. */
  private when(row: InboxRow): unknown {
    const requests = row.evidence.requests;
    if (row.evidence.price_gap && typeof requests === 'number') {
      const fact = `${requests.toLocaleString()} unpriced ${requests === 1 ? 'request' : 'requests'}`;
      return html`<time
        datetime=${row.requested_at ?? ''}
        title=${row.requested_at ? formatLocalDateTime(row.requested_at) : ''}
        >${fact}</time
      >`;
    }
    const left = timeLeft(row.deadline);
    if (!left && row.evidence.source === 'agent' && row.evidence.failed) {
      // The queue is ordered by session activity, including successful calls.
      const failedAt = row.evidence.last_failed_at;
      if (
        typeof failedAt !== 'string' ||
        !Number.isFinite(Date.parse(failedAt))
      )
        return nothing;
      return html`<time
        datetime=${failedAt}
        title=${formatLocalDateTime(failedAt)}
        >${isOld(failedAt) ? 'last failed ' : ''}${formatRelativeTime(failedAt)}</time
      >`;
    }
    if (left) return html`<time datetime=${row.deadline ?? ''}>${left}</time>`;
    if (!row.requested_at) return nothing;
    return html`<time
      datetime=${row.requested_at}
      title=${formatLocalDateTime(row.requested_at)}
      >${formatRelativeTime(row.requested_at)}</time
    >`;
  }

  /** A notice this person may dismiss for the account, as in Inbox. */
  private dismissible(row: InboxRow): boolean {
    const permissions = currentConsoleSession()?.permissions;
    return (
      !!row.fingerprint &&
      row.evidence.price_gap !== true &&
      !DECISION_KINDS.includes(row.kind) &&
      permissions !== undefined &&
      hasPermission(permissions, 'manage_agents')
    );
  }

  /** The session this row was read in is still the current one. */
  private live(cache: ConsoleReadCache | undefined): boolean {
    return (
      this.isConnected &&
      !cache?.disposed &&
      currentConsoleSession()?.cache === cache
    );
  }

  /**
   * After a row leaves, focus the row that took its place (or the one
   * before it); with none left, the way to show hidden items again.
   */
  private async focusAfter(index: number): Promise<void> {
    await this.updateComplete;
    const rows = [
      ...(this.shadowRoot?.querySelectorAll<HTMLElement>(
        '.rows > article[data-id]'
      ) ?? []),
    ];
    const target =
      rows[index] ??
      rows[index - 1] ??
      this.shadowRoot?.querySelector<HTMLElement>('button.show') ??
      this.shadowRoot?.querySelector<HTMLElement>('.receipt button');
    target?.focus({ focusVisible: true } as FocusOptions);
  }

  /** The routed queue holds more than was read: read again to backfill. */
  private backfill(): void {
    if (this.more && this.rows.length < NEEDS_YOU_LIMIT) this.reload();
  }

  /** Hide one item from Home for this person. Nothing is decided. */
  private hide(row: InboxRow): void {
    const index = this.rows.indexOf(row);
    this.hiddenIds = { ...this.hiddenIds, [row.id]: row.revision };
    saveHidden(this.cache, this.hiddenIds);
    this.receipt = { kind: 'hidden', row };
    this.refilter();
    saveShapes(
      this.cache,
      this.rows.map((r) => this.shape(r))
    );
    void this.focusAfter(index);
    this.backfill();
  }

  private unhide(ids: string[]): void {
    const next = { ...this.hiddenIds };
    for (const id of ids) delete next[id];
    this.hiddenIds = next;
    saveHidden(this.cache, next);
    this.receipt = undefined;
    this.refilter();
  }

  /**
   * Bring back every item this person hid in this scope, including those
   * beyond the rows read here, and focus the first row. When some hides lay
   * past the rows read, read the first page again so they show in order.
   */
  private async showHidden(): Promise<void> {
    const beyond =
      this.more ||
      Object.keys(this.hiddenIds).some(
        (id) => !this.pool.some((row) => row.id === id)
      );
    this.unhide(Object.keys(this.hiddenIds));
    if (beyond && !this.cache?.disposed) {
      this.cache?.invalidate('console.home.inbox');
      await this.load();
    }
    void this.focusAfter(0);
  }

  /** Dismiss a notice with the same reasons and write as Inbox. */
  private async dismiss(row: InboxRow, reason: Reason): Promise<void> {
    const cache = this.cache;
    if (!row.fingerprint || this.busy.has(row.id) || !this.dismissible(row))
      return;
    const index = this.rows.indexOf(row);
    this.busy.add(row.id);
    // Optimistic: the row leaves at once and returns if the write fails.
    this.gone = new Set([...this.gone, row.id]);
    this.total = Math.max(0, this.total - 1);
    this.receipt = { kind: 'dismissed', row, reason };
    this.refilter();
    void this.focusAfter(index);
    try {
      // Reconfirm the account's state first: someone else may have dismissed
      // it already. A failed check writes nothing.
      let current: Awaited<ReturnType<typeof getAttentionDismissals>>;
      try {
        current = await getAttentionDismissals();
      } catch {
        if (this.live(cache))
          this.rollback(
            row,
            'Could not check this notice, so nothing was changed. It is back in the list.'
          );
        return;
      }
      if (!this.live(cache)) return;
      if (
        Array.isArray(current) &&
        current.some(
          (d) => d.item_id === row.id && d.fingerprint === row.fingerprint
        )
      ) {
        this.receipt = {
          kind: 'error',
          row,
          text: 'Already dismissed for everyone in this account. Nothing was changed.',
        };
        cache?.invalidate(
          'console.inbox',
          'console.inbox.count',
          'console.home.inbox'
        );
        void refreshInboxCount();
        this.backfill();
        return;
      }
      if (current === DISMISSALS_UNSUPPORTED) {
        this.rollback(
          row,
          'This server cannot dismiss notices. Nothing was changed.'
        );
        return;
      }
      await dismissAttentionItem(row.id, {
        fingerprint: row.fingerprint,
        reason,
        ...(reason === 'snoozed' ? { snooze_days: 7 } : {}),
      });
      if (!this.live(cache)) return;
      cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
      void refreshInboxCount();
      this.backfill();
    } catch (error) {
      if (!this.live(cache)) return;
      // A refusal (4xx) wrote nothing. A lost connection or a server error
      // may have written: say so and let the next read show the truth. The
      // write is never sent again on its own.
      const status = (error as { status?: number }).status;
      this.rollback(
        row,
        status !== undefined && status >= 400 && status < 500
          ? 'Could not dismiss this notice. Nothing was changed. It is back in the list.'
          : UNKNOWN_DISMISS,
        status !== undefined && status >= 400 && status < 500
      );
    } finally {
      this.busy.delete(row.id);
    }
  }

  /** Put a row back after a failed write and read the queue afresh. */
  private rollback(row: InboxRow, text: string, known = true): void {
    const gone = new Set(this.gone);
    if (gone.delete(row.id) && known) this.total += 1;
    this.gone = gone;
    // Until the read answers, an unknown outcome shows the row nowhere.
    if (!known) this.pool = this.pool.filter((r) => r.id !== row.id);
    this.receipt = { kind: 'error', row, text };
    this.refilter();
    if (!known) {
      // Do not show the row as waiting until the read says it is.
      this.cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
      void refreshInboxCount();
      this.reload();
      return;
    }
    void this.updateComplete.then(() =>
      this.shadowRoot
        ?.querySelector<HTMLElement>(`article[data-id="${CSS.escape(row.id)}"]`)
        ?.focus({ focusVisible: true } as FocusOptions)
    );
    // The item may have changed or been settled elsewhere: refresh it.
    this.reload();
  }

  private async undo(): Promise<void> {
    const receipt = this.receipt;
    if (!receipt || receipt.kind === 'error') return;
    const { row } = receipt;
    if (receipt.kind === 'hidden') {
      this.unhide([row.id]);
      void this.focusAfter(Math.max(0, this.rows.indexOf(row)));
      return;
    }
    const cache = this.cache;
    if (this.busy.has(row.id)) return;
    this.busy.add(row.id);
    try {
      await restoreAttentionItem(row.id);
      if (!this.live(cache)) return;
      const gone = new Set(this.gone);
      gone.delete(row.id);
      this.gone = gone;
      this.receipt = undefined;
      cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
      void refreshInboxCount();
      this.reload();
    } catch (error) {
      const status = (error as { status?: number }).status;
      if (this.live(cache)) {
        this.receipt = {
          kind: 'error',
          row,
          text:
            status !== undefined && status >= 400 && status < 500
              ? 'Could not restore this notice. It is still dismissed for everyone. Try again from Inbox.'
              : 'Could not confirm the restore. Check Inbox before trying again.',
        };
        if (status === undefined || status >= 500) {
          cache?.invalidate(
            'console.inbox',
            'console.inbox.count',
            'console.home.inbox'
          );
          void refreshInboxCount();
          this.reload();
        }
      }
    } finally {
      this.busy.delete(row.id);
    }
  }

  /** The personal control on each row: Dismiss for notices, else Hide. */
  private own(row: InboxRow): unknown {
    // A price gap carries its own Dismiss for me.
    if (row.evidence.price_gap === true) return nothing;
    // A notice the person may dismiss for the account offers both scopes in
    // one menu, each under a heading that says who it affects, so the choice
    // is clear before anything is picked, on phones too.
    if (this.dismissible(row))
      return html`<sl-dropdown class="dismiss" hoist placement="bottom-end">
        <button
          slot="trigger"
          class="link own"
          type="button"
          aria-label=${`Hide or dismiss: ${row.title}`}
        >
          <sl-icon name="eye-slash" aria-hidden="true"></sl-icon
          ><span class="label">Hide or dismiss</span>
        </button>
        <sl-menu
          @sl-select=${(
            event: CustomEvent<{ item: { value: Reason | 'hide' } }>
          ) => {
            const value = event.detail.item.value;
            if (value === 'hide') this.hide(row);
            else void this.dismiss(row, value);
          }}
        >
          <sl-menu-label>Only you</sl-menu-label>
          <sl-menu-item value="hide">Hide from Home</sl-menu-item>
          <sl-divider></sl-divider>
          <sl-menu-label class="scope">Everyone in this account</sl-menu-label>
          <p class="scope-note">${ACCOUNT_SCOPE_NOTE}</p>
          <sl-menu-item value="expected">Expected</sl-menu-item>
          <sl-menu-item value="snoozed">Snooze 7 days</sl-menu-item>
          <sl-menu-item value="fixed">Fixed</sl-menu-item>
        </sl-menu>
      </sl-dropdown>`;
    return html`<button
      class="link own hide"
      type="button"
      aria-label=${`Hide from Home: ${row.title}`}
      title="Hides it from Home for you. It stays in Inbox until it is decided."
      @click=${() => this.hide(row)}
    >
      <sl-icon name="eye-slash" aria-hidden="true"></sl-icon
      ><span class="label">Hide from Home</span>
    </button>`;
  }

  private renderReceipt(): unknown {
    const r = this.receipt;
    if (!r) return nothing;
    if (r.kind === 'error')
      return html`<p class="receipt" role="alert">${r.text}</p>`;
    const text =
      r.kind === 'hidden'
        ? 'Hidden from Home for you. It is still waiting in Inbox.'
        : `${REASON_RECEIPT[r.reason]}. Inbox shows it again if it changes.`;
    return html`<p class="receipt" role="status">
      ${text}
      <button class="link" type="button" @click=${() => void this.undo()}>
        Undo
      </button>
    </p>`;
  }

  /** Remember the settled rows' heights at this width for the next visit. */
  private measure(): void {
    if (!this.loaded || this.failed || this.hidden || !this.total) return;
    const rows = [
      ...(this.shadowRoot?.querySelectorAll<HTMLElement>(
        '.rows > article[data-id]'
      ) ?? []),
    ];
    const w = Math.round(this.getBoundingClientRect().width);
    if (!rows.length || !w) return;
    saveSizes(this.cache, {
      w,
      rows: rows.map((a) => [
        a.className,
        // Tenths of a pixel: whole pixels would drift by the rounding.
        Math.round(a.getBoundingClientRect().height * 10) / 10,
      ]),
    });
  }

  /** The prior height of a placeholder row, when width and shape match. */
  private prior(shape: string, i: number): string | typeof nothing {
    const saved = this.fit ? this.sizes?.rows[i] : undefined;
    return saved?.[0] === shape
      ? `box-sizing:border-box;height:${saved[1]}px`
      : nothing;
  }

  protected willUpdate(): void {
    // The host's width does not depend on its rows: read it before paint.
    if (!this.loaded && this.sizes)
      this.fit =
        Math.round(this.getBoundingClientRect().width) === this.sizes.w;
    this.toggleAttribute(
      'data-estimating',
      !this.loaded && !this.failed && this.shapes === undefined
    );
    // Nothing waiting and nothing to say: leave no gap on Home.
    this.hidden =
      !this.policies.visible &&
      ((!this.failed && !this.loaded && this.shapes?.length === 0) ||
        (this.loaded &&
          !this.failed &&
          (this.total === 0 || (!this.rows.length && !this.hiddenSeen)) &&
          !this.partial));
  }

  render(): unknown {
    const error = this.failed
      ? html`<p role="status">
          Could not refresh the Inbox.
          <button @click=${this.reload}>Retry</button>
        </p>`
      : nothing;
    if (this.failed && !this.policies.visible) return error;
    if (!this.failed && !this.loaded)
      return html`<section class="reserved" aria-busy="true">
        <header>
          <span class="dot" aria-hidden="true"></span>
          <h2 data-skeleton-facts>Needs you</h2>
        </header>
        ${this.policies.render()}
        <div class="rows">
          ${
            // Before the count arrives, three compact rows: the smallest
            // shape three items take, so the count only adds to it.
            (this.shapes ?? UNKNOWN_SHAPES).map(
              (shape, i) =>
                html`<article
                  class=${shape}
                  style=${this.prior(shape, i)}
                  data-skeleton-row
                  aria-hidden="true"
                >
                  <span class="short"></span>
                  ${shape !== 'notice' ? html`<span class="line"></span>` : nothing}
                  ${shape === 'decision' || shape === 'ruled' || shape === 'discovery' ? html`<span class="line"></span>` : nothing}
                  ${shape === 'discovery' ? html`<span class="line wrap"></span>` : nothing}
                  <span class="act"></span>
                </article>`
            )
          }
        </div>
      </section>`;
    const routed =
      !this.failed && this.total > 0 && !!(this.rows.length || this.hiddenSeen);
    const incomplete =
      !routed && !this.failed && this.partial
        ? html`<p>
            Some sources reached their limit.
            <a href="/console/inbox">Check Inbox</a>
          </p>`
        : nothing;
    if (!routed && !this.policies.visible) return incomplete;
    const reviews = this.policies.preview;
    const waiting = (this.failed ? 0 : this.total) + (reviews?.count ?? 0);
    const shown = this.rows.length + (reviews?.first ? 1 : 0);
    const label = !waiting
      ? nothing
      : this.partial ||
          reviews?.partial ||
          this.failed ||
          (this.policies.visible && !reviews)
        ? `At least ${waiting} waiting`
        : needsYouLabel(shown || waiting, waiting);
    return html`<section aria-labelledby="needs-you">
      <header>
        <span class="dot" aria-hidden="true"></span>
        <h2 id="needs-you">Needs you</h2>
        <span class="count"
          >${label}${this.hiddenSeen ? html` · ${this.allHidden() && !this.policies.visible ? 'all' : this.hiddenSeen} hidden<span class="where"> from Home</span>` : nothing}</span
        >
        ${
          this.hiddenSeen
            ? html`<button
                class="link show"
                type="button"
                @click=${this.showHidden}
              >
                Show hidden
              </button>`
            : nothing
        }
        <a href="/console/inbox">View all</a>
      </header>
      ${this.policies.render()} ${error} ${incomplete}
      <div class="rows">
        ${repeat(
          routed ? this.rows : [],
          (row) => row.id,
          (row) => {
            const title = html`<p class="title" slot="title">
              <strong>${row.title}</strong>${this.when(row)}${this.own(row)}
            </p>`;
            return html`<article
              class=${this.shape(row)}
              data-id=${row.id}
              tabindex="-1"
              aria-label=${row.title}
            >
              ${
                // Agents and price gaps use the shared compact notice, so a
                // price gap can be fixed or dismissed for this person here.
                this.shape(row) === 'agent' || row.evidence.price_gap === true
                  ? html`<inbox-notice
                      compact
                      .row=${row}
                      .permissions=${currentConsoleSession()?.permissions}
                      >${title}</inbox-notice
                    >`
                  : html`${title}${this.body(row)}`
              }
            </article>`;
          }
        )}
      </div>
      ${
        routed && !this.rows.length && !this.allHidden()
          ? html`<p class="rest">
              The others waiting are further down the Inbox.
              <a href="/console/inbox">Open Inbox</a>
            </p>`
          : nothing
      }
      ${this.renderReceipt()}
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-needs-you': InboxNeedsYou;
  }
}
