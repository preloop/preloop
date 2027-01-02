import { notificationReceipts } from '../../components/notification-receipts';
import { pageFrameStyles } from '../../styles/page-frame';
import { disclose, motionSettled } from '../../console-motion';
import '../../components/browser-alerts';
import '../../components/personal-notices';
import '../../components/pin-view';
import { inboxPin } from '../../console-pins';
import {
  InboxPolicyReview,
  policyReviewStyles,
} from '../../components/inbox-policy-review';
import { proposalPrefix } from '../../components/rule-proposal-summary';
import {
  policyReviews,
  type ProposalMatches,
} from '../../components/policy-proposals';
import '../../components/access-request-dialog';
import type { AccessLaunch } from '../../components/access-request-dialog';
import {
  css,
  html,
  LitElement,
  nothing,
  render as renderPart,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { keyed } from 'lit/directives/keyed.js';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import {
  dismissAttentionItem,
  getUserProfile,
  restoreAttentionItem,
} from '../../api';
import { readLinkedFinding, type LinkedFinding } from '../../mcp-findings-api';
import { LOCATION_CHANGED } from '../../router';
import { legacyConsolePath } from '../../console-route-aliases';
import { confirmDialog } from '../../components/confirm-dialog';
import '../../components/inbox-access';
import '../../components/permission-denied';
import '../../components/inbox-notice';
import '../../components/price-gap-dismissed';
import type { NoticeDismissDetail } from '../../components/inbox-notice';
import '../../components/inbox-summary';
import { resetInboxStats } from '../../components/inbox-summary';
import '../../components/spend-outlier-settings-dialog.ts';
import { isTypingTarget } from '../../components/list-selection';
import '../../components/inbox-decision';
import '../../components/inbox-dismiss';
import {
  heldUntil,
  holdApproval,
  isHeld,
  onHeld,
  undoHeld,
} from '../../approval-hold';
import '../../components/hold-countdown';
import { DecisionKeys } from '../../utils/decision-keys';
import { ignoreHeldKeys, typingRun } from '../../utils/deliberate-press';
import '../../components/inbox-earlier';
import {
  dismissConsequence,
  dismissInboxItems,
  dismissSummary,
  isRequestRow,
} from '../../console-inbox-dismiss';
import { heldCallNews } from '../../utils/approvals';
import { argumentSummary } from '../../utils/argument-summary';
import { visibleLine } from '../../utils/visible-text';
import {
  decidedBy,
  decidedLine,
  decisionAbout,
  GONE,
  outcomeOf,
  lineAfterNews,
  decidedState,
  decidedTitle,
  decisionChip,
  reportRefusal,
  requestLine,
  requestTitle,
  timeLeft,
  type ApprovalEvidence,
  type DecidedLine,
  type InboxDecidedDetail,
  type InboxDecision,
} from '../../components/inbox-decision';
import { extensionReviewHref } from '../../components/inbox-discovery';
import '../../components/extension-change';
import '../../components/inbox-extension-step';
import '../../components/inbox-risk-checks';
import type { InboxRiskChecks } from '../../components/inbox-risk-checks';
import {
  checkOf,
  needsLook,
  opensFirst,
  riskLine,
} from '../../utils/extension-risk';
import type {
  ExtensionStepDetail,
  InboxExtensionStep,
} from '../../components/inbox-extension-step';
import { decideExtensions, holdExtensions } from '../../extension-step-api';
import {
  evidenceOf,
  groupTitle as alikeTitle,
  happened,
  mayDecideExtensions,
  nameOf,
  stepOf,
  unreadPart,
} from '../../utils/extension-step';
import { isWorkerRow } from '../../components/inbox-worker';
import {
  planOf,
  planSummary,
  receiptLine,
  receiptOf,
} from '../../utils/continuation';
import { skeletonStroke } from '../../components/console-route-skeleton';
import {
  DECISION_KINDS,
  decisionSentence,
  hasDecisionFacts,
  INBOX_CHANGED_EVENT,
  INBOX_KINDS,
  INBOX_RANGES,
  INBOX_STATUSES,
  inboxFilters,
  inboxCountKey,
  inboxOrigins,
  type InboxReturn,
  pendingDecision,
  inboxHref,
  matchedCount,
  readDismissed,
  cachedInboxCounts,
  readInboxCounts,
  renewInboxCounts,
  readInboxPage,
  refreshInboxCount,
  type DismissedRow,
  type InboxCounts,
  type InboxFilters,
  type InboxKind,
  type InboxRange,
  type InboxGroup,
  type InboxRow,
  groupCount,
  groupOf,
  groupOfItem,
  inboxAsides,
  problemsText,
} from '../../console-inbox-item';
import {
  bulkChoices,
  bulkGroups,
  bulkKind,
  bulkName,
  letterKeysOn,
  markNewSinceLastVisit,
  runBulk,
  saveLetterKeys,
  selectable,
  selectedByAll,
  type BulkChoice,
  type BulkOutcome,
} from '../../console-inbox-bulk';
import {
  CONSOLE_PAGE_SIZE,
  ConsolePager,
  primePage,
  type CursorSource,
} from '../../console-paging';
import { ConsoleReadCache, type ConsoleQuery } from '../../console-read-cache';
import { pageTitle } from '../../utils/page-title';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import type SlSwitch from '@shoelace-style/shoelace/dist/components/switch/switch.js';
import type SlSelect from '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import {
  currentConsoleSession,
  type ConsoleSession,
} from '../../console-session';
import { enterConsolePage } from '../../console-transition';
import { hasPermission, type UserPermissions } from '../../permissions';
import { onLiveReturn } from '../../utils/live-return';
import { ActivityRefresh } from '../../utils/activity-refresh';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import { formatLocalDateTime, formatRelativeTime } from '../../utils/date';
import { dismissBody, dismissedText } from '../../utils/inbox-wording';
import { Router } from '../../router';
import { randomUuid } from '../../utils/random-uuid';

/** Icons the mock uses per kind, from the product's icon set. */
const KIND_ICON: Record<InboxKind, string> = {
  approvals: 'shield',
  questions: 'chat-left-text',
  access: 'key',
  steps: 'list-check',
  discoveries: 'eye',
  failures: 'exclamation-triangle',
  limits: 'speedometer2',
  assignments: 'arrow-right-circle',
};

/** Pages one Review next press may read while looking for a reviewable row. */
const REVIEW_SCAN_PAGES = 2;

const LIVE_TOPICS = [
  'approvals',
  'managed_agents',
  'flow_executions',
  'budget_health',
  'runtime_sessions',
];

/** Sessions report every step. Only these can add or remove a worker row. */
const WORKER_EVENTS = new Set([
  'runtime_session_supervision_changed',
  'runtime_session_outcome_declared',
  'runtime_session_question_answered',
]);

function inboxKey(filters: InboxFilters): ConsoleQuery {
  return {
    resource: 'console.inbox',
    filters: {
      state: filters.state,
      kind: filters.kind ?? '',
      q: filters.q,
      status: filters.status ?? '',
      tool: filters.tool ?? '',
      routed: filters.others ? 'others' : filters.routed ? 'me' : '',
      group: filters.kind ? '' : (filters.group ?? ''),
    },
    range: filters.range,
    sort: filters.state === 'decided' ? 'decided_at.desc' : 'urgency',
  };
}

/** Read the first page of the waiting Inbox ahead of a likely visit. */
export async function warmInbox({ cache }: ConsoleSession): Promise<void> {
  const filters = inboxFilters('/console/inbox', '');
  await primePage(cache, inboxKey(filters), rowSource(filters, cache));
}

function rowSource(
  filters: InboxFilters,
  cache: ConsoleReadCache
): CursorSource<InboxRow> {
  return {
    async page(cursor, limit, signal) {
      const page = await readInboxPage(filters, cursor, limit, signal);
      return { items: page.items, nextCursor: page.next_cursor };
    },
    async count(signal) {
      const counts = await readInboxCounts(filters, signal, cache);
      const matched = matchedCount(counts, filters);
      return { matched, total: matched };
    },
  };
}

/** What became of a row, in the place it had. */
interface ResultLine extends Omit<DecidedLine, 'href'> {
  href?: string;
  undo?: () => Promise<void>;
  after: string | null;
  group: string;
}

/** The advisory rows somebody hid. None of them offers a decision. */
const DISMISSED = { resource: 'console.inbox.dismissed' } as const;
const DECISION_GROUP = 'Needs your decision';
/** The server ranks a limit that already stops work above other notices. */
const STOPPING_PRIORITY = 2;

/** Requests share one group; notices are grouped by what they are about. */
function groupTitle(row: InboxRow): string {
  if ((row.evidence as { own?: boolean }).own) return 'Waiting on others';
  if (row.evidence.for_others === true) return 'For other people';
  if (DECISION_KINDS.has(row.kind)) return DECISION_GROUP;
  if (row.kind === 'limits' && row.priority <= STOPPING_PRIORITY)
    return 'Limits stopping work';
  if (row.kind === 'failures')
    return row.evidence.setup === true ? 'Setup' : 'Failures';
  return INBOX_KINDS.find(([kind]) => kind === row.kind)?.[1] ?? 'Notices';
}

/** A row Review next stops at: something waits for this person's answer. */
function needsReview(row: InboxRow): boolean {
  return (
    row.eligible &&
    !isHeld(row.id) &&
    (DECISION_KINDS.has(row.kind) || row.kind === 'discoveries')
  );
}

/** What the confirmed decision does, for calls and for extensions. */
function consequence(
  approve: boolean,
  calls: number,
  extensions: number
): string {
  if (!approve)
    return [
      calls && 'These calls will not run.',
      extensions &&
        `${calls ? 'The' : 'These'} versions are denied. Where your settings are enforced, they stop working.`,
    ]
      .filter(Boolean)
      .join(' ');
  return [
    'You can undo for a few seconds after you confirm.',
    calls && 'Then each call may run once.',
    extensions &&
      'Only the exact versions listed here are approved. A later change asks again.',
  ]
    .filter(Boolean)
    .join(' ');
}

/** Extensions by what they have in common, then what differs, one by one. */
function extensionReview(rows: readonly InboxRow[]): unknown {
  const groups = new Map<string, InboxRow[]>();
  for (const row of rows) {
    const key = evidenceOf(row).group?.key ?? row.id;
    groups.set(key, [...(groups.get(key) ?? []), row]);
  }
  const alone = [...groups.values()].filter((g) => g.length === 1).flat();
  const line = (row: InboxRow): unknown => {
    const { text } = happened(row);
    return html`<details
      data-item
      @toggle=${(event: Event) => {
        const details = event.currentTarget as HTMLDetailsElement;
        const change = details.querySelector('extension-change');
        // Reading the text is recorded, so it is read only when asked for.
        if (change && details.open) change.row = row;
      }}
    >
      <summary>
        ${row.title}<small
          >${riskWords(row)}${row.detail}${text ? ` · ${text}` : ''}</small
        >
      </summary>
      <extension-change></extension-change>
    </details>`;
  };
  return html`${[...groups.values()]
    .filter((g) => g.length > 1)
    .map(
      (g) =>
        html`<section>
          <h3>
            ${g.length.toLocaleString()} ·
            ${alikeTitle(evidenceOf(g[0]).group!)}
          </h3>
          ${g.map(line)}
        </section>`
    )}${
    alone.length
      ? html`<section>
          <h3>
            ${groups.size > alone.length ? 'Others' : 'Skills and extensions'}
          </h3>
          ${alone.map(line)}
        </section>`
      : nothing
  }`;
}

/** What a bulk decision is about: what stands out first, alike calls together. */
function bulkReview(rows: readonly InboxRow[]): unknown {
  return html`${callReview(rows.filter((row) => row.kind !== 'discoveries'))}${extensionReview(rows.filter((row) => row.kind === 'discoveries'))}`;
}

function callReview(rows: readonly InboxRow[]): unknown {
  const groups = bulkGroups(rows);
  const facts = (row: InboxRow): unknown =>
    html`<inbox-decision reviewOnly .row=${row}></inbox-decision>`;
  return groups.map(({ rows: calls, same, differ, review }) => {
    const count = calls.length;
    if (count === 1)
      return html`<section>
        <h3>${decisionAbout(calls[0])}</h3>
        ${review ? html`<p data-read-first>Read this one first.</p>` : nothing}
        ${facts(calls[0])}
      </section>`;
    const { line } = argumentSummary(same);
    return html`<section>
      <h3>
        ${count.toLocaleString()} ×
        ${bulkName(calls[0])}${line ? ` · ${line}` : ''}
      </h3>
      ${review ? html`<p data-read-first>Read these first.</p>` : nothing}
      <p>
        ${differ.length ? `Only ${differ.map(visibleLine).join(' and ')} ${differ.length === 1 ? 'differs' : 'differ'}.` : 'The calls are the same.'}
      </p>
      <details>
        <summary>Show all ${count.toLocaleString()}</summary>
        ${calls.map(
          (row) =>
            html`<h4>${decisionAbout(row)}</h4>
              ${facts(row)}`
        )}
      </details>
    </section>`;
  });
}

/** After A opened a request, a second A sooner than this is not an answer. */
const KEY_REVIEW_MS = 600;

/** A held call this person may decide now. Questions need an answer instead. */
function canDecideByKey(row: InboxRow): boolean {
  return (
    row.kind === 'approvals' &&
    row.eligible &&
    row.state === 'waiting' &&
    !(row.evidence as { own?: boolean }).own &&
    hasDecisionFacts(row)
  );
}

/** What the risk check says, first in the second line. */
function riskWords(row: InboxRow): unknown {
  const line = row.state === 'waiting' ? riskLine(row) : undefined;
  if (!line) return nothing;
  return line.verdict
    ? html`<span class="risk" data-tone=${line.tone}>${line.verdict}</span
        >${line.text.slice(line.verdict.length).replace(/^:/, '')} · `
    : html`${line.text} · `;
}

/** The second line: for a request, what its title leaves out. */
function rowDetail(row: InboxRow): string {
  if (row.state === 'decided' && row.evidence.agent) return decidedLine(row);
  if (row.state === 'decided' && isWorkerRow(row)) {
    // An answered worker question: where the answer went, then what it did.
    const receipt = receiptOf(row.evidence.continuation);
    if (receipt)
      return [requestLine(row), receiptLine(receipt)]
        .filter(Boolean)
        .join(' · ');
  }
  if (row.state === 'waiting' && isWorkerRow(row)) {
    // What an answer does, before the row is opened.
    const plan = planOf(row);
    const next = plan ? planSummary(plan, 'answer') : '';
    if (next) return [next, requestLine(row)].filter(Boolean).join(' · ');
  }
  if (
    row.kind === 'discoveries' &&
    stepOf(row) === 'confirm' &&
    !['partial', 'own'].includes(riskLine(row)?.tone ?? '')
  )
    return `${row.detail} · ${evidenceOf(row).text?.state === 'none' ? 'Cannot be read or checked here' : 'Partly readable here'}`;
  return row.kind === 'approvals' || row.kind === 'questions'
    ? requestLine(row)
    : row.detail;
}

/** The right-hand fact of a closed row: deadline, age or decision. */
function rowMeta(row: InboxRow): unknown {
  if (row.state === 'decided') {
    const { status = '', comment } = row.evidence as {
      status?: string;
      comment?: string | null;
    };
    const asked = row.evidence as { server_request?: boolean; state?: string };
    if (asked.server_request)
      return asked.state === 'connected'
        ? html`<sl-badge class="chip" variant="success" pill
            >Connected</sl-badge
          >`
        : html`<sl-badge class="chip" variant="neutral" pill
            >Declined</sl-badge
          >`;
    const question = row.kind === 'questions';
    const at = row.decided_at;
    const answer = question && status === 'approved' ? comment?.trim() : '';
    return html`${
      answer
        ? html`<span class="answer" title=${answer}
            >${answer.length > 40 ? answer.slice(0, 39) + '…' : answer}</span
          >`
        : nothing
    }${decisionChip(decidedState(String(status), row.evidence), question, row.evidence, row.evidence.did_not_run === true, row.evidence.awaiting_poll === true)}${
      at
        ? html`<time
            class="when"
            datetime=${at}
            title=${formatLocalDateTime(at)}
            >${formatRelativeTime(at)}</time
          >`
        : nothing
    }`;
  }
  if ((row.evidence as { own?: boolean }).own)
    return html`<sl-badge class="chip" variant="neutral" pill
      >Waiting on others</sl-badge
    >`;
  // The opened row names who decides it. All of them wait for others.
  if (row.evidence.for_others === true) return nothing;
  const left = timeLeft(row.deadline);
  // The second line of a request says it already.
  if (left && row.kind !== 'approvals' && row.kind !== 'questions')
    return html`<span class="when">${left}</span>`;
  if (row.kind === 'discoveries') {
    const { at, text, title } = happened(row);
    return at
      ? html`<time class="when" datetime=${at} title=${title}>${text}</time>`
      : nothing;
  }
  // A failure group is as fresh as its newest failure.
  const newest = (row.evidence as { newest_at?: string }).newest_at;
  const at = newest ?? row.latest_at ?? row.requested_at;
  return at
    ? html`<time class="when" datetime=${at} title=${formatLocalDateTime(at)}
        >${formatRelativeTime(at)}</time
      >`
    : nothing;
}

/**
 * Inbox: the routed queue with Waiting and Decided.
 *
 * Same authorization, order, counts and decision state as Needs you on Home
 * and the navigation badge, all from `GET /console/inbox`. The first page
 * paints from the scoped cache and refreshes; rows page by 50 with counts
 * from their own read.
 */
/** How many closed requests a list holds, by the outcome it is filtered to. */
function closedText(count: number, status?: string): string {
  const words: Record<string, string> = {
    approved: 'approved',
    declined: 'denied',
    expired: 'not answered',
    cancelled: 'dismissed or cancelled',
  };
  const word = words[status ?? ''] ?? 'closed';
  return count
    ? `${count.toLocaleString()} ${word} in this range.`
    : `Nothing ${word} in this range.`;
}

@customElement('inbox-view')
export class InboxView extends LitElement {
  /** Tests and the frame may pass a location; otherwise window.location. */
  @property({ attribute: false }) location?: {
    pathname: string;
    search: string;
  };

  @state() private filters: InboxFilters = inboxFilters('/console/inbox', '');
  @state() private proposalId: string | null = null;
  @state() private counts?: InboxCounts;
  @state() private filtersOpen = false;
  @state() private countFailed = false;
  @state() private expanded = new Set<string>();
  @state() private dismissed: DismissedRow[] = [];
  @state() private accessLaunch?: AccessLaunch;
  @state() private windowStart = 0;
  /** Review next cursor: the row it last showed, and whether it ran out. */
  @state() private reviewAt?: string;
  @state() private reviewEnd = false;
  private reviewedPolicy?: string;
  private policies = new InboxPolicyReview(this, () =>
    this.showPolicyReviews &&
    !this.filters.q &&
    !this.filters.kind &&
    !this.filters.others &&
    this.proposalId === null &&
    !this.lastLinked &&
    this.canReviewPolicies
      ? this.cache
      : undefined
  );
  /** A visible status that is not the end: a failed or fruitless scan. */
  @state() private reviewShown = false;
  private reviewBusy = false;
  /** A press is reading more pages: the visible and spoken busy cue. */
  @state() private reviewLoading = false;
  /**
   * Ids that followed the row last shown, and its position, so the next
   * press continues from the same place after a decided row leaves the list.
   */
  private reviewFollow: string[] = [];
  private reviewPos = -1;
  private reviewToken = 0;
  /** The header is pinned to the top while the list scrolls under it. */
  @state() private stuck = false;
  private headerHeight = 0;
  @state() private reviewSaid = '';
  @state() private notice = '';
  @state() private linkedFinding?: LinkedFinding;
  @state() private findingId?: string;
  private findingRead?: AbortController;
  @state() private tick = 0;
  /** Rows picked for a bulk decision, by id; kept across a partial failure. */
  @state() private selected = new Map<string, InboxRow>();
  private confirmation?: AbortController;
  /** Extensions whose decision is on its way, and why the last one failed. */
  @state() private deciding = new Set<string>();
  @state() private problems = new Map<string, string>();
  @state() private bulkBusy = false;
  @state() private bulkResult = '';
  /** Waiting rows that arrived since the last visit: one dot each, once. */
  @state() private fresh = new Set<string>();
  @state() private spendAlerts = false;
  @state() private permissions: UserPermissions = undefined;
  /**
   * A read was refused (lost access or a changed scope) and the scope's
   * cache ended. Nothing more will load into it, so the page says so
   * instead of showing placeholders that never fill.
   */
  @state() private accessEnded = false;

  /** How Check again reloads when no newer session exists. Tests replace it. */
  static reloadPage = (): void => window.location.reload();

  private pager?: ConsolePager<InboxRow>;
  private cache?: ConsoleReadCache;
  private ownCache = false;
  private cleanup: Array<() => void> = [];
  private countAbort?: AbortController;
  private readonly activity = new ActivityRefresh(() => void this.revalidate());
  private searchTimer?: number;
  private openedFor = '';
  private lastLinked: string | null = null;
  private transitioned = false;
  private markedFresh = false;
  private returning = false;
  private returnTarget?: InboxReturn;
  private returnAbort?: AbortController;
  private dismissedRead?: AbortController;
  private frame = 0;
  private observer = new ResizeObserver(() => this.scheduleWindow());
  private scroller?: HTMLElement;
  private shellRoot?: ShadowRoot;

  private scrolled = false;
  private onScroll = (): void => {
    this.scrolled = true;
    this.scheduleWindow();
  };

  /** Continue a scroll without shifting its anchor or replacing a focused form. */
  private async extendWindow(
    pager: ConsolePager<InboxRow>,
    first: number
  ): Promise<void> {
    if (pager.loading || pager.pageFailed || !pager.ready) return;
    const start = this.windowStart;
    const end = start + 2 * CONSOLE_PAGE_SIZE;
    if (pager.rows.length <= end && pager.hasMore) await pager.loadMore();
    if (
      this.pager !== pager ||
      this.windowStart !== start ||
      pager.rows.length <= end ||
      first < CONSOLE_PAGE_SIZE
    )
      return;
    const active = this.shadowRoot?.activeElement?.closest('article');
    const leaving = pager.rows.slice(start, start + CONSOLE_PAGE_SIZE);
    if (
      leaving.some(
        (row) => this.sending.has(row.id) || row.id === active?.dataset.id
      )
    )
      return;
    const anchor = this.renderRoot.querySelector<HTMLElement>(
      `article[data-id="${CSS.escape(pager.rows[start + first]?.id ?? '')}"]`
    );
    if (!anchor) return;
    const top = anchor.getBoundingClientRect().top;
    this.windowStart += CONSOLE_PAGE_SIZE;
    await this.updateComplete;
    if (anchor.isConnected)
      (this.scroller ?? window).scrollBy(
        0,
        anchor.getBoundingClientRect().top - top
      );
  }

  /** On a cold route the parent may slot this view after connectedCallback. */
  private bindViewport(): void {
    // Listen on the root so replacing a slot with an equally sized one
    // also rebinds the list, even when neither box changes dimensions.
    const shell = this.parentElement?.shadowRoot;
    if (shell && !this.shellRoot) {
      this.shellRoot = shell;
      shell.addEventListener('slotchange', this.scheduleWindow);
    }
    const port =
      this.assignedSlot?.closest<HTMLElement>('.main-content') ?? undefined;
    if (port === this.scroller) return;
    this.releaseScroller();
    (this.scroller ?? window).removeEventListener('scroll', this.onScroll);
    if (this.scroller) this.observer.unobserve(this.scroller);
    this.scroller = port;
    if (port) this.observer.observe(port);
    (port ?? window).addEventListener('scroll', this.onScroll, {
      passive: true,
    });
  }

  /**
   * Keep what scrolls into view (a revealed row, a control reached by Tab)
   * clear of the pinned header, and draw its edge only once rows pass
   * under it.
   */
  private syncHeader(): void {
    const header = this.renderRoot.querySelector<HTMLElement>('header');
    const port = this.scroller;
    if (!header || !port) return;
    const height = Math.ceil(header.getBoundingClientRect().height);
    if (height !== this.headerHeight) {
      this.headerHeight = height;
      port.style.scrollPaddingTop = `${height}px`;
    }
    const top = `${-(parseFloat(getComputedStyle(port).paddingTop) || 0)}px`;
    if (header.style.getPropertyValue('--inbox-header-top') !== top)
      header.style.setProperty('--inbox-header-top', top);
    const stuck =
      port.scrollTop > 0 &&
      header.getBoundingClientRect().top - port.getBoundingClientRect().top < 1;
    if (stuck !== this.stuck) this.stuck = stuck;
  }

  private releaseScroller(): void {
    if (this.headerHeight)
      this.scroller?.style.removeProperty('scroll-padding-top');
    this.headerHeight = 0;
  }

  private scheduleWindow = (): void => {
    if (this.frame || !this.isConnected) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      this.bindViewport();
      this.syncHeader();
      const list = this.renderRoot.querySelector<HTMLElement>('.list');
      if (!list || !this.pager) return;
      const viewport = this.scroller?.getBoundingClientRect();
      if (!this.scrolled) return;
      const bottom = viewport?.bottom ?? window.innerHeight;
      const top = viewport?.top ?? 0;
      // The DOM is already bounded to two pages. Measure actual layout, including
      // everything between articles, only to decide when to fetch another page.
      const articles = [...list.querySelectorAll('article[data-id]')];
      const first = articles.findIndex(
        (article) => article.getBoundingClientRect().bottom > top
      );
      if (
        first > 0 &&
        articles[Math.max(0, articles.length - 4)].getBoundingClientRect()
          .top <= bottom
      )
        void this.extendWindow(this.pager, first);
      this.scrolled = false;
    });
  };

  protected updated(): void {
    this.scheduleWindow();
  }

  static styles = [
    unsafeCSS(consoleStyles),
    policyReviewStyles,
    reducedMotionStyles,
    css`
      .delivery {
        margin-block: var(--sl-spacing-medium);
        font-size: var(--console-text-meta, 13px);
      }
      .delivery strong {
        color: var(--sl-color-warning-600);
      }

      :host {
        display: block;
      }
      .page {
        padding: 0 0 var(--sl-spacing-3x-large);
      }
      /* Title and count on the left, actions on the right. The header stays
         at the top of the page while the list scrolls under it, so Review
         next is in reach however far a press has moved down the list. */
      header.page-head.page-head.page-head {
        position: sticky;
        /* The page scroller pins sticky boxes inside its top padding; the
           view sets this to minus that padding so the header meets the
           top edge and nothing shows above it. */
        top: var(--inbox-header-top, 0);
        z-index: 2;
        margin-top: calc(-1 * var(--sl-spacing-x-small));
        padding-top: var(--sl-spacing-x-small);
        padding-bottom: 12px;
        background: var(--console-page);
      }
      /* The tabs are outside the sticky block here, so they carry the gap
         the frame puts under it on the other pages. */
      .page-tabs.page-tabs.page-tabs {
        margin: 0 0 16px;
      }
      /* Leave room for counts when a queue empties or refreshes. */
      .tabs.page-tabs a:nth-child(-n + 3) {
        min-width: 13ch;
      }
      .tabs.page-tabs a:nth-child(2) {
        min-width: 17ch;
      }
      @media (max-width: 600px) {
        .tabs.page-tabs.page-tabs {
          display: grid;
          grid-template-columns: 25fr 30fr 25fr 20fr;
          gap: 0;
        }
        .tabs.page-tabs.page-tabs a {
          min-width: 0;
          justify-content: center;
          text-align: center;
          font-size: var(--console-text-meta);
          line-height: 18px;
          white-space: normal;
        }
      }
      /* At 400% zoom, or on a phone held sideways, the bar would hide the
         title of the request below it. */
      @media (max-height: 500px) {
        header.page-head.page-head.page-head {
          position: static;
        }
      }
      @media (max-width: 767px) {
        .page-tabs.page-tabs.page-tabs {
          margin-bottom: 12px;
        }
        /* The title may scroll off. The action row stays in reach. */
        header.page-head.page-head.page-head {
          top: calc(var(--inbox-header-top, 0px) - 60px);
          padding-bottom: var(--sl-spacing-x-small);
        }
      }
      /* Extensions that belong together: one line, one step for all. */
      .alike {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        padding: var(--sl-spacing-small) 0 var(--sl-spacing-x-small);
        border-top: 1px solid var(--console-hairline);
      }
      .group + .alike {
        border-top: 0;
        padding-top: 0;
      }
      .alike h3 {
        margin: 0;
        font-size: var(--console-text-body);
        font-weight: 600;
        overflow-wrap: anywhere;
      }
      .alike small {
        font-size: var(--console-text-meta);
        font-weight: 400;
        color: var(--console-meta-color);
      }
      .body inbox-extension-step {
        margin-top: var(--sl-spacing-small);
      }
      .group {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        justify-content: space-between;
        gap: var(--sl-spacing-x-small);
        margin: 0;
        padding: var(--sl-spacing-large) 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        font-weight: 600;
        color: var(--console-meta-color);
      }
      .group h2 {
        margin: 0;
        font: inherit;
      }
      .group .keys {
        margin-inline: auto var(--sl-spacing-small);
        font-weight: 400;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0 var(--sl-spacing-small);
      }
      .group .keys sl-switch::part(base) {
        min-height: var(--hit);
        align-items: center;
      }
      .group .keys sl-switch::part(label) {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .link-button {
        border: 0;
        background: none;
        padding: 0;
        font: inherit;
        font-weight: 400;
        color: var(--console-link-color);
        cursor: pointer;
      }
      .bulk.quiet {
        justify-content: flex-end;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .group .keys > span {
          display: none;
        }
      }
      /* A phone has no keys to turn off. A zoomed desktop still does. */
      @media (max-width: 767px) and (pointer: coarse) {
        .group .keys {
          display: none;
        }
      }
      header.stuck {
        box-shadow: 0 1px 0 var(--console-hairline);
      }
      /* A heading focused on arrival is a reading position, not a control. */
      h1[tabindex]:focus,
      h1[tabindex]:focus-visible {
        outline: none;
        box-shadow: none;
      }
      @media (prefers-reduced-motion: reduce) {
        /* The words carry the busy state; the spinner would keep turning. */
        .review-shown sl-spinner {
          display: none;
        }
      }
      .review-shown sl-spinner {
        font-size: var(--console-text-meta);
        --track-width: 2px;
        vertical-align: -0.125em;
        margin-inline-end: var(--sl-spacing-x-small);
      }
      .header-actions a {
        display: inline-flex;
        align-items: center;
        min-height: var(--page-control);
        color: var(--console-link-color);
        font-size: var(--console-text-meta);
      }
      .header-actions sl-dropdown {
        display: none;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .finding sl-button::part(base) {
          min-height: 44px;
        }
      }
      .filters {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        margin: var(--sl-spacing-medium) 0;
      }
      .filter-toggle {
        display: none;
      }
      .choices {
        display: contents;
      }
      .filters sl-select {
        inline-size: 9rem;
        min-inline-size: 0;
      }
      .filters sl-select[aria-label='Range'] {
        inline-size: 7.5rem;
      }
      .filters sl-select[aria-label='Kind'],
      .filters sl-select[aria-label='Tool'] {
        inline-size: 12rem;
      }
      sl-option {
        overflow-wrap: anywhere;
      }
      .filters input[type='search'] {
        flex: 1 1 12rem;
        min-width: 0;
      }
      /* Personal views revalidate on entry. Keep the space for Pin and
         Unpin without making either action available before that check. */
      .pin-slot {
        display: flex;
        flex: 0 0 7rem;
        min-height: 2rem;
      }
      @media (min-width: 768px) {
        .filters:has(.pin-slot) input[type='search'] {
          flex-basis: 10rem;
        }
      }
      .filters input {
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: 6px 10px;
        min-height: 34px;
        box-sizing: border-box;
      }
      .count {
        min-height: 1.5em;
        min-inline-size: 13ch;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        white-space: nowrap;
      }
      .finding {
        margin-top: var(--sl-spacing-medium);
        padding: var(--sl-spacing-medium);
        border-radius: var(--sl-border-radius-large);
        background: var(--console-surface);
        font-size: var(--console-text-body);
      }
      .finding h2 {
        font-size: var(--console-text-card-title);
        margin: 0 0 var(--sl-spacing-small);
      }
      .finding [role='status'] {
        color: var(--console-meta-color);
      }
      .list {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-large);
      }
      .answer {
        margin-inline-end: var(--sl-spacing-x-small);
      }
      .decided-line span {
        min-width: 0;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .decided-line a,
      .decided-line sl-button {
        flex: none;
      }
      .decided-line {
        display: flex;
        align-items: center;
        gap: 0 var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) 0;
        border-top: 1px solid var(--console-hairline);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      article + article {
        border-top: 1px solid var(--console-hairline);
      }
      .row {
        display: grid;
        grid-template-columns: 20px minmax(0, 1fr) auto;
        gap: var(--sl-spacing-small);
        align-items: center;
        margin-inline-start: calc(-1 * var(--row-inset));
        padding: var(--sl-spacing-small) var(--row-inset);
        border-radius: var(--sl-border-radius-medium);
        background: none;
        border: 0;
        color: inherit;
        font: inherit;
        text-align: left;
        cursor: pointer;
      }
      .line:hover {
        background: var(--console-hover-tint);
      }
      .row:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: -2px;
      }
      .review-said {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .title {
        font-size: var(--console-text-body);
        overflow-wrap: anywhere;
      }
      .chip + .when {
        margin-left: var(--sl-spacing-x-small);
      }
      .detail,
      .when {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .detail {
        overflow-wrap: anywhere;
      }
      .risk {
        display: inline-block;
        padding: 0 8px;
        border-radius: var(--sl-border-radius-pill);
        font-weight: 500;
      }
      .risk[data-tone='high'] {
        color: var(--sl-color-danger-800);
        background: color-mix(
          in srgb,
          var(--sl-color-danger-500) 16%,
          transparent
        );
      }
      .risk[data-tone='look'] {
        color: var(--sl-color-warning-800);
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 16%,
          transparent
        );
      }
      inbox-risk-checks {
        margin-top: var(--sl-spacing-x-small);
      }
      .chevron {
        flex: none;
        inline-size: 16px;
        cursor: pointer;
        transition: transform 120ms ease;
      }
      .row[aria-expanded='true'] ~ .chevron {
        transform: rotate(90deg);
      }
      /* Aligned with the title: icon plus gap, and the checkbox column
         when rows can be selected. */
      .body {
        --body-indent: calc(20px + var(--sl-spacing-small));
        padding: 0 0 var(--sl-spacing-medium) var(--body-indent);
      }
      .body.picking {
        --body-indent: calc(
          20px + var(--sl-spacing-x-small) + 20px + var(--sl-spacing-small)
        );
      }
      .advisory-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        align-items: center;
        margin-top: var(--sl-spacing-small);
      }
      a {
        color: var(--console-link-color);
      }
      .facts {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-body);
      }
      .more {
        gap: var(--sl-spacing-small);
        display: flex;
        justify-content: center;
        padding: var(--sl-spacing-medium) 0;
      }
      .empty {
        padding: var(--sl-spacing-2x-large) 0;
        text-align: center;
        color: var(--console-meta-color);
      }
      .loading-label {
        padding-block: var(--sl-spacing-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .state .stroke {
        max-inline-size: 19ch;
      }
      .skeleton-row .stroke:first-child {
        inline-size: min(41ch, 82%);
      }
      .skeleton-row .stroke:last-child {
        inline-size: min(26ch, 60%);
        height: 0.8em;
      }
      .finding .stroke,
      .skeleton-row .stroke,
      .state .stroke {
        display: block;
        height: 1em;
        background: var(--sl-color-neutral-100);
        border-radius: var(--sl-border-radius-medium);
      }
      .skeleton-row {
        display: grid;
        gap: 6px;
        padding: var(--sl-spacing-small) 0;
      }
      [role='alert'] {
        margin: var(--sl-spacing-small) 0;
        font-size: var(--console-text-meta);
      }
      details.dismissed {
        margin-top: var(--sl-spacing-large);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      details.dismissed li {
        padding: var(--sl-spacing-x-small) 0;
        list-style: none;
      }
      details.dismissed ul {
        padding: 0;
      }
      .line {
        /* The hover fill reaches past the text on both sides while the text
           stays aligned with the rest of the list. */
        --row-inset: var(--sl-spacing-small);
        margin-inline: calc(-1 * var(--row-inset));
        padding-inline: var(--row-inset);
        border-radius: var(--sl-border-radius-medium);
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      .line .row {
        flex: 1 1 auto;
        min-width: 0;
      }
      .line > inbox-decision,
      .line > inbox-extension-step,
      .line > .open-row {
        flex: none;
      }
      .line > inbox-decision {
        max-width: 50%;
      }
      .acts {
        display: flex;
        flex: none;
        flex-wrap: wrap;
        align-items: center;
        justify-content: flex-end;
        gap: var(--sl-spacing-2x-small);
        max-width: 60%;
      }
      .pick {
        flex: 0 0 20px;
        display: inline-flex;
        justify-content: center;
      }
      article.picked {
        background: var(--console-hover-tint);
      }
      .bulk {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        min-height: 34px;
      }
      .bulk .pick-all {
        display: inline-flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        cursor: pointer;
      }
      .bulk .hint {
        color: var(--console-meta-color);
      }
      .bulk-result {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-meta);
      }
      sl-button[variant='success']::part(base) {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 16%,
          transparent
        );
        border-color: transparent;
        color: var(--sl-color-success-800);
      }
      .dot {
        display: inline-block;
        inline-size: 8px;
        block-size: 8px;
        margin-inline-end: 6px;
        border-radius: 50%;
        background: var(--sl-color-primary-600);
        vertical-align: middle;
      }
      .sr-only {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip: rect(0 0 0 0);
        white-space: nowrap;
      }
      @media (max-width: 767px) {
        .page {
          padding: 0 0 var(--sl-spacing-x-large);
        }
        header {
          grid-template-columns: minmax(0, 1fr) repeat(2, auto);
          column-gap: var(--sl-spacing-x-small);
        }
        /* Below the title and the actions, the count line has the full
           width, so a status stays on one line instead of pushing the
           list down. */
        .state {
          grid-column: 1 / -1;
          grid-row: 2;
          min-inline-size: 0;
        }
        .header-actions > * {
          grid-row: 1;
        }
        .header-actions sl-dropdown {
          display: inline-block;
        }
        /* Three places and the history fill a phone; More has the routes. */
        .tabs .routes,
        .header-actions .approvals-link {
          display: none;
        }
        .header-actions sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
        nav.tabs {
          margin-top: var(--sl-spacing-small);
        }
        .filters {
          margin: var(--sl-spacing-small) 0;
          gap: var(--sl-spacing-x-small);
        }
        .filters input[type='search'] {
          flex-basis: 8rem;
        }
        .filter-toggle {
          display: inline-block;
        }
        .choices {
          display: none;
        }
        .choices.open {
          display: grid;
          grid-template-columns: repeat(2, minmax(0, 1fr));
          gap: var(--sl-spacing-x-small);
          flex-basis: 100%;
        }
        .filters .choices sl-select[aria-label] {
          inline-size: 100%;
        }
        .count {
          min-inline-size: 0;
        }
        .bulk .hint {
          display: none;
        }
        .list {
          padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        }
        .row {
          grid-template-columns: minmax(0, 1fr) auto;
        }
        .row > sl-icon:first-child {
          display: none;
        }
        /* The outcome and its time stand under the words, not beside them. */
        .row.history {
          row-gap: var(--sl-spacing-2x-small);
        }
        .row.history > span {
          grid-column: 1 / -1;
        }
        /* The decision stands under the words it is about. */
        .line {
          --row-inset: var(--sl-spacing-x-small);
          display: grid;
          grid-template-columns: auto minmax(0, 1fr) 16px;
          gap: 0;
        }
        .line > .pick {
          grid-area: 1 / 1;
          margin-inline-end: var(--sl-spacing-x-small);
        }
        .line > .row {
          grid-area: 1 / 2;
        }
        .line > .chevron {
          grid-area: 1 / 3;
        }
        .line > .acts,
        .line > inbox-decision,
        .line > inbox-extension-step,
        .line > .open-row {
          grid-area: 2 / 2;
          justify-self: start;
          max-width: none;
          margin-bottom: var(--sl-spacing-small);
        }
        .body {
          --body-indent: 0px;
          padding-left: 0;
        }
        .body.picking {
          --body-indent: calc(44px + var(--sl-spacing-x-small));
          padding-left: var(--body-indent);
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        .pin-slot {
          min-height: 44px;
        }
        .filters sl-select {
          --sl-input-height-small: 44px;
        }
        sl-option::part(base),
        sl-menu-item::part(base),
        sl-button::part(base),
        .empty a,
        .for-others a,
        details.dismissed summary {
          display: flex;
          align-items: center;
          justify-content: center;
          min-height: 44px;
          min-width: 44px;
        }
        .filters input,
        .row,
        .bulk .pick-all {
          min-height: 44px;
        }
        .pick {
          flex-basis: 44px;
          min-height: 44px;
          align-items: center;
        }
        .pick input,
        .pick-all input {
          inline-size: 20px;
          block-size: 20px;
        }
      }
    `,
    pageFrameStyles,
  ];

  constructor() {
    super();
    ignoreHeldKeys(this);
    // Nor does a bulk button take the second click of a double click.
    this.addEventListener(
      'click',
      (event) => {
        if (
          event.detail > 1 &&
          event
            .composedPath()
            .some(
              (node) =>
                node instanceof Element && node.matches('.bulk sl-button')
            )
        )
          event.stopImmediatePropagation();
      },
      { capture: true }
    );
  }

  connectedCallback(): void {
    super.connectedCallback();
    document.title = pageTitle('Inbox');

    const session = currentConsoleSession();
    if (session?.cache && !session.cache.disposed) {
      this.cache = session.cache;
    } else {
      // A private cache for this element only, never shared across people.
      const local = `inbox-${randomUuid()}`;
      this.cache = new ConsoleReadCache({
        person: local,
        effectivePerson: local,
        account: local,
        scope: local,
        accessRevision: local,
      });
      this.ownCache = true;
    }
    const reset = (): void => {
      this.inText = typingRun(isTypingTarget);
    };
    window.addEventListener('pointerdown', reset, true);
    this.cleanup.push(
      () => window.removeEventListener('pointerdown', reset, true),
      onHeld(() => this.requestUpdate())
    );
    window.addEventListener('keydown', this.onPageKey);
    this.cleanup.push(() =>
      window.removeEventListener('keydown', this.onPageKey)
    );
    const saved = inboxOrigins.get(this.cache);
    this.returning =
      !!saved &&
      (saved.marker === history.state?.inboxReturn ||
        saved.href === location.pathname + location.search);
    this.returnTarget = this.returning ? saved : undefined;
    inboxOrigins.delete(this.cache);
    if (this.returning) {
      // A slow cache miss must not undo newer keyboard, touch or scroll intent.
      const controller = (this.returnAbort = new AbortController());
      const cancel = () => controller.abort();
      for (const event of ['keydown', 'pointerdown', 'touchstart', 'wheel'])
        window.addEventListener(event, cancel, {
          signal: controller.signal,
          capture: true,
          passive: true,
        });
      this.cleanup.push(cancel);
    }
    this.cleanup.push(
      this.cache.onDispose(() => {
        this.confirmation?.abort();
        this.resetReview();
        this.countAbort?.abort();
        this.dismissedRead?.abort();
        this.accessLaunch = undefined;
        this.spendAlerts = false;
        this.notice = this.bulkResult = '';
        resetInboxStats();
        this.counts = undefined;
        this.dismissed = [];
        this.selected = new Map();
        this.resetReceipts();
        this.completed.clear();
        this.sending.clear();
        this.permissions = undefined;
        this.setFinding(undefined);
        this.expanded = new Set();
        this.accessEnded = true;
        this.tick++;
      })
    );
    window.addEventListener('scroll', this.onScroll, { passive: true });
    this.observer.observe(this);
    // Attaching the shell's shadow root can constrain its height while
    // leaving the slotted Inbox exactly as tall as before.
    if (this.parentElement) this.observer.observe(this.parentElement);
    this.cleanup.push(() => {
      this.shellRoot?.removeEventListener('slotchange', this.scheduleWindow);
      this.shellRoot = undefined;
      this.releaseScroller();
      (this.scroller ?? window).removeEventListener('scroll', this.onScroll);
      this.scroller = undefined;
      this.observer.disconnect();
      cancelAnimationFrame(this.frame);
      this.frame = 0;
    });
    this.readPermissions(session?.permissions);
    window.addEventListener(LOCATION_CHANGED, this.onPopState);
    this.cleanup.push(() =>
      window.removeEventListener(LOCATION_CHANGED, this.onPopState)
    );
    window.addEventListener('hashchange', this.onPopState);
    this.cleanup.push(() =>
      window.removeEventListener('hashchange', this.onPopState)
    );
    this.readLocation();
    const changed = () => this.onChanged();
    window.addEventListener(INBOX_CHANGED_EVENT, changed);
    window.addEventListener('popstate', this.onPopState);
    this.cleanup.push(() =>
      window.removeEventListener(INBOX_CHANGED_EVENT, changed)
    );
    this.cleanup.push(() =>
      window.removeEventListener('popstate', this.onPopState)
    );
    for (const topic of LIVE_TOPICS) {
      this.cleanup.push(
        unifiedWebSocketManager.subscribe(topic, (message: unknown) => {
          if (
            topic === 'runtime_sessions' &&
            !WORKER_EVENTS.has(String((message as { type?: string })?.type))
          )
            return;
          if (topic === 'approvals') this.onHeldCall(message);
          this.cache?.expire('console.inbox.count');
          // A new request has somebody waiting. The rest only adds notices.
          if (topic === 'approvals') this.activity.prompt();
          else this.activity.request();
        })
      );
    }
    // Nobody was told about a request raised while the connection was down.
    this.cleanup.push(
      onLiveReturn(() => {
        this.cache?.expire('console.inbox.count');
        this.recount = true;
        this.activity.prompt();
      })
    );
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.resetReceipts();
    this.completed.clear();
    this.sending.clear();
    this.confirmation?.abort();
    for (const release of this.cleanup.splice(0)) release();
    this.pager?.disconnect();
    this.pager = undefined;
    this.dismissedRead?.abort();
    this.countAbort?.abort();
    this.activity.reset();
    clearTimeout(this.searchTimer);
    this.setFinding(undefined);
    this.permissions = undefined;
    if (this.ownCache) this.cache?.dispose();
  }

  protected firstUpdated(): void {
    const page = this.renderRoot.querySelector<HTMLElement>('.page');
    if (page && !this.transitioned) {
      this.transitioned = true;
      this.cleanup.push(enterConsolePage(page));
    }
    if (!this.shadowRoot?.activeElement)
      this.renderRoot
        .querySelector<HTMLElement>('h1')
        ?.focus({ preventScroll: true });
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has('location') && this.location) this.readLocation();
  }

  private onPopState = (): void => this.readLocation();

  /** The session's permissions, else the profile's (tests, cold loads). */
  private readPermissions(known: UserPermissions): void {
    if (known !== undefined) {
      this.permissions = known;
      return;
    }
    const cache = this.cache;
    void getUserProfile()
      .then((profile) => {
        if (!this.isConnected || cache !== this.cache || cache?.disposed)
          return;
        this.permissions = profile.permissions ?? null;
        this.loadFinding();
      })
      .catch(() => {
        if (
          this.isConnected &&
          cache === this.cache &&
          !cache?.disposed &&
          this.findingId
        )
          this.linkedFinding = { status: 'failed' };
      });
  }

  private get canManageBudgets(): boolean {
    return (
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'manage_budgets')
    );
  }

  private setFinding(id?: string, refresh = false): void {
    if (!refresh && id === this.findingId) return;
    this.findingRead?.abort();
    this.findingRead = undefined;
    this.findingId = id;
    this.linkedFinding = undefined;
    this.loadFinding();
  }

  private get registeredFinding(): InboxRow | undefined {
    return this.findingId
      ? this.pager?.rows.find((row) => row.id === 'mcp:' + this.findingId)
      : undefined;
  }

  /** Let the routed page answer first. A report may also link settled
   * inventory that was never a waiting item, as in classic Attention. */
  private loadFinding(): void {
    const id = this.findingId;
    if (!id || !this.isConnected || this.cache?.disposed) return;
    if (this.registeredFinding) {
      this.findingRead?.abort();
      this.findingRead = undefined;
      this.linkedFinding = undefined;
      return;
    }
    if (
      this.permissions === undefined ||
      this.findingRead ||
      (!this.pager?.ready && !this.pager?.pageFailed) ||
      this.pager?.loading
    )
      return;
    const controller = (this.findingRead = new AbortController());
    void readLinkedFinding(id, this.permissions, controller.signal).then(
      (result) => {
        if (!controller.signal.aborted && !this.cache?.disposed)
          this.linkedFinding = result;
      }
    );
  }

  private retryFinding(): void {
    if (this.permissions === undefined) this.readPermissions(undefined);
    this.setFinding(this.findingId, true);
  }

  private findingContent(result: LinkedFinding): unknown {
    switch (result.status) {
      case 'failed':
        return html`<div role="alert">
          Could not load the server finding.
          <sl-button size="small" @click=${this.retryFinding}>Retry</sl-button>
        </div>`;
      case 'forbidden':
        return html`<div role="status">
          You don’t have access to this server finding.
        </div>`;
      case 'unavailable':
        return html`<div role="status">Server findings are unavailable.</div>`;
      case 'ready': {
        const { finding, truncated, limit, empty } = result;
        if (!finding && !truncated)
          return html`<div role="status">
            ${
              empty
                ? 'No server findings were returned.'
                : 'This server finding is unavailable.'
            }
          </div>`;
        return html`${
          finding
            ? keyed(
                finding.id,
                html`<inbox-notice
                  .finding=${finding}
                  .permissions=${this.permissions}
                ></inbox-notice>`
              )
            : nothing
        }
        ${
          truncated
            ? html`<div role="status">
                ${finding ? '' : 'This finding wasn’t in the available results.'}
                The server returns up to ${limit} findings. There may be more.
              </div>`
            : nothing
        }`;
      }
    }
  }

  private renderFinding(): unknown {
    if (!this.findingId || this.registeredFinding) return nothing;
    const result = this.linkedFinding;
    const finding = result?.status === 'ready' ? result.finding : undefined;
    const title =
      finding?.evidence_class === 'observed_call'
        ? 'Observed MCP call'
        : finding?.evidence_class === 'configured_route'
          ? 'Configured MCP route'
          : 'Server finding';
    return html`<section
      class="finding"
      aria-label="Server finding"
      aria-busy=${result ? 'false' : 'true'}
    >
      <h2>${title}</h2>
      ${result ? this.findingContent(result) : skeletonStroke()}
    </section>`;
  }

  private readLocation(): void {
    const where = this.location ?? window.location;
    // Spend links to its outlier alerts with this fragment: show the limits
    // and open the alert settings for someone who may change them.
    const spend = window.location.hash === '#spend-outliers';
    const next = inboxFilters(where.pathname, where.search);
    if (next.group && !next.kind && window.location.hash.startsWith('#item-'))
      next.group = groupOfItem(this.linkedItem());
    this.proposalId = new URLSearchParams(where.search).get('proposal');
    const id = this.linkedItem();
    const changedLink = this.lastLinked !== id;
    this.lastLinked = id;
    const previousPager = this.pager;
    this.apply(spend ? { ...next, kind: 'limits' } : next, false);
    if (
      changedLink &&
      previousPager === this.pager &&
      this.pager?.ready &&
      !this.returning
    ) {
      this.expanded = new Set();
      this.openedFor = '';
      this.onPage();
    }
    this.setFinding(id?.startsWith('mcp:') ? id.slice(4) : undefined);
    const target = this.registeredFinding;
    if (target && !this.expanded.has(target.id)) this.toggle(target);
    if (spend) void this.openSpendAlertsWhenAllowed();
  }

  private linkedItem(): string | null {
    const linked = new URLSearchParams(
      (this.location ?? window.location).search
    ).get('item');
    if (linked) return linked;
    const hash = window.location.hash;
    try {
      return hash.startsWith('#item-')
        ? decodeURIComponent(hash.slice(6))
        : null;
    } catch {
      return null;
    }
  }

  private async openSpendAlertsWhenAllowed(): Promise<void> {
    if (this.permissions === undefined) {
      const profile = await getUserProfile().catch(() => null);
      if (!this.isConnected || this.cache?.disposed || !profile) return;
      if (this.permissions === undefined)
        this.permissions = profile.permissions ?? null;
    }
    if (this.canManageBudgets) this.spendAlerts = true;
  }

  /** Switch filters: restart paging and the independent count. */
  private apply(next: InboxFilters, push: boolean): void {
    if (
      next.state !== 'decided' ||
      (next.kind && !['approvals', 'questions'].includes(next.kind))
    ) {
      next = { ...next, status: undefined, tool: undefined };
    }
    if (next.state !== 'decided' && next.range === 'all')
      next = { ...next, range: '30d' };
    // Only approvals and questions have a route, and what waits for others is
    // one list: choosing another kind leaves it.
    if (
      next.others &&
      next.kind &&
      (next.state !== 'decided' ||
        !['approvals', 'questions'].includes(next.kind))
    )
      next = { ...next, others: undefined };
    if (next.state === 'decided' || next.routed || next.others)
      next = { ...next, group: undefined };
    else
      next = {
        ...next,
        group: next.kind ? groupOf(next.kind) : (next.group ?? 'requests'),
      };
    const same =
      this.pager &&
      next.state === this.filters.state &&
      next.kind === this.filters.kind &&
      next.status === this.filters.status &&
      next.tool === this.filters.tool &&
      next.q === this.filters.q &&
      next.range === this.filters.range &&
      !!next.routed === !!this.filters.routed &&
      !!next.others === !!this.filters.others &&
      next.group === this.filters.group;
    if (!same) this.proposalMatches = undefined;
    const compatible =
      inboxCountKey(this.filters).filters.params ===
      inboxCountKey(next).filters.params;
    this.filters = next;
    if (push) {
      this.lastLinked = null;
      this.proposalId = null;
      this.setFinding(undefined);
      const href = inboxHref(next);
      if (href !== window.location.pathname + window.location.search)
        history.pushState(history.state, '', href);
    }
    if (same || this.cache?.disposed) return;
    this.resetReceipts();
    this.sending.clear();
    this.newer = 0;
    this.pager?.disconnect();
    this.dismissedRead?.abort();
    this.counts =
      compatible && this.counts
        ? this.counts
        : cachedInboxCounts(next, this.cache!);
    this.countFailed = false;
    this.expanded = new Set();
    this.selected = new Map();
    this.bulkResult = '';
    this.windowStart = 0;
    this.resetReview();
    this.openedFor = '';
    this.pager = new ConsolePager(
      this.cache!,
      inboxKey(next),
      rowSource(next, this.cache!),
      () => this.onPage()
    );
    this.pager.keep = (row) => this.staysOpen(row);
    this.refreshPage(this.returning);
    if (next.state === 'waiting') void this.loadDismissed();
  }

  private rememberLink(event: MouseEvent): void {
    if (
      !this.cache ||
      this.cache.disposed ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      event.button !== 0
    )
      return;
    const path = event.composedPath();
    const link = path.find(
      (el): el is HTMLAnchorElement => el instanceof HTMLAnchorElement
    );
    if (
      !link ||
      link.origin !== location.origin ||
      !link.pathname.startsWith('/console/') ||
      link.hasAttribute('download') ||
      (link.target && link.target !== '_self')
    )
      return;
    const article = path.find(
      (el) => el instanceof HTMLElement && el.tagName === 'ARTICLE'
    ) as HTMLElement | undefined;
    const id =
      article?.dataset.id ??
      path.find(
        (el): el is HTMLElement =>
          el instanceof HTMLElement && !!el.dataset.decided
      )?.dataset.decided;
    if (id) {
      // Popstate may mount the cached page before the shell sees the traversal.
      // Keep the row identity in memory and only an opaque marker in history.
      const marker = randomUuid();
      history.replaceState({ ...history.state, inboxReturn: marker }, '');
      inboxOrigins.set(this.cache, {
        href: inboxHref(this.filters),
        id,
        marker,
        link: link.href,
        top: link.getBoundingClientRect().top,
        start: this.windowStart,
        expanded: [...this.expanded],
        filtersOpen: this.filtersOpen,
      });
    }
  }

  private onPage(): void {
    const pager = this.pager;
    if (!pager) return;
    this.loadFinding();
    if (this.filters.state === 'waiting' && this.completed.size)
      pager.rows = pager.rows.filter(
        (row) => this.completed.get(row.id) !== row.revision
      );
    for (const row of pager.rows)
      if (
        row.state === 'waiting' &&
        !this.sending.has(row.id) &&
        pager.isKept(row.id)
      )
        void this.settledElsewhere(pager, row);
    const order = pager.rows.map((row) => row.id).join();
    if (order !== this.order) {
      if (this.order && !order.startsWith(this.order))
        this.movedAt = performance.now();
      this.order = order;
    }
    // A row opens only for a person: by a press, a link that names it or a
    // scoped Back traversal. The list never opens one by itself.
    const key = inboxHref(this.filters);
    if (pager.ready && this.openedFor !== key && pager.rows.length) {
      const saved =
        this.returning && !this.returnAbort?.signal.aborted && this.cache
          ? this.returnTarget
          : undefined;
      const back = saved?.href === key ? saved : undefined;
      const linked = back?.id ?? this.lastLinked;
      const target = linked
        ? pager.rows.find((row) => row.id === linked)
        : undefined;
      if (target || !linked || !pager.hasMore) {
        this.openedFor = key;
        this.returning = false;
      }
      if (target) {
        this.expanded = new Set(back?.expanded ?? [target.id]);
        // The opened row counts as shown: the first Review next moves on.
        if (target.eligible && this.filters.state === 'waiting')
          this.markReviewed(target.id);
        if (linked) {
          const index = pager.rows.indexOf(target);
          this.filtersOpen = back?.filtersOpen ?? this.filtersOpen;
          this.windowStart =
            back &&
            index >= back.start &&
            index < back.start + 2 * CONSOLE_PAGE_SIZE
              ? back.start
              : Math.floor(index / CONSOLE_PAGE_SIZE) * CONSOLE_PAGE_SIZE;
          requestAnimationFrame(() => {
            if (
              !this.isConnected ||
              this.pager !== pager ||
              this.cache?.disposed ||
              (back && this.returnAbort?.signal.aborted) ||
              !this.expanded.has(target.id)
            )
              return;
            const article = this.renderRoot.querySelector<HTMLElement>(
              `article[data-id="${CSS.escape(target.id)}"]`
            );
            const body = article?.querySelector('.body')?.firstElementChild;
            const link =
              back &&
              Array.from(body?.shadowRoot?.querySelectorAll('a') ?? []).find(
                (a) => a.href === back.link
              );
            const control = link ?? article?.querySelector<HTMLElement>('.row');
            if (!control) return;
            this.returnAbort?.abort();
            this.bindViewport();
            control.focus({ preventScroll: true });
            if (link && back)
              (this.scroller ?? window).scrollBy(
                0,
                link.getBoundingClientRect().top - back.top
              );
            control.scrollIntoView({ block: 'nearest' });
          });
        }
      }
    }
    if (pager.ready && !this.markedFresh && this.filters.state === 'waiting') {
      this.markedFresh = true;
      this.fresh = markNewSinceLastVisit(pager.rows);
    }
    if (this.selected.size) {
      // A row decided elsewhere or expired leaves the selection by itself.
      const live = new Map(pager.rows.map((row) => [row.id, row]));
      const kept = new Map<string, InboxRow>();
      for (const id of this.selected.keys()) {
        const row = live.get(id);
        if (
          row &&
          bulkKind(row) &&
          row.revision === this.selected.get(id)?.revision
        )
          kept.set(id, row);
      }
      this.selected = kept;
    }
    this.tick++;
  }

  private refreshPage(keepSnapshot = false): void {
    const { pager } = this;
    if (!pager) return;
    void this.activity.run(() =>
      Promise.all([pager.refresh(keepSnapshot), this.loadCounts()])
    );
  }

  /**
   * Live activity re-reads the queue, never the read already under way. The
   * counts follow only when the rows moved or more rows exist than are shown.
   */
  private async revalidate(): Promise<void> {
    const { pager } = this;
    if (!pager || !this.isConnected || this.cache?.disposed) return;
    if (this.filters.state === 'decided' && pager.ready) {
      await this.activity.run(() => this.renewHistory(pager));
      return;
    }
    const revision = (): string =>
      pager.rows.map((row) => row.id + ':' + row.revision).join();
    await this.activity.run(async () => {
      const before = revision();
      await pager.revalidate();
      if (pager !== this.pager || this.cache?.disposed) return;
      if (
        pager.hasMore ||
        this.countFailed ||
        this.recount ||
        before !== revision()
      ) {
        this.recount = false;
        this.checks?.refresh();
        await this.loadCounts(true);
      }
    });
  }

  /** The next passive read renews the counts even if no row moved. */
  private recount = false;

  /** Decisions made since the list was read. They wait for a press. */
  @state() private newer = 0;

  /**
   * History is read, not worked off: a new decision never pushes the rows
   * down. It is counted, and shown when the person asks for it. The rows on
   * show learn in their place what has become of them since.
   */
  private async renewHistory(pager: ConsolePager<InboxRow>): Promise<void> {
    const newer = await pager.renew();
    // After a failed read the next event looks again.
    if (newer === undefined || pager !== this.pager || !this.isConnected)
      return;
    this.newer = newer;
    this.redrawOpened();
  }

  /** An opened row keeps its object, so it does not notice new facts. */
  private redrawOpened(): void {
    this.renderRoot
      .querySelectorAll<InboxDecision>('article inbox-decision')
      .forEach((decision) => decision.requestUpdate());
  }

  private async showNewer(): Promise<void> {
    this.newer = 0;
    this.windowStart = 0;
    this.expanded = new Set();
    this.cache?.invalidate('console.inbox', 'console.inbox.count');
    this.refreshPage(true);
    (this.scroller ?? window).scrollTo({ top: 0 });
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('h1')?.focus();
  }

  private async loadCounts(passive = false): Promise<void> {
    this.countAbort?.abort();
    const controller = new AbortController();
    this.countAbort = controller;
    try {
      const counts = await (passive ? renewInboxCounts : readInboxCounts)(
        this.filters,
        controller.signal,
        this.cache
      );
      if (controller.signal.aborted || this.cache?.disposed) return;
      this.counts = counts;
      for (const row of this.pager?.rows ?? [])
        if (this.sending.has(row.id)) this.adjustCounts(row, -1);
      this.countFailed = false;
    } catch {
      if (!controller.signal.aborted) this.countFailed = true;
    }
  }

  private async loadDismissed(): Promise<void> {
    this.dismissedRead?.abort();
    const { cache } = this;
    if (!cache || cache.disposed) return;
    const { signal } = (this.dismissedRead = new AbortController());
    try {
      // A repeat visit keeps this line in place while the list is re-read.
      const { hit, refresh } = cache.read(DISMISSED, readDismissed, signal);
      if (hit) this.dismissed = hit.value;
      const dismissed = await refresh;
      if (!signal.aborted && !cache.disposed && this.isConnected)
        this.dismissed = dismissed;
    } catch {
      if (!signal.aborted) this.dismissed = [];
    }
  }

  private onChanged(): void {
    resetInboxStats();
    if (!this.isConnected || this.cache?.disposed) return;
    this.checks?.refresh();
    if (this.filters.state === 'decided' && this.pager?.rows.length) {
      void this.revalidate();
      void refreshInboxCount();
      return;
    }
    this.cache?.invalidate(
      'console.inbox',
      'console.inbox.count',
      DISMISSED.resource
    );
    this.refreshPage();
    this.setFinding(this.findingId, true);
    if (this.filters.state === 'waiting') void this.loadDismissed();
    if (
      this.filters.q ||
      this.filters.state === 'decided' ||
      this.filters.range !== '30d'
    )
      void refreshInboxCount();
  }

  /** One row is open at a time; the row pressed stays under the pointer. */
  private toggle(row: InboxRow): void {
    if (this.sending.has(row.id)) return;
    const opening = !this.expanded.has(row.id);
    if (opening) {
      const actions = this.renderRoot.querySelector(
        `article[data-id="${CSS.escape(row.id)}"] .line > :is(.acts,inbox-decision,inbox-extension-step,.open-row)`
      );
      if (actions)
        this.actionWidths.set(row.id, actions.getBoundingClientRect().width);
    }
    const control = this.renderRoot.querySelector<HTMLElement>(
      `article[data-id="${CSS.escape(row.id)}"] .row`
    );
    const top = control?.getBoundingClientRect().top;
    this.expanded = new Set([
      ...Array.from(this.expanded).filter((id) => this.sending.has(id)),
      ...(opening ? [row.id] : []),
    ]);
    // Review next goes on from the row the person is reading.
    if (opening && row.eligible && this.filters.state === 'waiting')
      this.markReviewed(row.id);
    if (!opening || !control || top === undefined) return;
    void this.updateComplete.then(() => {
      const moved = control.getBoundingClientRect().top - top;
      if (control.isConnected && Math.abs(moved) > 1)
        (this.scroller ?? window).scrollBy(0, moved);
    });
  }

  private resetReview(): void {
    this.reviewToken++;
    this.reviewBusy = false;
    this.reviewLoading = false;
    this.reviewAt = undefined;
    this.reviewedPolicy = undefined;
    this.reviewFollow = [];
    this.reviewPos = -1;
    this.reviewEnd = false;
    this.reviewShown = false;
    this.reviewSaid = '';
  }

  /** Remember the row just shown and what followed it in the list. */
  private markReviewed(id: string): void {
    const rows = this.pager?.rows ?? [];
    const index = rows.findIndex((row) => row.id === id);
    this.reviewAt = id;
    this.reviewPos = index;
    this.reviewFollow = rows.slice(index + 1).map((row) => row.id);
  }

  /**
   * Index of the row last shown. When it left the list (decided, then
   * refreshed away) the press continues before the first row that followed
   * it, so it never jumps back to the top of the queue.
   */
  private reviewAnchor(rows: InboxRow[]): number {
    if (this.reviewAt === undefined) return -1;
    const at = rows.findIndex((row) => row.id === this.reviewAt);
    if (at >= 0) return at;
    const position = new Map(rows.map((row, i) => [row.id, i]));
    for (const id of this.reviewFollow) {
      const next = position.get(id);
      if (next !== undefined) return next - 1;
    }
    return Math.min(this.reviewPos, rows.length) - 1;
  }

  /**
   * Review next: move to the next reviewable row after the one last shown,
   * open it, scroll it into view and focus its first useful control without
   * triggering it. Past the last row it says so, and the next press starts
   * again from the first. In Decided it opens the latest row.
   *
   * One press runs at a time and reads at most REVIEW_SCAN_PAGES more pages.
   * A failed or unfinished read is reported as unavailable, never as the end,
   * and a filter or scope change during the press cancels it without focus.
   */
  private async reviewNext(): Promise<void> {
    const pager = this.pager;
    if (!pager || this.reviewBusy || this.cache?.disposed || !this.isConnected)
      return;
    const token = this.reviewToken;
    const cache = this.cache;
    // A refused read (lost access) disposes the cache: the press is over.
    const live = (): boolean =>
      this.pager === pager && this.reviewToken === token && !cache?.disposed;
    if (this.filters.state === 'decided') {
      const latest = pager.rows[0];
      if (latest) await this.reveal(latest, 0, live);
      return;
    }
    this.reviewBusy = true;
    try {
      // Do not advance the routed cursor or activate any decision control.
      const policy = this.policies.preview?.first;
      if (policy && (this.reviewEnd || this.reviewedPolicy !== policy.id)) {
        const link = this.renderRoot.querySelector<HTMLAnchorElement>(
          '[data-policy-review]'
        );
        if (link) {
          if (this.reviewEnd && this.reviewedPolicy === policy.id)
            this.resetReview();
          this.reviewEnd = false;
          this.reviewedPolicy = policy.id;
          this.reviewShown = false;
          this.reviewSaid = 'Reviewing a proposed rule change.';
          link.focus({
            preventScroll: true,
            focusVisible: true,
          } as FocusOptions);
          link.scrollIntoView({ block: 'center' });
          return;
        }
      }
      const after = (): number => {
        const from = this.reviewEnd ? -1 : this.reviewAnchor(pager.rows);
        return pager.rows.findIndex((row, i) => i > from && needsReview(row));
      };
      // Say at once that the press is working, and drop the stale
      // "Reviewing ..." text, whenever it has to wait for a read.
      const loading = (): void => {
        this.reviewLoading = true;
        this.reviewSaid = 'Loading more items…';
      };
      // A read already in flight (scrolling, refresh) may hold the next row.
      if (pager.loading) {
        loading();
        await pager.settled();
      }
      // The status asked for another press after a failed read: retry it.
      if (pager.pageFailed && this.reviewShown) {
        loading();
        await pager.retry();
      }
      if (!live()) return;
      let index = after();
      let reads = 0;
      while (
        index < 0 &&
        pager.hasMore &&
        !pager.pageFailed &&
        reads < REVIEW_SCAN_PAGES
      ) {
        reads++;
        loading();
        await pager.loadMore();
        if (pager.loading) await pager.settled();
        if (!live()) return;
        index = after();
      }
      const target = pager.rows[index];
      if (!live()) return;
      if (!target) {
        if (pager.pageFailed) {
          this.reviewSaid = 'Could not load more items.';
        } else if (pager.hasMore) {
          this.reviewSaid = 'None of the next items can be reviewed here.';
        } else {
          const remaining =
            this.renderRoot.querySelector<HTMLAnchorElement>(
              '[data-policy-all]'
            );
          if (remaining) {
            remaining.focus({
              preventScroll: true,
              focusVisible: true,
            } as FocusOptions);
            remaining.scrollIntoView({ block: 'center' });
          }
          this.reviewEnd = true;
          this.reviewSaid = remaining
            ? 'Open all rule reviews to continue.'
            : this.policies.visible && !this.policies.preview?.first
              ? 'No more routed items. Check rule reviews separately.'
              : 'No more items to review.';
          return;
        }
        this.reviewShown = true;
        return;
      }
      this.markReviewed(target.id);
      this.reviewEnd = false;
      this.reviewShown = false;
      this.reviewSaid = `Reviewing ${target.title}`;
      await this.reveal(target, index, live);
    } finally {
      if (this.reviewToken === token) {
        this.reviewBusy = false;
        this.reviewLoading = false;
        if (!live()) this.reviewSaid = '';
      }
    }
  }

  /** Open a row inside the rendered window and focus its useful control. */
  private async reveal(
    target: InboxRow,
    position: number,
    live: () => boolean = () => true
  ): Promise<void> {
    if (
      position < this.windowStart ||
      position >= this.windowStart + 2 * CONSOLE_PAGE_SIZE
    )
      this.windowStart =
        Math.floor(position / CONSOLE_PAGE_SIZE) * CONSOLE_PAGE_SIZE;
    this.expanded = new Set([
      ...Array.from(this.expanded).filter((id) => this.sending.has(id)),
      target.id,
    ]);
    await this.updateComplete;
    if (!live()) return;
    const article = this.renderRoot.querySelector<HTMLElement>(
      `article[data-id="${CSS.escape(target.id)}"]`
    );
    if (!article) return;
    const body = article.querySelector<
      HTMLElement & {
        focusDecision?: (options?: FocusOptions) => boolean | void;
        updateComplete?: Promise<unknown>;
      }
    >(
      'inbox-decision, inbox-access, inbox-discovery, inbox-notice, inbox-worker'
    );
    if (body?.updateComplete) await body.updateComplete;
    if (!live()) return;
    const opened = article.querySelector<HTMLElement>('.body') ?? article;
    void motionSettled(opened).then(() => this.bringToTop(article));
    // The title, never a decision: the press that led here may still be down.
    // A click on Review next leaves no keyboard modality, so ask for the
    // focus ring explicitly: the person must see where they landed.
    const options = { preventScroll: true, focusVisible: true } as FocusOptions;
    article.querySelector<HTMLElement>('.row')?.focus(options);
  }

  /**
   * Show an opened row from its title on, so a decision on screen is never
   * the one of another request.
   */
  private bringToTop(article: HTMLElement): void {
    const port = this.scroller?.getBoundingClientRect();
    const header = this.renderRoot.querySelector<HTMLElement>('.page-head');
    const stuck =
      header && getComputedStyle(header).position === 'sticky'
        ? header.getBoundingClientRect().bottom
        : -Infinity;
    const top = Math.max(port?.top ?? 0, stuck);
    const bottom = Math.min(port?.bottom ?? Infinity, window.innerHeight);
    const box = article.getBoundingClientRect();
    if (box.top >= top && box.bottom <= bottom) return;
    const move =
      box.height > bottom - top || box.top < top
        ? box.top - top
        : box.bottom - bottom;
    (this.scroller ?? window).scrollBy(0, move);
  }

  /** Whether a row the server no longer lists stays, with what became of it. */
  private staysOpen(row: InboxRow): boolean {
    return (
      this.filters.state === 'waiting' &&
      (row.kind === 'approvals' || row.kind === 'questions') &&
      // The person's own decision has its line in this place.
      !this.decided.some((line) => line.id === row.id) &&
      (this.expanded.has(row.id) || this.focusedRow() === row.id)
    );
  }

  private focusedRow(): string | undefined {
    return this.shadowRoot?.activeElement?.closest('article')?.dataset.id;
  }

  /** Somebody else decided the request this person has open. Say who. */
  private async settledElsewhere(
    pager: ConsolePager<InboxRow>,
    row: InboxRow
  ): Promise<void> {
    const focused = this.focusedRow() === row.id;
    pager.settleKept(row.id, {
      state: 'decided',
      eligible: false,
      can_dismiss: false,
      evidence: { ...row.evidence, status: GONE },
    });
    if (this.selected.has(row.id)) {
      const selected = new Map(this.selected);
      selected.delete(row.id);
      this.selected = selected;
    }
    await this.updateComplete;
    // A text field keeps the cursor. A button that is gone gives its focus to
    // the title of the same request.
    if (focused && this.focusedRow() !== row.id) await this.focusRow(row.id);
    const outcome = await outcomeOf(row);
    if (this.pager !== pager || !this.isConnected || this.cache?.disposed)
      return;
    if (outcome) {
      pager.settleKept(row.id, {
        decided_at: outcome.decided_at,
        evidence: outcome.evidence,
      });
      await this.updateComplete;
      if (focused && this.focusNowhere()) await this.focusRow(row.id);
    }
    const by = outcome
      ? decidedBy(
          outcome.evidence as unknown as ApprovalEvidence,
          row.kind === 'questions'
        )
      : '';
    this.reviewSaid = `${by || 'No longer waiting'}: ${requestTitle(row)}`;
  }

  /** The person's own decisions, each in the place its row had. */
  @state() private decided: ResultLine[] = [];

  /**
   * A held call was handed back to its agent, left by it, or has run. The
   * row on screen takes the news at once, before any list is read again.
   */
  private onHeldCall(message: unknown): void {
    const news = heldCallNews(message);
    if (!news) return;
    const { id, evidence } = news;
    const shown = this.pager?.patch(id, (row) => {
      if (row.kind === 'approvals')
        row.evidence = { ...row.evidence, ...evidence };
    });
    if (shown) this.redrawOpened();
    if (this.decided.some((line) => line.id === id))
      this.decided = this.decided.map((line) =>
        line.id === id ? { ...line, text: lineAfterNews(line, news) } : line
      );
  }

  private readonly completed = new Map<string, string>();
  private readonly timers = new Map<string, number>();
  private readonly sending = new Set<string>();

  private resetReceipts(): void {
    this.decided = [];
    for (const timer of this.timers.values()) clearTimeout(timer);
    this.timers.clear();
    this.dismissing.clear();
    this.actionWidths.clear();
  }

  private onSending(
    event: CustomEvent<{ row: InboxRow; pending: boolean }>
  ): void {
    const { row, pending } = event.detail;
    if (pending) {
      if (this.sending.has(row.id)) return;
      if (
        (event.composedPath()[0] as HTMLElement).localName === 'inbox-dismiss'
      ) {
        this.dismissing.add(row.id);
        const box = this.renderRoot.querySelector(
          `article[data-id="${CSS.escape(row.id)}"] .acts`
        );
        if (box)
          this.actionWidths.set(row.id, box.getBoundingClientRect().width);
      }
      this.sending.add(row.id);
      this.adjustCounts(row, -1);
    } else if (this.sending.delete(row.id) && !this.completed.has(row.id)) {
      this.dismissing.delete(row.id);
      this.adjustCounts(row, 1);
    }
    this.requestUpdate();
  }

  private adjustCounts(row: InboxRow, delta: number): void {
    const c = this.counts;
    if (!c || row.state !== 'waiting') return;
    const change = (n: number) => Math.max(0, n + delta);
    this.counts = {
      ...c,
      waiting: change(c.waiting),
      by_kind: { ...c.by_kind, [row.kind]: change(c.by_kind[row.kind] ?? 0) },
      decisions:
        c.decisions !== undefined && DECISION_KINDS.has(row.kind)
          ? change(c.decisions)
          : c.decisions,
      routed_to_me:
        c.routed_to_me !== undefined &&
        (this.filters.routed || row.evidence.routed_to_me === true)
          ? change(c.routed_to_me)
          : c.routed_to_me,
    };
  }

  /** Keep completed versions out of keyboard, selection and refresh paths alike. */
  private removeCompleted(rows: readonly InboxRow[]): void {
    for (const row of rows) {
      if (!this.sending.has(row.id)) this.adjustCounts(row, -1);
      this.completed.set(row.id, row.revision);
      this.sending.delete(row.id);
      this.dismissing.delete(row.id);
      this.actionWidths.delete(row.id);
      this.expanded.delete(row.id);
      this.selected.delete(row.id);
    }
    if (this.pager) {
      this.pager.rows = this.pager.rows.filter(
        (row) => this.completed.get(row.id) !== row.revision
      );
      this.order = this.pager.rows.map((row) => row.id).join();
    }
    this.requestUpdate();
  }

  /** Say what was decided once the row itself has left the list. */
  private keepLine(
    detail?: Pick<InboxDecidedDetail, 'id' | 'text'> &
      Pick<ResultLine, 'href' | 'linkLabel' | 'undo' | 'receipt'>
  ): void {
    const rows = this.pager?.rows ?? [];
    const at = detail ? rows.findIndex((row) => row.id === detail.id) : -1;
    if (!detail?.text || at < 0) return;
    const after = rows[at - 1]?.id ?? null;
    const row = rows[at];
    this.removeCompleted([row]);
    const expire = (): void => {
      const line = this.renderRoot.querySelector<HTMLElement>(
        `[data-decided="${CSS.escape(row.id)}"]`
      );
      const anchors = this.renderRoot.querySelectorAll(
        'article:hover,article .body:focus-within,.decided-line:focus-within,.decided-line:hover'
      );
      if (
        line &&
        [...anchors].some(
          (anchor) =>
            line === anchor ||
            !!(
              line.compareDocumentPosition(anchor) &
              Node.DOCUMENT_POSITION_FOLLOWING
            )
        )
      ) {
        this.timers.set(row.id, window.setTimeout(expire, 250));
        return;
      }
      this.timers.delete(row.id);
      this.decided = this.decided.filter((item) => item.id !== row.id);
      this.movedAt = performance.now();
    };
    clearTimeout(this.timers.get(row.id));
    this.timers.set(
      row.id,
      window.setTimeout(expire, detail.undo ? 10000 : 4000)
    );
    this.decided = [
      // A line that followed this row now follows the one before it.
      ...this.decided
        .filter((line) => line.id !== detail.id)
        .map((line) => (line.after === detail.id ? { ...line, after } : line)),
      {
        id: detail.id,
        text: detail.text,
        href: detail.href,
        linkLabel: detail.linkLabel,
        undo: detail.undo,
        receipt: detail.receipt,
        group: groupTitle(row),
        after,
      },
    ];
  }

  private renderDecided(after: string | null, beforeHeading = false): unknown {
    const rows = this.pager?.rows ?? [];
    return this.decided
      .filter(
        (line) =>
          beforeHeading ===
            (after === null &&
              !!rows.length &&
              line.group !== groupTitle(rows[0])) &&
          !rows.some((row) => row.id === line.id) &&
          (line.after === after ||
            (after === (rows[rows.length - 1]?.id ?? null) &&
              line.after !== null &&
              !rows.some((row) => row.id === line.after)))
      )
      .map(
        (line) =>
          html`<div class="decided-line" data-decided=${line.id}>
            <span role="status">${line.text}</span>
            ${line.href ? html`<a href=${line.href}>${line.linkLabel ?? 'Open case'}</a>` : nothing}
            ${
              line.undo
                ? html`<sl-button
                    size="small"
                    ?loading=${this.undoing === line.id}
                    @click=${() => void this.undoLine(line)}
                    >Undo</sl-button
                  >`
                : nothing
            }
          </div>`
      );
  }

  private onDecided(event: CustomEvent<InboxDecidedDetail>): void {
    this.notice = '';
    const article = (event.composedPath()[0] as HTMLElement).closest('article');
    const active = this.shadowRoot?.activeElement ?? null;
    const next = event.detail?.id ? this.neighbour(event.detail.id) : undefined;
    this.keepLine(event.detail);
    // The pressed button is gone, or the confirm dialog took focus with it.
    // Go on from the next row itself, never from its Approve. A person who
    // has moved on to something else stays there.
    const decided = event.detail?.id ?? article?.dataset.id;
    if (decided && (article?.contains(active) || this.focusNowhere()))
      void this.focusAfter(decided, next);
  }

  /** Approve or Deny was pressed on an extension or on a group of them. */
  private onExtensionStep = async (
    event: CustomEvent<ExtensionStepDetail>
  ): Promise<void> => {
    const { rows, approve } = event.detail;
    const opener = event.composedPath()[0] as InboxExtensionStep;
    if (rows.length > 1) {
      await this.decideRows(rows, approve ? 'approve' : 'deny', opener);
      return;
    }
    const [row] = rows;
    if (!row || this.deciding.has(row.id) || isHeld(row.id)) return;
    const high = checkOf(row)?.risk === 'high';
    if (approve && (high || stepOf(row) === 'confirm')) {
      const controller = (this.confirmation = new AbortController());
      const confirmed = await confirmDialog({
        signal: controller.signal,
        returnFocusOnCancel: opener,
        title: `Approve ${nameOf(row)}?`,
        message: [
          high && `${riskLine(row)!.text}.`,
          unreadPart(row),
          'You approve this version as it is.',
        ]
          .filter(Boolean)
          .join(' '),
        confirmLabel: 'Approve this version',
        variant: 'primary',
      });
      if (this.confirmation === controller) this.confirmation = undefined;
      if (!confirmed || !this.isConnected || this.cache?.disposed) return;
      await this.dialogClosed();
    }
    const waiting = holdExtensions([row], approve);
    await this.updateComplete;
    await opener.updateComplete;
    if (opener.isConnected) opener.focusUndo();
    const sent = await waiting;
    if (!sent.length) {
      if (this.isConnected && this.focusNowhere()) void this.focusRow(row.id);
      return;
    }
    const [result] = await this.sendExtensions(sent, approve);
    if (!result || !this.isConnected || this.cache?.disposed) return;
    if (result.status !== 'saved') {
      this.problems = new Map(this.problems).set(
        row.id,
        `Not ${approve ? 'approved' : 'denied'}: ${result.message}.`
      );
      if (result.status === 'changed') this.onChanged();
      return;
    }
    const pressed = this.focusedRow() === row.id;
    this.keepSaved(row, approve);
    if (pressed || this.focusNowhere()) void this.focusAfter(row.id);
    this.onChanged();
  };

  /** Send what can no longer be undone. Every surface reads again after. */
  private async sendExtensions(
    rows: InboxRow[],
    approve: boolean
  ): Promise<Awaited<ReturnType<typeof decideExtensions>>> {
    this.deciding = new Set([...this.deciding, ...rows.map(({ id }) => id)]);
    const problems = new Map(this.problems);
    for (const { id } of rows) problems.delete(id);
    this.problems = problems;
    try {
      return await decideExtensions(rows, approve);
    } finally {
      const left = new Set(this.deciding);
      for (const { id } of rows) left.delete(id);
      this.deciding = left;
    }
  }

  private keepSaved(row: InboxRow, approve: boolean): void {
    this.keepLine({
      id: row.id,
      text: `${approve ? 'Approved' : 'Denied'} ${nameOf(row)}.`,
      href: extensionReviewHref(row).replace(/\?.*/, ''),
      linkLabel: 'Open in Agents',
    });
  }

  /** An approval was taken back: go on from its title. */
  private onUndone(event: CustomEvent<{ id: string }>): void {
    event.preventDefault();
    if (this.focusedRow() === event.detail.id || this.focusNowhere())
      void this.focusRow(event.detail.id);
  }

  /**
   * Record a dismissal, or a fix made in the row, and leave one line with
   * Undo where the row was.
   */
  private async dismiss({
    row,
    reason,
    text,
    undo,
  }: NoticeDismissDetail): Promise<void> {
    if (
      !row.fingerprint ||
      this.cache?.disposed ||
      !this.isConnected ||
      this.permissions === undefined ||
      !hasPermission(this.permissions, 'manage_agents')
    )
      return;
    this.notice = '';
    try {
      await dismissAttentionItem(row.id, dismissBody(row, reason));
      if (this.cache?.disposed || !this.isConnected) return;
      this.keepLine({
        id: row.id,
        text: text ?? dismissedText(row, reason),
        undo: async () => {
          await undo?.();
          await restoreAttentionItem(row.id);
        },
      });
      this.cache?.invalidate('console.home.inbox');
      window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
    } catch {
      this.notice = text
        ? `${text} The notice could not be put away. Dismiss it, or try again.`
        : 'Could not update this item. Check its state and try again.';
    }
  }

  private forgetDecision(id: string): void {
    this.completed.delete(id);
    clearTimeout(this.timers.get(id));
    this.timers.delete(id);
    this.decided = this.decided.filter((item) => item.id !== id);
  }

  /** Take back a result line: the row returns with the next read. */
  private async undoLine(line: ResultLine): Promise<void> {
    if (!line.undo || this.undoing) return;
    this.undoing = line.id;
    this.notice = '';
    try {
      await line.undo();
      if (this.cache?.disposed || !this.isConnected) return;
      this.forgetDecision(line.id);
      this.cache?.invalidate('console.home.inbox');
      window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
      await this.updateComplete;
      this.renderRoot
        .querySelector<HTMLElement>('h1')
        ?.focus({ preventScroll: true });
    } catch {
      this.notice = 'Could not undo this. Check its state and try again.';
    } finally {
      this.undoing = undefined;
    }
  }

  @state() private undoing?: string;

  private async restore(row: DismissedRow): Promise<void> {
    if (
      this.cache?.disposed ||
      !this.isConnected ||
      this.permissions === undefined ||
      !hasPermission(this.permissions, 'manage_agents')
    )
      return;
    try {
      await restoreAttentionItem(row.id);
      if (this.cache?.disposed || !this.isConnected) return;
      this.forgetDecision(row.id);
      this.cache?.invalidate('console.home.inbox');
      window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
    } catch {
      this.notice = 'Could not restore this item. Try again.';
    }
  }

  /** Escape clears the selection from anywhere in the list. */
  private onKeydown(event: KeyboardEvent): void {
    if (event.key !== 'Escape' || !this.selected.size) return;
    event.preventDefault();
    this.clearSelection();
  }

  private rememberRow = (event: FocusEvent): void => {
    this.keyRow =
      (event.target as HTMLElement).closest('article')?.dataset.id ??
      this.keyRow;
  };

  /** The row a person was on last, for a key pressed when nothing has focus. */
  private keyRow?: string;
  /** The row A is opening for reading, until that row has opened. */
  private keyReview?: string;
  /** When A last opened a row: the next A decides only after a pause. */
  private keyReviewedAt = -Infinity;
  /** The row that took the focus by itself after a decision. */
  private landedOn?: string;

  /** The letters can be turned off next to where they are listed. */
  @state() private letterKeys = letterKeysOn();

  /** Whether a key press is part of a text, also after its field went away. */
  private inText = typingRun(isTypingTarget);
  private decisionKeys = new DecisionKeys(this);

  /**
   * J and K move and X selects. Only a deliberate move or click enables
   * A and D for the focused request. Nothing here acts while
   * typing, in a menu or with a dialog open. The arrow keys move only from a
   * row, because elsewhere they scroll the page.
   */
  private onPageKey = (event: KeyboardEvent): void => {
    if (this.inText(event) && !isTypingTarget(event)) {
      // The field went away in the middle of a word.
      if (event.key === ' ' || event.key === 'Enter') event.preventDefault();
      return;
    }
    if (
      event.defaultPrevented ||
      event.ctrlKey ||
      event.metaKey ||
      event.altKey ||
      isTypingTarget(event)
    )
      return;
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    const arrow = key === 'ArrowDown' || key === 'ArrowUp';
    if (
      !arrow &&
      (!this.letterKeys || !['j', 'k', 'x', 'a', 'd'].includes(key))
    )
      return;
    const path = event
      .composedPath()
      .filter((node): node is HTMLElement => node instanceof HTMLElement);
    if (
      path.some((node) => node.matches('dialog, sl-dialog, sl-drawer, sl-menu'))
    )
      return;
    const mine = path.filter((node) => node.getRootNode() === this.shadowRoot);
    const focused = mine.some((node) => node.classList.contains('row'));
    if (arrow && !focused) return;
    // An open dialog holds focus, so a focused row means there is none.
    if (
      !focused &&
      document.documentElement.classList.contains('sl-scroll-lock')
    )
      return;
    const rows = this.pager?.rows ?? [];
    const id =
      mine.find((node) => node.localName === 'article')?.dataset.id ??
      this.keyRow;
    const index = rows.findIndex((row) => row.id === id);
    this.keyReview = undefined;
    if (key === 'a' || key === 'd') {
      const row = rows[index];
      if (
        performance.now() - this.keyReviewedAt < KEY_REVIEW_MS ||
        !focused ||
        !row ||
        this.sending.has(row.id) ||
        this.bulkBusy ||
        !this.decisionKeys.take(event, row.id)
      )
        return;
      if (!canDecideByKey(row)) {
        if (key === 'a' && row.state === 'waiting') void this.openRow(row);
        return;
      }
      const article = mine.find((node) => node.localName === 'article');
      const decision = article?.querySelector<InboxDecision>('inbox-decision');
      if (!decision || decision.row?.id !== row.id) return;
      if (key === 'd') void decision.askReason();
      else {
        this.keyReview = row.id;
        void decision.decide(true);
      }
      return;
    }
    if (arrow || key === 'j' || key === 'k') {
      if (this.decisionKeys.blocked(event)) return;
      // After a decision the next request already has the focus. The first J
      // takes it instead of passing over it.
      const landed =
        key === 'j' && focused && !!id && this.landedOn === id && index >= 0;
      const step = landed ? 0 : key === 'j' || key === 'ArrowDown' ? 1 : -1;
      const next = rows[index < 0 ? 0 : index + step];
      if (!next) return;
      event.preventDefault();
      void this.focusRow(next.id, true);
      return;
    }
    if (event.repeat) return;
    const row = index < 0 ? rows.find(selectable) : rows[index];
    if (!row || this.sending.has(row.id) || !selectable(row)) return;
    event.preventDefault();
    if (!focused) void this.focusRow(row.id);
    this.toggleSelected(row);
  };

  /** Focus a row, and mount it first when it is outside the drawn window. */
  private async focusRow(id: string, deliberate = false): Promise<boolean> {
    this.decisionKeys.clear();
    this.landedOn = undefined;
    const find = (): HTMLElement | null =>
      this.renderRoot.querySelector<HTMLElement>(
        `article[data-id="${CSS.escape(id)}"] .row`
      );
    let row = find();
    if (!row) {
      const position = (this.pager?.rows ?? []).findIndex((r) => r.id === id);
      if (position < 0) return false;
      if (
        position < this.windowStart ||
        position >= this.windowStart + 2 * CONSOLE_PAGE_SIZE
      )
        this.windowStart =
          Math.floor(position / CONSOLE_PAGE_SIZE) * CONSOLE_PAGE_SIZE;
      await this.updateComplete;
      row = find();
    }
    row?.focus();
    if (row && deliberate) this.decisionKeys.choose(row, id);
    this.keyRow = id;
    return !!row;
  }

  /** Nothing holds focus, or only the confirm dialog that just answered. */
  private focusNowhere(): boolean {
    const active = document.activeElement;
    return (
      !active ||
      active === document.body ||
      active.localName === 'confirm-dialog'
    );
  }

  /** A closing dialog keeps focus to itself, so wait for it. */
  private async dialogClosed(): Promise<void> {
    if (!document.documentElement.classList.contains('sl-scroll-lock')) return;
    await new Promise<void>((resolve) =>
      document.addEventListener('sl-after-hide', () => setTimeout(resolve), {
        once: true,
      })
    );
  }

  private async focusAfter(id: string, neighbour?: InboxRow): Promise<void> {
    const waited =
      document.documentElement.classList.contains('sl-scroll-lock');
    await this.dialogClosed();
    if (!this.isConnected || (waited && !this.focusNowhere())) return;
    const next = neighbour ?? this.neighbour(id);
    if (next && (await this.focusRow(next.id))) {
      this.landedOn = next.id;
      return;
    }
    this.renderRoot
      .querySelector<HTMLElement>('h1')
      ?.focus({ preventScroll: true });
  }

  /** The next request still open after this one, else the one before it. */
  private neighbour(id: string): InboxRow | undefined {
    const rows = this.pager?.rows ?? [];
    const at = rows.findIndex((row) => row.id === id);
    const gone = new Set(this.decided.map((line) => line.id));
    const open = (row: InboxRow): boolean =>
      row.id !== id &&
      !gone.has(row.id) &&
      !isHeld(row.id) &&
      row.state === 'waiting';
    return (
      rows.slice(at + 1).find(open) ??
      rows.slice(0, Math.max(at, 0)).reverse().find(open)
    );
  }

  private toggleSelected(row: InboxRow): void {
    const next = new Map(this.selected);
    if (next.has(row.id)) next.delete(row.id);
    else next.set(row.id, row);
    this.selected = next;
    this.bulkResult = '';
  }

  private clearSelection(): void {
    this.selected = new Map();
    this.bulkResult = '';
  }

  /**
   * Select the rows shown that need no reading first, or clear when all of
   * them already are.
   */
  private toggleAll(rows: readonly InboxRow[]): void {
    const pickable = rows.filter(selectedByAll);
    if (pickable.every((row) => this.selected.has(row.id))) {
      this.clearSelection();
      return;
    }
    this.selected = new Map(pickable.map((row) => [row.id, row]));
    this.bulkResult = '';
  }

  /**
   * Decide the selection after a confirm that names every row. Failed rows
   * stay selected with the reason, so a retry takes only those.
   */
  private async decideSelection(choice: BulkChoice): Promise<void> {
    await this.decideRows([...this.selected.values()], choice);
  }

  /** Decide a selection, or a group that was pressed as a whole. */
  private async decideRows(
    rows: InboxRow[],
    choice: BulkChoice,
    opener?: HTMLElement
  ): Promise<void> {
    // Selected before its own decision was pressed: that one is on its way.
    rows = rows.filter((row) => !isHeld(row.id) && !this.sending.has(row.id));
    if (!rows.length || this.bulkBusy) return;
    if (!bulkChoices(rows).includes(choice)) return;
    if (choice === 'dismiss') {
      await this.dismissSelection(rows);
      return;
    }
    const approve = choice === 'approve';
    const extensions = rows.filter((row) => row.kind === 'discoveries');
    const calls = rows.length - extensions.length;
    const noun = rows.length === 1 ? 'item' : 'items';
    // Every selected call needs its full evidence, even beyond the name
    // summary limit and when the row is outside the viewport.
    const content = document.createElement('div');
    content.dataset.inboxReview = '';
    renderPart(bulkReview(rows), content);
    const controller = (this.confirmation = new AbortController());
    const confirmed = await confirmDialog({
      content,
      signal: controller.signal,
      returnFocusOnCancel:
        opener ??
        (this.shadowRoot?.activeElement instanceof HTMLElement
          ? this.shadowRoot.activeElement
          : undefined),
      title: `${approve ? 'Approve' : 'Deny'} ${rows.length} ${noun}?`,
      message: consequence(approve, calls, extensions.length),
      confirmLabel: approve ? 'Approve' : 'Deny',
      variant: approve ? 'primary' : 'danger',
    });
    if (this.confirmation === controller) this.confirmation = undefined;
    content.replaceChildren();
    if (
      !confirmed ||
      !this.isConnected ||
      this.cache?.disposed ||
      controller.signal.aborted
    )
      return;
    if (
      // An extension is compared with its exact version again when it is sent.
      rows.some(
        (row) =>
          row.kind !== 'discoveries' &&
          this.selected.get(row.id)?.revision !== row.revision
      )
    ) {
      this.bulkResult = 'The selection changed. Review it again.';
      return;
    }
    this.bulkResult = '';
    let sent = rows;
    if (approve || extensions.length) {
      const deadline = rows
        .map((row) => row.deadline)
        .filter((at) => at !== null)
        .sort((a, b) => Date.parse(a) - Date.parse(b))[0];
      const waiting = calls
        ? holdApproval(
            rows.map((row) => row.id),
            deadline ?? null,
            approve
          )
        : holdExtensions(rows, approve).then(
            (left) => new Set(left.map(({ id }) => id))
          );
      this.undoableApprove = approve;
      if (rows.some((row) => isHeld(row.id))) {
        this.undoableBulk = rows.map((row) => row.id);
        await this.dialogClosed();
        await this.updateComplete;
        this.renderRoot
          .querySelector<HTMLElement>('[data-bulk-undo]')
          ?.focus({ preventScroll: true });
      }
      const going = await waiting;
      this.undoableBulk = undefined;
      sent = rows.filter((row) => going.has(row.id));
      if (!sent.length) {
        this.bulkResult = `Undone. Nothing was ${approve ? 'approved' : 'denied'}.`;
        return;
      }
    }
    this.bulkBusy = true;
    const finish = this.beginBatch(sent);
    try {
      const asked = sent.filter((row) => row.kind === 'approvals');

      const [{ done, failed, lost }, versions] = await Promise.all([
        asked.length
          ? runBulk(asked, choice)
          : ({ done: [], failed: [], lost: [] } as BulkOutcome),
        this.sendExtensions(
          sent.filter((row) => row.kind === 'discoveries'),
          approve
        ),
      ]);

      const moved: string[] = [];
      for (const { row, status, message = '' } of versions) {
        if (status === 'saved') done.push(row);
        else if (status === 'changed') moved.push(nameOf(row));
        else failed.push({ row, message });
      }

      // Kept above the page: these rows leave the list with the next read.
      for (const { row, status } of lost)
        void reportRefusal(row, approve, status);
      if (!this.isConnected || this.cache?.disposed) return;
      const verb = approve ? 'Approved' : 'Denied';
      const parts: string[] = [];
      this.removeCompleted(done);

      if (done.length) parts.push(`${verb} ${done.length}.`);
      if (lost.length)
        parts.push(
          `${lost.length} did not count: already decided. See the top of the page.`
        );
      if (moved.length)
        parts.push(
          `Could not ${approve ? 'approve' : 'deny'} ${moved.length}: ` +
            `${moved.join(', ')} changed since this list was read. ` +
            `Read ${moved.length === 1 ? 'it' : 'them'} again.`
        );
      if (failed.length) {
        const reasons = new Map<string, string[]>();
        for (const { row, message } of failed)
          reasons.set(message, [
            ...(reasons.get(message) ?? []),
            bulkName(row),
          ]);
        parts.push(
          `Could not ${approve ? 'approve' : 'deny'} ${failed.length}: ` +
            [...reasons]
              .map(([message, names]) => `${names.join(', ')} (${message})`)
              .join('; ') +
            '. ' +
            (opener ? 'They still wait.' : 'They stay selected.')
        );
      }
      this.bulkResult = parts.join(' ');
      if (!opener)
        this.selected = new Map(failed.map(({ row }) => [row.id, row]));
      else if (this.selected.size)
        this.selected = new Map(
          [...this.selected].filter(([id]) => !done.some((r) => r.id === id))
        );
      if (done.length || lost.length || moved.length) this.onChanged();
    } finally {
      finish();
      this.bulkBusy = false;
    }
  }

  /** Settle every optimistic change, including partial responses and disconnects. */
  private beginBatch(rows: readonly InboxRow[]): () => void {
    const pager = this.pager;
    const finish = rows.map((row) => {
      this.sending.add(row.id);
      this.adjustCounts(row, -1);
      return pendingDecision(undefined, row, false);
    });
    return () =>
      rows.forEach((row, index) => {
        const refused = this.completed.get(row.id) !== row.revision;
        finish[index](refused);
        if (this.pager === pager && this.sending.delete(row.id) && refused)
          this.adjustCounts(row, 1);
      });
  }

  /** Rows of a confirmed bulk approval that was not sent yet. */
  @state() private undoableBulk?: string[];
  private undoableApprove = true;

  /** Close the selection without deciding it, after saying what it affects. */
  private async dismissSelection(rows: InboxRow[]): Promise<void> {
    const controller = (this.confirmation = new AbortController());
    const confirmed = await confirmDialog({
      signal: controller.signal,
      returnFocusOnCancel:
        this.shadowRoot?.activeElement instanceof HTMLElement
          ? this.shadowRoot.activeElement
          : undefined,
      title: `Dismiss ${rows.length.toLocaleString()} ${rows.length === 1 ? 'item' : 'items'}?`,
      message: dismissConsequence(rows),
      confirmLabel: 'Dismiss',
      variant: rows.some(isRequestRow) ? 'danger' : 'primary',
    });
    if (this.confirmation === controller) this.confirmation = undefined;
    if (
      !confirmed ||
      !this.isConnected ||
      this.cache?.disposed ||
      controller.signal.aborted
    )
      return;
    this.bulkBusy = true;
    this.bulkResult = '';
    const finish = this.beginBatch(rows);
    try {
      const results = await dismissInboxItems(rows);
      if (!this.isConnected || this.cache?.disposed) return;
      this.bulkResult = dismissSummary(results);
      for (const result of results) {
        const row = rows.find((item) => item.id === result.id);
        if (row && result.result === 'dismissed')
          this.keepLine({
            id: row.id,
            text: `Dismissed: ${requestTitle(row)}`,
            undo: result.can_restore
              ? () => restoreAttentionItem(row.id).then(() => undefined)
              : undefined,
          });
      }
      const kept = new Set(
        results
          .filter(({ result }) => result === 'forbidden')
          .map(({ id }) => id)
      );
      // A changed row is read again before anybody selects it again.
      this.selected = new Map(
        rows.filter((row) => kept.has(row.id)).map((row) => [row.id, row])
      );
    } catch {
      this.bulkResult =
        'Could not confirm all of them. The list is read again; check it before you try again.';
      this.selected = new Map();
    } finally {
      finish();
      this.bulkBusy = false;
      if (this.isConnected && !this.cache?.disposed) {
        this.cache?.invalidate('console.home.inbox');
        window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
      }
    }
  }

  private onNoticeDismiss(event: CustomEvent<NoticeDismissDetail>): void {
    void this.dismiss(event.detail);
  }

  private set<K extends keyof InboxFilters>(
    key: K,
    value: InboxFilters[K]
  ): void {
    this.apply({ ...this.filters, [key]: value }, true);
  }

  /** One kind is a part of what the menu counts: name the part and the whole. */
  private partSentence(
    kind: InboxKind,
    waiting: number,
    counts: InboxCounts
  ): string {
    const name = INBOX_KINDS.find(([key]) => key === kind)?.[1] ?? 'Items';
    const all = counts.decisions ?? 0;
    const whole =
      DECISION_KINDS.has(kind) && all > waiting
        ? `, of ${all.toLocaleString()} requests that need your decision`
        : '';
    return `${name}: ${waiting.toLocaleString()} waiting for you${whole}.`;
  }

  private sentence(): unknown {
    if (this.showPolicyReviews && this.proposalId !== null)
      return 'Rule reviews are separate from the Inbox count.';
    const counts = this.counts;
    if (!counts)
      return this.countFailed ? 'Could not count the Inbox.' : skeletonStroke();
    const { state, kind, q, group } = this.filters;
    if (state === 'decided' && this.newer)
      return html`${this.newer === 1 ? '1 newer decision.' : `${this.newer >= CONSOLE_PAGE_SIZE ? 'At least ' : ''}${this.newer.toLocaleString()} newer decisions.`}
        <button
          class="link-button"
          type="button"
          @click=${() => void this.showNewer()}
        >
          Show ${this.newer === 1 ? 'it' : 'them'}
        </button>`;
    if (this.filters.others) {
      const n = counts.for_others ?? 0;
      if (state === 'decided')
        return n
          ? `${n.toLocaleString()} decided by others in this range.`
          : 'Nothing decided by others in this range.';
      return n === 1
        ? '1 request waits for other people. You can read it, not decide it.'
        : n
          ? `${n.toLocaleString()} requests wait for other people. You can read them, not decide them.`
          : 'Nothing waits for other people.';
    }
    if (state === 'decided')
      return closedText(counts.decided, this.filters.status);
    if (this.searchProposals?.count) {
      const total =
        matchedCount(counts, this.filters) + this.searchProposals.count;
      return `${counts.partial || this.searchProposals.more ? 'At least ' : ''}${total.toLocaleString()} matching ${total === 1 ? 'item' : 'items'}.`;
    }
    const preview = this.policies.preview;
    if (group === 'problems' && !kind) {
      const n = groupCount(counts, 'problems');
      return q
        ? `${n.toLocaleString()} matching ${n === 1 ? 'problem' : 'problems'}.`
        : n
          ? `${problemsText(counts).replace(/^a/, 'A')}.`
          : 'No problems.';
    }
    const waiting =
      (kind ? (counts.by_kind[kind] ?? 0) : groupCount(counts, 'requests')) +
      (preview?.count ?? 0);
    if (counts.partial)
      return waiting
        ? `At least ${waiting.toLocaleString()} waiting. Some sources reached their limit.`
        : 'Some sources reached their limit. The count is incomplete.';
    if (this.policies.visible) {
      if (waiting)
        return !preview || preview.partial
          ? `At least ${waiting.toLocaleString()} waiting for you.`
          : kind
            ? this.partSentence(kind, waiting, counts)
            : `${waiting.toLocaleString()} waiting for you.`;
      return preview?.failed
        ? 'Could not check all waiting items.'
        : skeletonStroke();
    }
    if (kind === 'approvals' && !waiting && !q)
      return 'No approvals to decide.';
    if (this.filters.routed) {
      const routed = counts.routed_to_me ?? 0;
      return routed
        ? `${routed.toLocaleString()} routed to you by name.`
        : 'Nothing is routed to you by name.';
    }
    if (!kind && !q && counts.decisions !== undefined)
      return groupCount(counts, 'requests') || counts.by_kind.discoveries
        ? decisionSentence(counts.decisions, 0, {
            ...inboxAsides(counts),
          })
        : 'Nothing needs your decision.';
    if (waiting && kind) return this.partSentence(kind, waiting, counts);
    return waiting
      ? `${waiting.toLocaleString()} waiting for you.`
      : kind || q
        ? 'No matching items waiting for you.'
        : 'Nothing is waiting for you.';
  }

  private renderHeader(): unknown {
    const decided = this.filters.state === 'decided';
    const rows = this.pager?.rows ?? [];
    const actionable = decided
      ? rows.length > 0
      : !!this.policies.preview?.first || rows.some(needsReview);
    const approvals =
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'view_approvals');
    const href = inboxHref({ ...this.filters, kind: 'approvals' });
    // A press that is reading, failed, found nothing or reached the end says
    // so in the line under the title, in place of the count (which the list
    // repeats), so the tabs and the list below never move.
    const policy = this.policies.preview?.first;
    const end =
      this.reviewEnd && (!policy || this.reviewedPolicy === policy.id);
    const shown = this.reviewLoading || end || this.reviewShown;
    const label = decided
      ? 'Open latest'
      : end
        ? 'Back to first'
        : this.reviewShown
          ? this.pager?.pageFailed
            ? 'Try again'
            : 'Keep looking'
          : 'Review next';
    return html`<header class=${this.stuck ? 'page-head stuck' : 'page-head'}>
      <h1 tabindex="-1">Inbox</h1>
      <div class="state page-state">
        <span role="status" class=${shown ? 'sr-only' : ''}
          >${shown ? nothing : this.sentence()}</span
        >${
          shown
            ? html`<span class="review-shown" aria-hidden="true"
                >${this.reviewLoading ? html`<sl-spinner></sl-spinner>` : nothing}${this.reviewSaid}</span
              >`
            : nothing
        }
      </div>
      <div class="review-said sr-only" role="status" aria-live="polite">
        ${this.reviewSaid}
      </div>
      <div class="page-actions header-actions">
        ${
          actionable
            ? html`<sl-button
                variant=${decided ? 'default' : 'primary'}
                size="medium"
                aria-busy=${this.reviewLoading ? 'true' : 'false'}
                @click=${() => this.reviewNext()}
                >${label}</sl-button
              >`
            : nothing
        }
        ${
          approvals
            ? html` <a
                  class="approvals-link"
                  href=${href}
                  aria-current=${this.filters.kind === 'approvals' ? 'page' : 'false'}
                  >All approvals</a
                >
                <sl-dropdown placement="bottom-end" hoist>
                  <sl-button slot="trigger" aria-label="More">
                    <sl-icon name="three-dots" label="More"></sl-icon>
                  </sl-button>
                  <sl-menu
                    @sl-select=${(
                      event: CustomEvent<{ item: { value: string } }>
                    ) =>
                      event.detail.item.value === 'routes'
                        ? Router.go('/console/inbox/approval-routes')
                        : this.set('kind', 'approvals')}
                    ><sl-menu-item value="approvals">All approvals</sl-menu-item
                    ><sl-menu-item value="routes"
                      >Approval routes</sl-menu-item
                    ></sl-menu
                  >
                </sl-dropdown>`
            : nothing
        }
      </div>
    </header>`;
  }

  private renderTabs(): unknown {
    const { state: current, routed, others, kind, group } = this.filters;
    const tab = (
      value: 'waiting' | 'decided',
      label: string,
      place?: InboxGroup | 'me'
    ) => {
      const next: InboxFilters = {
        ...this.filters,
        state: value,
        routed: place === 'me' || undefined,
        others: undefined,
        group: place === 'me' ? undefined : place,
        // A kind is listed in one place, so it does not come along.
        ...((place === 'me' || (kind && place && groupOf(kind) !== place)) && {
          kind: null,
        }),
      };
      const here =
        current === value &&
        !!routed === (place === 'me') &&
        (value === 'decided' ||
          !!routed ||
          (others ? place === 'requests' : group === place));
      return html`<a
        href=${inboxHref(next)}
        aria-current=${here ? 'page' : 'false'}
        @click=${(event: MouseEvent) => {
          if (event.metaKey || event.ctrlKey || event.shiftKey) return;
          event.preventDefault();
          this.apply(next, true);
        }}
        >${label}</a
      >`;
    };
    const { counts } = this;
    const toMe = counts?.routed_to_me;
    // One number per place, never a zero: an empty place needs no attention.
    const count = (n?: number): string =>
      n ? ` (${counts?.partial ? 'at least ' : ''}${n.toLocaleString()})` : '';
    return html`<nav class="tabs page-tabs" aria-label="Inbox">
      ${tab('waiting', 'Requests' + count(counts && groupCount(counts, 'requests')), 'requests')}
      ${tab('waiting', toMe ? `Routed to me (${toMe.toLocaleString()})` : 'Routed to me', 'me')}
      ${tab('waiting', 'Problems' + count(counts && groupCount(counts, 'problems')), 'problems')}
      ${tab('decided', 'Decided')}
      ${
        this.permissions !== undefined &&
        hasPermission(this.permissions, 'view_approvals')
          ? html`<a class="routes" href="/console/inbox/approval-routes"
              >Approval routes</a
            >`
          : nothing
      }
    </nav>`;
  }

  /** Whether any row in view can be decided or dismissed with others. */
  private get selectable(): boolean {
    if (this.filters.state !== 'waiting') return false;
    return (this.pager?.rows ?? []).some(selectable);
  }

  /** Checkboxes show once the person asks to decide several rows at once. */
  private get selecting(): boolean {
    return (this.picking || this.selected.size > 0) && this.selectable;
  }

  @state() private picking = false;

  private renderSelectSeveral(): unknown {
    return this.selectable && !this.selecting
      ? html`<button
          type="button"
          class="link-button"
          data-select-several
          @click=${async () => {
            this.picking = true;
            await this.updateComplete;
            this.renderRoot
              .querySelector<HTMLElement>('.bulk .pick-all input')
              ?.focus();
          }}
        >
          Select several
        </button>`
      : nothing;
  }

  private renderBulkBar(rows: readonly InboxRow[]): unknown {
    if (this.undoableBulk)
      return html`<div class="bulk" role="group" aria-label="Bulk decisions">
        <span role="status"
          ><hold-countdown .until=${heldUntil(this.undoableBulk[0])}
            >${this.undoableApprove ? 'Approving' : 'Denying'}
            ${this.undoableBulk.length.toLocaleString()}</hold-countdown
          >. Nothing is decided yet.</span
        >
        <sl-button
          size="small"
          data-bulk-undo
          @click=${() => undoHeld(...(this.undoableBulk ?? []))}
          >Undo</sl-button
        >
      </div>`;
    // With groups the control ends the heading line and takes no line itself.
    if (!this.selecting)
      return html`${this.filters.kind && this.selectable ? html`<div class="bulk quiet">${this.renderSelectSeveral()}</div>` : nothing}${this.renderBulkResult()}`;
    const count = this.selected.size;
    const pickable = rows.filter(selectedByAll);
    const unread = rows.filter(selectable).length - pickable.length;
    const matched = this.counts && matchedCount(this.counts, this.filters);
    const below = Math.max(0, (matched ?? 0) - rows.length);
    const all =
      pickable.length > 0 && pickable.every((row) => this.selected.has(row.id));
    const choices = bulkChoices([...this.selected.values()]);
    return html`<div class="bulk" role="group" aria-label="Bulk decisions">
        <label class="pick-all">
          <input
            type="checkbox"
            .checked=${all}
            .indeterminate=${count > 0 && !all}
            @change=${() => this.toggleAll(rows)}
          />
          ${count ? `${count.toLocaleString()} selected` : `Select the ${pickable.length.toLocaleString()} shown`}
        </label>
        ${
          unread || (all && below)
            ? html`<span class="hint" data-left-out
                >${[
                  unread
                    ? `${unread.toLocaleString()} left out: read ${unread === 1 ? 'it' : 'them'} first.`
                    : '',
                  all && below
                    ? `${below.toLocaleString()} more ${below === 1 ? 'is' : 'are'} not shown.`
                    : '',
                ]
                  .filter(Boolean)
                  .join(' ')}</span
              >`
            : nothing
        }
        ${
          count
            ? html`${choices.length ? nothing : html`<span role="status">These items cannot be decided together.</span>`}${choices.map(
                  (choice) =>
                    html`<sl-button
                      size="small"
                      variant=${choice === 'approve' ? 'success' : 'default'}
                      aria-busy=${this.bulkBusy}
                      ?disabled=${this.bulkBusy}
                      @click=${() => this.decideSelection(choice)}
                      >${{ dismiss: 'Dismiss', approve: 'Approve', deny: 'Deny' }[choice]}
                      ${count.toLocaleString()}</sl-button
                    >`
                )}
                <sl-button
                  size="small"
                  variant="text"
                  ?disabled=${this.bulkBusy}
                  @click=${() => this.clearSelection()}
                  >Clear</sl-button
                >`
            : !this.letterKeys
              ? nothing
              : html`<span class="hint">Press X on a row to select it.</span>
                  <sl-button
                    size="small"
                    variant="text"
                    @click=${() => (this.picking = false)}
                    >Done</sl-button
                  >`
        }
      </div>
      ${this.renderBulkResult()}`;
  }

  private renderBulkResult(): unknown {
    return this.bulkResult
      ? html`<div
          class="bulk-result"
          role=${/Could not|did not count/.test(this.bulkResult) ? 'alert' : 'status'}
        >
          ${this.bulkResult}
        </div>`
      : nothing;
  }

  private renderFilters(): unknown {
    const pager = this.pager;
    const extra = this.searchProposals?.count ?? 0;
    const shown =
      (pager?.rows.filter((row) => !this.sending.has(row.id)).length ?? 0) +
      extra;
    const partial =
      (this.searchProposals?.more || this.counts?.partial) &&
      this.filters.state === 'waiting';
    const matched = this.counts
      ? matchedCount(this.counts, this.filters) + extra
      : undefined;
    const hold =
      this.filters.q.startsWith('governor-hold:') &&
      this.filters.q === this.linkedItem();
    const tools = new Set(this.counts?.tools ?? []);
    if (this.filters.tool) tools.add(this.filters.tool);
    const history =
      this.filters.state === 'decided' &&
      (!this.filters.kind ||
        ['questions', 'approvals'].includes(this.filters.kind));
    const active = [
      this.filters.kind,
      this.filters.status,
      this.filters.tool,
      this.filters.range !== '30d',
    ].filter(Boolean).length;
    // Shoelace option values cannot contain spaces. Keep the actual tool
    // name intact in the label, URL, count and list requests.
    const select = (
      label: string,
      value: string,
      choices: readonly (readonly [string, string])[],
      change: (value: string) => void
    ) =>
      html` <sl-select
        aria-label=${label}
        size="small"
        hoist
        .value=${encodeURIComponent(value)}
        @sl-change=${(event: Event) => {
          const value = (event.currentTarget as SlSelect).value;
          if (typeof value === 'string') change(decodeURIComponent(value));
        }}
      >
        ${choices.map(([key, text]) => html`<sl-option value=${encodeURIComponent(key)}>${text}</sl-option>`)}
      </sl-select>`;
    return html`<div class="filters page-bar">
      ${
        hold
          ? html`<sl-button size="small" @click=${() => this.set('q', '')}
              >Show all holds and limits</sl-button
            >`
          : html`<input
              type="search"
              aria-label="Search Inbox"
              placeholder="Search Inbox"
              maxlength="200"
              .value=${this.filters.q}
              @input=${(event: Event) => {
                const value = (event.target as HTMLInputElement).value;
                clearTimeout(this.searchTimer);
                this.searchTimer = window.setTimeout(
                  () => this.set('q', value.trim()),
                  250
                );
              }}
            />`
      }
      <sl-button
        class="filter-toggle"
        size="small"
        aria-controls="inbox-choices"
        aria-expanded=${String(this.filtersOpen)}
        @click=${() => (this.filtersOpen = !this.filtersOpen)}
        >Filters${active ? ` (${active})` : ''}</sl-button
      >
      <div
        id="inbox-choices"
        class=${this.filtersOpen ? 'choices open' : 'choices'}
      >
        ${select('Kind', this.filters.kind ?? '', [['', this.filters.group === 'problems' ? 'All problems' : this.filters.group ? 'All requests' : 'All kinds'], ...INBOX_KINDS.filter(([key]) => !this.filters.group || groupOf(key) === this.filters.group)], (value) => this.set('kind', (value || null) as InboxKind | null))}
        ${
          history
            ? html`
                ${select('Status', this.filters.status ?? '', [['', 'All statuses'], ...INBOX_STATUSES], (value) => this.set('status', value || undefined))}
                ${select('Tool', this.filters.tool ?? '', [['', 'All tools'], ...[...tools].map((name) => [name, name] as const)], (value) => this.set('tool', value || undefined))}
              `
            : nothing
        }
        ${select(
          'Range',
          this.filters.range,
          INBOX_RANGES.filter(
            // Waiting items have no age limit, so only Decided offers all time.
            (range) => range !== 'all' || this.filters.state === 'decided'
          ).map((range) => [range, range === 'all' ? 'All time' : range]),
          (value) => this.set('range', value as InboxRange)
        )}
      </div>
      ${
        this.filters.kind === 'limits' && this.canManageBudgets
          ? html`<sl-button
              size="small"
              @click=${() => (this.spendAlerts = true)}
              >Spend alerts</sl-button
            >`
          : nothing
      }
      ${
        currentConsoleSession()?.enabled
          ? html`<span class="pin-slot"
              ><pin-view .pin=${inboxPin(this.filters)}></pin-view
            ></span>`
          : nothing
      }
      <span class="count" data-skeleton-count role="status" aria-live="polite"
        >${
          matched === undefined ||
          (matched === 0 && this.policies.visible && !partial)
            ? ''
            : partial && matched === 0
              ? 'Count incomplete'
              : `${this.policies.preview?.first ? 'Other items · ' : ''}${Math.min(shown, matched).toLocaleString()} of ${partial ? 'at least ' : ''}${matched.toLocaleString()}`
        }</span
      >
    </div>`;
  }

  private renderBody(row: InboxRow): unknown {
    if (isWorkerRow(row))
      return html`<inbox-worker
        .row=${row}
        .permissions=${this.permissions}
      ></inbox-worker>`;
    switch (row.kind) {
      case 'approvals':
      case 'questions':
        return html`<inbox-decision .row=${row}></inbox-decision>`;
      case 'access':
        return html`<inbox-access
          .row=${row}
          @inbox-access-decide=${(
            event: CustomEvent<{ requestId: string; approved: boolean }>
          ) => {
            if (
              row.eligible &&
              row.state === 'waiting' &&
              event.detail.requestId === row.evidence.request_id
            )
              this.accessLaunch = {
                request: event.detail.requestId,
                decline: !event.detail.approved,
              };
          }}
        ></inbox-access>`;
      case 'discoveries':
        return html`<inbox-discovery .row=${row}></inbox-discovery>
          ${this.renderExtensionStep(row)}`;
      default:
        return html`<inbox-notice
          .row=${row}
          .permissions=${this.permissions}
          .summaryInHeader=${true}
        ></inbox-notice>`;
    }
  }

  /**
   * The heading above the first row of each group: requests for a decision,
   * then notices by kind. The server already orders the rows this way.
   */
  private renderGroup(
    rows: readonly InboxRow[],
    index: number,
    start: number
  ): unknown {
    if (this.filters.state !== 'waiting' || this.filters.kind) return nothing;
    const title = groupTitle(rows[index]);
    const before = index ? groupTitle(rows[index - 1]) : null;
    if (title === before) return nothing;
    const first = start + index === 0;
    const letters =
      title === DECISION_GROUP
        ? 'J and K move · X select · A approve or review · D deny with a reason · Tab to a button, Enter to press it'
        : this.filters.others
          ? 'J and K move'
          : 'J and K move · X select';
    return html`<div class="group">
      <h2>${title}</h2>
      ${
        first
          ? html`<div class="keys">
              ${this.letterKeys ? html`<span aria-hidden="true">${letters}</span>` : nothing}
              <sl-switch
                size="small"
                ?checked=${this.letterKeys}
                @sl-change=${(event: Event) => {
                  this.letterKeys = (event.currentTarget as SlSwitch).checked;
                  saveLetterKeys(this.letterKeys);
                }}
                >Letter keys</sl-switch
              >
            </div>`
          : nothing
      }
      ${first ? this.renderSelectSeveral() : nothing}
    </div>`;
  }

  /** When the rows last changed place, so a press in flight is not a vote. */
  private movedAt = -Infinity;
  private order = '';

  /** Reserve the measured action column when the form replaces its button. */
  private readonly actionWidths = new Map<string, number>();
  private readonly dismissing = new Set<string>();

  private renderActs(row: InboxRow, open: boolean): unknown {
    const sending = this.sending.has(row.id);
    const dismissing = this.dismissing.has(row.id);
    if (sending && this.bulkBusy)
      return html`<span class="acts" role="status">Sending…</span>`;
    const decision = open || dismissing ? nothing : this.renderRowActions(row);
    if (!row.can_dismiss && (!open || !this.actionWidths.has(row.id)))
      return decision;
    const width = this.actionWidths.get(row.id);
    const reserve =
      (open || dismissing) && width
        ? `width:${width}px;justify-content:flex-start`
        : nothing;
    return html`<div class="acts" style=${reserve}>
      ${row.can_dismiss && (!sending || dismissing) ? html`<inbox-dismiss .row=${row} .movedAt=${this.movedAt}></inbox-dismiss>` : nothing}
      ${decision}
    </div>`;
  }

  private renderRowActions(row: InboxRow): unknown {
    if (row.state === 'waiting' && row.eligible) {
      const step = this.renderNextStep(row);
      if (step) return step;
    }
    if (!DECISION_KINDS.has(row.kind) || !row.eligible) return nothing;
    if (row.state !== 'waiting' || (row.evidence as { own?: boolean }).own)
      return nothing;
    if (canDecideByKey(row))
      return html`<inbox-decision
        bar
        .row=${row}
        .movedAt=${this.movedAt}
        @inbox-review=${(event: CustomEvent<{ reason?: boolean } | null>) => {
          event.preventDefault();
          if (this.keyReview === row.id && !event.detail?.reason)
            void this.reviewByKey(row);
          else void this.openRow(row, event.detail?.reason);
        }}
      ></inbox-decision>`;
    const answerable =
      row.kind === 'questions' && row.evidence.can_answer !== false;
    const label = answerable ? 'Answer' : 'Review';
    return html`<sl-button
      class="open-row"
      variant="primary"
      size="small"
      aria-label=${`${label}: ${requestTitle(row)}`}
      @click=${() => void this.openRow(row)}
      >${label}</sl-button
    >`;
  }

  /** The suggested step of a row that is not an answer to a held call. */
  private renderNextStep(row: InboxRow): unknown {
    const e = row.evidence as Record<string, unknown>;
    const about = requestTitle(row);
    const link = (label: string, href: string): unknown =>
      html`<sl-button
        class="open-row"
        size="small"
        href=${href}
        aria-label=${`${label}: ${about}`}
        >${label}</sl-button
      >`;
    if (row.kind === 'discoveries') {
      if (e.extension_kind === 'inventory')
        return html`<sl-button
          size="small"
          class="open-row"
          @click=${() => void this.openRow(row)}
          >View inventory</sl-button
        >`;
      if (e.extension_kind === 'device')
        return /^[0-9a-f]{64}$/.test(String(e.fingerprint))
          ? link(
              'Check evidence',
              `/console/devices/${String(e.fingerprint)}?tab=evidence`
            )
          : undefined;
      if (stepOf(row) !== 'review')
        return this.renderExtensionStep(row, opensFirst(row));
      return mayDecideExtensions() && e.agent_kind && !e.evidence_only
        ? link('Review', extensionReviewHref(row))
        : undefined;
    }
    if (row.kind === 'steps' && e.step)
      return link(
        'Open step',
        `/console/plan#${encodeURIComponent(String(e.step))}`
      );
    if (row.kind !== 'access') return undefined;
    if (e.server_request)
      return link(
        'Connect',
        `/console/tools?dialog=connect&server_request=${encodeURIComponent(String(e.request_id))}`
      );
    if (e.proposal && e.refused_case_id)
      return link(
        'Review rule',
        `/console/rules/edit?from_approval=${encodeURIComponent(String(e.refused_case_id))}&proposal=${encodeURIComponent(String(e.request_id))}`
      );
    if (!e.request_id || e.own) return undefined;
    // Both open the dialog that says what this allows and asks again.
    const decide = (decline: boolean, label: string): unknown =>
      html`<sl-button
        class="open-row"
        size="small"
        aria-label=${`${label}: ${about}`}
        @click=${() =>
          (this.accessLaunch = { request: String(e.request_id), decline })}
        >${label}</sl-button
      >`;
    return html`<div class="acts">
      ${decide(true, 'Deny')}${decide(false, e.agent_access ? 'Review access' : 'Give access')}
    </div>`;
  }

  private renderExtensionStep(row: InboxRow, look = false): unknown {
    if (stepOf(row) === 'review' || !mayDecideExtensions()) return nothing;
    return html`<inbox-extension-step
      .rows=${[row]}
      .about=${row.title}
      .look=${look}
      @inbox-extension-look=${() => void this.openRow(row)}
      .problem=${this.problems.get(row.id) ?? ''}
      .busy=${this.deciding.has(row.id)}
      .movedAt=${this.movedAt}
    ></inbox-extension-step>`;
  }

  /** One element for the whole visit: rows above it come and go. */
  private checks?: InboxRiskChecks;

  /** The suggestion above the first extension of the list. */
  private renderChecks(at: number): unknown {
    const rows = this.pager?.rows ?? [];
    const { state, q, others, routed } = this.filters;
    if (
      rows[at]?.kind !== 'discoveries' ||
      rows[at - 1]?.kind === 'discoveries' ||
      state !== 'waiting' ||
      q ||
      others ||
      routed ||
      !mayDecideExtensions()
    )
      return nothing;
    return (this.checks ??= document.createElement('inbox-risk-checks'));
  }

  private onApproveClear = (
    event: CustomEvent<{ rows: InboxRow[]; opener: HTMLElement }>
  ): void => {
    const { rows, opener } = event.detail;
    void this.decideRows(rows, 'approve', opener);
  };

  /**
   * One line above extensions that belong together, with one step for all of
   * them that can be read here. They follow each other in the served order.
   */
  private renderAlike(at: number, first: boolean): unknown {
    const rows = this.pager?.rows ?? [];
    if (rows[at]?.kind !== 'discoveries') return nothing;
    const key = (row?: InboxRow): string | undefined =>
      row && this.alikeOf(row)?.key;
    const of = (one?: string): InboxRow[] =>
      one ? rows.filter((row) => key(row) === one) : [];
    const group = this.alikeOf(rows[at]);
    const before = key(rows[at - 1]);
    if (group && before === group.key && !first) return nothing;
    const alike = of(group?.key);
    if (!group || alike.length < 2)
      // A group ends here, or this row would read as a part of it.
      return of(before).length > 1
        ? html`<div class="alike"><h3>${nameOf(rows[at])}</h3></div>`
        : nothing;
    // A held row already has its decision: the group takes only the others.
    const held = alike.every((row) => isHeld(row.id));
    const free = alike.filter(selectable);
    // What opens first is approved one by one. Denying needs no look.
    const plain = free.filter((row) => !opensFirst(row));
    const denyOnly = !held && plain.length < 2;
    const open = held ? alike : denyOnly ? free : plain;
    const total = Math.max(group.count ?? 0, alike.length);
    const title = alikeTitle(group);
    const facts = [
      `${total.toLocaleString()} items`,
      total > alike.length && `${alike.length.toLocaleString()} shown`,
      open.length > 1 &&
        open.length < alike.length &&
        `${(alike.length - open.length).toLocaleString()} to decide one by one`,
      needsLook(rows[at]) && 'look at these first',
    ].filter(Boolean);
    return html`<div class="alike" data-alike=${group.key}>
      <h3>${title} <small>${facts.join(' · ')}</small></h3>
      ${
        open.length > 1
          ? html`<inbox-extension-step
              .rows=${open}
              .denyOnly=${denyOnly}
              .about=${title}
              .busy=${open.some((row) => this.deciding.has(row.id))}
              .movedAt=${this.movedAt}
            ></inbox-extension-step>`
          : nothing
      }
    </div>`;
  }

  private alikeOf(row: InboxRow) {
    return row.kind === 'discoveries' && row.state === 'waiting'
      ? evidenceOf(row).group
      : undefined;
  }

  /** Open a request that A may not approve unread. The next A decides it. */
  private async reviewByKey(row: InboxRow): Promise<void> {
    this.keyReview = undefined;
    this.keyReviewedAt = performance.now();
    await this.openRow(row);
    const button = this.renderRoot.querySelector<HTMLElement>(
      `article[data-id="${CSS.escape(row.id)}"] .row`
    );
    if (button?.matches(':focus')) this.decisionKeys.choose(button, row.id);
  }

  /** Open a row from its button and go to the first thing to read or do. */
  private async openRow(row: InboxRow, reason = false): Promise<void> {
    if (!this.expanded.has(row.id)) this.toggle(row);
    await this.updateComplete;
    if (row.kind === 'questions' && !reason) {
      const host = this.renderRoot.querySelector(
        `article[data-id="${CSS.escape(row.id)}"] .body inbox-worker, article[data-id="${CSS.escape(row.id)}"] .body inbox-decision`
      ) as LitElement | null;
      await host?.updateComplete;
      const panel = host?.shadowRoot?.querySelector('question-answer-panel');
      await panel?.updateComplete;
      const input = (panel ?? host)?.shadowRoot?.querySelector<HTMLElement>(
        'sl-textarea,sl-radio-group,sl-button'
      );
      if (input) {
        input.focus();
        return;
      }
    }
    if (reason) {
      const body = this.renderRoot.querySelector<InboxDecision>(
        `article[data-id="${CSS.escape(row.id)}"] .body inbox-decision`
      );
      await body?.updateComplete;
      await body?.askReason();
      return;
    }
    this.renderRoot
      .querySelector<HTMLElement>(
        `article[data-id="${CSS.escape(row.id)}"] .row`
      )
      ?.focus({ preventScroll: true });
  }

  private renderRow(row: InboxRow, index: number): unknown {
    const open = this.expanded.has(row.id);
    const bodyId = `body-${row.id}`;
    const pick = selectable(row);
    const picked = this.selected.has(row.id);
    return html`<article
      data-id=${row.id}
      aria-posinset=${this.windowStart + index + 1}
      aria-setsize=${this.pager?.count?.matched ?? -1}
      id=${`item-${row.id}`}
      class=${picked ? 'picked' : ''}
    >
      <div class="line">
        ${
          this.selecting
            ? html`<label class="pick"
                >${
                  pick
                    ? html`<input
                        type="checkbox"
                        .checked=${picked}
                        aria-label=${`Select ${requestTitle(row)}`}
                        @change=${() => this.toggleSelected(row)}
                      />`
                    : nothing
                }</label
              >`
            : nothing
        }
        <button
          type="button"
          class=${row.state === 'decided' ? 'row history' : 'row'}
          aria-expanded=${open ? 'true' : 'false'}
          aria-controls=${bodyId}
          aria-keyshortcuts=${pick ? 'X' : nothing}
          @click=${(event: MouseEvent) => {
            this.toggle(row);
            if (event.detail === 1)
              this.decisionKeys.choose(
                event.currentTarget as HTMLElement,
                row.id
              );
          }}
        >
          <sl-icon
            name=${KIND_ICON[row.kind] ?? 'circle'}
            aria-hidden="true"
          ></sl-icon>
          <span>
            ${
              this.fresh.has(row.id)
                ? html`<span class="dot" title="New since your last visit"
                    ><span class="sr-only">New. </span></span
                  >`
                : nothing
            }<span class="title"
              >${row.state === 'decided' ? decidedTitle(row) : requestTitle(row)}</span
            ><br />
            <span class="detail">${riskWords(row)}${rowDetail(row)}</span>
          </span>
          <span class="meta">${rowMeta(row)}</span>
        </button>
        ${this.renderActs(row, open)}
        <sl-icon
          class="chevron"
          name="chevron-right"
          aria-hidden="true"
          @click=${() => this.toggle(row)}
        ></sl-icon>
      </div>
      ${disclose(open, () => html`<div class=${this.selecting ? 'body picking' : 'body'} id=${bodyId} ?inert=${this.dismissing.has(row.id)}>${this.renderBody(row)}${notificationReceipts(row)}</div>`)}
    </article>`;
  }

  private renderSkeleton(): unknown {
    return html`<div
      class="list"
      aria-busy="true"
      aria-label="Loading the Inbox"
    >
      <div class="loading-label">
        Loading
        ${this.filters.state === 'decided' ? 'decision history' : 'waiting items'}…
      </div>
      ${[0, 1, 2].map(
        () =>
          html`<div class="skeleton-row" data-skeleton-row>
            ${skeletonStroke()}${skeletonStroke()}
          </div>`
      )}
    </div>`;
  }

  /** Move between two-page windows, mounting the destination before focus. */
  private async moveWindow(direction: 1 | -1): Promise<void> {
    const pager = this.pager;
    if (!pager || pager.loading) return;
    const end = Math.min(
      this.windowStart + 2 * CONSOLE_PAGE_SIZE,
      pager.rows.length
    );
    if (direction === 1 && end === pager.rows.length) await pager.loadMore();
    if (pager !== this.pager || pager.pageFailed) return;
    const target =
      direction === 1 ? end : Math.max(0, this.windowStart - CONSOLE_PAGE_SIZE);
    this.windowStart = Math.max(
      0,
      target - (direction === 1 ? CONSOLE_PAGE_SIZE : 0)
    );
    await this.updateComplete;
    const id = pager.rows[target]?.id;
    const row = id
      ? this.renderRoot.querySelector<HTMLElement>(
          `article[data-id="${CSS.escape(id)}"] .row`
        )
      : null;
    row?.focus({ preventScroll: true });
    row?.scrollIntoView({ block: 'nearest' });
  }

  /** What waits beside approvals: each part by its own name and number. */
  private renderOtherParts(): unknown {
    const { counts } = this;
    if (!counts) return undefined;
    const least = counts.partial ? 'at least ' : '';
    const requests =
      groupCount(counts, 'requests') - (counts.by_kind.approvals ?? 0);
    const found = counts.by_kind.discoveries ?? 0;
    const parts = [
      requests > 0 && {
        href: inboxHref({ ...this.filters, kind: null, group: 'requests' }),
        text: `${least}${requests.toLocaleString()} other request${requests === 1 ? '' : 's'}`,
      },
      groupCount(counts, 'problems') > 0 && {
        href: inboxHref({ ...this.filters, kind: null, group: 'problems' }),
        text: problemsText(counts),
      },
      found > 0 && {
        href: '/console/inbox?kind=discoveries',
        text: `${least}${found.toLocaleString()} new or changed extension${found === 1 ? '' : 's'}`,
      },
    ].filter((part) => !!part);
    if (!parts.length) return undefined;
    return html`<p>
      Not approvals, and also waiting:
      ${parts.map(
        ({ href, text }, i) =>
          html`${i ? ', ' : ''}<a data-part href=${href}>${text}</a>`
      )}.
    </p>`;
  }

  /** An empty place names what waits in the other one, and links to it. */
  private renderElsewhere(): unknown {
    const { group, state, q, others, routed } = this.filters;
    const { counts } = this;
    if (state !== 'waiting' || others || !counts) return undefined;
    const unnamed = !!routed && groupCount(counts, 'requests') > 0;
    const other: InboxGroup =
      group === 'problems' || unnamed ? 'requests' : 'problems';
    const n = groupCount(counts, other);
    if (!n) return undefined;
    const next: InboxFilters = {
      ...this.filters,
      kind: null,
      routed: undefined,
      group: other,
    };
    return html`<a
      data-elsewhere
      href=${inboxHref(next)}
      @click=${(event: MouseEvent) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey) return;
        event.preventDefault();
        this.apply(next, true);
      }}
      >${
        other === 'problems'
          ? `See ${problemsText(counts)}${q ? ' that match' : ''}`
          : `See ${n.toLocaleString()} request${n === 1 ? '' : 's'}${q ? ' that match' : ''}${unnamed ? ` that ${n === 1 ? 'does' : 'do'} not name you` : ''}`
      }</a
    >`;
  }

  /** Someone who may see other people's requests hears how many there are. */
  private renderOthers(): unknown {
    const { state, kind, group, others } = this.filters;
    const n = this.counts?.for_others ?? 0;
    if (
      !n ||
      others ||
      group === 'problems' ||
      (kind && !['approvals', 'questions'].includes(kind))
    )
      return nothing;
    const decided = state === 'decided';
    const next: InboxFilters = {
      ...this.filters,
      kind: decided ? kind : null,
      routed: undefined,
      group: undefined,
      others: true,
    };
    return html`<p class="for-others">
      <a
        data-others
        href=${inboxHref(next)}
        @click=${(event: MouseEvent) => {
          if (event.metaKey || event.ctrlKey || event.shiftKey) return;
          event.preventDefault();
          this.apply(next, true);
        }}
        >${n.toLocaleString()}
        ${
          decided
            ? 'decided by others'
            : `request${n === 1 ? ' waits' : 's wait'} for others`
        }</a
      >
    </p>`;
  }

  private renderList(): unknown {
    const pager = this.pager;
    // Deciding the last item leaves an empty list, never an empty answer.
    return html`${pager?.ready && !pager.rows.length ? this.renderDecided(null) : nothing}${this.renderRows()}`;
  }

  private renderRows(): unknown {
    const pager = this.pager;
    if (!pager) return this.renderSkeleton();
    if (pager.pageFailed && !pager.rows.length)
      return html`<div role="alert">
        Could not load the Inbox.
        <sl-button size="small" @click=${() => pager.retry()}>Retry</sl-button>
      </div>`;
    if (!pager.ready) return this.renderSkeleton();
    if (!pager.rows.length) {
      if (
        this.policies.visible ||
        (this.canReviewPolicies &&
          this.showPolicyReviews &&
          proposalPrefix(this.filters.q))
      )
        return nothing;
      if (this.counts?.partial && this.filters.state === 'waiting')
        return html`<p class="empty">No matches in the available items.</p>`;
      if (
        this.filters.state === 'waiting' &&
        this.filters.kind === 'approvals' &&
        !this.filters.q &&
        this.filters.range === '30d'
      ) {
        if (!this.counts && !this.countFailed) return this.renderSkeleton();
        return html`<div class="empty">
          ${
            this.renderOtherParts() ??
            html`<p>Requests for you will appear here.</p>
              <a href="/console/inbox">Open Inbox</a>`
          }
          ${this.renderOthers()}
        </div>`;
      }
      const filtered = Boolean(
        this.filters.kind ||
        this.filters.status ||
        this.filters.tool ||
        this.filters.q ||
        this.filters.range !== '30d'
      );
      return filtered
        ? html`<div class="empty">
            <p>Nothing matches these filters.</p>
            <sl-button
              size="small"
              @click=${() =>
                this.apply(
                  {
                    state: this.filters.state,
                    group: this.filters.group,
                    routed: this.filters.routed,
                    others: this.filters.others,
                    kind: null,
                    q: '',
                    range: '30d',
                  },
                  true
                )}
              >Clear filters</sl-button
            >
            ${this.renderElsewhere()} ${this.renderOthers()}
          </div>`
        : html`<div class="empty">
            <p>
              ${
                this.filters.others
                  ? 'Requests for other people will appear here.'
                  : this.filters.state === 'decided'
                    ? 'Decisions you make will appear here.'
                    : this.filters.group === 'problems'
                      ? 'Failures, limits and setup gaps will appear here.'
                      : 'Requests for you will appear here.'
              }
            </p>
            ${this.renderElsewhere() ?? html`<a href="/console">Go Home</a>`}
            ${this.renderOthers()}
          </div>`;
    }
    const start = this.windowStart < pager.rows.length ? this.windowStart : 0;
    const rows = pager.rows.slice(start, start + 2 * CONSOLE_PAGE_SIZE);
    const more = pager.hasMore || start + rows.length < pager.rows.length;
    return html`${
        start > 0
          ? html`<div class="more">
              <sl-button size="small" @click=${() => this.moveWindow(-1)}
                >Previous 50</sl-button
              >
            </div>`
          : nothing
      }
      ${this.renderBulkBar(rows)}
      <div
        class="list"
        @click=${this.rememberLink}
        @keydown=${this.onKeydown}
        @focusin=${this.rememberRow}
        @inbox-sending=${this.onSending}
        @inbox-decided=${this.onDecided}
        @inbox-undone=${this.onUndone}
        @inbox-extension-step=${this.onExtensionStep}
        @inbox-risk-checked=${() => this.onChanged()}
        @inbox-risk-approve=${this.onApproveClear}
        @inbox-notice-dismiss=${this.onNoticeDismiss}
        @inbox-spend-alerts=${() => (this.spendAlerts = true)}
      >
        ${start ? nothing : this.renderDecided(null, true)}
        ${repeat(
          rows,
          (row) => row.id,
          (row, index) =>
            html`${this.renderGroup(rows, index, start)}${!index && !start ? this.renderDecided(null) : nothing}${this.renderChecks(start + index)}${this.renderAlike(start + index, index === 0)}${this.renderRow(row, index)}${this.renderDecided(row.id)}`
        )}
      </div>
      ${more ? nothing : this.renderOthers()}
      ${
        pager.pageFailed
          ? html`<div role="alert">
              Could not load more of the Inbox.
              ${pager.staleSince ? html`Showing items from ${formatRelativeTime(new Date(pager.staleSince).toISOString())}.` : nothing}
              <sl-button size="small" @click=${() => pager.retry()}
                >Retry</sl-button
              >
            </div>`
          : nothing
      }
      ${
        more
          ? keyed(
              start + rows.length,
              html`<div class="more">
                <sl-button
                  size="small"
                  ?disabled=${pager.loading && !pager.loadingMore}
                  ?loading=${pager.loadingMore}
                  @click=${() => this.moveWindow(1)}
                  >Show ${CONSOLE_PAGE_SIZE} more</sl-button
                >
              </div>`
            )
          : nothing
      }`;
  }

  /** Worker rows that need nobody any more, folded, on the whole list only. */
  private renderEarlier(): unknown {
    const { state, others, routed, kind, q } = this.filters;
    if (state !== 'waiting' || others || routed || kind || q) return nothing;
    return html`<inbox-earlier
      .count=${this.counts?.earlier ?? 0}
      .permissions=${this.permissions}
    ></inbox-earlier>`;
  }

  private renderDismissed(): unknown {
    if (
      this.filters.state !== 'waiting' ||
      this.filters.others ||
      !this.dismissed.length ||
      this.permissions === undefined ||
      !hasPermission(this.permissions, 'manage_agents')
    )
      return nothing;
    return html`<details class="dismissed">
      <summary>Dismissed (${this.dismissed.length})</summary>
      <ul>
        ${this.dismissed.map(
          (row) =>
            html`<li>
              ${requestTitle(row)} ·
              ${
                row.reason === 'snoozed'
                  ? `Hidden until ${row.snooze_until ? formatLocalDateTime(row.snooze_until) : 'later'}`
                  : row.reason === 'fixed'
                    ? isWorkerRow(row)
                      ? 'Marked as handled'
                      : 'Marked as fixed'
                    : 'Expected, not told again'
              }
              ${row.dismissed_at ? html` · ${formatRelativeTime(row.dismissed_at)}` : nothing}
              <sl-button
                size="small"
                variant="text"
                @click=${() => this.restore(row)}
                >Restore</sl-button
              >
            </li>`
        )}
      </ul>
    </details>`;
  }

  /**
   * Check again after a refused read. A newer live session (the frame
   * already moved on) gets a fresh Inbox in place; otherwise the page is
   * reloaded so access is read from scratch. Only the person's press does
   * this: there is no automatic retry.
   */
  private recheck = (): void => {
    const session = currentConsoleSession();
    if (session && session.cache !== this.cache && this.parentNode) {
      const fresh = document.createElement('inbox-view');
      fresh.location = this.location;
      this.replaceWith(fresh);
      return;
    }
    InboxView.reloadPage();
  };

  private renderAccessEnded(): unknown {
    return html`<div class="page">
      <permission-denied
        title="Inbox is not available"
        message="The Inbox stopped answering for this account, so nothing more is shown. Your access may have changed. Nothing was decided. Check again, or ask an account admin."
        focus-heading
        .retry=${this.recheck}
      ></permission-denied>
    </div>`;
  }

  @state() private proposalMatches?: ProposalMatches;
  private recordMatches = (event: CustomEvent<ProposalMatches>): void => {
    const next = event.detail;
    if (
      next.prefix === proposalPrefix(this.filters.q) &&
      (this.proposalMatches?.prefix !== next.prefix ||
        this.proposalMatches.count !== next.count ||
        this.proposalMatches.more !== next.more)
    )
      this.proposalMatches = next;
  };
  private get searchProposals(): ProposalMatches | undefined {
    return this.showPolicyReviews &&
      this.canReviewPolicies &&
      this.proposalId === null &&
      this.proposalMatches?.prefix === proposalPrefix(this.filters.q)
      ? this.proposalMatches
      : undefined;
  }
  private get showPolicyReviews(): boolean {
    return (
      this.filters.state === 'waiting' &&
      (!this.filters.kind || this.filters.kind === 'approvals') &&
      (this.proposalId !== null ||
        (!this.filters.routed &&
          !this.filters.others &&
          this.filters.group !== 'problems' &&
          !this.filters.tool &&
          (!this.filters.q || !!proposalPrefix(this.filters.q)) &&
          this.filters.range === '30d'))
    );
  }

  /** Only the Approvals routes have a separate page grant. */
  private get canReviewPolicies(): boolean {
    const { pathname } = this.location ?? window.location;
    return (
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'manage_policies') &&
      (legacyConsolePath(pathname) !== '/console/approvals' ||
        hasPermission(this.permissions, 'view_approvals'))
    );
  }

  render(): unknown {
    void this.tick;
    if (this.accessEnded) return this.renderAccessEnded();
    const waiting = this.filters.state === 'waiting';
    const native = (this.pager?.rows ?? []).some(
      (row) =>
        typeof (row.evidence as { arguments?: Record<string, unknown> })
          .arguments?._preloop_native_delivery_warning === 'string'
    );
    return html`<div class="page">
      ${this.renderHeader()} ${this.renderTabs()}
      ${
        waiting
          ? html`<inbox-summary
              mode="waiting"
              ?native-warning=${native}
            ></inbox-summary>`
          : this.filters.others
            ? nothing
            : html`<inbox-summary
                mode="decided"
                .counts=${this.counts}
              ></inbox-summary>`
      }
      ${waiting ? html`<browser-alerts offer></browser-alerts>` : nothing}
      ${
        // Nobody decides them, so they are on the first place only.
        waiting &&
        !this.filters.kind &&
        !this.filters.others &&
        this.filters.group !== 'problems'
          ? html`<personal-notices></personal-notices>`
          : nothing
      }
      ${this.renderFinding()} ${this.renderFilters()}
      ${
        this.showPolicyReviews &&
        this.permissions !== undefined &&
        (this.proposalId !== null ||
          this.filters.kind === 'approvals' ||
          !!proposalPrefix(this.filters.q))
          ? policyReviews(
              this.cache!,
              this.proposalId,
              this.canReviewPolicies,
              undefined,
              this.filters.q,
              this.recordMatches
            )
          : this.policies.render()
      }
      ${
        this.countFailed
          ? html`<div role="alert">
              Could not refresh the count.
              <sl-button size="small" @click=${() => this.loadCounts()}
                >Retry</sl-button
              >
            </div>`
          : nothing
      }
      ${this.notice ? html`<div role="alert">${this.notice}</div>` : nothing}
      ${this.renderList()} ${this.renderEarlier()} ${this.renderDismissed()}
      ${
        this.filters.state === 'waiting'
          ? html`<price-gap-dismissed
              .permissions=${this.permissions}
            ></price-gap-dismissed>`
          : nothing
      }
      <spend-outlier-settings-dialog
        ?open=${this.spendAlerts}
        @spend-outlier-settings-hide=${() => (this.spendAlerts = false)}
      ></spend-outlier-settings-dialog>
      ${
        this.accessLaunch
          ? html`<access-request-dialog
              .launch=${this.accessLaunch}
              @access-close=${() => {
                this.accessLaunch = undefined;
                this.onChanged();
              }}
            ></access-request-dialog>`
          : nothing
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-view': InboxView;
  }
}
