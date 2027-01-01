import { disclose } from '../../console-motion';
import type { SavedRead } from '../../console-read-cache';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '../../components/console-route-skeleton';
import '../../components/console-windowed-list';
import type { ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import type { ConsoleRow } from '../../components/console-windowed-list';
import { request, DirectoryError } from '../../components/tool-directory';
import { ConsolePager, primePage } from '../../console-paging';
import {
  consoleSessionReady,
  type ConsoleSession,
} from '../../console-session';
import { enterConsolePage, pressConsoleLink } from '../../console-transition';
import { warmOnIntent } from '../../console-intent';
import {
  INBOX_CHANGED_EVENT,
  refreshInboxCount,
} from '../../console-inbox-item';
import { hasPermission } from '../../permissions';
import { pageTitle } from '../../utils/page-title';
import { pageFrameStyles } from '../../styles/page-frame';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  CHANNEL_LABEL,
  COVERAGE_LABEL,
  EMPTY_QUERY,
  INVENTORY_FILTERS,
  ROSTER_SOURCE_LABEL,
  RUNNER_LABEL,
  SETTINGS_LABEL,
  deviceSummaryPath,
  deviceTitle,
  hasGap,
  maskFingerprint,
  nextAction,
  progressSource,
  readCounts,
  windowLabel,
  type Channel,
  type DeviceRow,
  type ProgressCounts,
  type ProgressQuery,
  type RunnerFilter,
} from '../../discovery-progress-api';

/**
 * A classic fleet sort by device (``sort=device`` with ``desc=1``) as the
 * same sort here. ``sort=last_seen`` has no equivalent here: it is the
 * latest fleet signal, heartbeats included, not the last inventory report,
 * so the Devices host keeps that request on the classic list.
 */
export function classicSort(sort: string, descending: boolean): string {
  const key = { device: 'label' }[sort];
  return key ? (descending ? '-' : '') + key : '';
}

/**
 * The classic list sorted by last seen, keeping the filters it understands.
 *
 * @param query - The current filters of this list.
 * @returns The address of the classic list, newest signal first.
 */
export function lastSeenHref(
  query: Pick<ProgressQuery, 'inventory' | 'findings'> &
    Partial<Pick<ProgressQuery, 'runner'>>
): string {
  const params = new URLSearchParams({ sort: 'last_seen', desc: '1' });
  if (query.inventory) params.set('inventory', query.inventory);
  const runner = query.runner ?? '';
  // The classic list filters one runner state, and one attention: open
  // findings, or any offline runner. Open findings win a clash.
  if (runner && runner !== 'with_offline') params.set('runner', runner);
  if (query.findings === 'open') params.set('attention', 'open');
  else if (runner === 'with_offline') params.set('attention', 'offline');
  return '/console/devices?' + params.toString();
}

/**
 * A Map, Roster or Coverage settings link that keeps this list's filters, so
 * the section's back link returns to the same list. Other links are kept.
 *
 * @param link - A page menu link.
 * @param search - This list's address query.
 * @returns The link, carrying the filters when it opens a Devices section.
 */
export function sectionLink<T extends { href: string }>(
  link: T,
  search: string
): T {
  const target = new URL(link.href, location.origin);
  const own = target.searchParams;
  if (
    target.pathname !== '/console/devices' ||
    !(own.get('view') === 'canvas' || own.has('tab'))
  )
    return link;
  for (const [key, value] of new URLSearchParams(search))
    if (!own.has(key) && !['dialog', 'view', 'classic'].includes(key))
      own.set(key, value);
  return { ...link, href: target.pathname + target.search };
}

/**
 * Filters of this list the classic Last seen list cannot apply, in words.
 *
 * @param query - The current filters of this list.
 * @param window - The report window key; empty for the default.
 * @returns The names of the filters the link leaves behind.
 */
export function lastSeenDropped(query: ProgressQuery, window = ''): string[] {
  const dropped: string[] = [];
  if (query.query) dropped.push('search');
  if (query.scope) dropped.push('expected machines');
  if (query.state) dropped.push('coverage');
  if (query.settings) dropped.push('settings receipt');
  if (query.channel) dropped.push('source');
  if (query.governance) dropped.push('agents');
  if (query.runner === 'with_offline' && query.findings === 'open')
    dropped.push(RUNNER_LABEL.with_offline.toLowerCase());
  if (window) dropped.push('report window');
  return dropped;
}
import { devicesShape } from './device-routes';
import {
  invalidateDirectory,
  optionalSection,
  SectionRefused,
  summaryPath,
  when,
} from './agent-collection';

/** The account strip read; only managers get waiting decisions. */
export interface DevicesSummary {
  agents?: number;
  machines?: number;
  definitions?: number;
  types?: string[];
  failed?: number;
  failed_device?: string | null;
  missing?: number | null;
  missing_device?: string | null;
  not_governed?: number;
  discovered?: number;
}

/** How the page loaded: a reload keeps the entry's state but is no return. */
let loadType = (
  performance.getEntriesByType('navigation')[0] as
    PerformanceNavigationTiming | undefined
)?.type;

/**
 * The address Back or Forward just returned to. The router may render the
 * list inside its own popstate listener, before this one, so the list reads
 * it once that task ends. It is used once and lapses after a second.
 */
let poppedTo = '';
let poppedTimer: ReturnType<typeof setTimeout> | undefined;
window.addEventListener('popstate', () => {
  poppedTo = location.href;
  clearTimeout(poppedTimer);
  poppedTimer = setTimeout(() => (poppedTo = ''), 1000);
});

/** The first link with this href, inside nested open shadow roots too. */
function findLink(root: ParentNode, href: string): HTMLAnchorElement | null {
  for (const element of root.querySelectorAll<HTMLElement>('*')) {
    if (element instanceof HTMLAnchorElement) {
      if (element.getAttribute('href') === href) return element;
    } else if (element.shadowRoot) {
      const found = findLink(element.shadowRoot, href);
      if (found) return found;
    }
  }
  return null;
}

/** The focused element, through open shadow roots. */
function deepActive(): Element | null {
  let active = document.activeElement;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement;
  return active;
}

const FP = /^[0-9a-f]{64}$/;
const evidenceHref = (fp: string): string =>
  '/console/devices/' + fp + '?tab=evidence';
const decisionsHref = '/console/agents/extensions?state=waiting_on_devices';

const RUNNER_FILTERS: readonly RunnerFilter[] = [
  'online',
  'busy',
  'idle',
  'asleep',
  'offline',
  'never',
  'with_offline',
];

function plural(n: number, one: string, many = one + 's'): string {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}

/**
 * The strip sentence. Empty parts are hidden; with nothing waiting the strip
 * is gone. Review opens failed delivery first, then a missing report, then
 * any open definition.
 */
export function stripParts(s: DevicesSummary | undefined): {
  text: string;
  review?: string;
} | null {
  if (!s) return null;
  const parts: string[] = [];
  if (s.agents) parts.push(`${plural(s.agents, 'agent')} in coverage.`);
  if (s.machines) parts.push(`${plural(s.machines, 'machine')} on the roster.`);
  if (s.definitions)
    parts.push(
      `${s.definitions.toLocaleString()} ${s.definitions === 1 ? 'extension needs' : 'extensions need'} a decision on devices.`
    );
  if (s.failed) parts.push(`${plural(s.failed, 'write')} failed.`);
  if (s.missing)
    parts.push(
      `${s.missing.toLocaleString()} ${s.missing === 1 ? 'machine has' : 'machines have'} not reported.`
    );
  const waiting = s.definitions || s.failed || s.missing;
  if (!waiting) return null;
  const review =
    s.failed && s.failed_device && FP.test(s.failed_device)
      ? evidenceHref(s.failed_device)
      : s.missing && s.missing_device && FP.test(s.missing_device)
        ? evidenceHref(s.missing_device)
        : s.definitions
          ? decisionsHref
          : undefined;
  return { text: parts.join(' '), review };
}

/** Literal chip variants only: success, warning or neutral, never primary. */
function coverageChip(
  label: string,
  variant: 'success' | 'warning' | 'neutral'
): unknown {
  return variant === 'success'
    ? html`<sl-badge class="chip" pill variant="success">${label}</sl-badge>`
    : variant === 'warning'
      ? html`<sl-badge class="chip" pill variant="warning">${label}</sl-badge>`
      : html`<sl-badge class="chip" pill variant="neutral">${label}</sl-badge>`;
}

/**
 * "29 of 30 machines reported · Last 24 hours". Without an expected list the
 * total is the one the list below counts, never a second number of machines.
 */
export function headerSentence(
  c: ProgressCounts | undefined,
  known?: number
): string {
  if (!c) return 'Compare recent reports with the machines you expect.';
  const window = windowLabel(c.window_start, c.window_end);
  if (c.expected !== null && c.matched !== null)
    return `${c.matched.toLocaleString()} of ${plural(c.expected, 'machine')} reported · ${window}`;
  if (known !== undefined && known >= c.reporting)
    return `${c.reporting.toLocaleString()} of ${plural(known, 'machine')} reported · ${window}`;
  return `${plural(c.reporting, 'machine')} reported · ${window}`;
}

interface FollowUp {
  row: DeviceRow;
  reason?: string;
  token?: string;
  recipient?: { id: string; name: string; role: string };
  assigned?: boolean;
  result?: 'sent' | 'skipped' | 'failed';
  note?: string;
  send: boolean;
}

const WINDOWS: Record<string, [string, number]> = {
  '': ['Last 7 days', 0],
  '24h': ['Last 24 hours', 24],
  '72h': ['Last 3 days', 72],
};

/** Why a machine has no assignable repair, including any visible findings. */
export function repairStatus(findings?: number | null): string {
  return (
    'No assignable repair' +
    (findings ? ' · ' + plural(findings, 'open finding') : '')
  );
}

/**
 * Devices in the new console: expected machines against authenticated
 * reports, server paged, with counts from their own reads. Today's roster,
 * settings, map and classic list stay at their paths.
 */
/** Read the first page of Devices ahead of a likely visit. */
export async function warmDevices(session: ConsoleSession): Promise<void> {
  if (!hasPermission(session.permissions, 'view_agents')) return;
  const query = { ...EMPTY_QUERY, sort: 'label' };
  await primePage(
    session.cache,
    {
      resource: 'devices.progress',
      filters: { ...query, window: '' },
      sort: query.sort,
    },
    progressSource(query, () => undefined)
  );
}

@customElement('device-coverage')
export class DeviceCoverage extends LitElement {
  @state() private session: ConsoleSession | null = null;
  @state() private query: ProgressQuery = { ...EMPTY_QUERY };
  @state() private window = '';
  @state() private grouped = false;
  @state() private counts?: ProgressCounts;
  @state() private account?: ProgressCounts;
  @state() private accountFailed = false;
  @state() private summary?: DevicesSummary;
  @state() private tick = 0;
  @state() private manageFleet = false;
  @state() private asking: FollowUp[] | null = null;
  @state() private askBusy = false;
  @state() private askMessage = '';
  @state() private filtersOpen = false;
  /** Filters from the address this person may not use; named, not applied. */
  @state() private unavailable: string[] = [];
  private pager?: ConsolePager<DeviceRow>;
  /** The first page of the current pager; Ask owners waits for it. */
  private firstPage: Promise<void> = Promise.resolve();
  /** Bumped on each Ask owners open so a late read cannot fill a newer list. */
  private askGeneration = 0;
  /** Whether Ask owners was opened from More, so focus returns there. */
  private askFromMore = false;
  @state() private askLoading = false;
  private cleanup: Array<() => void> = [];
  private searchTimer?: number;
  /**
   * After Back or Forward into this list, the link that left it: focus goes
   * there once the rows show, or to the heading when it is gone.
   */
  private returnFocus: string | null = null;
  private ticket = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    pageFrameStyles,
    css`
      :host {
        display: block;
      }
      console-route-skeleton,
      console-windowed-list {
        --console-columns: minmax(0, 2fr) minmax(6.5rem, 0.7fr) minmax(0, 1.4fr)
          minmax(0, 1fr) minmax(6rem, 0.6fr) minmax(0, 1fr) minmax(0, 0.9fr)
          minmax(0, 1.1fr) 4rem;
      }
      .filters {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        align-items: center;
      }
      .filters input,
      .filters button {
        min-height: var(--target, var(--page-control));
        font: inherit;
        color: inherit;
        background: var(--console-page);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding-inline: var(--sl-spacing-small);
      }
      .filters input {
        min-width: 14rem;
      }
      .filters .secondary {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        flex-basis: 100%;
      }
      .filters button[aria-pressed='true'],
      .filters button[aria-expanded='true'] {
        border-color: var(--console-action);
      }
      .strip {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        border: 1px solid var(--sl-color-warning-600);
        border-radius: var(--sl-border-radius-medium);
        background: color-mix(
          in srgb,
          var(--sl-color-warning-600) 8%,
          transparent
        );
        margin-bottom: var(--sl-spacing-medium);
      }
      .strip span {
        flex: 1;
      }
      .compare {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        margin: 0 0 var(--sl-spacing-small);
      }
      .compare a,
      .details a,
      .strip a,
      .empty a,
      .limits a,
      .last-seen a {
        color: var(--console-link-color);
      }
      .last-seen {
        margin: var(--sl-spacing-medium) 0 0;
        font-size: var(--console-text-meta);
      }
      .last-seen [data-testid='last-seen-dropped'] {
        display: block;
        color: var(--console-meta-color);
      }
      @media (max-width: 767px) {
        .last-seen a {
          display: inline-block;
          min-height: 44px;
          line-height: 44px;
        }
      }
      details.coverage-more {
        margin: 0 0 var(--sl-spacing-small);
      }
      details.coverage-more summary {
        color: var(--console-link-color);
        font-size: var(--console-text-meta);
        cursor: pointer;
      }
      @media (max-width: 767px) {
        details.coverage-more summary {
          min-height: 44px;
          line-height: 44px;
        }
      }
      .compare strong {
        color: var(--console-text-color, inherit);
        font-weight: 600;
      }
      .details {
        display: grid;
        gap: var(--sl-spacing-2x-small);
      }
      .details .gap {
        color: var(--sl-color-warning-700);
      }
      .details .links {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small) var(--sl-spacing-medium);
      }
      .details .destructive {
        margin-top: var(--sl-spacing-small);
      }
      .limits {
        margin-top: var(--sl-spacing-large);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .empty p {
        color: var(--console-help-color);
      }
      dialog {
        max-width: min(40rem, calc(100vw - 2rem));
        width: 100%;
        background: var(--console-surface, var(--console-page));
        color: inherit;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
      }
      dialog ul {
        list-style: none;
        padding: 0;
        margin: var(--sl-spacing-medium) 0;
        display: grid;
        gap: var(--sl-spacing-small);
        max-height: 50vh;
        overflow: auto;
      }
      dialog li label {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: flex-start;
      }
      dialog small {
        display: block;
        color: var(--console-meta-color);
      }
      dialog footer {
        display: flex;
        justify-content: flex-end;
        gap: var(--sl-spacing-small);
      }
      @media (max-width: 767px) {
        .filters input,
        .filters select,
        .filters button {
          flex: 1 1 45%;
          min-width: 0;
          min-height: 44px;
        }
        .filters input {
          flex-basis: 100%;
        }
        .strip {
          align-items: flex-start;
        }
        .compare a,
        .strip a {
          display: inline-block;
          padding-block: 12px;
        }
        .filters .secondary select {
          flex: 1 1 45%;
        }
      }
      @media (prefers-reduced-motion: reduce) {
        * {
          transition: none !important;
          animation: none !important;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    // Back or Forward into this list: return to the link that left it, or
    // to the heading for an entry entered directly.
    const load = loadType;
    loadType = undefined;
    // Before this list rewrites its own address.
    const entered = location.href;
    setTimeout(() => {
      if (!this.isConnected || load === 'reload') return;
      const popped = poppedTo === entered;
      poppedTo = '';
      const opener = history.state?.devicesOpener;
      if (typeof opener === 'string') this.returnFocus = opener;
      else if (popped || load === 'back_forward') this.returnFocus = '';
      else return;
      void this.updateComplete.then(() => this.restoreFocus());
    });
    this.addEventListener('click', this.rememberOpener);
    this.readLocation(location.search);
    // A classic attention or sort link becomes the matching new one in place.
    const classic = new URLSearchParams(location.search);
    if (
      classic.has('attention') ||
      classic.has('desc') ||
      classic.get('sort') === 'device'
    )
      this.writeLocation();
    void consoleSessionReady().then((session) => {
      if (!this.isConnected) return;
      this.session = session;
      if (session?.enabled) document.title = pageTitle('Devices');
      if (session)
        this.cleanup.push(
          session.cache.onDispose(() => {
            this.asking = null;
            this.summary = this.account = this.counts = undefined;
            this.requestUpdate();
          })
        );
      this.start();
      void this.loadAccount();
      if (new URLSearchParams(location.search).get('dialog') === 'ask-owners')
        void this.openAsk();
    });
    void import('../../device-fleet-api')
      .then(({ fleetAccess }) => fleetAccess())
      .then((access) => {
        if (this.isConnected) this.manageFleet = access.manage;
      })
      .catch(() => {});
  }

  /**
   * A link that leaves this list is written into the entry being left, so
   * Back can return focus to it. The router writes the new entry afterwards.
   */
  private rememberOpener = (e: MouseEvent): void => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
      return;
    const link = e
      .composedPath()
      .find(
        (node): node is HTMLAnchorElement => node instanceof HTMLAnchorElement
      );
    const href = link?.getAttribute('href');
    if (!link || !href || link.target || link.origin !== location.origin)
      return;
    history.replaceState({ ...history.state, devicesOpener: href }, '');
  };

  /**
   * Once the rows show after Back, focus the link that left the list, or the
   * heading when it is gone or the entry was entered directly. Focus the
   * person moved meanwhile is kept; the frame's own heading focus is not a
   * choice of theirs.
   */
  private restoreFocus(): void {
    const target = this.returnFocus;
    const pager = this.pager;
    if (target === null || !pager || (!pager.ready && !pager.pageFailed))
      return;
    this.returnFocus = null;
    // Used once: a later reload of this entry is not a return.
    const { devicesOpener: _used, ...rest } = history.state ?? {};
    history.replaceState(rest, '');
    // After a frame, the page being left is gone and its heading with it.
    requestAnimationFrame(() => {
      if (!this.isConnected) return;
      const skeleton = this.renderRoot.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      );
      const active = deepActive();
      // A frame heading took focus on entry; anything else was a choice.
      if (
        active &&
        active !== document.body &&
        active.isConnected &&
        !(active instanceof HTMLHeadingElement && active.tabIndex === -1)
      )
        return;
      this.focusReturn(skeleton, target);
    });
  }

  private focusReturn(
    skeleton: ConsoleRouteSkeleton | null,
    target: string
  ): void {
    const link = target ? findLink(this.renderRoot, target) : null;
    if (link) {
      link.focus({ preventScroll: true });
      link.scrollIntoView({ block: 'nearest' });
    } else skeleton?.focusHeading();
  }

  protected updated(): void {
    if (this.returnFocus !== null)
      void this.updateComplete.then(() => this.restoreFocus());
  }

  disconnectedCallback(): void {
    this.removeEventListener('click', this.rememberOpener);
    for (const release of this.cleanup.splice(0)) release();
    // A pending Ask owners ends with the page: no reads after navigation.
    this.askGeneration++;
    this.asking = null;
    this.pager?.disconnect();
    clearTimeout(this.searchTimer);
    super.disconnectedCallback();
  }

  private readLocation(search: string): void {
    const p = new URLSearchParams(search);
    const pick = <T extends string>(key: string, values: readonly T[]): T =>
      (values as readonly string[]).includes(p.get(key) ?? '')
        ? (p.get(key) as T)
        : ('' as T);
    this.window = pick('window', ['24h', '72h']);
    this.grouped = p.get('group') === 'source';
    const sort = p.get('sort') ?? '';
    this.query = {
      ...EMPTY_QUERY,
      query: p.get('q') ?? '',
      scope: pick('scope', ['expected', 'unmatched']),
      state: pick('state', [
        'current',
        'partial',
        'failed',
        'unsupported',
        'opted_out',
        'missing',
        'stale',
        'unverified',
      ]),
      settings: pick('settings', [
        'locked',
        'failed',
        'removed',
        'manual',
        'current',
        'missing',
        'stale',
        'unverified',
      ]),
      channel: pick('channel', [
        'organization',
        'mdm',
        'managed_settings',
        'cli',
        'unknown',
      ]),
      governance: pick('governance', ['governed', 'discovered', 'unassigned']),
      // Classic links say attention=offline or attention=open; keep them.
      runner:
        pick('runner', RUNNER_FILTERS) ||
        (p.get('attention') === 'offline' ? 'with_offline' : ''),
      findings:
        pick('findings', ['open']) ||
        (p.get('attention') === 'open' ? 'open' : ''),
      inventory: pick(
        'inventory',
        INVENTORY_FILTERS.map(([key]) => key)
      ),
      sort: /^-?(label|report|state|channel)$/.test(sort)
        ? sort
        : classicSort(sort, p.get('desc') === '1') ||
          (this.grouped ? 'channel' : 'label'),
    };
  }

  private get allowed(): boolean {
    return Boolean(
      this.session?.enabled &&
      !this.session.cache.disposed &&
      hasPermission(this.session.permissions, 'view_agents')
    );
  }

  private can(permission: string): boolean {
    return this.allowed && hasPermission(this.session!.permissions, permission);
  }

  /** A fixed start for the whole paging session; the server caps it to 7 days. */
  private since(): string {
    const hours = WINDOWS[this.window]?.[1];
    if (!hours) return '';
    const start = new Date(Date.now() - hours * 3_600_000);
    start.setUTCSeconds(0, 0);
    return start.toISOString();
  }

  /**
   * Whether runner presence or findings may be filtered: the role first, then
   * the account count, which is null when the server cannot show them.
   * Undefined while the count is still on its way.
   */
  private fleetAccess(kind: 'runner' | 'findings'): boolean | undefined {
    if (!this.can(kind === 'runner' ? 'view_flows' : 'view_device_fleet'))
      return false;
    // A failed count is not a refusal: keep the filter and wait for Retry.
    if (!this.account) return undefined;
    return kind === 'runner'
      ? this.account.runner_states != null
      : this.account.open_findings != null;
  }

  /**
   * Never send a filter the server would refuse: a refusal ends the whole
   * read scope. Wait for the account count, then drop and name what is
   * not available instead of changing the list silently.
   */
  private gateFleetFilters(): boolean {
    const blocked: string[] = [];
    let waiting = false;
    for (const [kind, label] of [
      ['runner', 'Runner'],
      ['findings', 'Findings'],
    ] as const) {
      if (!this.query[kind]) continue;
      const access = this.fleetAccess(kind);
      if (access === undefined) waiting = true;
      else if (!access) blocked.push(label);
    }
    if (waiting) return false;
    if (blocked.length) {
      this.unavailable = [...new Set([...this.unavailable, ...blocked])];
      this.query = {
        ...this.query,
        runner: blocked.includes('Runner') ? '' : this.query.runner,
        findings: blocked.includes('Findings') ? '' : this.query.findings,
      };
      this.writeLocation();
    }
    return true;
  }

  private start(): void {
    this.pager?.disconnect();
    this.pager = undefined;
    this.counts = undefined;
    if (!this.allowed || !this.session) return;
    if (!this.gateFleetFilters()) return;
    const query = { ...this.query, since: this.since() };
    const ticket = ++this.ticket;
    this.pager = new ConsolePager(
      this.session.cache,
      {
        resource: 'devices.progress',
        filters: { ...query, window: this.window },
        sort: query.sort,
      },
      progressSource(
        query,
        (counts) => {
          if (ticket === this.ticket) this.counts = counts;
        },
        Object.entries(this.query).some(
          ([key, value]) => value && key !== 'sort' && key !== 'since'
        )
          ? undefined
          : (signal) => this.readAccount(signal).refresh
      ),
      () => this.tick++
    );
    this.firstPage = this.pager.refresh();
    void this.updateComplete.then(() => {
      const skeleton = this.renderRoot.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      );
      if (skeleton) this.cleanup.push(enterConsolePage(skeleton));
    });
  }

  /** The strip above the table and an unfiltered table share this count. */
  private readAccount(signal?: AbortSignal): {
    hit?: SavedRead<ProgressCounts>;
    refresh: Promise<ProgressCounts>;
  } {
    const since = this.since();
    return this.session!.cache.read(
      { resource: 'devices.account', filters: { window: this.window } },
      (s) => readCounts(since, s),
      signal
    );
  }

  /** Account counts stay independent of the table filters. */
  private async loadAccount(): Promise<void> {
    if (!this.allowed || !this.session) return;
    const cache = this.session.cache;
    this.accountFailed = false;
    const counts = this.readAccount();
    if (counts.hit) this.account = counts.hit.value;
    if (counts.hit && !this.pager && (this.query.runner || this.query.findings))
      this.start();
    // The strip is optional: its refusal must not retire the page's scope.
    const summary = cache.read(
      { resource: summaryPath },
      optionalSection((signal) =>
        request<DevicesSummary>(summaryPath, { signal })
      )
    );
    if (summary.hit) this.summary = summary.hit.value;
    const [a, s] = await Promise.allSettled([counts.refresh, summary.refresh]);
    if (!this.isConnected || !this.allowed) return;
    if (a.status === 'fulfilled') this.account = a.value;
    else this.accountFailed = true;
    // A runner or findings filter from the address waited for this answer.
    if (!this.pager && (this.query.runner || this.query.findings)) this.start();
    if (s.status === 'fulfilled') this.summary = s.value;
    // A refused strip must not keep showing an answer read before.
    else if (s.reason instanceof SectionRefused) this.summary = undefined;
  }

  private setQuery(
    next: Partial<ProgressQuery>,
    extra?: { window?: string; grouped?: boolean }
  ): void {
    if (!this.allowed) return;
    this.query = { ...this.query, ...next };
    if (extra?.window !== undefined) this.window = extra.window;
    if (extra?.grouped !== undefined) {
      this.grouped = extra.grouped;
      this.query.sort = this.grouped ? 'channel' : 'label';
    }
    if (next.runner !== undefined || next.findings !== undefined)
      this.unavailable = [];
    this.writeLocation();
    this.start();
    if (extra?.window !== undefined) void this.loadAccount();
  }

  private writeLocation(): void {
    const url = new URL(location.href);
    const values: Record<string, string> = {
      q: this.query.query,
      scope: this.query.scope,
      state: this.query.state,
      settings: this.query.settings,
      channel: this.query.channel,
      governance: this.query.governance,
      runner: this.query.runner,
      findings: this.query.findings,
      inventory: this.query.inventory,
      attention: '',
      desc: '',
      sort:
        this.query.sort === (this.grouped ? 'channel' : 'label')
          ? ''
          : this.query.sort,
      window: this.window,
      group: this.grouped ? 'source' : '',
    };
    for (const [key, value] of Object.entries(values))
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    history.replaceState(history.state, '', url);
  }

  private get secondaryCount(): number {
    const q = this.query;
    return [
      q.settings,
      q.channel,
      q.governance,
      q.runner,
      q.findings,
      q.inventory,
      q.scope,
      this.window,
    ].filter(Boolean).length;
  }

  private get filtered(): boolean {
    const q = this.query;
    return Boolean(
      q.query ||
      q.scope ||
      q.state ||
      q.settings ||
      q.channel ||
      q.governance ||
      q.runner ||
      q.findings ||
      q.inventory
    );
  }

  private warm(row: DeviceRow): (() => void) | undefined {
    if (!this.session) return undefined;
    return warmOnIntent({
      cache: this.session.cache,
      allowed: () => this.allowed,
      load: () => import('./device-page'),
      query: { resource: 'device.summary', filters: { fp: row.fingerprint } },
      summary: (signal) =>
        request(deviceSummaryPath(row.fingerprint), { signal }),
    });
  }

  private reportText(row: DeviceRow): unknown {
    if (row.state === 'missing') return 'No report yet';
    const at = row.observed_at ?? row.received_at;
    return html`${at ? when(at) : 'No inventory report'} ·
    ${SETTINGS_LABEL[row.settings] ?? row.settings}`;
  }

  private sourceText(row: DeviceRow): string {
    if (row.state === 'missing' && row.channel === 'unknown')
      return 'Expected roster';
    return CHANNEL_LABEL[row.channel] ?? row.channel;
  }

  private present(row: DeviceRow): ConsoleRow {
    const [label, variant] = COVERAGE_LABEL[row.state] ?? [
      row.state,
      'neutral',
    ];
    const next = nextAction(row);
    const ext = row.extensions;
    const href = '/console/devices/' + row.fingerprint;
    const offRoster = row.expected === false && this.account?.expected != null;
    const agents =
      row.governed || row.discovered
        ? [
            row.governed ? `${row.governed} governed` : '',
            row.discovered ? `${row.discovered} discovered` : '',
          ]
            .filter(Boolean)
            .join(' · ')
        : row.state === 'missing'
          ? 'Unknown'
          : 'None reported';
    return {
      id: row.id,
      name: deviceTitle(row),
      href,
      warm: this.warm(row),
      annotation: html`${
        offRoster
          ? html` <sl-badge class="chip" pill variant="neutral"
              >Not on roster</sl-badge
            >`
          : nothing
      }${
        row.open_findings
          ? html` <sl-badge class="chip" pill variant="warning"
              >${plural(row.open_findings, 'open finding')}</sl-badge
            >`
          : nothing
      }`,
      compactSummary: nothing,
      facts: [
        coverageChip(label, variant),
        this.reportText(row),
        this.sourceText(row),
        // The device page names them under People.
        row.owners
          ? html`<a
              href=${href}
              title="Owners of the agents linked to this machine"
              @pointerdown=${pressConsoleLink}
              >${plural(row.owners, 'owner')}</a
            >`
          : 'No owner linked',
        agents,
        ext.total
          ? `${ext.total}${ext.needs_decision ? ` · ${ext.needs_decision} to decide` : ''}`
          : '—',
        row.settings === 'current'
          ? row.receipt_source === 'runner'
            ? 'Applied, reported by the device'
            : 'Applied'
          : row.settings === 'manual'
            ? 'Reported manually, not device proof'
            : SETTINGS_LABEL[row.settings],
      ],
      detailFacts: false,
      actions: html`<div class="details">
        <div>
          Fingerprint · <code>${maskFingerprint(row.fingerprint)}</code>
        </div>
        <div>
          Reporting source ·
          ${this.sourceText(row)}${row.reporter ? ` · ${row.reporter === 'organization' ? 'Claude organization plugin' : 'Preloop CLI'}` : ''}
        </div>
        <div>
          First report ·
          ${row.first_report_at ? when(row.first_report_at) : 'None in this window'}
          · Last complete report ·
          ${row.complete_at ? when(row.complete_at) : 'None'}
        </div>
        ${row.bootstrap_state ? html`<div>Organization setup · ${row.bootstrap_state.replace(/_/g, ' ')}</div>` : nothing}
        <div>
          Runners ·
          ${row.runners}${
            row.runner_state == null
              ? ''
              : ` · ${RUNNER_LABEL[row.runner_state] ?? row.runner_state}`
          }
        </div>
        ${
          row.open_findings == null
            ? nothing
            : html`<div>
                Open findings ·
                ${
                  row.open_findings
                    ? html`<a
                        href=${href + '?tab=findings'}
                        @pointerdown=${pressConsoleLink}
                        >${row.open_findings}</a
                      >`
                    : '0'
                }
              </div>`
        }
        <div>
          Agents · ${row.governed} governed · ${row.discovered} discovered
        </div>
        <div>
          Extensions · ${ext.total}
          reported${
            ext.needs_decision
              ? ` · ${ext.needs_decision} ${ext.needs_decision === 1 ? 'needs' : 'need'} a decision`
              : ''
          }
          · ${ext.not_allowed} not allowed · ${ext.changed} changed
        </div>
        <div>
          Decision applied ·
          ${SETTINGS_LABEL[row.settings]}${row.delivery_at ? html` · ${when(row.delivery_at)}` : nothing}
        </div>
        <div>Later runtime check · Cannot tell yet</div>
        ${next ? html`<div class="gap">Next · ${next}</div>` : nothing}
        <div class="links">
          <a href=${href} @pointerdown=${pressConsoleLink}>Open device</a>
          <a
            href=${evidenceHref(row.fingerprint)}
            @pointerdown=${pressConsoleLink}
            >Check evidence</a
          >
          ${
            hasGap(row) && this.can('manage_agents')
              ? html`<a href=${evidenceHref(row.fingerprint)}>Ask owner</a>`
              : nothing
          }
          ${
            row.next_action === 'managed_settings'
              ? html`<a href="/console/settings/claude-organization"
                  >Managed settings</a
                >`
              : nothing
          }
          ${
            ext.total
              ? html`<a
                  href=${'/console/agents/extensions?fingerprint=' + row.fingerprint}
                  >Review extensions</a
                >`
              : nothing
          }
          ${
            row.runners
              ? html`<a href="/console/flows/runners">Runners</a>`
              : nothing
          }
          ${
            row.open_findings
              ? html`<a
                  href=${href + '?tab=findings'}
                  @pointerdown=${pressConsoleLink}
                  >Findings</a
                >`
              : nothing
          }
          ${
            row.fleet_key
              ? html`<a
                  href=${'/console/devices?classic=1&device=' + encodeURIComponent(row.fleet_key)}
                  >Fleet detail</a
                >`
              : nothing
          }
        </div>
      </div>`,
    };
  }

  private select(
    label: string,
    value: string,
    options: readonly (readonly [string, string])[],
    change: (value: string) => void
  ): unknown {
    return html`<select
      class="page-select"
      aria-label=${label}
      .value=${value}
      @change=${(e: Event) => change((e.target as HTMLSelectElement).value)}
    >
      ${options.map(([v, text]) => html`<option value=${v} ?selected=${v === value}>${text}</option>`)}
    </select>`;
  }

  private renderFilters(): unknown {
    const q = this.query;
    return html`<div slot="filters" class="filters">
      <input
        type="search"
        aria-label="Search devices"
        placeholder="Search devices"
        .value=${q.query}
        @input=${(e: Event) => {
          const value = (e.target as HTMLInputElement).value;
          clearTimeout(this.searchTimer);
          this.searchTimer = window.setTimeout(
            () => this.setQuery({ query: value }),
            250
          );
        }}
      />
      ${this.select(
        'Coverage',
        q.state,
        [
          ['', 'All states'],
          ['current', 'Covered'],
          ['missing', 'Missing'],
          ['stale', 'Stale'],
          ['partial', 'Incomplete'],
          ['unverified', 'Unverified'],
          ['failed', 'Scan failed'],
          ['unsupported', 'Unsupported'],
          ['opted_out', 'Opted out'],
        ],
        (state) => this.setQuery({ state: state as ProgressQuery['state'] })
      )}
      <button
        type="button"
        class="toggle"
        aria-expanded=${this.filtersOpen ? 'true' : 'false'}
        @click=${() => (this.filtersOpen = !this.filtersOpen)}
      >
        Filters${this.secondaryCount ? ` · ${this.secondaryCount}` : ''}
      </button>
      <button
        type="button"
        aria-pressed=${this.grouped ? 'true' : 'false'}
        @click=${() => this.setQuery({}, { grouped: !this.grouped })}
      >
        ${this.grouped ? 'Show list' : 'Group by source'}
      </button>
      ${disclose(
        this.filtersOpen || this.secondaryCount,
        () =>
          html`<div class="secondary" role="group" aria-label="More filters">
            ${this.select(
              'Decision applied',
              q.settings,
              [
                ['', 'Any settings'],
                ['current', 'Settings current'],
                ['failed', 'Write failed'],
                ['locked', 'Settings locked'],
                ['manual', 'Reported manually'],
                ['stale', 'Older settings'],
                ['removed', 'Settings removed'],
                ['unverified', 'Settings unverified'],
                ['missing', 'No settings receipt'],
              ],
              (settings) =>
                this.setQuery({
                  settings: settings as ProgressQuery['settings'],
                })
            )}
            ${this.select(
              'Enrollment source',
              q.channel,
              [
                ['', 'All sources'],
                ...(Object.entries(CHANNEL_LABEL) as [Channel, string][]),
              ],
              (channel) =>
                this.setQuery({
                  channel: channel as ProgressQuery['channel'],
                })
            )}
            ${this.select(
              'Governed status',
              q.governance,
              [
                ['', 'Any agents'],
                ['governed', 'Governed agents'],
                ['discovered', 'Discovered agents'],
                ['unassigned', 'Unassigned person'],
              ],
              (governance) =>
                this.setQuery({
                  governance: governance as ProgressQuery['governance'],
                })
            )}
            ${this.renderFleetFilters()}
            ${this.select(
              'Roster',
              q.scope,
              [
                ['', 'All machines'],
                ['expected', 'On the roster'],
                ['unmatched', 'Not on the roster'],
              ],
              (scope) =>
                this.setQuery({ scope: scope as ProgressQuery['scope'] })
            )}
            ${this.select(
              'Report age',
              this.window,
              Object.entries(WINDOWS).map(([k, [text]]) => [k, text] as const),
              (window) => this.setQuery({}, { window })
            )}
          </div>`
      )}
      ${
        this.filtered
          ? html`<a
              href="/console/devices"
              @click=${(e: Event) => {
                e.preventDefault();
                this.setQuery({
                  ...EMPTY_QUERY,
                  sort: this.grouped ? 'channel' : 'label',
                });
              }}
              >Clear filters</a
            >`
          : nothing
      }
    </div>`;
  }

  /**
   * Runner presence and open findings, offered only to people who may see
   * them. Each option carries its account count so an empty choice is
   * visible before it is picked.
   */
  private renderFleetFilters(): unknown {
    const q = this.query;
    const c = this.account;
    const counted = (label: string, n: number | undefined): string =>
      n === undefined ? label : `${label} · ${n.toLocaleString()}`;
    return html`${this.select(
      'Extensions',
      q.inventory,
      [
        ['', 'Any extensions'],
        ...INVENTORY_FILTERS.map(
          ([key, label]) => [key, counted(label, c?.inventory?.[key])] as const
        ),
      ],
      (inventory) =>
        this.setQuery({ inventory: inventory as ProgressQuery['inventory'] })
    )}
    ${
      this.fleetAccess('runner')
        ? this.select(
            'Runner',
            q.runner,
            [
              ['', 'Any runner'],
              ...RUNNER_FILTERS.map(
                (state) =>
                  [
                    state,
                    counted(RUNNER_LABEL[state], c?.runner_states?.[state]),
                  ] as const
              ),
            ],
            (runner) =>
              this.setQuery({ runner: runner as ProgressQuery['runner'] })
          )
        : nothing
    }
    ${
      this.fleetAccess('findings')
        ? this.select(
            'Findings',
            q.findings,
            [
              ['', 'Any findings'],
              ['open', counted('Open findings', c?.open_findings ?? undefined)],
            ],
            (findings) =>
              this.setQuery({ findings: findings as ProgressQuery['findings'] })
          )
        : nothing
    }`;
  }

  private filterLink(label: unknown, next: Partial<ProgressQuery>): unknown {
    return html`<a
      href=${'/console/devices?' + new URLSearchParams(Object.entries(next).filter(([, v]) => v) as [string, string][]).toString()}
      @click=${(e: Event) => {
        e.preventDefault();
        this.setQuery({ ...EMPTY_QUERY, sort: this.query.sort, ...next });
      }}
      >${label}</a
    >`;
  }

  /** One line of counters. The rest is one click away, on any screen. */
  private renderCompare(): unknown {
    const c = this.account;
    if (!c)
      return this.accountFailed
        ? html`<p class="compare" role="alert">
            Could not load the coverage counts.
            <sl-button size="small" @click=${() => this.loadAccount()}
              >Retry</sl-button
            >
          </p>`
        : nothing;
    const known = c.expected !== null;
    const channels = Object.entries(c.channels ?? {}) as [Channel, number][];
    const line =
      known || c.locked
        ? html`<p class="compare" data-testid="coverage-compare">
            ${
              known
                ? html`${this.filterLink(html`<strong>${c.expected}</strong> expected`, { scope: 'expected' })}
                    <span><strong>${c.reporting}</strong> reporting</span>
                    ${c.unmatched ? this.filterLink(html`<strong>${c.unmatched}</strong> not on the roster`, { scope: 'unmatched' }) : nothing}
                    ${c.missing ? this.filterLink(html`<strong>${c.missing}</strong> missing`, { state: 'missing' }) : html`<span><strong>0</strong> missing</span>`}`
                : nothing
            }
            ${c.locked ? this.filterLink(html`<strong>${c.locked}</strong> locked`, { settings: 'locked' }) : nothing}
          </p>`
        : nothing;
    return html`${line}
      <details class="coverage-more">
        <summary>Coverage details</summary>
        <p class="compare">
          <span data-testid="current-settings"
            ><strong>${c.current.toLocaleString()}</strong>
            ${c.current === 1 ? 'machine has' : 'machines have'} the current
            settings</span
          >
          ${known ? nothing : html`<span>${c.roster_unavailable ? 'The list of expected machines could not be read' : 'No list of expected machines'}</span>`}
          ${
            c.not_governed
              ? html`<span data-testid="not-governed"
                  ><strong>${c.not_governed}</strong> not governed:
                  <a href="/console/agents?state=discovered"
                    >${plural(c.discovered, 'discovered agent')}</a
                  >${known && c.missing ? html`, ${this.filterLink(plural(c.missing, 'machine') + ' not reporting', { state: 'missing' })}` : nothing}</span
                >`
              : nothing
          }
          ${
            c.unlinked
              ? html`<span data-testid="unlinked"
                  >${plural(c.unlinked, 'fleet record')} without a device
                  fingerprint ·
                  <a href="/console/devices?tab=roster"
                    >Reconcile in Roster</a
                  ></span
                >`
              : nothing
          }
          ${known && c.roster_source ? html`<span>Expected list from ${ROSTER_SOURCE_LABEL[c.roster_source] ?? c.roster_source}</span>` : nothing}
        </p>
        ${this.renderFleetCounts(c)}
        ${
          channels.length
            ? html`<p class="compare" data-testid="rollout-channels">
                <span>Rollout</span>
                ${channels.map(([name, n]) => this.filterLink(html`${CHANNEL_LABEL[name] ?? name} <strong>${n}</strong>`, { channel: name }))}
              </p>`
            : nothing
        }
      </details>`;
  }

  /** Runners and open findings across the account, each a filter. */
  private renderFleetCounts(c: ProgressCounts): unknown {
    const runners =
      this.fleetAccess('runner') && c.runner_states ? c.runner_states : null;
    const findings = this.fleetAccess('findings') ? c.open_findings : null;
    if (!runners && findings == null) return nothing;
    const parts = runners
      ? RUNNER_FILTERS.filter((state) => runners[state]).map((state) =>
          this.filterLink(
            html`${RUNNER_LABEL[state]} <strong>${runners[state]}</strong>`,
            { runner: state }
          )
        )
      : [];
    return html`<div data-testid="fleet-counts">
      ${runners ? html`<p class="compare"><span>Runners</span>${parts.length ? parts : html`<span>None reported</span>`}</p>` : nothing}
      ${
        findings == null
          ? nothing
          : html`<p class="compare">
              <span>Findings</span>${
                findings
                  ? this.filterLink(
                      html`<strong>${findings}</strong>
                        ${findings === 1 ? 'machine has' : 'machines have'} open
                        findings`,
                      { findings: 'open' }
                    )
                  : html`<span>None open</span>`
              }
            </p>`
      }
    </div>`;
  }

  private renderStrip(): unknown {
    if (!this.can('manage_agents')) return nothing;
    const strip = stripParts(this.summary);
    if (!strip) return nothing;
    return html`<aside class="strip" data-testid="devices-strip">
      <sl-icon name="exclamation-triangle" aria-hidden="true"></sl-icon>
      <span>${strip.text}</span>
      ${strip.review ? html`<a href=${strip.review} @pointerdown=${pressConsoleLink}>Review</a>` : nothing}
    </aside>`;
  }

  /** Ask owners: one Inbox request per selected machine, each to its own owner. */
  private async openAsk(fromMore = false): Promise<void> {
    if (!this.can('manage_agents')) return;
    this.askFromMore = fromMore;
    const generation = ++this.askGeneration;
    const current = (): boolean =>
      generation === this.askGeneration && this.asking !== null;
    this.askMessage = '';
    // A cold entry (the address or the skeleton's link) opens before the
    // first page arrives: show the dialog as loading and wait for the rows.
    if (!this.pager?.ready) {
      this.asking = [];
      this.askLoading = true;
      await this.updateComplete;
      const dialog = this.renderRoot.querySelector('dialog');
      if (dialog && !dialog.open) dialog.showModal();
      await this.firstPage;
      if (generation !== this.askGeneration) return;
      this.askLoading = false;
      if (!this.asking) return;
    }
    const rows = (this.pager?.rows ?? []).filter(hasGap).slice(0, 50);
    this.asking = rows.map((row) => ({ row, send: false }));
    await this.updateComplete;
    const dialog = this.renderRoot.querySelector('dialog');
    if (dialog && !dialog.open) dialog.showModal();
    await Promise.all(
      rows.map(async (row, i) => {
        try {
          const proof = await request<{
            gaps: string[];
            token: string;
            recipients: { id: string; name: string; role: string }[];
            assignments: { reason: string }[];
          }>('/agents/discovery-devices/' + row.fingerprint + '/evidence');
          const reason = proof.gaps.find(
            (gap) => !proof.assignments.some((a) => a.reason === gap)
          );
          const recipient =
            proof.recipients.find((r) => r.role === 'Owner') ??
            proof.recipients[0];
          if (!current() || this.asking![i]?.row !== row) return;
          this.asking![i] = {
            row,
            reason,
            token: proof.token,
            recipient,
            assigned: !reason && proof.gaps.length > 0,
            send: Boolean(reason && recipient),
          };
          this.asking = [...this.asking!];
        } catch {
          if (current() && this.asking![i]?.row === row) {
            this.asking![i] = {
              row,
              send: false,
              note: 'Could not read evidence.',
            };
            this.asking = [...this.asking!];
          }
        }
      })
    );
  }

  /** The single dismissal path: Cancel, Close and Escape all end here. */
  private closeAsk(): void {
    const wasOpen = this.asking !== null;
    this.renderRoot.querySelector('dialog')?.close();
    this.asking = null;
    const url = new URL(location.href);
    if (url.searchParams.get('dialog')) {
      url.searchParams.delete('dialog');
      history.replaceState(history.state, '', url);
    }
    if (!wasOpen) return;
    // The More link that opened the dialog is hidden once the menu closes, so
    // the browser would return focus to the body. Return it to More; a direct
    // address had no opener, so the heading takes focus without an outline.
    const skeleton = this.renderRoot.querySelector('console-route-skeleton');
    const more =
      skeleton?.shadowRoot?.querySelector<HTMLElement>('.more summary');
    const heading = skeleton?.shadowRoot?.querySelector<HTMLElement>('h1');
    if (this.askFromMore && more) more.focus();
    else heading?.focus({ preventScroll: true });
  }

  private async sendAsk(): Promise<void> {
    const items = this.asking;
    if (!items || this.askBusy || !this.can('manage_agents')) return;
    this.askBusy = true;
    for (const item of items) {
      if (!item.send || !item.reason || !item.token || !item.recipient) {
        if (!item.result) item.result = 'skipped';
        continue;
      }
      try {
        await request(
          '/agents/discovery-devices/' + item.row.fingerprint + '/follow-up',
          {
            method: 'PUT',
            body: JSON.stringify({
              reason: item.reason,
              recipient_id: item.recipient.id,
              token: item.token,
              withdraw: false,
            }),
          }
        );
        item.result = 'sent';
      } catch (error) {
        item.result = 'failed';
        item.note =
          error instanceof DirectoryError && error.status === 409
            ? 'Evidence changed. Check the device again.'
            : 'Not sent.';
      }
      this.asking = [...items];
    }
    this.askBusy = false;
    const sent = items.filter((i) => i.result === 'sent').length;
    const failed = items.filter((i) => i.result === 'failed').length;
    this.askMessage = `${plural(sent, 'request')} sent to Inbox${failed ? `, ${failed} not sent` : ''}. Gaps close only after a new report.`;
    if (sent && this.session) {
      this.session.cache.invalidate(
        'device.evidence',
        'console.inbox',
        'console.inbox.count'
      );
      invalidateDirectory(this.session);
      window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
      void refreshInboxCount();
    }
  }

  private renderAsk(): unknown {
    const items = this.asking;
    if (!items) return nothing;
    const reasons: Record<string, string> = {
      failed: 'Check the failed settings write',
      missing: 'Send a first complete report',
      stale: 'Report current settings again',
      removed: 'Check why settings were removed',
      version: 'Update to the pinned release',
    };
    // The close event is queued: a list reopened meanwhile must stay open.
    const generation = this.askGeneration;
    return html`<dialog
      aria-labelledby="ask-title"
      @close=${(e: Event) => {
        // Lit rebinds this listener on the same element, so a close queued
        // before a reopen arrives with the new generation: the dialog being
        // open again marks it as stale.
        if ((e.currentTarget as HTMLDialogElement).open) return;
        if (generation === this.askGeneration && this.asking) this.closeAsk();
      }}
      @cancel=${(e: Event) => {
        e.preventDefault();
        this.closeAsk();
      }}
      aria-busy=${this.askLoading ? 'true' : 'false'}
    >
      <h2 id="ask-title">Ask owners</h2>
      <p>
        Each selected machine sends one Inbox request to its owner, or to an
        account admin when no owner is linked. Only missing reports, settings
        repairs and pinned version updates can be assigned here. Review security
        findings separately on the device page. Settings do not change.
      </p>
      ${
        items.length
          ? html`<ul>
              ${items.map(
                (item) =>
                  html`<li>
                    <label>
                      <input
                        type="checkbox"
                        .checked=${item.send}
                        ?disabled=${!item.reason || !item.recipient || this.askBusy || !!item.result}
                        @change=${(e: Event) => {
                          item.send = (e.target as HTMLInputElement).checked;
                          this.asking = [...items];
                        }}
                      />
                      <span
                        >${deviceTitle(item.row)}
                        <small
                          >${
                            item.note
                              ? item.note
                              : item.assigned
                                ? 'Already assigned in Inbox'
                                : item.reason
                                  ? `${reasons[item.reason] ?? item.reason} · ${item.recipient ? `${item.recipient.name} · ${item.recipient.role}` : 'No eligible owner or admin is visible'}`
                                  : item.token
                                    ? repairStatus(item.row.open_findings)
                                    : 'Checking evidence…'
                          }${item.result === 'sent' ? ' · Sent' : item.result === 'failed' ? ' · Not sent' : ''}</small
                        ></span
                      >
                    </label>
                    ${item.row.open_findings ? html`<a href=${'/console/devices/' + item.row.fingerprint + '?tab=findings'}>Review findings</a>` : nothing}
                  </li>`
              )}
            </ul>`
          : this.askLoading
            ? html`<p role="status">Loading machines in this view…</p>`
            : this.pager?.pageFailed
              ? html`<p role="alert">
                  Could not load devices. Close and retry.
                </p>`
              : html`<p>
                  No assignable report or settings repairs in this view.
                </p>`
      }
      ${this.askMessage ? html`<p role="status">${this.askMessage}</p>` : nothing}
      <footer>
        <sl-button @click=${() => this.closeAsk()}
          >${this.askMessage ? 'Close' : 'Cancel'}</sl-button
        >
        ${
          this.askMessage
            ? nothing
            : html`<sl-button
                variant="primary"
                ?disabled=${this.askBusy || !items.some((i) => i.send)}
                ?loading=${this.askBusy}
                @click=${() => this.sendAsk()}
                >Send requests</sl-button
              >`
        }
      </footer>
    </dialog>`;
  }

  render() {
    if (this.session && !this.session.enabled) return nothing;
    void this.tick;
    const permissions = this.session?.permissions ?? null;
    const base = devicesShape(
      this.session ? permissions : [],
      this.manageFleet
    );
    const shape = {
      ...base,
      state: headerSentence(this.account, this.pager?.count?.total),
      more: base.more?.map((link) => sectionLink(link, location.search)),
    };
    if (this.session && !this.allowed)
      return html`<console-route-skeleton
        .shape=${{ ...shape, state: 'Compare recent reports with the machines you expect.', action: undefined, more: undefined, filters: undefined, columns: undefined }}
        .busy=${false}
      >
        <p role="alert">
          You cannot see devices here. An account admin can review your access.
          <a href="/console">Home</a>
        </p>
      </console-route-skeleton>`;
    const pager = this.pager;
    const ready = pager?.ready ?? false;
    const empty = ready && !pager!.rows.length;
    const age = pager?.staleSince;
    return html`<console-route-skeleton
        .shape=${shape}
        .busy=${!ready && !pager?.pageFailed}
        .empty=${empty && !this.filtered}
        .count=${pager?.count}
        @click=${(e: Event) => {
          const target = e.composedPath()[0];
          if (
            target instanceof HTMLAnchorElement &&
            new URL(target.href).searchParams.get('dialog') === 'ask-owners'
          ) {
            e.preventDefault();
            target.closest('details')?.removeAttribute('open');
            void this.openAsk(true);
          }
        }}
      >
        <div slot="lead">${this.renderStrip()}</div>
        ${this.renderFilters()}
        <div slot="notice">
          ${
            this.unavailable.length
              ? html`<p role="status" data-testid="filters-unavailable">
                  ${this.unavailable.join(' and ')}
                  ${this.unavailable.length === 1 ? 'filter is' : 'filters are'}
                  not available to you here, so
                  ${this.unavailable.length === 1 ? 'it was' : 'they were'} not
                  applied.
                </p>`
              : nothing
          }
          ${
            this.accountFailed &&
            !pager &&
            (this.query.runner || this.query.findings)
              ? html`<p role="status">
                  The runner and findings filters wait for the coverage counts.
                </p>`
              : nothing
          }
          ${this.renderCompare()}
          ${
            pager?.pageFailed || pager?.countFailed
              ? html`<div role="alert">
                  ${pager.pageFailed ? 'Could not load devices.' : 'Could not load the count.'}
                  ${age ? `Showing results saved ${new Date(age).toLocaleString()}.` : nothing}
                  <sl-button size="small" @click=${() => pager.retry()}
                    >Retry</sl-button
                  >
                </div>`
              : nothing
          }
        </div>
        ${
          empty
            ? html`<div class="empty">
                <p>
                  ${this.filtered ? 'No machine matches these filters.' : 'Onboard agents to see which machines are reporting.'}
                </p>
                ${
                  this.filtered
                    ? this.filterLink('Clear filters', {})
                    : this.can('manage_agents')
                      ? html`<a href="/console/agents?dialog=onboard"
                          >Onboard agents</a
                        >`
                      : nothing
                }
              </div>`
            : ready
              ? html`<console-windowed-list
                  label="Devices"
                  .columns=${shape.columns}
                  .count=${pager!.count}
                  .rows=${pager!.rows}
                  .sort=${this.query.sort}
                  .present=${(row: DeviceRow) => this.present(row)}
                  .more=${pager!.hasMore}
                  .fetching=${pager!.loading}
                  @load-more=${() => pager!.loadMore()}
                  @sort-change=${(e: CustomEvent<string>) => this.setQuery({ sort: e.detail })}
                ></console-windowed-list>`
              : nothing
        }
        <p class="last-seen">
          <a href=${lastSeenHref(this.query)}
            >Sort by last seen, including runner heartbeats</a
          >${(() => {
            const dropped = lastSeenDropped(this.query, this.window);
            return dropped.length
              ? html`<span class="meta" data-testid="last-seen-dropped">
                  That list cannot filter by ${dropped.join(', ')}; it opens
                  without
                  ${dropped.length === 1 ? 'that filter' : 'those filters'}.</span
                >`
              : nothing;
          })()}
        </p>
        <details class="limits">
          <summary>What this page can and cannot prove</summary>
          <p>
            Covered means an authenticated inventory report arrived in this
            window. A settings receipt shows delivery only. Neither shows that
            an agent loaded an extension or that a check ran. Only a list of
            expected machines gives a total; seats never count as machines.
          </p>
        </details>
      </console-route-skeleton>
      ${this.renderAsk()}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'device-coverage': DeviceCoverage;
  }
}
