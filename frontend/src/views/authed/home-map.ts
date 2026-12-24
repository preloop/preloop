import { disclose } from '../../console-motion';
import { pinControl } from '../../components/pin-view';
/**
 * Home > Map and its table twin. Both representations read one projection,
 * so they show the same ids, counts, filters, gaps and selection. View,
 * selection and filters live in the URL. Below 768 px the table comes first,
 * with the map one tap away.
 *
 * Lanes are fixed. Each node keeps its slot: a refresh appends new nodes and
 * reserves the slot of a removed one until the person asks for a relayout.
 */
import { css, html, LitElement, nothing, svg, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import { getAccountDetails, getUserProfile } from '../../api';
import '../../components/fleet-map-launcher';
import '../../components/map-node';
import './home-map-table';
import type { MapTableRow } from './home-map-table';
import {
  allNodes,
  DEFAULT_FILTERS,
  EVIDENCE_WORDS,
  fetchEdges,
  fetchKindPage,
  filtersFromUrl,
  KIND_TITLES,
  LANE_TITLES,
  connectionWords,
  mapName,
  mapScope,
  MapReadError,
  readMap,
  urlWith,
  type ConsoleMap,
  type MapEdge,
  type MapFilters,
  type MapKind,
  type MapLane,
  type MapNode,
  type MapWindow,
} from '../../console-map-api';
import { currentConsoleSession } from '../../console-session';
import {
  enterConsolePage,
  focusConsoleHeading,
} from '../../console-transition';
import { LOCATION_CHANGED } from '../../router';
import { historyStateForNavigation } from '../../utils/in-app-history';
import { memberMayOpenActivity } from '../../utils/fleet-map-access';
import { pageTitle } from '../../utils/page-title';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import {
  getConsolePreferences,
  getNavigation,
  subscribeConsolePreferences,
  updateConsolePreferences,
} from '../../utils/console-preferences';

/** The work activity map opens on the period the map already shows. */
const WINDOW_RANGE: Record<MapWindow, string> = {
  '24h': 'last-24h',
  '7d': 'last-7',
  '30d': 'last-30',
  '1y': 'last-365',
};
/** Nodes shown per kind before a group is drilled into. */
export const GROUP_PREVIEW = 8;
const LEGEND = 'Solid line · Own sign-in. Dashed line · Shared connection.';
const NARROW = '(max-width: 767px)';
const TABLE_GROUPS: Record<MapKind, string> = {
  ...KIND_TITLES,
  expected: 'Expected devices without reports',
  discovered: 'Discovered agents',
  server: 'Servers',
};

/** Add catalogue ids each lane's plus offers, in tree order. */
export const LANE_ADD: Record<MapLane, string[]> = {
  people_devices: ['person.invite'],
  agents: ['agent.create'],
  rules: ['rule.create'],
  tools_models: ['server.connect', 'model.create'],
  work: ['flow.create', 'tracker.connect'],
};

const KIND_ICON: Record<MapKind, string> = {
  person: 'person',
  device: 'laptop',
  expected: 'laptop',
  agent: 'robot',
  discovered: 'eye',
  rule: 'shield',
  server: 'hdd-stack',
  model: 'cpu',
  flow: 'diagram-3',
};

/**
 * Merge a fresh id order into the slots already drawn. Existing ids keep
 * their index, removed ids leave a reserved hole (null), new ids append.
 */
export function mergeSlots(
  previous: readonly (string | null)[],
  next: readonly string[]
): (string | null)[] {
  const present = new Set(next);
  const slots = previous.map((id) => (id && present.has(id) ? id : null));
  const placed = new Set(slots.filter(Boolean));
  for (const id of next) if (!placed.has(id)) slots.push(id);
  return slots;
}

export { connectionWords } from '../../console-map-api';

function hasDevices(map: ConsoleMap): boolean {
  return map.lanes.some((l) =>
    l.kinds.some((k) => k.kind === 'device' || k.kind === 'expected')
  );
}

/** Words for the gaps line. Never claims full coverage. */
export function gapsSentence(map: ConsoleMap | undefined): string {
  if (!map) return 'Checking coverage…';
  const { gaps } = map;
  const parts: string[] = [];
  const devices = hasDevices(map);
  if (devices && gaps.uncovered)
    parts.push(
      `${gaps.uncovered} expected ${gaps.uncovered === 1 ? 'device has' : 'devices have'} no report`
    );
  if (gaps.discovered)
    parts.push(
      `${gaps.discovered} discovered ${gaps.discovered === 1 ? 'agent is' : 'agents are'} not governed`
    );
  if (!devices) return parts.length ? parts.join('. ') + '.' : '';
  if (gaps.unknown)
    parts.push(
      `${gaps.unknown} ${gaps.unknown === 1 ? 'device has' : 'devices have'} unknown evidence`
    );
  if (gaps.expected === null)
    parts.push('Expected devices unknown, so coverage cannot be complete');
  const when = gaps.reporting_at
    ? `Last report ${new Date(gaps.reporting_at).toLocaleString()}`
    : 'No device reports yet';
  return [...parts, when].join('. ') + '.';
}

@customElement('home-map')
export class HomeMap extends LitElement {
  @state() private map?: ConsoleMap;
  @state() private failed = false;
  @state() private staleSince?: number;
  @state() private scopeLost = false;
  @state() private filters: MapFilters = { ...DEFAULT_FILTERS };
  @state() private evidence: MapEdge['evidence'] | '' = '';
  @state() private view: 'map' | 'table' = 'map';
  @state() private selected = '';
  @state() private account = '';
  @state() private expanded = new Set<MapKind>();
  @state() private extra = new Map<MapKind, MapNode[]>();
  @state() private cursors = new Map<MapKind, string | null>();
  @state() private extraEdges: MapEdge[] = [];
  @state() private paging = new Set<MapKind>();
  @state() private retry = new Set<MapKind>();
  @state() private slots = new Map<MapLane, (string | null)[]>();
  @state() private addFor: MapLane | '' = '';
  @state() private addActions: {
    id: string;
    label: string;
    consequence: string;
  }[] = [];
  @state() private lines: {
    d: string;
    sign: MapEdge['sign_in'];
    evidence: MapEdge['evidence'];
  }[] = [];
  @state() private narrow = false;
  private origin?: string;
  private closing = false;
  private readKey = '';
  private refreshedAt = 0;
  private abort = new AbortController();
  private cleanup: (() => void)[] = [];
  private observer?: ResizeObserver;
  private frame = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    reducedMotionStyles,
    css`
      :host {
        display: block;
      }
      .page {
        padding: 0 0 var(--sl-spacing-3x-large);
      }
      h1 {
        margin: 0;
        font-size: var(--console-text-h1);
        font-weight: 600;
      }
      .state,
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        overflow-wrap: anywhere;
      }
      .state {
        margin-top: 4px;
        min-height: 1.3em;
      }
      nav.tabs {
        display: flex;
        gap: var(--sl-spacing-large);
        margin: var(--sl-spacing-large) 0 var(--sl-spacing-medium);
        border-bottom: 1px solid var(--console-hairline);
      }
      nav.tabs a {
        padding: var(--sl-spacing-x-small) 0;
        color: var(--console-meta-color);
        text-decoration: none;
        border-bottom: 2px solid transparent;
        margin-bottom: -1px;
      }
      nav.tabs a[aria-current='page'] {
        color: var(--sl-color-neutral-1000);
        border-bottom-color: var(--sl-color-primary-600);
      }
      .toolbar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        min-height: 36px;
      }
      .toolbar .spacer {
        flex: 1;
      }
      .toolbar .placeholder {
        visibility: hidden;
      }
      .toolbar [role='status'] {
        min-width: 12ch;
      }
      .scope {
        color: var(--console-link-color);
        overflow-wrap: anywhere;
        min-width: 0;
      }
      select,
      .button {
        font: inherit;
        color: inherit;
        min-height: 32px;
        background: var(--console-button-face, var(--console-surface));
        border: 1px solid var(--console-button-border, var(--console-hairline));
        border-radius: 4px;
        padding: 0 10px;
        cursor: pointer;
        max-width: 100%;
      }
      label.idle {
        display: inline-flex;
        gap: 6px;
        align-items: center;
      }
      .gaps {
        display: flex;
        gap: var(--sl-spacing-medium);
        align-items: flex-start;
        margin: var(--sl-spacing-medium) 0;
        min-height: 2.6em;
      }
      .gaps p {
        flex: 1;
        margin: 0;
        line-height: 1.4;
      }
      .gaps a {
        color: var(--console-link-color);
        text-decoration: none;
      }
      .graph {
        position: relative;
      }
      .lanes {
        position: relative;
        z-index: 1;
        display: grid;
        grid-template-columns: repeat(var(--lanes, 5), minmax(0, 1fr));
        gap: var(--sl-spacing-x-large);
      }
      svg.links {
        position: absolute;
        inset: 0;
        width: 100%;
        height: 100%;
        pointer-events: none;
        z-index: 0;
      }
      svg.links path {
        fill: none;
        stroke: var(--console-meta-color);
        stroke-width: 1;
        opacity: 0.7;
      }
      svg.links path.shared {
        stroke-dasharray: 4 4;
      }
      svg.links path.unknown {
        opacity: 0.35;
      }
      sl-icon {
        width: 1em;
        height: 1em;
        flex: none;
      }
      .lane {
        position: relative;
        min-width: 0;
      }
      .lane-head {
        display: flex;
        align-items: center;
        min-height: 36px;
        margin-bottom: var(--sl-spacing-small);
        font-weight: 600;
      }
      .lane-head span {
        flex: 1;
      }
      .plus {
        display: inline-grid;
        place-items: center;
        width: 32px;
        height: 32px;
        padding: 0;
        background: none;
        border: 0;
        color: inherit;
        cursor: pointer;
        border-radius: 4px;
      }
      .lane-body {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }
      .group {
        display: flex;
        justify-content: space-between;
        align-items: center;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin-top: var(--sl-spacing-x-small);
      }
      .node {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        min-height: 76px;
        box-sizing: border-box;
        padding: var(--sl-spacing-small);
        background: var(--console-surface);
        border: 1px solid transparent;
        border-radius: 6px;
        color: inherit;
        text-decoration: none;
      }
      .node[aria-current='true'] {
        border-color: var(--sl-color-primary-600);
      }
      .node:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      .node b {
        display: block;
        font-weight: 600;
        overflow-wrap: anywhere;
        margin-bottom: var(--sl-spacing-2x-small);
      }
      .node:hover {
        border-color: var(--console-hairline);
      }
      .node > span {
        min-width: 0;
      }
      .node .meta {
        line-height: 1.4;
      }
      .node sl-icon {
        margin-top: 3px;
        flex: none;
      }
      .reserved {
        min-height: 76px;
        border: 1px dashed var(--console-hairline);
        border-radius: 6px;
      }
      .link {
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        color: var(--console-link-color);
        cursor: pointer;
      }
      .slot {
        min-height: 76px;
        border-radius: 6px;
        background: var(--sl-color-neutral-50);
      }
      .menu {
        position: absolute;
        z-index: 20;
        margin-top: 4px;
        box-sizing: border-box;
        width: max(100%, 240px);
        overflow-wrap: anywhere;
        padding: 6px;
        background: var(--console-surface-raised, var(--console-surface));
        border: 1px solid var(--console-hairline);
        border-radius: 8px;
      }
      .lane:last-child .menu {
        right: 0;
      }
      .menu button {
        display: block;
        width: 100%;
        text-align: left;
        min-height: 44px;
        padding: 6px 8px;
        background: none;
        border: 0;
        border-radius: 4px;
        color: inherit;
        font: inherit;
        cursor: pointer;
      }
      .menu button:hover,
      .menu button:focus-visible {
        background: var(--sl-color-neutral-50);
      }
      .empty,
      .error {
        padding: var(--sl-spacing-large);
        background: var(--console-surface);
        border-radius: 6px;
        line-height: 1.5;
      }
      .empty .link {
        display: flex;
        align-items: center;
        margin-top: var(--sl-spacing-x-small);
      }
      @media (max-width: 767px) {
        .toolbar {
          gap: var(--sl-spacing-x-small);
        }
        .gaps {
          min-height: 4.2em;
        }
        .toolbar select {
          max-width: 100%;
        }
        nav.tabs {
          margin-top: var(--sl-spacing-small);
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        nav.tabs a,
        .scope,
        .gaps a,
        .link,
        .idle,
        select,
        .button,
        .plus {
          display: inline-flex;
          box-sizing: border-box;
          align-items: center;
          min-height: 44px;
          min-width: 44px;
        }
        .plus {
          justify-content: center;
        }
      }
      @media (max-width: 1100px) {
        .lanes {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
        svg.links {
          display: none;
        }
      }
      @media (max-width: 767px) {
        .lanes {
          grid-template-columns: minmax(0, 1fr);
        }
        .node,
        select,
        .button {
          min-height: 44px;
        }
      }
    `,
  ];

  /** Who opens the work activity map; the server scopes what it shows. */
  @state() private reader?: { userId: string; instanceAdmin: boolean };

  connectedCallback(): void {
    super.connectedCallback();
    document.title = pageTitle('Map');
    this.abort = new AbortController();
    const media = window.matchMedia(NARROW);
    this.narrow = media.matches;
    const onMedia = (e: MediaQueryListEvent): void => {
      this.narrow = e.matches;
    };
    media.addEventListener('change', onMedia);
    this.cleanup.push(() => media.removeEventListener('change', onMedia));
    this.readUrl();
    const onPop = (): void => {
      if (location.pathname.replace(/\/$/, '') === '/console/map')
        this.readUrl(true);
    };
    window.addEventListener('popstate', onPop);
    window.addEventListener(LOCATION_CHANGED, onPop);
    this.cleanup.push(() =>
      window.removeEventListener(LOCATION_CHANGED, onPop)
    );
    this.cleanup.push(() => window.removeEventListener('popstate', onPop));
    const cache = currentConsoleSession()?.cache;
    const clear = (): void => {
      this.abort.abort();
      this.scopeLost = true;
      this.map = undefined;
      this.account = this.selected = this.addFor = '';
      this.reader = undefined;
      this.extra.clear();
      this.cursors.clear();
      this.extraEdges = [];
      this.slots.clear();
      this.addActions = [];
      this.lines = [];
      this.origin = undefined;
      this.paging.clear();
      this.retry.clear();
      this.expanded.clear();
    };
    if (cache) this.cleanup.push(cache.onDispose(clear));
    const nav = (): void => {
      const mask = getNavigation();
      if (mask && !mask.children.home?.includes('map')) clear();
      this.requestUpdate();
    };
    nav();
    this.cleanup.push(subscribeConsolePreferences(nav));
    if (this.scopeLost) return;
    void this.read();
    // The work activity map keeps its own places and filters per person.
    void getUserProfile()
      .then((user) => {
        if (user?.id && this.isConnected && !this.scopeLost && !cache?.disposed)
          this.reader = {
            userId: String(user.id),
            instanceAdmin: user.is_superuser === true,
          };
      })
      .catch(() => undefined);
    void getAccountDetails()
      .then((details: { organization_name?: string | null }) => {
        const name = details?.organization_name?.trim();
        if (name && this.isConnected && !this.scopeLost && !cache?.disposed)
          this.account = name;
      })
      .catch(() => undefined);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.abort.abort();
    this.observer?.disconnect();
    cancelAnimationFrame(this.frame);
    for (const release of this.cleanup.splice(0)) release();
  }

  protected firstUpdated(): void {
    const page = this.renderRoot.querySelector<HTMLElement>('.page');
    if (page) this.cleanup.push(enterConsolePage(page));
    const heading = this.renderRoot.querySelector<HTMLElement>('h1');
    if (heading && !this.selected) focusConsoleHeading(heading);
    this.observer = new ResizeObserver(() => this.scheduleLines());
    const graph = this.renderRoot.querySelector('.page');
    if (graph) this.observer.observe(graph);
  }

  protected updated(): void {
    this.scheduleLines();
  }

  /** Read view, selection and filters from the address. */
  private readUrl(fromHistory = false): void {
    if (this.scopeLost) return;
    const params = new URLSearchParams(location.search);
    const previous = this.filters;
    this.filters = filtersFromUrl(location.search);
    const view = params.get('view');
    this.view =
      view === 'table' || view === 'map' ? view : this.narrow ? 'table' : 'map';
    this.evidence = this.filters.evidence;
    const old = this.selected;
    this.selected = params.get('node') ?? '';
    if (this.closing) {
      this.closing = false;
      // The first selection may itself have come from a shared URL.
      if (this.selected) this.clearSelection();
    }
    if (fromHistory && old && !this.selected) void this.restoreFocus(old);
    if (
      fromHistory &&
      (previous.window !== this.filters.window ||
        previous.person !== this.filters.person ||
        previous.idle !== this.filters.idle)
    )
      void this.read();
  }

  /** Server-keyed filters: window, person and idle. Kind and evidence are local. */
  private serverFilters(): MapFilters {
    return { ...this.filters, kind: '', evidence: '' };
  }

  async read(): Promise<void> {
    if (this.scopeLost || !this.isConnected) return;
    this.abort.abort();
    const abort = (this.abort = new AbortController());
    const filters = this.serverFilters();
    const key = JSON.stringify(filters);
    if (this.readKey !== key) {
      this.map = undefined;
      this.staleSince = undefined;
      this.slots = new Map();
      this.extra = new Map();
      this.cursors = new Map();
      this.extraEdges = [];
      this.expanded = new Set();
      this.addFor = '';
      this.readKey = key;
    }
    this.paging = new Set();
    this.retry = new Set();
    const { hit, savedAt, refresh } = readMap(
      currentConsoleSession()?.cache,
      filters,
      abort.signal
    );
    if (hit) {
      this.accept(hit);
      this.refreshedAt = savedAt ?? Date.now();
    }
    this.failed = false;
    try {
      const map = await refresh;
      if (abort.signal.aborted) return;
      this.refreshedAt = Date.now();
      this.staleSince = undefined;
      this.accept(map);
    } catch (error) {
      if (abort.signal.aborted) return;
      if (error instanceof MapReadError && [401, 403].includes(error.status)) {
        this.scopeLost = true;
        this.map = undefined;
      } else if (this.map) this.staleSince = this.refreshedAt;
      else this.failed = true;
    }
  }

  private accept(map: ConsoleMap): void {
    const keepExtra = this.map?.revision === map.revision;
    this.map = map;
    if (!keepExtra) {
      this.extra = new Map();
      this.cursors = new Map(
        map.lanes.flatMap((l) => l.kinds.map((k) => [k.kind, k.next_cursor]))
      );
      this.extraEdges = [];
    }
    this.placeSlots();
  }

  private kindNodes(kind: MapKind): MapNode[] {
    const page = this.map?.lanes
      .flatMap((l) => l.kinds)
      .find((k) => k.kind === kind);
    return [...(page?.nodes ?? []), ...(this.extra.get(kind) ?? [])];
  }

  private placeSlots(): void {
    const next = new Map(this.slots);
    for (const lane of this.map?.lanes ?? []) {
      const ids = lane.kinds
        .flatMap((k) => this.kindNodes(k.kind))
        .map((n) => n.id);
      next.set(lane.lane, mergeSlots(this.slots.get(lane.lane) ?? [], ids));
    }
    this.slots = next;
  }

  private relayout(): void {
    this.slots = new Map();
    this.placeSlots();
  }

  private go(changes: Parameters<typeof urlWith>[1]): void {
    const search = urlWith(location.search, changes);
    const url = `${location.pathname}${search}${location.hash}`;
    if (changes.node)
      history.pushState(
        {
          ...historyStateForNavigation('push'),
          mapSteps: (history.state?.mapSteps ?? 0) + 1,
        },
        '',
        url
      );
    else history.replaceState(history.state, '', url);
  }

  private setFilter(changes: Partial<MapFilters>): void {
    this.go(changes);
    const server =
      'window' in changes || 'person' in changes || 'idle' in changes;
    this.filters = { ...this.filters, ...changes };
    if ('evidence' in changes) this.evidence = changes.evidence ?? '';
    if (server) void this.read();
  }

  private setView(view: 'map' | 'table'): void {
    this.view = view;
    this.go({ view });
  }

  /** First activation selects; a second on the same node opens its page. */
  private activate = (event: MouseEvent, node: MapNode): void => {
    if (
      event.altKey ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.button
    )
      return;
    if (this.selected === node.id && node.href) return;
    event.preventDefault();
    this.origin = node.id;
    this.select(node.id);
  };

  private select(id: string): void {
    if (this.scopeLost || this.closing || this.selected === id) return;
    this.selected = id;
    this.go({ node: id });
  }

  private closeNode(): void {
    if (this.closing || !this.selected) return;
    const depth = history.state?.mapSteps;
    if (Number.isSafeInteger(depth) && depth > 0 && depth < history.length) {
      this.closing = true;
      history.go(-depth);
      return;
    }
    const old = this.selected;
    this.clearSelection();
    void this.restoreFocus(old);
  }

  private clearSelection(): void {
    this.selected = '';
    this.go({ node: '' });
  }

  private async restoreFocus(old: string): Promise<void> {
    const origin = this.origin ?? old;
    this.origin = undefined;
    await this.updateComplete;
    if (!this.isConnected || this.selected || this.scopeLost) return;
    const table = this.renderRoot.querySelector('home-map-table');
    if (table && (await table.focusItem(origin))) return;
    const target =
      this.renderRoot.querySelector<HTMLElement>(
        `[data-node="${CSS.escape(origin)}"]`
      ) ?? this.renderRoot.querySelector<HTMLElement>('h1');
    target?.focus();
  }

  private async more(kind: MapKind): Promise<void> {
    if (this.scopeLost || !this.isConnected || this.paging.has(kind)) return;
    const cursor = this.cursors.get(kind);
    if (this.view === 'map') this.expanded = new Set(this.expanded).add(kind);
    if (!cursor) return;
    const { signal } = this.abort;
    const cache = currentConsoleSession()?.cache;
    const scope = mapScope(cache);
    const revision = this.map?.revision;
    this.paging = new Set(this.paging).add(kind);
    this.retry.delete(kind);
    try {
      const page = await fetchKindPage(
        kind,
        cursor,
        this.serverFilters(),
        scope,
        signal
      );
      if (
        signal.aborted ||
        revision !== this.map?.revision ||
        this.cursors.get(kind) !== cursor
      )
        return;
      const edges = page.nodes.length
        ? await fetchEdges(
            page.nodes.map((n) => n.id),
            this.serverFilters(),
            scope,
            signal
          )
        : [];
      if (signal.aborted || revision !== this.map?.revision) return;
      const ids = new Set(this.kindNodes(kind).map((n) => n.id));
      const extra = new Map(this.extra);
      extra.set(kind, [
        ...(extra.get(kind) ?? []),
        ...page.nodes.filter((n) => !ids.has(n.id)),
      ]);
      this.extra = extra;
      const cursors = new Map(this.cursors);
      cursors.set(kind, page.next_cursor);
      this.cursors = cursors;
      this.placeSlots();
      this.extraEdges = [...this.extraEdges, ...edges];
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof MapReadError && [401, 403].includes(error.status)) {
        cache?.dispose();
        this.scopeLost = true;
      } else this.retry = new Set(this.retry).add(kind);
    } finally {
      if (!signal.aborted) {
        this.paging.delete(kind);
        this.paging = new Set(this.paging);
      }
    }
  }

  private collapse(kind: MapKind): void {
    const expanded = new Set(this.expanded);
    expanded.delete(kind);
    this.expanded = expanded;
  }

  private openAdd(lane: MapLane): void {
    if (this.scopeLost) return;
    const ids = LANE_ADD[lane];
    this.addActions = [];
    this.dispatchEvent(
      new CustomEvent('console-lane-add', {
        bubbles: true,
        composed: true,
        detail: {
          ids,
          respond: (
            actions: { id: string; label: string; consequence: string }[]
          ) => {
            if (!this.scopeLost)
              this.addActions = actions.filter((a) => ids.includes(a.id));
          },
        },
      })
    );
    this.addFor = this.addFor === lane ? '' : lane;
    void this.updateComplete.then(() =>
      (
        this.renderRoot.querySelector<HTMLElement>('.menu button') ??
        this.renderRoot.querySelector<HTMLElement>('.menu')
      )?.focus()
    );
  }

  private launch(id: string): void {
    this.addFor = '';
    this.dispatchEvent(
      new CustomEvent('console-launch', {
        bubbles: true,
        composed: true,
        detail: { id },
      })
    );
  }

  private visibleKind(kind: MapKind): boolean {
    const want = this.filters.kind;
    if (!want) return true;
    return KIND_TITLES[want] === KIND_TITLES[kind];
  }

  private edges(): MapEdge[] {
    const all = [...(this.map?.edges ?? []), ...this.extraEdges];
    return this.evidence
      ? all.filter((e) => e.evidence === this.evidence)
      : all;
  }

  /** Counted nodes after the local kind filter, and the scope total. */
  private counts(): {
    matched: number;
    total: number;
    exact: boolean;
    matchedExact: boolean;
  } {
    let matched = 0;
    let total = 0;
    let exact = true;
    let matchedExact = true;
    for (const page of this.map?.lanes.flatMap((l) => l.kinds) ?? []) {
      total += page.total;
      exact &&= page.exact;
      if (this.visibleKind(page.kind)) {
        matched += page.total;
        matchedExact &&= page.exact;
      }
    }
    return { matched, total, exact, matchedExact };
  }

  private scheduleLines(): void {
    cancelAnimationFrame(this.frame);
    this.frame = requestAnimationFrame(() => this.measureLines());
  }

  /** Draw links between nodes on screen. Off-screen ends are not drawn. */
  private measureLines(): void {
    if (this.view !== 'map' || !this.map) {
      if (this.lines.length) this.lines = [];
      return;
    }
    const graph = this.renderRoot.querySelector<HTMLElement>('.graph');
    if (!graph) return;
    const box = graph.getBoundingClientRect();
    const rect = new Map<string, DOMRect>();
    for (const el of graph.querySelectorAll<HTMLElement>('[data-node]'))
      rect.set(el.dataset.node ?? '', el.getBoundingClientRect());
    const lines: typeof this.lines = [];
    for (const edge of this.edges()) {
      const a = rect.get(edge.source);
      const b = rect.get(edge.target);
      if (!a || !b) continue;
      const [left, right] = a.left <= b.left ? [a, b] : [b, a];
      const x1 = left.right - box.left;
      const y1 = left.top + left.height / 2 - box.top;
      const x2 = right.left - box.left;
      const y2 = right.top + right.height / 2 - box.top;
      if (x2 <= x1) continue;
      const mid = (x1 + x2) / 2;
      lines.push({
        d: `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`,
        sign: edge.sign_in,
        evidence: edge.evidence,
      });
    }
    const same =
      lines.length === this.lines.length &&
      lines.every(
        (l, i) =>
          l.d === this.lines[i].d &&
          l.sign === this.lines[i].sign &&
          l.evidence === this.lines[i].evidence
      );
    if (!same) this.lines = lines;
  }

  /** Vertical arrows stay in a lane, horizontal arrows keep the row if possible. */
  private moveNode(event: KeyboardEvent): void {
    if (event.altKey || event.metaKey || event.ctrlKey || event.shiftKey)
      return;
    const link = event.target as HTMLElement;
    if (!link.matches('[data-node]')) return;
    const lanes = [...this.renderRoot.querySelectorAll('.lane')]
      .map((lane) => [...lane.querySelectorAll<HTMLElement>('[data-node]')])
      .filter((links) => links.length);
    const column = lanes.findIndex((links) => links.includes(link));
    if (column < 0) return;
    const lane = lanes[column];
    const index = lane.indexOf(link);
    let target: HTMLElement | undefined;
    switch (event.key) {
      case 'ArrowUp':
        target = lane[index - 1] ?? lanes[column - 1]?.slice(-1)[0];
        break;
      case 'ArrowDown':
        target = lane[index + 1] ?? lanes[column + 1]?.[0];
        break;
      case 'ArrowLeft':
      case 'ArrowRight': {
        const other = lanes[column + (event.key === 'ArrowRight' ? 1 : -1)];
        target = other?.[index] ?? other?.slice(-1)[0];
        break;
      }
      case 'Home':
        target = lane[0];
        break;
      case 'End':
        target = lane[lane.length - 1];
        break;
      default:
        return;
    }
    event.preventDefault();
    target?.focus();
  }

  private renderNode(node: MapNode): unknown {
    return html`<a
      class="node"
      href=${node.href ?? '#'}
      data-node=${node.id}
      aria-current=${this.selected === node.id ? 'true' : 'false'}
      aria-label="${mapName(node)}, ${node.state}, ${KIND_TITLES[node.kind]}"
      @click=${(e: MouseEvent) => this.activate(e, node)}
    >
      <sl-icon name=${KIND_ICON[node.kind]} aria-hidden="true"></sl-icon>
      <span
        ><b>${mapName(node)}</b
        ><span class="meta"
          >${[node.state, connectionWords(node)].filter(Boolean).join(' · ')}</span
        ></span
      >
    </a>`;
  }

  private renderLane(lane: MapLane): unknown {
    const data = this.map?.lanes.find((l) => l.lane === lane);
    if (!data) return nothing;
    const slots = this.slots.get(lane) ?? [];
    const byId = new Map(
      data.kinds.flatMap((k) => this.kindNodes(k.kind)).map((n) => [n.id, n])
    );
    return html`<section class="lane" aria-label=${LANE_TITLES[lane]}>
      <div class="lane-head">
        <span>${LANE_TITLES[lane]}</span>
        ${
          data.can_add
            ? html`<button
                class="plus"
                type="button"
                aria-label="Add to ${LANE_TITLES[lane]}"
                aria-expanded=${this.addFor === lane ? 'true' : 'false'}
                @click=${() => this.openAdd(lane)}
              >
                <sl-icon name="plus-lg" aria-hidden="true"></sl-icon>
              </button>`
            : nothing
        }
      </div>
      ${disclose(this.addFor === lane, () => this.renderAddMenu())}
      <div class="lane-body">
        ${data.kinds
          .filter((k) => this.visibleKind(k.kind))
          .map((page) => {
            const open = this.expanded.has(page.kind);
            const kindSlots = slots.filter(
              (id) => id === null || byId.get(id)?.kind === page.kind
            );
            const shown = open ? kindSlots : kindSlots.slice(0, GROUP_PREVIEW);
            const loaded = this.kindNodes(page.kind).length;
            const grouped = page.total > GROUP_PREVIEW;
            return html`${
              grouped
                ? html`<div class="group">
                    <span
                      >${`${KIND_TITLES[page.kind]} · ${page.total}${page.exact ? '' : '+'}`}</span
                    >
                    ${
                      open
                        ? html`<button
                            class="link"
                            type="button"
                            @click=${() => this.collapse(page.kind)}
                          >
                            Show fewer
                          </button>`
                        : html`<button
                            class="link"
                            type="button"
                            @click=${() => void this.more(page.kind)}
                          >
                            Show all ${page.total}
                          </button>`
                    }
                  </div>`
                : nothing
            }
            ${repeat(
              shown,
              (id, i) => id ?? i,
              (id) =>
                id === null
                  ? html`<div class="reserved" aria-hidden="true"></div>`
                  : this.renderNode(byId.get(id)!)
            )}
            ${
              open && this.cursors.get(page.kind) && loaded < page.total
                ? html`<button
                    class="link"
                    type="button"
                    @click=${() => void this.more(page.kind)}
                  >
                    ${this.retry.has(page.kind) ? 'Retry' : this.paging.has(page.kind) ? 'Loading…' : `Show ${Math.min(50, page.total - loaded)} more`}
                  </button>`
                : nothing
            }`;
          })}
      </div>
    </section>`;
  }

  private renderAddMenu(): unknown {
    return html`<div
      class="menu"
      role="menu"
      tabindex="-1"
      @keydown=${(e: KeyboardEvent) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          this.addFor = '';
          (
            this.renderRoot.querySelector(
              '.plus[aria-expanded="true"]'
            ) as HTMLElement
          )?.focus();
        }
      }}
    >
      ${
        this.addActions.length
          ? this.addActions.map(
              (a) =>
                html`<button
                  type="button"
                  role="menuitem"
                  @click=${() => this.launch(a.id)}
                >
                  ${a.label}
                  <div class="meta">${a.consequence}</div>
                </button>`
            )
          : html`<p class="meta">Nothing to add here with your access.</p>`
      }
    </div>`;
  }

  private renderGraph(): unknown {
    if (!this.map)
      return html`<div class="lanes" aria-busy="true">
        ${Object.keys(LANE_TITLES).map(
          (lane) =>
            html`<div>
              <div class="lane-head">
                <span>${LANE_TITLES[lane as MapLane]}</span>
              </div>
              <div class="lane-body">
                <div class="slot"></div>
                <div class="slot"></div>
              </div>
            </div>`
        )}
      </div>`;
    const lanes = this.map.lanes.map((l) => l.lane);
    return html`<div class="graph">
      <svg class="links" aria-hidden="true">
        ${this.lines.map(
          (l) => svg`<path class="${l.sign} ${l.evidence}" d=${l.d}></path>`
        )}
      </svg>
      <div
        class="lanes"
        style="--lanes:${lanes.length}"
        @keydown=${this.moveNode}
      >
        ${lanes.map((lane) => this.renderLane(lane))}
      </div>
    </div>`;
  }

  private renderTable(): unknown {
    const rows: MapTableRow[] = [];
    for (const lane of this.map?.lanes ?? []) {
      for (const page of lane.kinds) {
        const { kind, total, exact } = page;
        if (!this.visibleKind(kind) || !total) continue;
        const group = TABLE_GROUPS[kind];
        const nodes = this.kindNodes(kind);
        const count = String(total) + (exact ? '' : '+');
        rows.push({ id: 'group-' + kind, kind, group, count }, ...nodes);
        if (this.cursors.get(kind))
          rows.push({
            id: 'more-' + kind,
            kind,
            more: this.paging.has(kind)
              ? 'Loading…'
              : `Show more ${group.toLowerCase()} (${nodes.length} of ${count})`,
            pending: this.paging.has(kind),
            failed: this.retry.has(kind),
          });
      }
    }
    return html`<home-map-table
      .rows=${rows}
      .loading=${!this.map}
      .activate=${this.activate}
      .selected=${this.selected}
      .load=${(kind: MapKind) => void this.more(kind)}
    ></home-map-table>`;
  }

  private renderBody(): unknown {
    if (this.failed)
      return html`<div class="error" role="alert">
        Could not load coverage.
        <button class="link" type="button" @click=${() => void this.read()}>
          Retry
        </button>
      </div>`;
    if (this.map && !this.map.lanes.length)
      return html`<div class="empty">
        No readable sources.
        <a href="/console?tab=briefing">Return to Briefing</a>
      </div>`;
    const { total, matched } = this.counts();
    if (
      this.map &&
      total === 0 &&
      !this.filters.kind &&
      !this.filters.person &&
      this.filters.idle
    )
      return html`<div class="empty">
        Connect an agent to see what it reaches.
        <a href="/console?tab=briefing">Return to Briefing</a>
      </div>`;
    if (this.map && matched === 0)
      return html`<div class="empty">
        ${
          hasDevices(this.map) &&
          (this.filters.kind === 'device' || this.filters.kind === 'expected')
            ? 'No device reports or expected devices match this scope. Inventory can count fleet devices even if they have no discovery report.'
            : 'No matches.'
        }
        <button
          class="link"
          type="button"
          @click=${() =>
            this.setFilter({ kind: '', evidence: '', person: '', idle: true })}
        >
          Clear filters
        </button>
      </div>`;
    return this.view === 'map' ? this.renderGraph() : this.renderTable();
  }

  private renderToolbar(): unknown {
    const { matched, total, exact, matchedExact } = this.counts();
    const people = this.kindNodes('person');
    const kinds = [...new Set(Object.values(KIND_TITLES))].filter((title) =>
      this.map?.lanes.some((l) =>
        l.kinds.some((k) => KIND_TITLES[k.kind] === title)
      )
    );
    const kindFor = (title: string): MapKind =>
      (Object.keys(KIND_TITLES) as MapKind[]).find(
        (k) => KIND_TITLES[k] === title
      )!;
    const reserved = [...this.slots.values()].some((s) => s.includes(null));
    return html`<div class="toolbar" role="group" aria-label="Map filters">
      ${
        getNavigation()?.children.settings?.includes('account')
          ? html`<a class="scope" href="/console/settings/account"
              >${this.account || 'This account'}</a
            >`
          : nothing
      }
      <select
        aria-label="Kind"
        @change=${(e: Event) =>
          this.setFilter({
            kind: ((e.target as HTMLSelectElement).value
              ? kindFor((e.target as HTMLSelectElement).value)
              : '') as MapKind | '',
          })}
      >
        <option value="" ?selected=${!this.filters.kind}>All kinds</option>
        ${kinds.map(
          (title) =>
            html`<option
              value=${title}
              ?selected=${
                !!this.filters.kind && KIND_TITLES[this.filters.kind] === title
              }
            >
              ${title}
            </option>`
        )}
      </select>
      <select
        aria-label="Evidence"
        @change=${(e: Event) =>
          this.setFilter({
            evidence: (e.target as HTMLSelectElement)
              .value as MapFilters['evidence'],
          })}
      >
        <option value="" ?selected=${!this.evidence}>All evidence</option>
        ${(['configured', 'effective', 'observed'] as const).map(
          (ev) =>
            html`<option value=${ev} ?selected=${this.evidence === ev}>
              ${EVIDENCE_WORDS[ev]}
            </option>`
        )}
      </select>
      ${
        people.length > 1 ||
        this.filters.person ||
        (!this.map && getNavigation()?.children.people?.includes('members'))
          ? html`<select
              aria-label="Person"
              class=${!this.map && !this.filters.person ? 'placeholder' : ''}
              @change=${(e: Event) =>
                this.setFilter({
                  person: (e.target as HTMLSelectElement).value.replace(
                    /^person:/u,
                    ''
                  ),
                })}
            >
              <option value="" ?selected=${!this.filters.person}>
                Everyone
              </option>
              ${people.map(
                (p) =>
                  html`<option
                    value=${p.id}
                    ?selected=${p.id === `person:${this.filters.person}`}
                  >
                    ${p.name}
                  </option>`
              )}
            </select>`
          : nothing
      }
      <select
        aria-label="Activity window"
        title="Observed links count calls recorded in this window."
        @change=${(e: Event) =>
          this.setFilter({
            window: (e.target as HTMLSelectElement)
              .value as MapFilters['window'],
          })}
      >
        ${(['24h', '7d', '30d', '1y'] as const).map(
          (w) =>
            html`<option value=${w} ?selected=${this.filters.window === w}>
              ${w}
            </option>`
        )}
      </select>
      <label class="idle meta"
        ><input
          type="checkbox"
          .checked=${this.filters.idle}
          @change=${(e: Event) =>
            this.setFilter({ idle: (e.target as HTMLInputElement).checked })}
        />Include idle</label
      >
      ${pinControl('map', { ...this.filters, view: this.view, idle: this.filters.idle ? '1' : '0' })}
      <span class="meta" role="status" aria-live="polite"
        >${
          this.map
            ? `${matched}${matchedExact ? '' : '+'} of ${total}${exact ? '' : '+'} nodes`
            : ''
        }</span
      >
      <span class="spacer"></span>
      ${this.renderHomeChoice()}
      ${
        reserved && this.view === 'map'
          ? html`<button
              class="button"
              type="button"
              @click=${() => this.relayout()}
            >
              Relayout
            </button>`
          : nothing
      }
      <button
        class="button"
        type="button"
        @click=${() => this.setView(this.view === 'map' ? 'table' : 'map')}
      >
        ${this.view === 'map' ? 'Open table' : 'Show map'}
      </button>
    </div>`;
  }

  /**
   * Offered only after the server reports the five Map criteria passed. The
   * choice applies to an unqualified Home visit; explicit tab URLs win.
   */
  private renderHomeChoice(): unknown {
    if (!this.map?.home_default_available) return nothing;
    const home = getConsolePreferences().home_tab;
    const next = home === 'map' ? 'briefing' : 'map';
    return html`<button
      class="button"
      type="button"
      @click=${() => {
        void updateConsolePreferences({ home_tab: next }).catch(() =>
          this.requestUpdate()
        );
        this.requestUpdate();
      }}
    >
      ${next === 'map' ? 'Make Map my Home' : 'Make Briefing my Home'}
    </button>`;
  }

  render(): unknown {
    if (this.scopeLost)
      return html`<p role="status">
        Your access changed. <a href="/console?tab=briefing">Return to Home</a>
      </p>`;
    const known = this.selected
      ? (allNodes(this.map).find((n) => n.id === this.selected) ??
        [...this.extra.values()].flat().find((n) => n.id === this.selected))
      : undefined;
    const devices = getNavigation()?.children.devices?.includes('devices');
    const gaps = gapsSentence(this.map);
    return html`<div class="page">
      <h1 tabindex="-1">Home</h1>
      <div class="state">
        ${this.account || 'Your account'} · See what agents can reach and where
        coverage is missing.
      </div>
      <nav class="tabs" aria-label="Home">
        <a href="/console?tab=briefing">Briefing</a>
        <a href="/console/map" aria-current="page">Map</a>
      </nav>
      ${this.renderToolbar()}
      <div class="gaps">
        <p class="meta">
          ${gaps}${this.view === 'map' ? html`${gaps ? html`<br />` : nothing}${LEGEND}` : nothing}
        </p>
        ${devices ? html`<a href="/console/devices">Devices</a>` : nothing}
        ${
          this.reader &&
          memberMayOpenActivity(
            getNavigation(),
            currentConsoleSession()?.permissions
          )
            ? html`<fleet-map-launcher
                activity
                time-range=${WINDOW_RANGE[this.filters.window]}
                user-id=${this.reader.userId}
                ?instance-admin=${this.reader.instanceAdmin}
              ></fleet-map-launcher>`
            : nothing
        }
      </div>
      ${
        this.staleSince && this.map
          ? html`<p role="status">
              Could not refresh coverage. Showing data from
              ${new Date(this.staleSince).toLocaleString()}.
              <button class="link" @click=${() => void this.read()}>
                Retry
              </button>
            </p>`
          : nothing
      }
      ${this.renderBody()}
      ${
        this.selected
          ? html`<map-node
              .node=${this.selected}
              .known=${known}
              .window=${this.filters.window}
              scope=${mapScope(currentConsoleSession()?.cache)}
              @node-close=${() => this.closeNode()}
              @node-select=${(e: CustomEvent<string>) => this.select(e.detail)}
            ></map-node>`
          : nothing
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'home-map': HomeMap;
  }
}
