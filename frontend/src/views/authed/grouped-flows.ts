/**
 * Flows, grouped by preset, tracker, runner pool or state, for people on the
 * new console. Mounted by the Flows list when a grouping is chosen; the
 * ungrouped table with every column and tool stays the list's other body.
 *
 * Groups start closed and show how many flows match, how many are paused (or
 * retired) and the latest result. A group opens in place with its own
 * cursor. People pick rows, a whole group or every matching flow (with
 * exclusions); a bulk change goes through the selection dialog, which
 * freezes the exact list on the server before anything is applied.
 */
import { disclose } from '../../console-motion';
import { statusBadge, type StatusTone } from '../../utils/status-badge';
import { css, html, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { flowDetailUrl, manualStartAllowed } from '../../actions/flow-actions';
import { ApiError, triggerFlowExecution, updateFlow } from '../../api';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import {
  renderSelectionBar,
  WorkSelection,
  type BarAction,
  type ScopeChoice,
  type WorkDialogOptions,
  type WorkSelectionDialog,
} from '../../components/work-selection';
import '../../components/work-selection';
import { hasPermission } from '../../permissions';
import { Router } from '../../router';
import {
  flowCount,
  flowGroups,
  groupFlows,
  restoreFlow,
  retireFlow,
  type FlowFilters,
  type FlowGroup,
  type FlowGroupBy,
  type FlowItem,
  type WorkAction,
  type WorkSelectionRequest,
} from '../../run-groups-api';
import { formatLocalDateTime, formatRelativeTime } from '../../utils/date';
import { readPagedList } from '../../utils/console-snapshot';
import { RunWindow } from './run-window';
import type { FlowRange } from './flows-view';
import { rememberFlow, type FlowListSession } from './flows-route';
import {
  chevron,
  cleanFilters,
  CursorChain,
  focusedAnchor,
  formatCount,
  groupedStyles,
  MenuState,
  placeholderGroups,
  plural,
  type PagePlace,
  readCount,
  rowMenu,
  scrollerOf,
  type MenuItem,
} from './grouped-list';

export const FLOW_GROUPINGS: ReadonlyArray<[FlowGroupBy, string]> = [
  ['preset', 'Preset'],
  ['tracker', 'Tracker and repository'],
  ['pool', 'Runner pool'],
  ['state', 'State'],
];

/** Read keys of this page; a change anywhere on Flows drops them all. */
export const FLOW_GROUP_RESOURCES = [
  'flows.groups',
  'flows.groups.count',
  'flows.group.flows',
];

const RUN_WORDS: Record<string, string> = {
  PENDING: 'Waiting',
  QUEUED: 'Waiting',
  INITIALIZING: 'Running',
  RUNNING: 'Running',
  SUCCEEDED: 'Succeeded',
  COMPLETED: 'Succeeded',
  FAILED: 'Failed',
  ERROR: 'Failed',
  TIMEOUT: 'Failed',
  CANCELLED: 'Cancelled',
  STOPPED: 'Stopped',
  SKIPPED: 'Skipped',
};

/** A run status in the console's words; unknown ones pass through. */
export function runWord(status: string | null | undefined): string {
  if (!status) return '';
  const upper = status.toUpperCase();
  return RUN_WORDS[upper] ?? upper.charAt(0) + upper.slice(1).toLowerCase();
}

function runVariant(status: string): StatusTone {
  const word = runWord(status);
  if (word === 'Failed') return 'danger';
  if (word === 'Succeeded') return 'success';
  return 'neutral';
}

type FlowState = 'Enabled' | 'Paused' | 'Draft' | 'Retired';

function stateOf(flow: FlowItem): FlowState {
  if (flow.retired_at) return 'Retired';
  if (!flow.is_enabled) return 'Paused';
  if (
    !flow.is_shared &&
    !flow.trigger_event_source &&
    !flow.last_run &&
    flow.total_runs === 0
  )
    return 'Draft';
  return 'Enabled';
}

const SENTENCES: Record<Exclude<WorkAction, 'stop'>, string> = {
  pause: 'Pause these flows. Runs already in progress will finish.',
  resume: 'Resume these flows. Each starts again on its next event.',
  retire:
    'Retire these flows. Nothing starts them, manual runs and retries included. Their history stays, and Restore returns them paused.',
  restore:
    'Restore these flows. They return paused and start again only after Resume.',
};

const VERBS: Record<Exclude<WorkAction, 'stop'>, string> = {
  pause: 'Pause',
  resume: 'Resume',
  retire: 'Retire',
  restore: 'Restore',
};

const RECEIPTS = {
  pause: 'Paused',
  resume: 'Resumed',
  retire: 'Retired',
  restore: 'Restored, paused',
} as const;

type FlowAction = Exclude<WorkAction, 'stop'>;

function flowIds(action: FlowAction, ids: string[]): WorkSelectionRequest {
  return { kind: 'flow', action, scope: { type: 'ids', ids }, exclude_ids: [] };
}

/** The table and groups use the same review and retry only the failed IDs. */
function flowReview(action: FlowAction, scope: ScopeChoice): WorkDialogOptions {
  return {
    kind: 'flow',
    action,
    title: `${VERBS[action]} ${scope.count === 1 ? 'flow' : 'flows'}`,
    verb: VERBS[action],
    noun: { one: 'flow', many: 'flows' },
    sentence: SENTENCES[action],
    scopes: [scope],
    receipts: {
      eligible: 'Will change',
      applied: RECEIPTS[action],
      already: 'Already in this state',
      blocked: 'Blocked',
      changed: 'Changed since the review',
      failed: 'Failed',
      rejected: 'Rejected',
    },
    retry: (ids) => flowIds(action, ids),
  };
}

export function selectedFlowReview(
  action: FlowAction,
  rows: readonly { id: string; name: string }[]
): WorkDialogOptions {
  const ids = rows.map((row) => row.id);
  return flowReview(action, {
    id: 'ids',
    label: rows.length === 1 ? rows[0].name : `${rows.length} selected flows`,
    count: rows.length,
    names: rows.map((row) => row.name),
    request: () => flowIds(action, ids),
  });
}

/** Kept only in the scoped parent list's history entry. */
export interface FlowGroupVisit {
  place?: PagePlace<string> & {
    groupPages: number;
    groupWindow: RunWindow;
    memberWindow: RunWindow;
  };
}

@customElement('console-flow-groups')
export class ConsoleFlowGroups extends LitElement {
  static styles = [
    ...groupedStyles,
    css`
      /* The window already omits offscreen rows. Measure the mounted rows
         at their actual height, including wrapped names and touch controls. */
      .member {
        content-visibility: visible;
      }
      /* Keep the selected count in place while Select all gets its total. */
      .dock:not(.active) .bulk-bar > button:first-child {
        min-width: 16ch;
      }
      .dock[aria-busy='true'] .bulk-bar > button:first-child {
        display: inline-flex;
        visibility: hidden;
      }
      .group .select-group {
        flex: none;
      }
      .block:first-child .group {
        border-radius: var(--console-card-radius, var(--sl-border-radius-large))
          var(--console-card-radius, var(--sl-border-radius-large)) 0 0;
      }
      @media (max-width: 767px), (pointer: coarse) {
        /* Touch targets: the name and the last run are links in their own
           right, so each gets the full hit height. */
        .member a.name,
        .member a.last-run {
          display: inline-flex;
          align-items: center;
          min-height: var(--hit);
        }
      }
      @media (max-width: 767px) {
        /* Only what can be done now; the count and actions stay in reach
           above the bottom bar while something is selected. */
        .bulk-bar .btn[disabled] {
          display: none;
        }
        .dock.active {
          position: sticky;
          bottom: 0;
          z-index: 4;
          padding-block: var(--sl-spacing-x-small);
          background: var(--console-page);
          border-top: 1px solid var(--console-hairline);
        }
        .dock .bulk-bar {
          margin-bottom: 0;
          flex-wrap: nowrap;
          overflow-x: auto;
        }
      }
    `,
  ];

  /** Set by the Flows list before connection. */
  @property({ attribute: false }) session?: FlowListSession;
  @property({ attribute: false }) visit: FlowGroupVisit = {};
  @property({ attribute: false }) range: FlowRange = 'month';
  @property({ attribute: false }) by: FlowGroupBy = 'preset';
  @property({ attribute: false }) filters: FlowFilters = {};
  /** Words for a trigger, from the Flows list (one source for both bodies). */
  @property({ attribute: false }) triggerLabel: (flow: FlowItem) => string = (
    flow
  ) => flow.trigger_event_source ?? 'Manual';

  @state() private open: string | null = null;
  @state() private matched?: number;
  @state() private total?: number;
  @state() private notice = '';
  @state() private countFailed = false;
  @state() private pending = new Map<string, string>();

  private groups?: CursorChain<FlowGroup>;
  private members?: CursorChain<FlowItem>;
  private readonly selection = new WorkSelection();
  private readonly menu = new MenuState(this);
  private countAbort?: AbortController;
  private counting?: Promise<void>;
  private key = '';
  private groupWindow = new RunWindow();
  private memberWindow = new RunWindow();
  private frame = 0;
  private scroller?: HTMLElement;
  private readonly resize = new ResizeObserver(() => this.measure());
  private offset = 0;
  private lastAnchor: string | null = null;
  private departing = false;
  private restoring = false;

  private get memberEstimate(): number {
    return innerWidth < 768
      ? 136
      : matchMedia('(pointer: coarse)').matches
        ? 80
        : 65;
  }

  private readonly measure = (): void => {
    if (this.frame || !this.isConnected || this.departing || this.restoring)
      return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      if (
        !this.isConnected ||
        this.departing ||
        this.restoring ||
        !this.session ||
        this.cache.disposed
      )
        return;
      const scroller = scrollerOf(this);
      if (scroller !== this.scroller) {
        this.scroller?.removeEventListener('scroll', this.measure);
        this.scroller = scroller;
        scroller.addEventListener('scroll', this.measure, { passive: true });
      }
      this.offset = scroller.scrollTop;
      const groups = this.groupWindow.measure(
        this.renderRoot.querySelector('.card[role=list]'),
        this.groups?.rows.map((group) => group.key) ?? [],
        69
      );
      const members = this.memberWindow.measure(
        this.renderRoot.querySelector('.members [role=list]'),
        this.members?.rows.map((flow) => flow.id) ?? [],
        this.memberEstimate
      );
      if (groups || members) this.requestUpdate();
    });
  };

  private readonly rememberFocus = (): void => {
    this.lastAnchor = focusedAnchor(this.shadowRoot);
  };

  private rememberLink(
    event: MouseEvent,
    flow: FlowItem,
    lastRun = false
  ): void {
    if (
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    )
      return;
    this.lastAnchor = (lastRun ? 'last:' : 'flow:') + flow.id;
    this.offset = scrollerOf(this).scrollTop;
    this.departing = true;
    if (!lastRun) rememberFlow(this.cache, flow.id, event);
  }

  private get cache() {
    return this.session!.cache;
  }

  private can(permission: string): boolean {
    return hasPermission(this.session?.permissions ?? null, permission);
  }

  private get filterSet() {
    return cleanFilters(this.filters);
  }

  // Unfiltered headers and totals describe the same flows as the window
  // rolls. Members, filters and selection keep the visit's exact cutoff.
  private get readFilters() {
    return this.filtered ? this.filterSet : { range: this.range };
  }

  /** The scope of every read and selection: grouping and filters. */
  private get scopeKey(): string {
    return JSON.stringify([this.by, this.filterSet]);
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.menu.connect();
    this.departing = false;
    this.resize.observe(this);
    window.addEventListener('scroll', this.measure, { passive: true });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.menu.disconnect();
    this.resize.disconnect();
    window.removeEventListener('scroll', this.measure);
    this.scroller?.removeEventListener('scroll', this.measure);
    this.scroller = undefined;
    cancelAnimationFrame(this.frame);
    this.frame = 0;
    if (this.session && !this.cache.disposed)
      this.visit.place = {
        state: this.key,
        open: this.open,
        pages: this.members?.pages ?? 1,
        groupPages: this.groups?.pages ?? 1,
        focus: this.lastAnchor,
        scroll: this.offset,
        groupWindow: this.groupWindow,
        memberWindow: this.memberWindow,
      };
    this.groups?.dispose();
    this.members?.dispose();
    this.countAbort?.abort();
    this.groups = this.members = undefined;
    this.key = '';
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    if (!this.session || this.cache.disposed) return;
    if (changed.has('visit')) {
      this.key = '';
      this.selection.clear();
    }
    if (this.scopeKey !== this.key) void this.reload();
  }

  /** Read groups and counts for the current grouping and filters. */
  private async reload(): Promise<void> {
    const first = !this.key;
    const previous = this.key;
    this.key = this.scopeKey;
    this.groups?.dispose();
    this.members?.dispose();
    this.members = undefined;
    const back = first ? this.visit.place : undefined;
    const restoring = back?.state === this.key ? back : undefined;
    this.groupWindow = restoring?.groupWindow ?? new RunWindow();
    this.memberWindow = restoring?.memberWindow ?? new RunWindow();
    this.lastAnchor = restoring?.focus ?? null;
    this.offset = restoring?.scroll ?? 0;
    this.restoring = !!restoring;
    this.open = restoring?.open ?? null;
    if (!this.selection.empty && previous && previous !== this.key) {
      // A frozen selection never follows a filter change.
      this.selection.clear();
      this.notice = 'Filters changed. Select again.';
    }
    const by = this.by;
    const filters = this.filters;
    this.groups = new CursorChain<FlowGroup>(
      this.cache,
      'flows.groups',
      { ...this.readFilters, by },
      (cursor, limit, signal) =>
        readPagedList('flows', signal, () =>
          flowGroups(by, filters, cursor, limit, signal)
        ),
      () => this.requestUpdate()
    );
    const groups = this.groups;
    const loaded = groups.load(Math.max(1, restoring?.groupPages ?? 1));
    this.readCount();
    const members = this.open ? this.openMembers(this.open) : undefined;
    const opened = members?.load(Math.max(1, restoring?.pages ?? 1));
    if (!restoring) return;

    // A cached window can return immediately. A partial chain would
    // clamp the scroll position before the missing pages arrive.
    if (groups.pages < restoring.groupPages) await loaded;
    if (restoring.open && (members?.pages ?? 0) < restoring.pages) await opened;
    await this.updateComplete;
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() => resolve())
    );
    if (
      !this.isConnected ||
      this.groups !== groups ||
      this.members !== members ||
      this.cache.disposed
    )
      return;
    scrollerOf(this).scrollTop = restoring.scroll;
    if (restoring.focus) {
      const id = CSS.escape(restoring.focus);
      this.renderRoot
        .querySelector<HTMLElement>(
          `[data-anchor="${id}"] a, [data-anchor="${id}"] button, a[data-anchor="${id}"]`
        )
        ?.focus({ preventScroll: true });
    }
    this.restoring = false;
    this.measure();
  }

  private readCount(): void {
    this.countAbort?.abort();
    const abort = (this.countAbort = new AbortController());
    const filters = this.filters;
    const read = readCount(
      this.cache,
      'flows.groups.count',
      this.readFilters,
      (signal) =>
        readPagedList('flows', signal, () => flowCount(filters, signal)),
      abort.signal
    );
    if (read.hit) {
      this.matched = read.hit.matched;
      this.total = read.hit.total;
    } else this.matched = this.total = undefined;
    this.countFailed = false;
    this.counting = read.refresh.then(
      (count) => {
        if (abort.signal.aborted) return;
        this.matched = count.matched;
        this.total = count.total;
      },
      () => {
        if (!abort.signal.aborted) this.countFailed = true;
      }
    );
  }

  /** Changes made elsewhere: read again what is shown, and move nothing. */
  async revalidate(): Promise<void> {
    if (!this.session || this.cache.disposed) return;
    const { key } = this;
    await Promise.all([
      this.groups?.revalidate(),
      this.members?.revalidate(),
      this.counting?.then(() => {
        if (this.isConnected && key === this.key && !this.cache.disposed)
          this.readCount();
      }),
    ]);
  }

  private openMembers(key: string): CursorChain<FlowItem> {
    this.members?.dispose();
    const by = this.by;
    const filters = this.filters;
    this.members = new CursorChain<FlowItem>(
      this.cache,
      'flows.group.flows',
      { ...this.filterSet, by, key },
      (cursor, limit, signal) =>
        readPagedList('flows', signal, () =>
          groupFlows(by, key, filters, cursor, limit, signal)
        ),
      () => this.requestUpdate()
    );
    return this.members;
  }

  private expand(key: string): void {
    this.restoring = false;
    this.memberWindow.clear();
    if (this.open === key) {
      this.open = null;
      this.members?.dispose();
      this.members = undefined;
      return;
    }
    this.open = key;
    void this.openMembers(key).load();
  }

  /** A removed preset can move its instances into another group. */
  presetRemoved(): void {
    this.selection.clear();
    this.changed();
  }

  /** After any change: drop every Flows read and tell the list. */
  private changed(): void {
    this.cache.invalidate(...FLOW_GROUP_RESOURCES);
    this.dispatchEvent(
      new CustomEvent('flows-changed', { bubbles: true, composed: true })
    );
    void this.groups?.load(this.groups.pages);
    void this.members?.load(this.members.pages);
    this.readCount();
  }

  // -- Selection -------------------------------------------------------

  private get retiredScope(): boolean {
    return this.filters.state === 'retired';
  }

  private request(
    action: FlowAction,
    scope: 'ids' | 'group' | 'all'
  ): WorkSelectionRequest {
    const selection = this.selection;
    const exclude = [...selection.excluded.keys()];
    if (scope === 'ids') return flowIds(action, [...selection.ids.keys()]);
    return {
      kind: 'flow',
      action,
      scope: {
        type: 'query',
        filters: { ...this.filterSet },
        group:
          scope === 'group' && selection.group
            ? { by: selection.group.by, key: selection.group.key }
            : null,
      },
      exclude_ids: exclude,
    };
  }

  private trackScope(): () => boolean {
    const cache = this.cache;
    const key = this.key;
    return () =>
      this.isConnected &&
      !cache.disposed &&
      this.session?.cache === cache &&
      this.can('view_flows') &&
      this.can('edit_flows') &&
      this.scopeKey === key;
  }

  private openDialog(
    action: Exclude<WorkAction, 'stop'>,
    trigger: HTMLElement
  ): void {
    const dialog = this.renderRoot.querySelector<WorkSelectionDialog>(
      'work-selection-dialog'
    );
    if (!dialog || this.selection.empty) return;
    const selection = this.selection;
    const scope: ScopeChoice = {
      id: selection.mode,
      label: selection.describe({ one: 'flow', many: 'flows' }),
      count: selection.size,
      names:
        selection.mode === 'ids'
          ? [...selection.ids.values()]
          : [...selection.excluded.values()],
      request: () => this.request(action, selection.mode),
    };
    const currentScope = this.trackScope();
    const currentRows = selection.track();
    const options: WorkDialogOptions = {
      ...flowReview(action, scope),
      isCurrent: () => currentScope() && currentRows(),
      reselect: () => {
        if (!currentScope() || !currentRows()) return;
        this.selection.clear();
        this.changed();
      },
      stale: selection.filtersKey !== '' && selection.filtersKey !== this.key,
      excluded: [...selection.excluded.values()],
      done: (progress) => {
        if (progress.counts.applied) {
          this.selection.clear();
          this.changed();
        }
      },
    };
    dialog.open(options, trigger);
  }

  private barActions(): BarAction[] {
    if (!this.can('edit_flows')) return [];
    const some = !this.selection.empty;
    const act = (action: Exclude<WorkAction, 'stop'>): BarAction => ({
      label: VERBS[action],
      enabled: some,
      run: (trigger) => this.openDialog(action, trigger),
    });
    if (this.retiredScope) return [act('restore')];
    const codeSelected =
      this.selection.mode === 'ids' &&
      this.members?.rows.some(
        (flow) =>
          flow.agent_type === 'mcp_code' && this.selection.ids.has(flow.id)
      );
    const actions = codeSelected
      ? [act('retire')]
      : [act('pause'), act('resume'), act('retire')];
    if (this.filters.status?.includes('retired')) actions.push(act('restore'));
    return actions;
  }

  private toggleGroup(group: FlowGroup): void {
    if (
      this.selection.mode === 'group' &&
      this.selection.group?.key === group.key
    )
      this.selection.clear();
    else
      this.selection.selectGroup(
        { by: this.by, key: group.key, label: group.label, count: group.flows },
        this.key
      );
    this.notice = '';
    this.requestUpdate();
  }

  // -- Row actions -----------------------------------------------------

  private async rowChange(
    flow: FlowItem,
    action: 'pause' | 'resume' | 'retire' | 'restore'
  ): Promise<void> {
    if (this.pending.has(flow.id)) return;
    const words = {
      pause: 'Pausing…',
      resume: 'Resuming…',
      retire: 'Retiring…',
      restore: 'Restoring…',
    };
    this.pending = new Map(this.pending).set(flow.id, words[action]);
    this.notice = '';
    try {
      if (action === 'retire') await retireFlow(flow.id, flow.config_revision);
      else if (action === 'restore')
        await restoreFlow(flow.id, flow.config_revision);
      else await updateFlow(flow.id, { is_enabled: action === 'resume' });
      this.changed();
    } catch (error) {
      this.notice =
        error instanceof ApiError && error.status === 412
          ? 'This flow changed. Check its current state.'
          : error instanceof Error && error.message
            ? error.message
            : 'Could not change this flow.';
    } finally {
      const next = new Map(this.pending);
      next.delete(flow.id);
      this.pending = next;
    }
  }

  private async run(flow: FlowItem): Promise<void> {
    if (
      !manualStartAllowed(flow) ||
      !flow.is_enabled ||
      this.pending.has(flow.id)
    )
      return;
    const code = flow.agent_type === 'mcp_code';
    if (code && flow.config_revision == null) {
      Router.go(flowDetailUrl(flow));
      return;
    }
    this.pending = new Map(this.pending).set(flow.id, 'Starting…');
    try {
      const execution = code
        ? await triggerFlowExecution(flow.id, undefined, {
            noReplay: true,
            revision: flow.config_revision!,
          })
        : await triggerFlowExecution(flow.id);
      Router.go(
        '/console/flows/executions/' + encodeURIComponent(execution.id)
      );
    } catch (error) {
      this.notice =
        error instanceof Error && error.message
          ? error.message
          : 'Could not start the flow. Try again.';
    } finally {
      const next = new Map(this.pending);
      next.delete(flow.id);
      this.pending = next;
    }
  }

  private flowMenu(flow: FlowItem): MenuItem[] {
    const href = flowDetailUrl(flow);
    const items: MenuItem[] = [{ label: 'Open flow', href }];
    const state = stateOf(flow);
    const busy = this.pending.has(flow.id);
    if (flow.is_shared) return items;
    if (flow.is_preset && state !== 'Retired') {
      if (this.can('create_flows'))
        items.push({
          label: 'Use preset',
          href: '/console/flows/new?preset_id=' + encodeURIComponent(flow.id),
        });
      return items;
    }
    if (
      state !== 'Retired' &&
      this.can('execute_flows') &&
      manualStartAllowed(flow)
    )
      items.push({
        label: 'Run now',
        disabled: busy || state === 'Paused',
        run: () => void this.run(flow),
      });
    if (this.can('edit_flows')) {
      if (
        flow.agent_type !== 'mcp_code' &&
        (state === 'Enabled' || state === 'Draft')
      )
        items.push({
          label: 'Pause',
          disabled: busy,
          run: () => void this.rowChange(flow, 'pause'),
        });
      if (flow.agent_type !== 'mcp_code' && state === 'Paused')
        items.push({
          label: 'Resume',
          disabled: busy,
          run: () => void this.rowChange(flow, 'resume'),
        });
      if (state === 'Retired')
        items.push({
          label: 'Restore',
          disabled: busy,
          run: () => void this.rowChange(flow, 'restore'),
        });
      else
        items.push({
          label: 'Retire',
          separated: true,
          disabled: busy,
          run: () => this.openRetire(flow),
        });
    }
    return items;
  }

  /** One flow's retirement still goes through the review, like a group. */
  private openRetire(flow: FlowItem): void {
    // Focus returns to the row's menu button once the dialog closes.
    const trigger = this.renderRoot.querySelector<HTMLElement>(
      `[data-anchor="${CSS.escape('menu:flow:' + flow.id)}"] > button`
    );
    const dialog = this.renderRoot.querySelector<WorkSelectionDialog>(
      'work-selection-dialog'
    );
    if (!dialog) return;
    dialog.open(
      {
        ...selectedFlowReview('retire', [flow]),
        isCurrent: this.trackScope(),
        done: (progress) => {
          if (progress.counts.applied) this.changed();
        },
      },
      trigger
    );
  }

  // -- Rendering -------------------------------------------------------

  private renderFlow(flow: FlowItem, group: FlowGroup, index: number): unknown {
    const groupKey = group.key;
    const href = flowDetailUrl(flow);
    const state = stateOf(flow);
    const pending = this.pending.get(flow.id);
    const checked = this.selection.has(flow.id, groupKey);
    const run = flow.last_run;
    const unavailable = flow.is_shared || flow.total_runs === null;
    const canSelect =
      this.can('edit_flows') && this.selection.canToggle(groupKey);
    return html`<div
      class="member"
      role="listitem"
      data-window=${flow.id}
      aria-posinset=${index + 1}
      aria-setsize=${group.flows}
      data-anchor=${'flow:' + flow.id}
    >
      ${
        this.can('edit_flows')
          ? html`<label class="check">
              <input
                type="checkbox"
                .checked=${checked}
                ?disabled=${!canSelect}
                aria-label=${'Select ' + flow.name}
                @change=${() => {
                  this.selection.toggle(flow.id, flow.name, groupKey, this.key);
                  this.notice = '';
                  this.requestUpdate();
                }}
              />
            </label>`
          : nothing
      }
      <span class="grow">
        <a
          class="name"
          href=${href}
          @click=${(event: MouseEvent) => this.rememberLink(event, flow)}
          @pointerenter=${() =>
            void consoleRouteLoaders[
              flow.agent_type === 'mcp_code' ? 'code-flow-view' : 'flow-view'
            ]().catch(() => undefined)}
          >${flow.name}</a
        >
        <span class="meta"
          >${flow.is_shared ? 'Shared · ' : flow.is_preset ? 'Saved preset · ' : ''}${this.triggerLabel(flow)}</span
        >
      </span>
      <span class="facts">
        ${statusBadge(pending ?? state, state === 'Enabled' && !pending ? 'success' : 'neutral')}
        ${
          unavailable
            ? html`<span>Last run unavailable</span>`
            : run
              ? html`<a
                  class="last-run"
                  data-anchor=${'last:' + flow.id}
                  @click=${(event: MouseEvent) => this.rememberLink(event, flow, true)}
                  href=${'/console/flows/executions/' + encodeURIComponent(run.id)}
                  title=${run.start_time ? formatLocalDateTime(run.start_time) : ''}
                  >${statusBadge(runWord(run.status), runVariant(run.status))}
                  ${run.start_time ? formatRelativeTime(run.start_time) : ''}</a
                >`
              : html`<span>Never run</span>`
        }
        ${unavailable ? nothing : html`<span class="medium-up">${plural(flow.total_runs ?? 0, 'run')}</span>`}
      </span>
      ${rowMenu(
        'flow:' + flow.id,
        flow.name,
        this.flowMenu(flow),
        this.menu.open === 'flow:' + flow.id,
        this.menu.toggle
      )}
    </div>`;
  }

  private groupDetail(group: FlowGroup): string {
    const parts = [group.detail ?? ''];
    if (group.latest_status)
      parts.push('Last run ' + runWord(group.latest_status).toLowerCase());
    else
      parts.push(
        group.has_shared || group.has_unavailable_runs
          ? 'Last run unavailable'
          : 'Never run'
      );
    return parts.filter(Boolean).join(' · ');
  }

  private renderGroup(group: FlowGroup): unknown {
    const open = this.open === group.key;
    const members = open ? this.members : undefined;
    const selected =
      this.selection.mode === 'group' &&
      this.selection.group?.key === group.key;
    const second = this.retiredScope
      ? `${formatCount(group.retired)} retired`
      : `${formatCount(group.paused)} paused`;
    return html`<div class="block" data-group=${group.key}>
      <div class="group" data-anchor=${'group:' + group.key}>
        <button
          type="button"
          class="toggle"
          aria-expanded=${open}
          @click=${() => this.expand(group.key)}
        >
          ${chevron(open)}
          <span class="grow">
            <span class="name">${group.label}</span>
            <span class="meta">${this.groupDetail(group)}</span>
          </span>
          <span class="right">
            ${plural(group.flows, 'flow')}
            <span class="meta">${second}</span>
          </span>
        </button>
        ${
          this.can('edit_flows')
            ? html`<button
                type="button"
                class="btn select-group"
                aria-pressed=${selected}
                ?disabled=${this.selection.mode === 'all'}
                @click=${() => this.toggleGroup(group)}
              >
                ${selected ? 'Selected' : `Select ${formatCount(group.flows)}`}
              </button>`
            : nothing
        }
      </div>
      ${disclose(
        members,
        (members) =>
          html`<div class="members">
            <div class="group-tools">
              <span class="grow"
                >By name ·
                ${formatCount(Math.min(members.rows.length, group.flows))} of
                ${plural(group.flows, 'flow')}</span
              >
            </div>
            ${
              members.failed
                ? html`<div class="notice member-notice" role="alert">
                    Could not load the flows of this group.
                    <button
                      type="button"
                      class="btn"
                      @click=${() => void members.retry()}
                    >
                      Retry
                    </button>
                  </div>`
                : nothing
            }
            <div role="list" aria-label=${'Flows in ' + group.label}>
              ${
                !members.ready && members.loading
                  ? html`<div class="member placeholder" aria-hidden="true">
                      <span class="stroke wide"></span>
                    </div>`
                  : this.memberWindow.render(
                      members.rows,
                      (flow) => flow.id,
                      this.memberEstimate,
                      [
                        this.lastAnchor?.split(':').pop() ?? null,
                        this.menu.open?.split(':').pop() ?? null,
                      ],
                      (flow, index) => this.renderFlow(flow, group, index)
                    )
              }
            </div>
            ${
              members.hasMore
                ? html`<div class="more-row">
                    <button
                      type="button"
                      class="btn"
                      ?disabled=${members.loading}
                      @click=${() => void members.more()}
                    >
                      Show more
                    </button>
                  </div>`
                : nothing
            }
          </div>`
      )}
    </div>`;
  }

  private get filtered(): boolean {
    return Object.keys(this.filterSet).some((key) => key !== 'stats_since');
  }

  private renderBody(): unknown {
    const groups = this.groups;
    if (!groups) return nothing;
    if (!groups.ready && !groups.failed) return placeholderGroups(5);
    if (groups.ready && !groups.rows.length)
      return html`<div class="card">
        <div class="empty">
          ${
            this.filtered
              ? html`No matching flows.
                  <button
                    type="button"
                    class="btn"
                    @click=${() =>
                      this.dispatchEvent(
                        new CustomEvent('clear-filters', {
                          bubbles: true,
                          composed: true,
                        })
                      )}
                  >
                    Clear filters
                  </button>`
              : html`Flows run agents when an event happens.
                ${
                  this.can('create_flows')
                    ? html`<a class="btn primary" href="/console/flows/new"
                        >New flow</a
                      >`
                    : nothing
                }`
          }
        </div>
      </div>`;
    return html`<div
        class="card"
        role="list"
        aria-label="Flow groups"
        @focusin=${this.rememberFocus}
      >
        ${this.groupWindow.render(
          groups.rows,
          (group) => group.key,
          69,
          [
            this.open,
            this.lastAnchor?.startsWith('group:')
              ? this.lastAnchor.slice(6)
              : null,
          ],
          (group, index) =>
            html`<div
              role="listitem"
              data-window=${group.key}
              aria-posinset=${index + 1}
              aria-setsize=${groups.hasMore ? -1 : groups.rows.length}
            >
              ${this.renderGroup(group)}
            </div>`
        )}
      </div>
      ${
        groups.hasMore
          ? html`<div class="more-row bare">
              <button
                type="button"
                class="btn"
                ?disabled=${groups.loading}
                @click=${() => void groups.more()}
              >
                Show more groups
              </button>
            </div>`
          : nothing
      }`;
  }

  render(): unknown {
    if (!this.session) return nothing;
    const groups = this.groups;
    return html`
      ${
        this.can('edit_flows')
          ? html`<div
              class=${this.selection.empty ? 'dock' : 'dock active'}
              aria-busy=${this.matched === undefined && !this.countFailed && this.selection.empty}
            >
              ${renderSelectionBar({
                selection: this.selection,
                matched: this.matched,
                noun: { one: 'flow', many: 'flows' },
                actions: this.barActions(),
                selectAll: () => {
                  if (this.matched === undefined) return;
                  this.selection.selectAll(this.matched, this.key);
                  this.notice = '';
                  this.requestUpdate();
                },
                clear: () => {
                  this.selection.clear();
                  this.requestUpdate();
                },
              })}
            </div>`
          : nothing
      }
      ${
        groups?.failed || this.countFailed || this.notice
          ? html`<div class="notice" role="alert">
              ${
                this.notice ||
                (groups?.failed
                  ? 'Could not refresh flows.'
                  : 'Could not count flows.')
              }
              ${
                groups?.failed || this.countFailed
                  ? html`<button
                      type="button"
                      class="btn"
                      @click=${() => {
                        if (groups?.failed) void groups.retry();
                        if (this.countFailed) this.readCount();
                      }}
                    >
                      Retry
                    </button>`
                  : nothing
              }
            </div>`
          : nothing
      }
      ${this.renderBody()}
      <work-selection-dialog></work-selection-dialog>
    `;
  }

  protected updated(): void {
    this.measure();
    this.toggleAttribute('selecting', !this.selection.empty);
    const count =
      this.matched === undefined || this.total === undefined
        ? undefined
        : { matched: this.matched, total: this.total };
    const key = JSON.stringify(count ?? null);
    if (key === this.reported) return;
    this.reported = key;
    // The list prints the count in its own toolbar, as for the flat table.
    this.dispatchEvent(new CustomEvent('flow-count', { detail: count }));
  }

  private reported = '';
}

declare global {
  interface HTMLElementTagNameMap {
    'console-flow-groups': ConsoleFlowGroups;
  }
}
