import { failedRunsHref } from '../utils/failure-category';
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
  REQUEST_KINDS,
  inboxAsides,
  type InboxAsides,
  INBOX_CHANGED_EVENT,
  INBOX_COUNT_EVENT,
  INBOX_KINDS,
  decisionSentence,
  homeInboxReader,
  InboxCountEvent,
  routedInboxBadge,
  inboxCountKey,
  readInboxCounts,
  readInboxPage,
  refreshInboxCount,
  type HomeInbox,
  type InboxRow,
  type InboxCounts,
} from '../console-inbox-item';
import consoleStyles from '../styles/console-styles.css?inline';
import type { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { Router } from '../router';
import { unifiedWebSocketManager } from '../services/unified-websocket-manager';
import { heldCallNews } from '../utils/approvals';
import { formatCount } from '../utils/count-format';
import { onLiveReturn } from '../utils/live-return';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import { InboxPolicyReview, policyReviewStyles } from './inbox-policy-review';
import { policyReviewLabel } from '../console-inbox-policy';
import './inbox-access';
import {
  hasMoreMenu,
  requestTitle,
  timeLeft,
  lineAfterNews,
  type DecidedLine,
  type InboxDecidedDetail,
} from './inbox-decision';
import './inbox-discovery';
import { isWorkerRow } from './inbox-worker';
import './inbox-dismiss';
import { inboxClosed } from '../console-inbox-dismiss';
import {
  dismissBody,
  dismissChoices,
  dismissedText,
  type DismissReason,
} from '../utils/inbox-wording';
import { isOld, noticeSource, type NoticeDismissDetail } from './inbox-notice';

/** Home shows this many items open; above it, the first ones and the total. */
export const NEEDS_YOU_LIMIT = 3;

const SHAPES = ['agent', 'decision', 'held', 'discovery', 'notice'];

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
  /** Height of the failing flows and budgets named below the rows. */
  trouble?: number;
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
      ) &&
      (raw.trouble === undefined || (raw.trouble > 0 && raw.trouble < 500))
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
/** The server's largest page, for the notices behind the requests. */
const BEHIND_PAGE = 50;
/** Failing flows, and budgets, named on Home before "and N more". */
const TROUBLE_NAMES = 3;

/** Said in the menu before anything is chosen, on every width. */
export const ACCOUNT_SCOPE_NOTE =
  'Removes it from Home and Inbox for every member of this account.';

/** The write may or may not have landed: say so, never guess. */
const UNKNOWN_DISMISS =
  'Could not confirm the dismissal. It may already be gone for everyone; ' +
  'the list below is read again. Check Inbox before trying again.';

/** What the last hide or dismissal did, with its Undo. */
type Receipt =
  | { kind: 'hidden'; row: InboxRow }
  | {
      kind: 'dismissed';
      row: InboxRow;
      text: string;
      undo?: () => Promise<void>;
    }
  | { kind: 'error'; row: InboxRow; text: string };

/** "3 waiting" or "3 of 7 waiting", as the strip heads its items. */
export function needsYouLabel(shown: number, total: number): string {
  return shown < total ? `${shown} of ${total} waiting` : `${total} waiting`;
}

/** The least height of the line that says how many cards are left out. */
const MORE_LINE = 28;

/** Placeholder rows while the routed count is still unknown. */
const UNKNOWN_SHAPES = ['agent', 'agent', 'agent'];

type Page = {
  rows: InboxRow[];
  more: boolean;
  /** Failing flows and budgets that wait behind a full page of requests. */
  behind?: InboxRow[];
};
/** The first answer of a load, or null to read the parts apart. */
type HomeReader = ReturnType<typeof homeInboxReader>;
type Badge = Pick<InboxCounts, 'waiting' | 'partial' | 'decisions'> &
  Partial<Pick<InboxCounts, 'by_kind'>>;
type Slot = InboxRow | { height: number } | { line: DecidedLine };

/**
 * The same item, with the same thing to decide and the same rights to it.
 * A new deadline or another person's vote updates the row in place; other
 * arguments or fewer rights never do, because the controls on show would
 * then act on something the person did not read.
 */
function sameItem(a: InboxRow, b: InboxRow): boolean {
  if (a.id !== b.id || a.state !== b.state || a.eligible !== b.eligible)
    return false;
  if (!REQUEST_KINDS.has(a.kind)) return a.kind === b.kind;
  const decided = ({ evidence }: InboxRow): string => {
    // Votes and what an approval still runs change no fact and no right.
    const {
      votes: _votes,
      awaiting_poll: _later,
      caller_left: _left,
      caller_stopped: _stopped,
      ...rest
    } = evidence;
    return JSON.stringify(rest);
  };
  return a.kind === b.kind && decided(a) === decided(b);
}

/** How long the page is left alone before a new request may take its place. */
const STILL_MS = 1500;
const USE_EVENTS = [
  'pointerdown',
  'pointermove',
  'keydown',
  'wheel',
  'scroll',
  'touchmove',
] as const;

/** Something is being typed, chosen or answered somewhere on the page. */
function inUse(): boolean {
  if (document.documentElement.classList.contains('sl-scroll-lock'))
    return true;
  let active = document.activeElement;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement;
  return !!active?.matches(
    'input, textarea, select, [contenteditable], [role="menuitem"], [aria-expanded="true"], dialog *'
  );
}

/** The pointer rests on something that a press would use. */
function onControl(): boolean {
  let root: Document | ShadowRoot | null = document;
  while (root) {
    const over: Element | undefined = [
      ...root.querySelectorAll(':hover'),
    ].pop();
    if (over?.closest('a, button, input, sl-button, sl-menu-item, summary'))
      return true;
    root = over?.shadowRoot ?? null;
  }
  return false;
}

/** The box that scrolls this element, through every shadow root. */
function scrollerOf(element: Element): Element {
  let node: Node | null = element;
  while (node) {
    if (
      node instanceof Element &&
      node.scrollHeight > node.clientHeight &&
      /auto|scroll/.test(getComputedStyle(node).overflowY)
    )
      return node;
    node =
      (node as Element).assignedSlot ??
      node.parentNode ??
      (node as ShadowRoot).host ??
      null;
  }
  return document.scrollingElement ?? document.documentElement;
}

/** A measured border box in layout pixels, including at fractional zoom. */
function cssHeight(el: HTMLElement): number {
  return el.getBoundingClientRect().height / (el.currentCSSZoom || 1);
}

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
  /** Failing flows and budgets read past the pool, only to name them. */
  private behind: InboxRow[] = [];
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
  @state() private decisions?: number;
  /** Handed steps and discoveries within `total`. */
  @state() private asides?: InboxAsides;
  @state() private partial = false;
  @state() private loaded = false;
  @state() private failed = false;
  /**
   * The strip's height, kept for this visit, once controls below it became
   * usable before its rows arrived. Late rows then fill this place (scrolling
   * if they need more) instead of moving those controls; Show in full gives
   * the strip its natural height on request. A verified zero still clears.
   */
  @state() private place?: number;
  /** The kept place holds more than it shows. */
  @state() private overflowing = false;
  /**
   * How tall the whole cards are that fit into the kept place. Undefined when
   * all of them fit, or when not even the first one does and the place scrolls.
   */
  @state() private fits?: number;
  /** Cards the kept place leaves out, behind "N more". */
  @state() private beyond = 0;
  /** The cards on show leave no height for "N more", so the header has it. */
  @state() private moreInHeader = false;
  private counted = false;
  /** Only unchanged rows may keep their old positions until Show latest. */
  @state() private pending?: Slot[];
  private focusLatest = false;
  /** Decided here: never listed again while the next read catches up. */
  private decided = new Set<string>();
  /** A decision made here is on its way; the row stays until it lands. */
  private deciding = false;
  private movedAt = -Infinity;
  private readonly dismissing = new Set<string>();
  @state() private sending = new Set<string>();
  private onSending(
    event: CustomEvent<{ row: InboxRow; pending: boolean }>
  ): void {
    const { row, pending } = event.detail;
    if (pending) {
      this.sending.add(row.id);
      if (
        (event.composedPath()[0] as HTMLElement).localName === 'inbox-dismiss'
      )
        this.dismissing.add(row.id);
    } else {
      this.sending.delete(row.id);
      this.dismissing.delete(row.id);
    }
    this.sending = new Set(this.sending);
    this.deciding = this.sending.size > 0;
    if (!this.deciding && this.missed) this.catchUp();
  }
  private readonly receipts = new Map<string, number>();
  /** Live updates were away while a decision was being sent. */
  private missed = false;
  /** The next read may fill the space a decision made here gave back. */
  private fill = false;
  private focusSettled?: string;
  /** A previously absent strip has no space above the live plan. */
  private collapsed = false;
  private reportedDeferred = false;
  /**
   * Keep a late policy result from shifting already usable routed rows: the
   * height of the review the person has seen here, or 0 beside rows without one.
   */
  private policyHeight?: number;
  private policyId?: string;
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
    this.behind = [];
    this.hiddenSeen = 0;
    this.receipt = undefined;
    // Nothing to reserve once the session or access ends: hide, rather
    // than hold a placeholder no read will fill.
    this.shapes = [];
    this.sizes = undefined;
    this.pageShapes = false;
    this.total = 0;
    this.decisions = this.asides = undefined;
    this.loaded = false;
    this.place = undefined;
    this.counted = false;
    this.focusLatest = false;
    this.pending = undefined;
    this.decided.clear();
    this.clearTimers();
    this.deciding = this.missed = this.fill = false;
    this.focusSettled = undefined;
    this.policyHeight = undefined;
    this.policyId = undefined;
    this.collapsed = false;
    this.announcedSize = false;
    this.failed = false;
    this.partial = false;
  };
  private readonly reload = (event?: Event) => {
    if (this.cache?.disposed) return;
    this.cache?.invalidate('console.home.inbox');
    void this.load(event?.type === INBOX_CHANGED_EVENT);
  };
  private readonly onCount = (event: Event) => {
    const count = (event as CustomEvent<number>).detail;
    if (typeof count === 'number' && this.loaded) {
      // The badge counts a decision as made while it is still being sent.
      if (!count && this.deciding) return;
      const { total, decisions } = this;
      const routed =
        event instanceof InboxCountEvent && routedInboxBadge(this.cache);
      this.total = routed ? routed.waiting : count;
      this.decisions = routed
        ? routed.decisions
        : event instanceof InboxCountEvent
          ? event.decisions
          : undefined;
      this.asides = inboxAsides(routed || undefined);
      this.partial = routed
        ? !!routed.partial
        : event instanceof InboxCountEvent && event.partial;
      // A later positive count alone can never re-authorize old decisions.
      if (!this.total && this.pool.length) {
        this.cache?.invalidate('console.home.inbox');
        this.show([], { waiting: 0, partial: this.partial });
      } else if (
        !this.abort &&
        (this.total > total || (this.decisions ?? 0) > (decisions ?? Infinity))
      ) {
        // A live count (including an optimistic rollback) can bring work.
        // Only a fresh scoped page may supply its controls.
        void this.load(true);
      }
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
         the routed count inline and Open Inbox. The rows below are neutral. */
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
      /* Nothing here asks for an answer, so nothing here is amber. */
      header.notices {
        background: var(--console-surface);
        border-color: var(--console-hairline);
      }
      header.notices .dot {
        background: var(--console-meta-color);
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
        min-inline-size: 0;
        overflow-wrap: anywhere;
      }
      .count.held {
        white-space: nowrap;
      }
      header a {
        margin-inline-start: auto;
      }
      /* Scroll only if late rows outgrow the space above live controls. */
      section.kept {
        display: flex;
        flex-direction: column;
        box-sizing: border-box;
      }
      section.kept > header {
        flex: none;
      }
      /* Share the phone header's existing height with the count, leaving
         both actions their full targets on any phone and in wide fonts. */
      @container (max-width: 26rem) {
        .kept > header:has(.full) {
          display: grid;
          grid-template-columns: auto minmax(0, 1fr) auto auto;
          grid-template-rows: 1fr 1fr;
          gap: 0 var(--sl-spacing-x-small);
        }
        .kept header:has(.full) > :is(.dot, .full, a) {
          grid-row: 1 / 3;
        }
        .kept header:has(.full) h2 {
          grid-area: 1 / 2;
          align-self: end;
          line-height: normal;
        }
        .kept header:has(.full) .count {
          grid-area: 2 / 2;
          align-self: start;
        }
        /* Two links leave no room for the count beside them. */
        header:has(.show) {
          flex-wrap: wrap;
          row-gap: 0;
        }
        header:has(.show) .count {
          order: 1;
          flex: 1 1 100%;
          padding-bottom: var(--sl-spacing-x-small);
        }
      }
      .kept-body {
        flex: 1 1 auto;
        min-height: 0;
        overflow: auto;
        overscroll-behavior: contain;
      }
      .kept-body:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      /* Give the scroll cue its own line inside the reservation. It must
         never sit on top of a decision, its explanation or its controls. */
      .scroll-cue {
        flex: none;
        width: 100%;
        border-radius: 0 0 var(--sl-border-radius-large)
          var(--sl-border-radius-large);
        background: var(--console-surface);
        color: var(--console-meta-color);
        font-size: var(--console-text-body);
      }
      .scroll-cue[data-end] {
        visibility: hidden;
      }
      /* Whole cards only: what does not fit waits behind "N more". */
      .kept-body.whole {
        flex: none;
        overflow: hidden;
      }
      .kept-body [data-beyond] {
        visibility: hidden;
      }
      .kept > .more {
        flex: 1 1 auto;
        min-height: 0;
        padding-inline: var(--sl-spacing-medium);
        text-align: start;
        font-size: var(--console-text-meta);
      }
      .policy-place {
        overflow: auto;
      }
      /* What this person decided here: one line where the card was. */
      article.settled span {
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      article.settled a,
      article.settled button {
        flex: none;
      }
      article.settled {
        display: flex;
        align-items: center;
        gap: 0 var(--sl-spacing-small);
        padding-block: var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      article.settled:focus {
        outline: none;
      }
      article.settled:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: -2px;
      }
      article.stale {
        display: flex;
        align-items: center;
        justify-content: center;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        overflow: hidden;
      }
      header .full,
      header .latest {
        position: relative;
        flex: none;
        white-space: nowrap;
      }
      /* A 44 px target without a taller header. */
      header .full::after,
      header .latest::after {
        content: '';
        position: absolute;
        inset-inline: 0;
        top: 50%;
        height: 44px;
        transform: translateY(-50%);
      }
      header .show {
        margin-inline-start: auto;
      }
      /* Keep both links on one line. */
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
      /* Dismiss closes the item for everyone; the personal control follows. */
      .title inbox-dismiss {
        margin-inline-start: auto;
      }
      .title inbox-dismiss + :is(.own, .dismiss) {
        margin-inline-start: 0;
      }
      /* On a notice it is the last of the row's links, at the right edge. */
      .mine,
      .mine .dismiss,
      .mine .own,
      .title .dismiss,
      .title .own {
        display: inline-flex;
        align-items: center;
        vertical-align: middle;
        line-height: 1;
      }
      .mine {
        flex: none;
        font-size: var(--console-text-meta);
        white-space: nowrap;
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
        :is(.title, .mine) .own,
        :is(.title, .mine) .dismiss {
          position: absolute;
          inset-block-start: 0;
          inset-inline-end: 0;
          margin: 0;
        }
        :is(.title, .mine) .own {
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
      /* Not hoisted: a size container is no longer the containing block of
         fixed content, and Shoelace's own maths still assumes it is, which
         puts a hoisted menu far from its button. */
      sl-dropdown {
        position: relative;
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
      .trouble,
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
          grid-row: 1 / span 2;
          height: calc(var(--console-text-body) * 1.4);
          border-block: 0.3em solid transparent;
          margin-top: 0;
        }
      }
      @media (max-width: 767px) {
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
        /* The 44 px link already carries the space around the line, and
           below a sentence that takes more than one. */
        article.settled {
          padding-block: 0;
        }
        article.settled span {
          padding-block: var(--sl-spacing-x-small);
        }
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
        align-items: center;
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
    this.collapsed = false;
    this.cache = currentConsoleSession()?.cache;
    this.unbind = this.cache?.onDispose(this.clear);
    window.addEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.addEventListener(INBOX_COUNT_EVENT, this.onCount);
    // The count alone cannot say that one request replaced another.
    this.unwatch = onLiveReturn(this.catchUp);
    this.unfollow = unifiedWebSocketManager.subscribe(
      'approvals',
      this.onHeldCall
    );
    for (const type of USE_EVENTS)
      window.addEventListener(type, this.used, {
        capture: true,
        passive: true,
      });
    this.shapes = this.cache?.disposed ? [] : savedShapes(this.cache);
    this.sizes = this.cache?.disposed ? undefined : savedSizes(this.cache);
    this.observer = new ResizeObserver(() => {
      this.measure();
      this.checkOverflow();
    });
    this.observer.observe(this);
    this.pageShapes = false;
    this.hiddenIds = hiddenFromHome(this.cache);
    const counts = this.cache?.peek<InboxCounts>(inboxCountKey({}))?.value;
    if (counts) this.reserve(counts);
    void this.load(true);
  }

  /**
   * Controls below the strip are usable from now on: keep the strip's
   * present height for this visit, so rows that arrive later cannot move
   * them. Nothing to keep once the rows, an error or nothing are on show.
   */
  holdPlace(): void {
    if (this.hidden) {
      this.collapsed = true;
      return;
    }
    if (this.loaded || this.failed || this.place !== undefined) return;
    // At the deadline an unknown queue might still be empty. Release its
    // skeleton before enabling the controls below, just as for a known zero.
    if (
      !this.sized &&
      !this.counted &&
      !routedInboxBadge(this.cache) &&
      !this.policies.visible
    ) {
      this.collapsed = true;
      this.requestUpdate();
      return;
    }
    const height = cssHeight(this);
    if (height > 0) this.place = height;
  }

  private unwatch?: () => void;
  private unfollow?: () => void;

  /** A new result needs an explicit reveal if there was no strip to fill. */
  get deferred(): boolean {
    return (
      this.collapsed &&
      this.hasContent &&
      (this.loaded || this.failed || this.policies.visible)
    );
  }

  /** When the person last pressed, typed, scrolled or moved the pointer. */
  private usedAt = -Infinity;
  private readonly used = (): void => {
    this.usedAt = performance.now();
  };
  private revealTimer?: number;
  private reportedFirst = false;

  /**
   * A request that arrives on an open Home becomes its card on its own, once
   * the page has been still for a moment. Never while something is typed or
   * a menu or dialog is open: until then the link in the header names it.
   * Notices stay behind that link, because nobody waits for them.
   */
  private revealWhenStill(): void {
    window.clearTimeout(this.revealTimer);
    if (!this.isConnected || !this.loaded) return;
    if (!this.deferred && !this.firstRequest) return;
    if (!this.rows.some((row) => REQUEST_KINDS.has(row.kind))) return;
    const still = performance.now() - this.usedAt;
    // A pointer that rests on a notice is about to use it.
    const held = !this.deferred && this.matches(':hover, :focus-within');
    if (still < STILL_MS || held || inUse()) {
      this.revealTimer = window.setTimeout(
        () => this.revealWhenStill(),
        Math.max(200, STILL_MS - still)
      );
      return;
    }
    void this.revealInPlace();
  }

  /**
   * The strip shows only notices and a request has come. With a request or a
   * confirmation on screen "Show latest" stays the way: a card must never
   * take the place of the one somebody is about to answer.
   */
  private get firstRequest(): boolean {
    return (
      this.unseen &&
      !this.deciding &&
      !this.settled &&
      !this.pending!.some(
        (slot) => 'id' in slot && REQUEST_KINDS.has(slot.kind)
      )
    );
  }

  private blankTimer?: number;

  /**
   * A row that went away leaves its height behind only while somebody uses
   * the page, so that nothing moves under a press. Then the space closes on
   * its own. The rows that stay keep their order, and a new request still
   * waits for Show latest beside them.
   */
  private closeBlanksWhenStill(): void {
    window.clearTimeout(this.blankTimer);
    const slots = this.pending;
    if (!this.isConnected || !slots?.some((slot) => 'height' in slot)) return;
    const still = performance.now() - this.usedAt;
    if (still < STILL_MS || this.deciding || inUse() || onControl()) {
      this.blankTimer = window.setTimeout(
        () => this.closeBlanksWhenStill(),
        Math.max(200, STILL_MS - still)
      );
      return;
    }
    const kept = slots.filter((slot) => !('height' in slot));
    const latest =
      !kept.length ||
      (kept.length === this.rows.length &&
        kept.every((slot, i) => slot === this.rows[i]));
    const focused = !!this.renderRoot.querySelector('button.latest:focus');
    void this.revealInPlace(latest ? undefined : kept).then(() => {
      if (focused && !this.renderRoot.querySelector('button.latest'))
        void this.focusAfter(0);
    });
  }

  /** Show the cards. What a scrolled page has on screen stays where it is. */
  private async revealInPlace(pending?: Slot[]): Promise<void> {
    const below = this.nextElementSibling;
    const before = below?.getBoundingClientRect().top;
    this.collapsed = false;
    this.place = undefined;
    this.overflowing = false;
    this.fits = undefined;
    this.pending = pending;
    this.requestUpdate();
    await this.updateComplete;
    if (!below || before === undefined || before >= 0) return;
    scrollerOf(this).scrollBy({
      top: below.getBoundingClientRect().top - before,
      behavior: 'instant',
    });
  }

  /** What a deferred strip holds, for the control that reveals it. */
  get waitingLabel(): string {
    const reviews = this.policies.preview;
    const waiting = (this.failed ? 0 : this.total) + (reviews?.count ?? 0);
    if (!waiting) return 'Show waiting items';
    const least = this.partial || reviews?.partial || this.failed;
    return `Show ${least ? 'at least ' : ''}${waiting.toLocaleString()} waiting ${waiting === 1 ? 'item' : 'items'}`;
  }

  /** Expand in response to a deliberate action, keeping focus in the queue. */
  reveal = async (): Promise<void> => {
    const policy =
      !!this.policies.preview &&
      this.policies.visible &&
      !this.renderRoot.querySelector('[data-policy-review]');
    this.collapsed = false;
    this.place = undefined;
    this.overflowing = false;
    this.fits = undefined;
    const undoable =
      this.pending?.filter((slot) => 'line' in slot && slot.line.undo) ?? [];
    this.pending = undoable.length ? [...this.rows, ...undoable] : undefined;
    this.policyHeight = undefined;
    this.policyId = undefined;
    this.requestUpdate();
    await this.updateComplete;
    if (this.rows.length && !policy) await this.focusAfter(0);
    else {
      const target =
        this.renderRoot.querySelector<HTMLElement>(
          '[data-policy-review], [data-policy-retry], button.show, p button'
        ) ?? this.renderRoot.querySelector('a');
      target?.focus();
    }
  };

  /**
   * Keep the old layout, never an old grant. A page may narrow the evidence
   * or action rights without changing the underlying item's revision.
   */
  private keepSlots(next: InboxRow[]): void {
    const slots = this.pending ?? this.rows;
    const articles =
      this.renderRoot.querySelectorAll<HTMLElement>('.rows > article');
    const kept: Slot[] = [];
    slots.forEach((slot, i) => {
      if (!('id' in slot)) {
        // Nothing waits any more: only the confirmations are worth space.
        if (next.length || 'line' in slot) kept.push(slot);
        return;
      }
      const fresh = next.find((item) => sameItem(slot, item));
      if (fresh) {
        kept.push(fresh);
        return;
      }
      // Put away here: the person expects it to close.
      if (this.gone.has(slot.id) || this.isHidden(slot)) return;
      if (!next.length) return;
      const article = articles[i];
      if (article?.matches(':focus-within')) this.focusLatest = true;
      kept.push({ height: article ? cssHeight(article) : 0 });
    });
    if (this.fill) {
      this.fill = false;
      const open = (): number => kept.filter((slot) => 'id' in slot).length;
      for (const row of next)
        if (open() < NEEDS_YOU_LIMIT && !kept.includes(row)) kept.push(row);
    }
    this.pending =
      kept.length === next.length && kept.every((slot, i) => slot === next[i])
        ? undefined
        : kept;
  }

  /** Lines that say what this person decided here. */
  private get settled(): boolean {
    return !!this.pending?.some((slot) => 'line' in slot);
  }

  /** Something changed that the kept slots do not show yet. */
  private get unseen(): boolean {
    const slots = this.pending;
    return (
      !!slots &&
      (slots.some((slot) => 'height' in slot) ||
        this.rows.some((row) => !slots.includes(row)))
    );
  }

  /** Requests that came while the rows on screen keep their places. */
  private get held(): number {
    const slots = this.pending;
    if (!slots) return 0;
    return this.rows.filter(
      (row) => REQUEST_KINDS.has(row.kind) && !slots.includes(row)
    ).length;
  }

  /** How many requests wait, so nobody answers one and thinks that was all. */
  private get heldLabel(): unknown {
    const all = Math.max(
      (this.decisions ?? 0) + (this.asides?.steps ?? 0),
      this.rows.filter((row) => REQUEST_KINDS.has(row.kind)).length
    );
    // A phone has room for the number and one word beside the two links.
    return html`${all.toLocaleString()}<span class="where"
        >${all === 1 ? ' request' : ' requests'}</span
      >
      waiting`;
  }

  private onDeciding(): void {
    this.deciding = true;
  }

  /** Refused, or taken back before it was sent: nothing is being decided. */
  private onNotDecided(): void {
    this.deciding = false;
    if (this.missed) this.catchUp();
  }

  private readonly catchUp = (): void => {
    this.missed = this.deciding;
    if (this.missed || !this.cache || this.cache.disposed) return;
    this.cache.expire('console.home.inbox');
    void this.load(true);
  };

  /** A held call was handed back to its agent, left by it, or has run. */
  private readonly onHeldCall = (message: unknown): void => {
    const news = heldCallNews(message);
    if (!news) return;
    const { id } = news;
    const { awaiting_poll, caller_left, caller_stopped } = news.evidence;
    const old = this.pool.find((row) => row.id === id);
    if (
      old?.kind === 'approvals' &&
      (!!old.evidence.awaiting_poll !== awaiting_poll ||
        !!old.evidence.caller_left !== caller_left ||
        !!old.evidence.caller_stopped !== caller_stopped)
    ) {
      // One new object for all lists, so the card keeps its slot.
      const row: InboxRow = {
        ...old,
        evidence: {
          ...old.evidence,
          awaiting_poll,
          caller_left,
          caller_stopped,
        },
      };
      const swap = <T extends Slot>(slot: T): T | InboxRow =>
        'id' in slot && slot.id === id ? row : slot;
      this.pool = this.pool.map(swap);
      this.rows = this.rows.map(swap);
      this.pending = this.pending?.map(swap);
    }
    this.pending = this.pending?.map((slot) =>
      'line' in slot && slot.line.id === id
        ? {
            line: {
              ...slot.line,
              text: lineAfterNews(slot.line, news),
            },
          }
        : slot
    );
    this.requestUpdate();
  };

  /**
   * One line takes the place of a card this person decided, and what waits
   * next may use the space it gives back.
   */
  private onDecided(event: CustomEvent<InboxDecidedDetail>): void {
    const { id, text, href, linkLabel, undo, receipt } = event.detail;
    this.sending.delete(id);
    this.dismissing.delete(id);
    this.deciding = this.sending.size > 0;
    const article = this.renderRoot.querySelector<HTMLElement>(
      `article[data-id="${CSS.escape(id)}"]`
    );
    if (article?.matches(':focus-within')) this.focusSettled = id;
    const line: Slot = { line: { id, text, href, linkLabel, undo, receipt } };
    const slots: Slot[] = (this.pending ?? this.rows).map((slot) =>
      'id' in slot && slot.id === id ? line : slot
    );

    this.pending = slots;
    const expire = (): void => {
      if (!this.isConnected) return;
      if (
        inUse() ||
        onControl() ||
        this.renderRoot.querySelector(
          'article:hover, article:focus-within:not(.settled), .settled button:focus'
        )
      ) {
        this.receipts.set(id, window.setTimeout(expire, 250));
        return;
      }
      this.receipts.delete(id);
      this.pending = this.pending?.filter(
        (slot) => !('line' in slot && slot.line.id === id)
      );
      this.movedAt = performance.now();
      this.fill = true;
      this.refilter();
    };
    clearTimeout(this.receipts.get(id));
    this.receipts.set(id, window.setTimeout(expire, undo ? 10000 : 4000));
    this.decided.add(id);
    this.pool = this.pool.filter((row) => row.id !== id);
    this.rows = this.rows.filter((row) => row.id !== id);
    this.movedAt = performance.now();
    this.fill = true;
    this.refilter();
    // Keep every Undo below the open rows, including during rapid dismissals.
    if (this.pending) {
      const rest = this.pending.filter(
        (slot) => !('line' in slot && slot.line.undo)
      );
      this.pending = [
        ...rest,
        ...this.pending.filter((slot) => 'line' in slot && slot.line.undo),
      ];
    }
    this.fill = true;
    // The kept height was for the card. It must not stay behind empty.
    this.place = undefined;
    this.overflowing = false;
    this.fits = undefined;
    if (this.missed) this.catchUp();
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
      approvals: 'held',
      limits: 'agent',
      failures: 'agent',
      discoveries: 'discovery',
    };
    const estimate: string[] = [];
    for (const [kind] of INBOX_KINDS) {
      const count = counts.by_kind?.[kind] ?? 0;
      for (let i = 0; i < count && estimate.length < n; i++)
        estimate.push(sizes[kind] ?? 'decision');
    }
    while (estimate.length < n) estimate.push('held');
    this.shapes = estimate;
  }

  private shape(row: InboxRow): string {
    if (row.kind === 'approvals') return 'held';
    if (row.kind === 'discoveries') return 'discovery';
    return ['approvals', 'questions', 'access'].includes(row.kind) ||
      ['mcp', 'steps', 'assignments'].includes(noticeSource(row))
      ? 'decision'
      : 'agent';
  }

  private clearTimers(): void {
    for (const timer of this.receipts.values()) clearTimeout(timer);
    this.receipts.clear();
    this.sending.clear();
    this.dismissing.clear();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unbind?.();
    this.observer?.disconnect();
    this.clear();
    window.removeEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.removeEventListener(INBOX_COUNT_EVENT, this.onCount);
    this.unwatch?.();
    this.unfollow?.();
    for (const type of USE_EVENTS)
      window.removeEventListener(type, this.used, { capture: true });
    window.clearTimeout(this.revealTimer);
    window.clearTimeout(this.blankTimer);
    this.abort?.abort();
  }

  /**
   * Read the page and count independently. Even if the count stalls, a
   * refreshed page must retire any rows that no longer belong to the reader.
   */
  async load(background = false): Promise<void> {
    this.abort?.abort();
    const controller = new AbortController();
    this.abort = controller;
    const { signal } = controller;
    const cache = this.cache;
    if (cache?.disposed) return;
    const home = homeInboxReader(cache);
    try {
      const result = cache?.read(
        { resource: 'console.home.inbox' },
        (request) => this.readPool(request, home),
        signal
      );
      const count = readInboxCounts(
        {},
        signal,
        cache,
        async (request) => (await home(request))?.counts ?? null
      ).catch((error: unknown) => {
        const status = (error as { status?: number }).status;
        if (signal.aborted || status === 401 || status === 403) throw error;
        return undefined;
      });
      const badge = routedInboxBadge(cache);
      if (!this.loaded && result?.hit && badge) {
        const { rows, more, behind } = result.hit.value;
        this.behind = behind ?? [];
        this.show(rows, badge, more);
      }
      let painted = false;
      const [page, counts] = await Promise.all([
        (result?.refresh ?? this.readPool(signal, home)).then((page) => {
          if (signal.aborted || cache?.disposed) return page;
          this.behind = page.behind ?? [];
          const current = routedInboxBadge(cache);
          if (!this.loaded && this.shapes !== undefined && !this.sized) {
            this.shapes = this.visible(page.rows)
              .slice(0, NEEDS_YOU_LIMIT)
              .map((row) => this.shape(row));
            this.pageShapes = true;
          }
          // The shell can supply a count before our own read settles.
          if (current?.waiting) {
            this.show(page.rows, current, page.more, background);
            painted = true;
          }
          return page;
        }),
        count.then((counts) => {
          if (!counts || signal.aborted || cache?.disposed) return counts;
          this.counted = true;
          if (this.shapes !== undefined || counts.waiting === 0)
            this.reserve(counts);
          return counts;
        }),
      ]);
      if (signal.aborted || cache?.disposed) return;
      const latest: Badge | undefined =
        counts || page.rows.length
          ? (routedInboxBadge(cache) ??
            counts ?? { waiting: page.rows.length, partial: true })
          : undefined;
      // No rows and no count is not the same as nothing waiting.
      if (!latest) throw new Error('Could not load the Inbox.');
      if (!painted || !latest.waiting)
        this.show(page.rows, latest, page.more, background);
    } catch (error) {
      const status = (error as { status?: number }).status;
      // Refusal can already have disposed the cache and aborted our signal.
      if (status === 401 || status === 403) {
        saveShapes(cache, []);
        if (!signal.aborted) this.clear();
        return;
      }
      if (signal.aborted || (error as Error)?.name === 'AbortError') return;
      controller.abort();
      if (this.loaded && !this.hidden && this.place === undefined)
        this.place = cssHeight(this);
      this.failed = true;
      this.pending = undefined;
    } finally {
      if (this.abort === controller) this.abort = undefined;
    }
  }

  /**
   * The eligible waiting rows in Inbox order. When hidden items leave fewer
   * than three to show, read on (a few pages at most) to backfill them.
   */
  private async readPool(signal: AbortSignal, home: HomeReader): Promise<Page> {
    const whole = await home(signal);
    signal.throwIfAborted();
    const unreadPart =
      whole?.page &&
      whole.failed.some((part) => part === 'notices' || part === 'workers');
    const rows: InboxRow[] = [];
    let cursor: string | null = null;
    for (let pages = 0; pages < 3; pages++) {
      const page: NonNullable<HomeInbox['page']> =
        !pages && whole?.page && !unreadPart
          ? whole.page
          : await readInboxPage(
              { state: 'waiting' },
              cursor,
              PAGE,
              signal
            ).catch((error: unknown) => {
              const status = (error as { status?: number }).status;
              if (
                pages ||
                signal.aborted ||
                status === 401 ||
                status === 403 ||
                !whole?.page?.items.length
              )
                throw error;
              // The notices cannot be read. The requests still can.
              return whole.page;
            });
      rows.push(...page.items.filter((row) => row.eligible));
      cursor = page.next_cursor;
      if (!cursor || this.visible(rows).length >= NEEDS_YOU_LIMIT) break;
    }
    // Requests come first, then budgets. Whatever the bounded read left out is
    // read apart, so Home names every failing flow and not just the first.
    const unread: ('limits' | 'failures')[] = !cursor
      ? []
      : rows.every(
            (row) => REQUEST_KINDS.has(row.kind) || row.kind === 'limits'
          )
        ? ['limits', 'failures']
        : ['failures'];
    let behind: InboxRow[] | undefined;
    if (unread.length)
      behind = (
        await Promise.all(
          unread.map((kind) => {
            const known = whole?.behind?.[kind];
            if (known && !unreadPart)
              return known.filter((row) => row.eligible);
            return readInboxPage(
              { state: 'waiting', kind },
              null,
              BEHIND_PAGE,
              signal
            )
              .then((page) => page.items.filter((row) => row.eligible))
              .catch((error: unknown) => {
                const status = (error as { status?: number }).status;
                // The requests above stay useful without these names.
                if (signal.aborted || status === 401 || status === 403)
                  throw error;
                return [];
              });
          })
        )
      ).flat();
    return { rows, more: !!cursor, behind };
  }

  private isHidden(row: InboxRow): boolean {
    return this.hiddenIds[row.id] === row.revision;
  }

  /** Show requests first, keeping the Inbox order within each group. */
  private visible(rows: InboxRow[]): InboxRow[] {
    return rows
      .filter(
        (row) =>
          !this.isHidden(row) &&
          !this.gone.has(row.id) &&
          !this.decided.has(row.id)
      )
      .sort(
        (a, b) =>
          Number(REQUEST_KINDS.has(b.kind)) - Number(REQUEST_KINDS.has(a.kind))
      );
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
  private refilter(background = false): void {
    const next = this.visible(this.pool).slice(0, NEEDS_YOU_LIMIT);
    if (
      this.loaded &&
      !this.hidden &&
      ((background && next.length) || this.settled)
    ) {
      // The person's own change frees a place, or brings its row back.
      if (!background) this.fill = true;
      this.keepSlots(next);
    } else this.pending = undefined;
    this.rows = next;
    this.hiddenSeen = this.pool.filter(
      (row) => this.isHidden(row) && !this.gone.has(row.id)
    ).length;
  }

  private show(
    rows: InboxRow[],
    badge: Badge,
    more = false,
    background = false
  ): void {
    if (!badge.waiting) rows = [];
    this.pool = rows;
    this.more = more;
    if (this.receipt?.kind === 'hidden') {
      const hidden = this.receipt.row;
      if (
        !rows.some(
          (row) => row.id === hidden.id && row.revision === hidden.revision
        )
      )
        this.receipt = undefined;
    }
    // A hide outlives a change only when the revision is the same: forget
    // the stale ones among the rows read.
    let pruned = false;
    for (const row of rows)
      if (row.id in this.hiddenIds && !this.isHidden(row)) {
        delete this.hiddenIds[row.id];
        pruned = true;
      }
    if (pruned) saveHidden(this.cache, this.hiddenIds);
    this.refilter(background);
    rows = this.rows;
    this.total = badge.waiting;
    this.decisions = badge.decisions;
    this.asides = inboxAsides(badge);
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
        this.reportedDeferred !== this.deferred ||
        changed.has('loaded') ||
        changed.has('failed') ||
        changed.has('total') ||
        changed.has('rows')) &&
      (this.loaded || this.failed || this.deferred || this.reportedDeferred)
    ) {
      this.reportedHidden = this.hidden;
      this.reportedDeferred = this.deferred;
      // Personal Home nests this strip inside a second shadow root.
      this.dispatchEvent(new Event('inbox-ready', { composed: true }));
      if (this.deferred) {
        // Never in the moment it arrives: a press may be on its way.
        this.used();
        this.revealWhenStill();
      }
    }
    const first = this.firstRequest;
    if (first && !this.reportedFirst) {
      this.used();
      this.revealWhenStill();
    }
    this.reportedFirst = first;
    this.closeBlanksWhenStill();
    if (this.hidden) {
      this.place = undefined;
      this.policyHeight = undefined;
      this.policyId = undefined;
    } else if (this.loaded && this.policyHeight === undefined) {
      // Only a review itself earns a lasting place, never the line that says
      // it is being looked for or could not be read.
      const slot = this.renderRoot.querySelector<HTMLElement>('.policy-place');
      if (slot?.querySelector('[data-policy-review]'))
        this.policyHeight = cssHeight(slot);
      else if (!slot?.childElementCount) this.policyHeight = 0;
    }
    if (!this.hidden && this.renderRoot.querySelector('[data-policy-review]'))
      this.policyId = this.policies.preview?.first?.id;
    if (this.focusLatest) {
      this.focusLatest = false;
      this.renderRoot
        .querySelector<HTMLButtonElement>('button.latest')
        ?.focus({ preventScroll: true });
    }
    if (this.focusSettled) {
      const id = this.focusSettled;
      this.focusSettled = undefined;
      this.renderRoot
        .querySelector<HTMLElement>(`[data-settled="${CSS.escape(id)}"]`)
        ?.focus({ preventScroll: true });
    }
    if (changed.has('rows') && this.loaded) this.measure();
    if (this.sized && !this.announcedSize) {
      this.announcedSize = true;
      this.dispatchEvent(new Event('inbox-sized', { composed: true }));
    }
    // Nested Lit components finish after the parent. Observe their content
    // box as well as the fixed-height strip, including after a resize.
    const rows = this.renderRoot.querySelector('.kept-body .rows');
    if (rows) this.observer?.observe(rows);
    this.checkOverflow();
  }

  /**
   * End the kept place after the last card that fits completely, so no card
   * is cut in the middle of a line. False when everything fits, when the
   * first card alone is too tall, or when the card in use would be left out:
   * then the place scrolls.
   */
  private wholeCards(kept: HTMLElement | null): boolean {
    const blocks = kept
      ? [...kept.children]
          .flatMap((el) => (el.matches('.rows') ? [...el.children] : [el]))
          .filter((el) => el.getBoundingClientRect().height > 0)
      : [];
    let fits: number | undefined;
    let left: Element[] = [];
    if (kept && blocks.length) {
      // Measured from the first line, wherever a scrolled place stands.
      const top = kept.getBoundingClientRect().top - kept.scrollTop;
      const end = (el: Element) => el.getBoundingClientRect().bottom - top;
      const room =
        kept.parentElement!.getBoundingClientRect().bottom -
        top -
        kept.scrollTop;
      if (end(blocks[blocks.length - 1]) > room + 1) {
        const within = (height: number) =>
          blocks.filter((el) => end(el) <= height);
        const isCard = (el: Element) => el.matches('article');
        let whole = within(room - MORE_LINE);
        // One tall card, on a narrow phone with wide letters, may fill the
        // place by itself. It is still shown whole.
        this.moreInHeader = !whole.some(isCard);
        if (this.moreInHeader) whole = within(room);
        left = blocks.slice(whole.length);
        if (
          whole.some(isCard) &&
          !left.some((el) => el.matches(':focus-within'))
        )
          fits = end(whole[whole.length - 1]);
        else left = [];
      }
    }
    for (const el of blocks)
      el.toggleAttribute('data-beyond', left.includes(el));
    this.fits = fits;
    this.beyond = left.filter((el) => el.matches('article')).length;
    if (fits === undefined) return false;
    kept!.scrollTop = 0;
    this.overflowing = true;
    return true;
  }

  private checkOverflow(): void {
    const kept = this.renderRoot.querySelector<HTMLElement>('.kept-body');
    if (this.wholeCards(kept)) return;
    const cue = this.renderRoot.querySelector('.scroll-cue');
    // The cue itself must not keep an otherwise fitting queue scrollable.
    const extra = kept ? kept.scrollHeight - kept.clientHeight : 0;
    this.overflowing = extra > (cue?.clientHeight ?? 0);
    if (kept && cue)
      cue.toggleAttribute('data-end', extra - kept.scrollTop <= 1);
  }

  /** Only notices wait: no request, handed step, discovery or rule review. */
  private get onlyNotices(): boolean {
    return (
      this.decisions === 0 &&
      this.total > 0 &&
      !this.failed &&
      !this.asides?.steps &&
      !this.asides?.discoveries &&
      !this.policies.visible &&
      !this.rows.some((row) => REQUEST_KINDS.has(row.kind))
    );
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

  private body(row: InboxRow, title?: unknown): unknown {
    if (isWorkerRow(row))
      return html`<inbox-worker compact .row=${row}></inbox-worker>`;
    switch (row.kind) {
      case 'approvals':
      case 'questions':
        return html`<inbox-decision
          compact
          .row=${row}
          @inbox-hide=${() => this.hide(row)}
          >${title}</inbox-decision
        >`;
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
        return nothing;
    }
  }

  /** Time left before a deadline, or how long the item has waited. */
  private when(row: InboxRow): unknown {
    // The text of a grouped notice says when it last happened. So does this.
    const at = row.latest_at ?? row.requested_at;
    const requests = row.evidence.requests;
    if (row.evidence.price_gap && typeof requests === 'number') {
      const fact = `${requests.toLocaleString()} unpriced ${requests === 1 ? 'request' : 'requests'}`;
      return html`<time
        datetime=${at ?? ''}
        title=${at ? formatLocalDateTime(at) : ''}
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
    if (!at) return nothing;
    return html`<time datetime=${at} title=${formatLocalDateTime(at)}
      >${formatRelativeTime(at)}</time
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
  private async dismiss({
    row,
    reason,
    text,
    undo,
  }: NoticeDismissDetail): Promise<void> {
    const cache = this.cache;
    // Something was fixed in the row itself: the write only puts it away.
    const fixed = reason === 'fixed' && text !== undefined;
    const body = dismissBody(row, reason);
    if (!row.fingerprint || this.busy.has(row.id) || !this.dismissible(row))
      return;
    const index = this.rows.indexOf(row);
    this.busy.add(row.id);
    // Optimistic: the row leaves at once and returns if the write fails.
    this.gone = new Set([...this.gone, row.id]);
    this.total = Math.max(0, this.total - 1);
    this.receipt = {
      kind: 'dismissed',
      row,
      text: text ?? dismissedText(row, reason),
      undo,
    };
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
            fixed
              ? `${text} The notice could not be put away, so it is back in the list.`
              : 'Could not check this notice, so nothing was changed. It is back in the list.'
          );
        return;
      }
      if (!this.live(cache)) return;
      if (
        !fixed &&
        Array.isArray(current) &&
        current.some(
          (d) =>
            d.item_id === row.id &&
            [row.fingerprint, body.fingerprint].includes(d.fingerprint) &&
            (!d.snooze_until || Date.parse(d.snooze_until) > Date.now())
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
          'console.inbox.dismissed',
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
      await dismissAttentionItem(row.id, body);
      if (!this.live(cache)) return;
      cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.inbox.dismissed',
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
          ? fixed
            ? `${text} The notice could not be put away, so it is back in the list.`
            : 'Could not dismiss this notice. Nothing was changed. It is back in the list.'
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
        'console.inbox.dismissed',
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
      await receipt.undo?.();
      await restoreAttentionItem(row.id);
      if (!this.live(cache)) return;
      const gone = new Set(this.gone);
      gone.delete(row.id);
      this.gone = gone;
      this.receipt = undefined;
      cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.inbox.dismissed',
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
            'console.inbox.dismissed',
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

  /** Undo a dismissal made here: the row returns with the next read. */
  private async takeBack(line: DecidedLine): Promise<void> {
    const cache = this.cache;
    if (!line.undo || this.busy.has(line.id)) return;
    this.busy.add(line.id);
    const drop = (slots: Slot[]): Slot[] =>
      slots.filter((slot) => !('line' in slot && slot.line === line));
    try {
      await line.undo();
      if (!this.live(cache)) return;
      if (this.pending) this.pending = drop(this.pending);
      this.decided.delete(line.id);
      inboxClosed();
    } catch {
      if (!this.live(cache) || !this.pending) return;
      this.pending = this.pending.map((slot) =>
        'line' in slot && slot.line === line
          ? {
              line: {
                ...line,
                undo: undefined,
                text: 'Could not undo this. Restore it in the Inbox, under Dismissed.',
              },
            }
          : slot
      );
    } finally {
      this.busy.delete(line.id);
    }
  }

  /** Dismiss for everyone where it is allowed, then the personal control. */
  private controls(row: InboxRow): unknown {
    const own = this.own(row);
    if (!row.can_dismiss) return own;
    if (this.sending.has(row.id) && !this.dismissing.has(row.id))
      return nothing;
    return html`<inbox-dismiss
        .row=${row}
        .movedAt=${this.movedAt}
      ></inbox-dismiss
      >${own}`;
  }

  /** The personal control on each row: Dismiss for notices, else Hide. */
  private own(row: InboxRow): unknown {
    // A price gap carries its own Dismiss for me.
    if (row.evidence.price_gap === true) return nothing;
    // A held call has Hide from Home in its More menu.
    if (hasMoreMenu(row)) return nothing;
    // A notice the person may dismiss for the account offers both scopes in
    // one menu, each under a heading that says who it affects, so the choice
    // is clear before anything is picked, on phones too.
    if (this.dismissible(row))
      return html`<sl-dropdown class="dismiss" placement="bottom-end">
        <button
          slot="trigger"
          class="link own"
          type="button"
          aria-label=${`${row.can_dismiss ? 'More ways to hide' : 'Hide or dismiss'}: ${row.title}`}
        >
          <sl-icon name="eye-slash" aria-hidden="true"></sl-icon
          ><span class="label"
            >${row.can_dismiss ? 'More' : 'Hide or dismiss'}</span
          >
        </button>
        <sl-menu
          @sl-select=${(
            event: CustomEvent<{ item: { value: DismissReason | 'hide' } }>
          ) => {
            const value = event.detail.item.value;
            if (value === 'hide') this.hide(row);
            else void this.dismiss({ row, reason: value });
          }}
        >
          <sl-menu-label>Only you</sl-menu-label>
          <sl-menu-item value="hide">Hide from Home</sl-menu-item>
          <sl-divider></sl-divider>
          <sl-menu-label class="scope">Everyone in this account</sl-menu-label>
          <p class="scope-note">${ACCOUNT_SCOPE_NOTE}</p>
          ${dismissChoices(row).map(
            ([reason, label]) =>
              html`<sl-menu-item value=${reason}>${label}</sl-menu-item>`
          )}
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
        : r.text;
    return html`<p class="receipt" role="status">
      ${text}
      <button class="link" type="button" @click=${() => void this.undo()}>
        Undo
      </button>
    </p>`;
  }

  /** Failing flows and budgets that are not among the rows on show. */
  private renderTrouble(): unknown {
    if (this.failed) return nothing;
    const shown = new Set(this.rows.map((row) => row.id));
    const seen = new Set<string>();
    const rows = this.visible([...this.pool, ...this.behind]).filter((row) => {
      if (shown.has(row.id) || seen.has(row.id)) return false;
      seen.add(row.id);
      return true;
    });
    const flows = new Map<
      string,
      {
        name: string;
        causes: string[];
        keys: string[];
        runs: number;
        latest?: string;
      }
    >();
    const budgets: InboxRow[] = [];
    for (const row of rows) {
      const { flow_id, flow, policy_id, test } = row.evidence;
      if (row.kind === 'failures' && flow_id && flow) {
        const id = String(flow_id);
        const entry = flows.get(id) ?? {
          name: String(flow),
          causes: [],
          keys: [],
          latest: row.evidence.builtin
            ? `/console/runs/${encodeURIComponent(String(row.evidence.execution_id))}`
            : undefined,
          runs: 0,
        };
        const cause = row.detail
          .trim()
          .split(/[.!?](?:\s|$)/, 1)[0]
          .toLowerCase();
        if (cause && !entry.causes.includes(cause)) entry.causes.push(cause);
        entry.keys.push(String(row.evidence.cause ?? ''));
        entry.runs += Number(row.evidence.count) || 0;
        flows.set(id, entry);
      } else if (row.kind === 'limits' && policy_id && !test) budgets.push(row);
    }
    const others = (n: number, href: string) =>
      n > 0 ? html` and <a href=${href}>${formatCount(n)} more</a>` : nothing;
    // The flow that fails most comes first.
    const failing = [...flows].sort(([, a], [, b]) => b.runs - a.runs);
    const causes = '/console/runs?group=cause&status=failed&range=7d';
    return html`${
      failing.length
        ? html`<p class="trouble" data-trouble="flows">
            <strong>Failing:</strong>
            ${failing
              .slice(0, TROUBLE_NAMES)
              .map(
                ([id, flow], i) =>
                  html`${i ? ', ' : ''}<a
                      href=${flow.latest ?? failedRunsHref(id, flow.keys.length === 1 ? flow.keys[0] : '')}
                      >${flow.name}</a
                    >
                    (${flow.causes.slice(0, 2).join(', ')})`
              )}${others(failing.length - TROUBLE_NAMES, causes)}.
            <a href=${causes}>Runs by cause</a>
          </p>`
        : nothing
    }
    ${
      budgets.length
        ? html`<p class="trouble" data-trouble="budgets">
            <strong>Budgets:</strong>
            ${budgets.slice(0, TROUBLE_NAMES).map((row, i) => {
              const { scope, policy_id, stopped, refused, spent_usd } =
                row.evidence;
              const period = String(row.evidence.period ?? '').replace(
                /_/g,
                ' '
              );
              const state =
                stopped || refused
                  ? 'at its limit'
                  : Number(spent_usd) >= Number(row.evidence.soft_limit_usd)
                    ? 'past its warning'
                    : 'close to its warning';
              return html`${i ? ', ' : ''}<a
                  href=${`/console/spend/budgets?policy=${encodeURIComponent(String(policy_id))}`}
                  >${String(scope)}, ${period}</a
                >
                (${state})`;
            })}${others(budgets.length - TROUBLE_NAMES, '/console/inbox?kind=limits')}.
          </p>`
        : nothing
    }`;
  }

  /** Remember the settled rows' heights at this width for the next visit. */
  private measure(): void {
    if (
      !this.loaded ||
      this.failed ||
      this.hidden ||
      !this.total ||
      this.pending
    )
      return;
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
      trouble:
        [...this.renderRoot.querySelectorAll('.trouble')].reduce(
          (sum, p) => sum + p.getBoundingClientRect().height + 6,
          0
        ) || undefined,
    });
  }

  /** The prior height of a placeholder row, when width and shape match. */
  private prior(shape: string, i: number): string | typeof nothing {
    const saved = this.fit ? this.sizes?.rows[i] : undefined;
    return saved?.[0] === shape
      ? `box-sizing:border-box;height:${saved[1]}px`
      : nothing;
  }

  private get hasContent(): boolean {
    return (
      this.policies.visible ||
      this.failed ||
      (this.loaded
        ? this.partial ||
          this.settled ||
          (this.total > 0 && !!(this.rows.length || this.hiddenSeen))
        : this.shapes?.length !== 0)
    );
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
  }

  protected update(changed: Map<PropertyKey, unknown>): void {
    // The policy controller starts its optional read in hostUpdate, after
    // willUpdate. Check its visibility before declaring an empty strip.
    this.hidden = this.collapsed || !this.hasContent;
    super.update(changed);
  }

  render(): unknown {
    if (this.hidden) return nothing;
    const error = this.failed
      ? html`<p role="status">
          Could not refresh the Inbox.
          <button @click=${this.reload}>Retry</button>
        </p>`
      : nothing;
    const kept = this.place !== undefined;
    if (this.failed && !this.policies.visible && !kept) return error;
    if (!this.failed && !this.loaded)
      return html`<section
        class="reserved"
        aria-busy="true"
        style=${kept ? `height:${this.place}px;overflow:hidden` : nothing}
      >
        <header class=${this.onlyNotices ? 'notices' : nothing}>
          <span class="dot" aria-hidden="true"></span>
          <h2 data-skeleton-facts>
            ${this.onlyNotices ? 'Problems' : 'Needs you'}
          </h2>
        </header>
        ${this.policies.render('summary')}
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
                  ${shape === 'decision' || shape === 'discovery' ? html`<span class="line"></span>` : nothing}
                  ${shape === 'discovery' ? html`<span class="line wrap"></span>` : nothing}
                  <span class="act"></span>
                </article>`
            )
          }
        </div>
        ${this.fit && this.sizes?.trouble ? html`<div aria-hidden="true" style=${`height:${this.sizes.trouble}px`}></div>` : nothing}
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
    const settled = !this.failed && this.settled;
    if (!routed && !this.policies.visible && !kept && !this.pending && !settled)
      return incomplete;
    const reviews = this.policies.preview;
    const waiting = (this.failed ? 0 : this.total) + (reviews?.count ?? 0);
    const shown = this.rows.length + (reviews?.first ? 1 : 0);
    const label = !waiting
      ? settled
        ? 'Nothing else is waiting'
        : nothing
      : this.partial ||
          reviews?.partial ||
          this.failed ||
          (this.policies.visible && !reviews)
        ? `At least ${waiting} waiting`
        : this.decisions !== undefined &&
            this.decisions >= 0 &&
            this.decisions <= this.total
          ? decisionSentence(
              this.decisions + (reviews?.count ?? 0),
              Math.max(
                0,
                this.total -
                  this.decisions -
                  (this.asides?.steps ?? 0) -
                  (this.asides?.discoveries ?? 0)
              ),
              this.asides
            )
          : needsYouLabel(shown || waiting, waiting);
    // Beside rows that can be used, say nothing until the answer is there:
    // most often there is no review, and a line that goes moves the buttons.
    const looking =
      this.policies.visible && !reviews && routed && !!this.rows.length;
    const newPolicy =
      this.policies.visible &&
      !looking &&
      (this.policyHeight === 0 ||
        (!!this.policyId && this.policyId !== reviews?.first?.id));
    const latest = this.unseen || newPolicy;
    const body = html`<div
        class="policy-place"
        style=${this.policyHeight !== undefined ? `height:${this.policyHeight}px` : nothing}
      >
        ${
          !newPolicy && !looking && this.policies.visible
            ? this.policies.render('summary')
            : this.policyHeight
              ? html`<div class="policy-preview" role="status">
                  Rule reviews updated.
                </div>`
              : nothing
        }
      </div>
      ${error} ${incomplete}
      <div
        class="rows"
        @inbox-sending=${this.onSending}
        @inbox-deciding=${this.onDeciding}
        @inbox-decided=${this.onDecided}
        @inbox-refused=${this.onNotDecided}
        @inbox-undone=${this.onNotDecided}
        @inbox-notice-dismiss=${(event: CustomEvent<NoticeDismissDetail>) => {
          event.stopPropagation();
          void this.dismiss(event.detail);
        }}
      >
        ${repeat(
          routed || settled ? (this.pending ?? this.rows) : [],
          (row, i) =>
            'id' in row ? row.id : 'line' in row ? `settled:${row.line.id}` : i,
          (row) => {
            if ('line' in row)
              return html`<article
                class="settled"
                data-settled=${row.line.id}
                tabindex="-1"
              >
                <span role="status">${row.line.text}</span>
                ${
                  row.line.href
                    ? html`<a href=${row.line.href}
                        >${row.line.linkLabel ?? 'Open case'}</a
                      >`
                    : nothing
                }${
                  row.line.undo
                    ? html`<button
                        class="link"
                        type="button"
                        @click=${() => void this.takeBack(row.line)}
                      >
                        Undo
                      </button>`
                    : nothing
                }
              </article>`;
            if (!('id' in row))
              return html`<article
                class="stale"
                inert
                aria-hidden="true"
                style="box-sizing:border-box;height:${row.height}px"
              >
                Item updated
              </article>`;
            // The same notice, buttons and words as the Inbox: whatever can
            // be fixed there can be fixed here.
            const notice =
              !REQUEST_KINDS.has(row.kind) &&
              row.kind !== 'discoveries' &&
              !isWorkerRow(row);
            const own = this.controls(row);
            const title = html`<p class="title" slot="title">
              <strong>${requestTitle(row)}</strong
              >${row.kind === 'approvals' && timeLeft(row.deadline) ? nothing : this.when(row)}${notice ? nothing : own}
            </p>`;
            return html`<article
              class=${this.shape(row)}
              data-id=${row.id}
              tabindex="-1"
              aria-label=${row.title}
            >
              ${
                notice
                  ? html`<inbox-notice
                      compact
                      .row=${row}
                      .permissions=${currentConsoleSession()?.permissions}
                      >${title}${own === nothing ? nothing : html`<span class="mine" slot="own">${own}</span>`}</inbox-notice
                    >`
                  : row.kind === 'approvals' && hasMoreMenu(row)
                    ? this.body(row, title)
                    : html`${title}
                        <div ?inert=${this.dismissing.has(row.id)}>
                          ${this.body(row)}
                        </div>`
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
      ${this.renderReceipt()} ${this.renderTrouble()}`;
    // Changes the person has not asked to see yet take no new line: the
    // header keeps its height and the kept place its own.
    const moreLabel =
      this.fits !== undefined && this.beyond
        ? `Show ${this.beyond} more`
        : 'Show in full';
    // Short in the header, which a narrow phone fills with the count.
    const moreInHeader = this.moreInHeader && moreLabel !== 'Show in full';
    const header = html`${
      latest
        ? html`<span class="count held" role="status"
              >${
                this.held
                  ? this.heldLabel
                  : newPolicy && !this.unseen && reviews?.first
                    ? policyReviewLabel(reviews)
                    : 'Updated'
              }</span
            >
            <button class="link latest" type="button" @click=${this.reveal}>
              Show latest
            </button>`
        : html`<span class="count"
            >${label}${this.hiddenSeen ? html` · ${this.allHidden() && !this.policies.visible ? 'all' : this.hiddenSeen} hidden<span class="where"> from Home</span>` : nothing}</span
          >`
    }
    ${
      kept &&
      this.overflowing &&
      (this.fits === undefined || this.moreInHeader) &&
      !latest
        ? html`<button
            class="link full"
            type="button"
            aria-label=${moreLabel}
            @click=${this.reveal}
          >
            ${moreInHeader ? `${this.beyond} more` : moreLabel}
          </button>`
        : nothing
    }
    ${
      this.hiddenSeen && !latest && !(kept && this.overflowing)
        ? html`<button
            class="link show"
            type="button"
            @click=${this.showHidden}
          >
            Show hidden
          </button>`
        : nothing
    }`;
    return html`<section
      aria-labelledby="needs-you"
      class=${kept ? 'kept' : nothing}
      style=${kept ? `height:${this.place}px` : nothing}
    >
      <header class=${this.onlyNotices ? 'notices' : nothing}>
        <span class="dot" aria-hidden="true"></span>
        <h2 id="needs-you">${this.onlyNotices ? 'Problems' : 'Needs you'}</h2>
        ${header}
        <a href="/console/inbox">Open Inbox</a>
      </header>
      ${
        kept
          ? html`<div
                class=${this.fits === undefined ? 'kept-body' : 'kept-body whole'}
                style=${this.fits === undefined ? nothing : `height:${this.fits}px`}
                role="region"
                aria-label="Items that need you"
                tabindex=${this.overflowing && this.fits === undefined ? '0' : nothing}
                @scroll=${this.checkOverflow}
              >
                ${body}
              </div>
              ${
                this.fits !== undefined && this.moreInHeader
                  ? nothing
                  : this.fits !== undefined
                    ? html`<button
                        class="link full more"
                        type="button"
                        @click=${this.reveal}
                      >
                        ${moreLabel}
                      </button>`
                    : this.overflowing
                      ? html`<sl-icon
                          class="scroll-cue"
                          library="system"
                          name="chevron-down"
                          aria-hidden="true"
                        ></sl-icon>`
                      : nothing
              }`
          : body
      }
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-needs-you': InboxNeedsYou;
  }
}
