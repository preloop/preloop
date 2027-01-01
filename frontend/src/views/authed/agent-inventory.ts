import { disclose } from '../../console-motion';
import { pinControl } from '../../components/pin-view';
import { agentsRoute } from './agent-routes';
import '../../components/view-header';
import '../../components/copilot-activity-panel';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import { html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  getAgentOffboardFlows,
  updateAccountAgent,
  updateDiscoveryCandidate,
} from '../../api';
import {
  AGENT_LIFECYCLE_WORDING,
  agentLifecycleReason,
} from '../../actions/agent-actions';
import { confirmDialog } from '../../components/confirm-dialog';
import { confirmAgentOffboard } from '../../components/agent-offboard-dialog';
import type { ResourceAction } from '../../components/resource-actions';
import type {
  ConsoleColumn,
  ConsoleRow,
  ListScroll,
} from '../../components/console-windowed-list';
import '../../components/token-figures';
import '../../table/column-picker';
import {
  clearTablePreferences,
  readTablePreferences,
  writeTablePreferences,
} from '../../table/table-preferences';
import { formatCount } from '../../utils/count-format';
import { agentCostFacts, costLabel } from '../../utils/cost-label';
import { subscriptionEstimate } from '../../utils/subscription-estimate';
import {
  primeDirectory,
  request,
  type ToolDirectoryList,
} from '../../components/tool-directory';
import type { ConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
import { agentKindLabel } from '../../utils/agent-kinds';
import {
  agentSpendOf,
  hasLegacyZero,
  spendWords,
} from '../../utils/agent-spend';
import { formatUsd, formatUsdExact } from '../../utils/money';
import type { ManagedAgentSummary } from '../../types';
import {
  AgentCollection,
  deviceGaps,
  type DeviceGaps,
  agentsPath,
  summaryPath,
  optionalSection,
  SectionRefused,
  statusChip,
  when,
} from './agent-collection';

interface AgentRow {
  id: string;
  name: string;
  agent_kind: string;
  agent?: ManagedAgentSummary;
  candidate_id?: string;
  state: string;
  source: string;
  device?: string;
  owner?: string;
  owner_id?: string;
  reporter?: string;
  reports?: number;
  seen?: string;
  first_seen_at?: string;
  last_seen_at?: string;
  reported_at?: string;
  agent_version?: string;
  mcp_server_count: number;
  reported_enrolled: boolean;
  cli_version?: string;
  workstation_fingerprint?: string;
  manageable: boolean;
  connection_counts?: Record<string, number>;
  connections: { id: string; name: string; state: string; last_use?: string }[];
}
interface Summary extends DeviceGaps {
  types?: string[];
  definitions?: number;
  /** Discovered agents plus expected machines with no fresh report. */
  not_governed?: number;
  discovered?: number;
}

/** One count that opens both halves: discovered agents and silent machines. */
export function notGoverned(s?: Summary): unknown {
  if (!s?.not_governed) return nothing;
  const discovered = s.discovered ?? 0;
  const missing = s.missing ?? 0;
  return html`<span class="not-governed" data-testid="not-governed"
    ><strong>${s.not_governed.toLocaleString()} not governed</strong>:
    ${discovered ? html`<a href="/console/agents?state=discovered">${discovered} discovered agent${discovered === 1 ? '' : 's'}</a>` : nothing}${discovered && missing ? ', ' : nothing}
    ${missing ? html`<a href="/console/devices?state=missing">${missing} machine${missing === 1 ? '' : 's'} not reporting</a>` : nothing}</span
  >`;
}
interface Options {
  kinds: string[];
  sources: string[];
  groups?: Record<string, number>;
  /** Agents in the total that Preloop manages. The rest are discovered. */
  managed?: number;
  copilot_seat_activity?: boolean;
  /** Usage columns the server can order by for this reader. */
  usage_sort?: string[];
}

interface AgentColumn extends ConsoleColumn {
  id: string;
  /** Its share of a wide row. */
  width: string;
  /** Orders by stored usage, when the server offers it. */
  usage?: boolean;
  /** Shows an amount, so it needs `view_cost`. */
  cost?: boolean;
  /** Off until chosen; the row's details always carry the figure. */
  optional?: boolean;
}
const [NAME, STATE, CONNECTION, OWNER, SEEN, REQUESTS, TOKENS, SPEND] =
  agentsRoute.columns as ConsoleColumn[];
const figure = { usage: true, descendingFirst: true, numeric: true };
const COLUMNS: AgentColumn[] = [
  { ...NAME, id: 'name', width: 'minmax(0, 2fr)' },
  { ...STATE, id: 'state', width: '8rem' },
  { ...CONNECTION, id: 'connection', wrap: true, width: '6.25rem' },
  { ...OWNER, id: 'owner', wrap: true, width: 'minmax(0, 1fr)' },
  { ...SEEN, id: 'seen', width: '5.25rem' },
  {
    ...REQUESTS,
    ...figure,
    id: 'requests',
    sort: 'requests',
    width: '5.25rem',
  },
  {
    ...TOKENS,
    ...figure,
    id: 'tokens',
    sort: 'tokens',
    width: '4.5rem',
  },
  {
    ...SPEND,
    ...figure,
    id: 'spend',
    sort: 'spend',
    cost: true,
    wrap: true,
    width: '8rem',
  },
  {
    label: 'Without subscriptions',
    ...figure,
    id: 'unsubscribed',
    sort: 'unsubscribed',
    cost: true,
    optional: true,
    width: 'minmax(9.5rem, 1fr)',
  },
];
const COLUMN_LIST = 'agents-directory';

/** What the agent goes through Preloop for, in words instead of a key name. */
export function connectionWords(
  a: ManagedAgentSummary,
  active: number,
  total: number
): string {
  if (total && !active) return 'No active key';
  if (a.model_gateway_configured && a.mcp_proxy_configured)
    return 'Models and tools';
  if (a.mcp_proxy_configured) return 'Tools only';
  if (a.model_gateway_configured) return 'Models only';
  if (a.onboarding_state === 'waiting_for_local_config')
    return 'Waiting for setup';
  return active ? 'Key only' : 'Not connected';
}

const decisions = '/console/agents/extensions?state=waiting_on_devices';
const connections = '/console/agents/connections';
const typeReview = (kind: string): string =>
  '/console/agents?reviewType=' + encodeURIComponent(kind);

const DEFAULTS = {
  query: '',
  sort: '-seen',
  kind: '',
  source: '',
  state: '',
  owner: '',
  coverage: '',
  seen: '',
  group: '',
  identify: '',
};

/** Read the first page of Agents ahead of a likely visit. */
export async function warmAgents(session: ConsoleSession): Promise<void> {
  if (hasPermission(session.permissions, 'view_agents'))
    await primeDirectory(session.cache, agentsPath, DEFAULTS);
}

@customElement('agent-inventory')
export class AgentInventory extends AgentCollection<AgentRow> {
  protected path = agentsPath;
  protected defaults = { ...DEFAULTS };
  @property({ attribute: false }) actions!: (
    a: ManagedAgentSummary
  ) => ResourceAction[];
  @property({ attribute: false }) features: Record<string, unknown> = {};
  @property() pending = '';
  @state() private summary?: Summary;
  @state() private summaryFailed = false;
  @state() private summaryRefused = false;
  @state() private selecting = false;
  @state() private selected = new Set<string>();
  @state() private busy = new Set<string>();
  @state() private shown: Record<string, boolean> =
    readTablePreferences(COLUMN_LIST)?.columnVisibility ?? {};
  private summaryTicket = 0;

  @state() private reading = false;
  private get offered(): AgentColumn[] {
    const sorts = (this.directory?.totals as unknown as Options | undefined)
      ?.usage_sort;
    return COLUMNS.filter((c) => !c.cost || this.can('view_cost')).map((c) =>
      c.usage && !sorts?.includes(c.sort!) ? { ...c, sort: undefined } : c
    );
  }
  private isShown = (c: AgentColumn): boolean =>
    c.id === 'name' || (this.shown[c.id] ?? !c.optional);
  private get columns(): AgentColumn[] {
    return this.offered.filter(this.isShown);
  }
  private showColumn(id: string, visible: boolean): void {
    this.shown = { ...this.shown, [id]: visible };
    writeTablePreferences(COLUMN_LIST, { columnVisibility: this.shown });
  }
  private resetColumns = (): void => {
    this.shown = {};
    clearTablePreferences(COLUMN_LIST);
  };

  protected override permit(
    next: Record<string, string>
  ): Record<string, string> {
    const by = COLUMNS.find((c) => c.sort === next.sort.replace(/^-/, ''));
    return by?.cost && !this.can('view_cost')
      ? { ...next, sort: this.defaults.sort }
      : next;
  }

  protected override updated(): void {
    super.updated();
    // A linked usage order the server cannot give yet must not end the list.
    const totals = this.directory?.totals as unknown as Options | undefined;
    const by = this.filters.sort?.replace(/^-/, '');
    if (
      totals &&
      COLUMNS.some((c) => c.usage && c.sort === by) &&
      !totals.usage_sort?.includes(by)
    ) {
      this.notice =
        'Usage totals are still being counted. Agents are shown by last seen.';
      this.change('sort', this.defaults.sort);
    }
  }

  protected resetDraft(): void {
    this.summaryTicket++;
    this.selected = new Set();
    this.selecting = this.filtersOpen = this.summaryFailed = false;
    this.summaryRefused = false;
    this.busy = new Set();
    this.summary = undefined;
  }
  protected startScope(): void {
    void this.loadSummary();
  }
  override refresh(): void {
    super.refresh();
    if (this.live) void this.loadSummary();
  }
  override async revalidate(totals = true): Promise<void> {
    await Promise.all([
      super.revalidate(totals),
      totals ? this.loadSummary() : undefined,
    ]);
  }
  private async loadSummary(): Promise<void> {
    if (!this.live || !this.can('manage_agents')) return;
    const ticket = ++this.summaryTicket;
    this.summaryFailed = false;
    this.summaryRefused = false;
    const read = this.session.cache.read(
      { resource: summaryPath },
      optionalSection((signal) => request<Summary>(summaryPath, { signal }))
    );
    if (read.hit) this.summary = read.hit.value;
    try {
      const data = await read.refresh;
      if (this.live && ticket === this.summaryTicket) this.summary = data;
    } catch (error) {
      if (!this.live || ticket !== this.summaryTicket) return;
      // Refused waiting work leaves the list and its permitted actions.
      // Drop the earlier summary too, so a later pending read cannot show it.
      if (error instanceof SectionRefused) {
        this.summaryRefused = true;
        this.summary = undefined;
      } else this.summaryFailed = true;
    }
  }
  /** Onboarded agents are the set Home counts; discovered ones only show here. */
  protected includes(): string {
    const counts = this.directory?.totals as unknown as Options | undefined;
    if (!counts || counts.managed === undefined) return '';
    const found = (this.directory?.totals?.total ?? 0) - counts.managed;
    return found
      ? ` · ${counts.managed.toLocaleString()} onboarded, ${found.toLocaleString()} discovered`
      : ' · all onboarded';
  }
  private review(): unknown {
    const s = this.summary,
      total = this.directory?.totals?.total;
    if (this.summaryRefused) return nothing;
    if (this.summaryFailed)
      return html`<p role="alert">
        Could not check waiting decisions.
        <sl-button size="small" @click=${this.loadSummary}>Retry</sl-button>
      </p>`;
    if (!s && this.can('manage_agents'))
      return html`<div class="notice placeholder">
        <sl-skeleton effect="none"></sl-skeleton>
      </div>`;
    if (
      !s ||
      !(
        s.types?.length ||
        s.definitions ||
        s.failed ||
        s.missing ||
        s.not_governed
      )
    )
      return nothing;
    const link = s.types?.length
      ? typeReview(s.types[0])
      : s.definitions
        ? decisions
        : undefined;
    const parts = [
      total &&
        `${total} agent${total === 1 ? '' : 's'}${s.machines ? ` on ${s.machines} machines` : ''}.`,
      s.types?.length &&
        `${s.types.length} agent type${s.types.length === 1 ? ' needs' : 's need'} a decision.`,
      s.definitions &&
        `${s.definitions} extension${s.definitions === 1 ? ' needs' : 's need'} a decision on devices.`,
    ];
    return html`<aside class="notice">
      <sl-icon name="exclamation-triangle"></sl-icon
      ><span>${parts.filter(Boolean).join(' ')}</span>
      ${link ? html`<a href=${link}>Review</a>` : nothing} ${deviceGaps(s)}
      ${notGoverned(s)}
    </aside>`;
  }
  /**
   * On a phone the header and the notice take half the screen. Reading down
   * the list puts them away; the top of the list brings them back.
   */
  private readingDown = (event: CustomEvent<ListScroll>): void => {
    const { top, spare } = event.detail;
    // A short list would lose its scroll range with the space it gains.
    if (!this.reading && top > 40 && spare > 400) this.reading = true;
    else if (this.reading && top <= 0) this.reading = false;
  };
  private emit(value: string): void {
    this.dispatchEvent(new CustomEvent('agents-action', { detail: value }));
  }
  private more(): unknown {
    return html`<sl-dropdown hoist placement="bottom-end">
      <sl-button slot="trigger" size="small" caret>More</sl-button>
      <sl-menu
        @sl-select=${(e: CustomEvent) => {
          const v = e.detail.item.value;
          if (v === 'select') {
            this.selecting = !this.selecting;
            this.selected = new Set();
          } else this.emit(v);
        }}
      >
        ${this.can('manage_agents') ? html`<sl-menu-item value="onboard">Onboard agents</sl-menu-item>` : nothing}
        ${this.can('manage_own_agents') ? html`<sl-menu-item value="deploy">Deploy a new agent</sl-menu-item><sl-menu-item value="select">${this.selecting ? 'Cancel selection' : 'Select agents'}</sl-menu-item>` : nothing}
        <sl-menu-item value="metrics">Agents and flows together</sl-menu-item>
        <sl-menu-item value="cards">Cards</sl-menu-item>
        <sl-menu-item value="canvas">Canvas</sl-menu-item>
        <sl-menu-item value="map">Map</sl-menu-item>
        ${this.can('manage_account') ? html`<sl-menu-item value="connections">Unassigned keys</sl-menu-item>` : nothing}
        ${this.can('view_flows') ? html`<sl-menu-item value="flows">Flows</sl-menu-item>` : nothing}
        ${this.can('manage_agents') ? html`<sl-menu-item value="types">Type decisions</sl-menu-item><sl-menu-item value="approval">New extensions need approval</sl-menu-item>` : nothing}
        ${this.features.fleet_coverage && this.can('view_device_fleet') ? html`<sl-menu-item value="coverage">Coverage</sl-menu-item>` : nothing}
        ${this.features.preloop_agent === true ? html`<sl-menu-item value="builtin">Preloop agent · Built in</sl-menu-item>` : nothing}
      </sl-menu></sl-dropdown
    >`;
  }
  private async candidate(row: AgentRow): Promise<void> {
    if (!row.manageable || !row.candidate_id || this.busy.size) return;
    if (
      row.state !== 'ignored' &&
      !(await confirmDialog({
        title: 'Ignore discovery',
        message: row.name,
        detail:
          'This report will leave review. You can restore it later. The type decision stays unchanged.',
        confirmLabel: 'Ignore discovery',
        variant: 'primary',
      }))
    )
      return;
    if (!this.live) return;
    this.busy = new Set([row.id]);
    const status = row.state === 'ignored' ? 'new' : 'ignored';
    try {
      await updateDiscoveryCandidate(row.candidate_id, status);
      this.notice =
        status === 'ignored'
          ? 'Report ignored. The type decision is unchanged.'
          : 'Report restored.';
    } catch {
      this.notice =
        'The report could not be changed. Check its current state and try again.';
    } finally {
      this.busy = new Set();
      this.refresh();
    }
  }
  private async apply(
    move: 'suspend' | 'resume' | 'decommission'
  ): Promise<void> {
    if (this.busy.size || !this.live) return;
    const targets = this.directory!.pager.rows.filter(
      (row) =>
        this.selected.has(row.id) &&
        row.manageable &&
        row.agent &&
        row.state !== 'decommissioned' &&
        (move === 'decommission' ||
          (row.state === 'suspended') === (move === 'resume'))
    );
    const excluded = this.selected.size - targets.length;
    if (!targets.length) {
      this.notice = 'No selected agents can make this change.';
      return;
    }
    const wording = AGENT_LIFECYCLE_WORDING[move];
    const changes = new Map<string, Parameters<typeof updateAccountAgent>[1]>();
    this.busy = new Set(targets.map((r) => r.id));
    this.notice = '';
    try {
      if (move === 'decommission') {
        for (const row of targets) {
          const decision = await confirmAgentOffboard(row.id, row.name);
          if (!decision || !this.live) return;
          changes.set(row.id, decision);
        }
      } else {
        const names = new Set<string>();
        let hidden = false;
        for (const row of targets) {
          const plan = await getAgentOffboardFlows(row.id);
          if (!this.live) return;
          for (const flow of plan.flows) names.add(flow.name);
          hidden ||= !!plan.hidden_flows;
        }
        if (
          !(await confirmDialog({
            title: wording.title + ' selected agents',
            message: `${wording.title} ${targets.map((r) => r.name).join(', ')}?`,
            detail: `${wording.detail} Affected flows include ${[...names].join(', ') || 'no visible flows'}. ${hidden ? 'Other flows are outside your visibility. ' : ''}${excluded} excluded.`,
            variant: 'primary',
            confirmLabel: wording.title,
          }))
        )
          return;
      }
      const failed = new Set<string>();
      for (const row of targets) {
        if (!this.live) return;
        try {
          const result = await updateAccountAgent(row.id, {
            ...changes.get(row.id),
            lifecycle_action: move,
            reason: agentLifecycleReason(move, 'Agents'),
          });
          if (
            result.lifecycle_state !==
            (
              {
                suspend: 'suspended',
                resume: 'active',
                decommission: 'decommissioned',
              } as const
            )[move]
          )
            failed.add(row.id);
        } catch {
          failed.add(row.id);
        }
      }
      this.selected = failed;
      this.notice = `${targets.length - failed.size} confirmed. ${excluded} excluded. ${failed.size ? 'Check the remaining selection before retrying.' : ''}`;
      this.refresh();
    } catch {
      this.notice =
        'Could not check affected flows. Review your selection and retry.';
    } finally {
      this.busy = new Set();
    }
  }
  private bulk(): unknown {
    if (!this.selecting) return nothing;
    return html`<div class="bar">
      <span>${this.selected.size} selected</span>
      <sl-button
        size="small"
        ?disabled=${!!this.busy.size}
        @click=${() => {
          this.selected = new Set(
            this.directory?.pager.rows
              .filter((r) => r.agent && r.manageable)
              .map((r) => r.id)
          );
        }}
        >Select loaded</sl-button
      >
      <sl-button size="small" @click=${() => (this.selected = new Set())}
        >Clear</sl-button
      >
      ${(['suspend', 'resume', 'decommission'] as const).map((move) => html`<sl-button size="small" class=${move === 'decommission' ? 'danger' : ''} ?outline=${move === 'decommission'} variant=${move === 'decommission' ? 'danger' : 'default'} ?disabled=${!this.selected.size || !!this.busy.size} @click=${() => this.apply(move)}>${AGENT_LIFECYCLE_WORDING[move].title}</sl-button>`)}
    </div>`;
  }
  private row = (r: AgentRow): ConsoleRow => {
    const a = r.agent;
    const usage = a?.is_shared || a?.usage_computed === false ? undefined : a;
    const spend = agentSpendOf(usage, this.can('view_cost'));
    const cost =
      usage && (spend.kind === 'amount' || spend.kind === 'unpriced')
        ? costLabel(agentCostFacts(usage))
        : { ...spendWords(spend, formatUsd, formatUsdExact), note: '' };
    const groups = (this.directory?.totals as unknown as Options)?.groups;
    const active = r.connections.filter((key) => key.state === 'active');
    const counts = r.connection_counts;
    const current = counts?.active ?? active.length;
    const total = counts
      ? Object.values(counts).reduce((sum, n) => sum + n, 0)
      : r.connections.length;
    const all =
      connections + '?agent=' + encodeURIComponent(r.id) + '&state=all';
    const href = a
      ? '/console/agents/' + r.id
      : '/console/agents?identify=' + encodeURIComponent(r.id);
    const busy = this.busy.has(r.id) || this.pending === r.id;
    const info = a
      ? a.is_shared
        ? '—'
        : html`<span title=${active.map((key) => key.name).join(', ')}
            >${connectionWords(a, current, total)}${current > 1 ? ` · ${current} keys` : ''}</span
          >`
      : 'No verified link';
    const count = (value?: number | null): unknown =>
      value == null
        ? '—'
        : html`<span title=${value.toLocaleString()}
            >${formatCount(value)}</span
          >`;
    const estimate =
      usage &&
      spend.kind === 'amount' &&
      spend.unpriced === 0 &&
      !hasLegacyZero(usage) &&
      usage.subscription_usage_computed === true &&
      usage.subscription_usage !== undefined
        ? subscriptionEstimate(spend.value, usage.subscription_usage)
        : undefined;
    const facts: Record<string, unknown> = {
      state: busy
        ? statusChip('pending')
        : statusChip(r.state === 'active' && a ? a.activity_status : r.state),
      connection: info,
      // Both wrap: two machines may differ only at the end of their names.
      owner: html`<span
          >${r.owner || 'Unassigned'}${a?.owner_claimed ? ' (claimed)' : ''}</span
        ><small>${r.device || 'Unknown device'}</small>`,
      seen: when(r.seen),
      requests: count(usage?.total_requests),
      tokens: count(usage?.token_usage?.total_tokens),
      spend: a
        ? html`<span title=${cost.title} style="white-space: normal"
            >${cost.text}${cost.note ? html` <small>${cost.note}</small>` : nothing}</span
          >`
        : '—',
      unsubscribed: estimate
        ? html`<span title=${estimate.title}>${estimate.text}</span>`
        : '—',
    };
    return {
      id: r.id,
      name: r.name,
      href,
      // A discovered agent has no page: its name opens the report in place.
      activate: a
        ? undefined
        : () =>
            this.renderRoot
              .querySelector<ToolDirectoryList>('tool-directory-list')
              ?.toggleDetails(r.id),
      busy,
      warm: a
        ? () => {
            void import('./agent-detail-view');
          }
        : undefined,
      annotation: html`${
        this.selecting && a && r.manageable
          ? html`<sl-checkbox
              aria-label=${'Select ' + r.name}
              ?disabled=${!!this.busy.size}
              ?checked=${this.selected.has(r.id)}
              @sl-change=${() => {
                const next = new Set(this.selected);
                if (!next.delete(r.id)) next.add(r.id);
                this.selected = next;
              }}
            ></sl-checkbox>`
          : nothing
      }
      ${this.filters.group ? html`<small>${agentKindLabel(r.agent_kind)} · ${groups?.[r.agent_kind] ?? ''}</small>` : nothing}`,
      // A narrow row has room for two columns. Whose agent it is, where it
      // runs, when it was last seen and what it cost are what tells two of
      // them apart, so they stay under the name.
      compactSummary: html`${
          this.columns.slice(1, 3).some((c) => c.id === 'owner')
            ? nothing
            : html`<span style="display: block; white-space: normal"
                >${r.owner || 'Unassigned'}${a?.owner_claimed ? ' (claimed)' : ''}
                · ${r.device || 'Unknown device'}</span
              >`
        }<span style="display: block; white-space: normal" data-recency
          >Seen
          ${when(r.seen)}${usage && spend.kind !== 'withheld' ? html` · <span title=${cost.title}>${cost.text}</span>` : nothing}</span
        >`,
      facts: this.columns.slice(1).map((c) => facts[c.id]),
      actions: html`<section>
        <span class="full"
          >${agentKindLabel(r.agent_kind)} ${r.agent_version} ·
          ${r.source.replace(/_/g, ' ')} · ${r.device || 'Unknown device'} ·
          ${r.owner || 'Unassigned'}
          ${a?.owner_claimed ? '(claimed)' : ''}</span
        >
        ${r.candidate_id ? html`<span class="full">${r.state === 'discovered' && r.first_seen_at && !r.reported_enrolled && Date.now() - Date.parse(r.first_seen_at) < 7 * 86400000 ? 'New this week · ' : ''}Reported by ${r.reporter || 'Unknown reporter'} ${r.workstation_fingerprint ? '· Device ' + r.workstation_fingerprint.slice(0, 8) : ''} · First seen ${when(r.first_seen_at)} · Last seen ${when(r.last_seen_at)} · ${r.mcp_server_count} servers ${r.cli_version ? ' · CLI ' + r.cli_version : ''} ${(r.reports ?? 0) > 1 ? ' · ' + r.reports + ' linked reports' : ''}</span>` : nothing}
        ${
          !a
            ? html`<span class="full"
                  >${r.reported_enrolled ? 'Enrollment reported without a verified link.' : 'No verified link to a registered agent.'}
                  Ignoring a report does not approve the type.</span
                >
                ${
                  r.manageable
                    ? html`<sl-button
                          size="small"
                          ?disabled=${!!this.busy.size}
                          @click=${() => this.candidate(r)}
                          >${r.state === 'ignored' ? 'Restore' : 'Ignore discovery'}</sl-button
                        >
                        <sl-button
                          size="small"
                          @click=${() => this.emit('onboard')}
                          >Onboard</sl-button
                        ><code>preloop agents onboard ${r.agent_kind}</code
                        ><sl-copy-button
                          value=${'preloop agents onboard ' + r.agent_kind}
                          copy-label="Copy onboard command"
                        ></sl-copy-button>`
                    : nothing
                }`
            : html` ${
                  a.is_shared
                    ? nothing
                    : html`<span class="full"
                        >${usage ? html`All time · ${usage.total_requests ?? '—'} requests · ${usage.token_usage?.total_tokens ?? '—'} tokens · ` : nothing}
                        ${estimate ? html`<span title=${estimate.title}>${estimate.text} without subscriptions</span> ·` : nothing}
                        ${a.tool_set_name ? html`Tool set ${a.tool_set_name} ·` : nothing}
                        ${a.latest_model_alias || 'No model recorded'} ·
                        ${Object.entries(a.tags || {})
                          .map(([k, v]) => k + '=' + v)
                          .join(', ')}</span
                      >`
                }
                ${
                  total
                    ? html`<span class="full">
                        ${active.slice(0, 2).map((key) => html`<a href=${connections + '?identify=key:' + key.id}>${key.name} · Active · ${when(key.last_use)}</a>`)}
                        <a href=${all}>${'All connections (' + total + ')'}</a>
                        ${counts ? ['expired', 'revoked'].map((state) => (counts[state] ? html` · ${counts[state]} ${state}` : nothing)) : nothing}
                      </span>`
                    : nothing
                }
                <a href=${href}>Open agent</a>
                ${r.owner_id && this.can('view_users') ? html`<a href=${'/console/people/' + r.owner_id}>Owner</a>` : nothing}
                ${r.manageable ? html`<resource-actions size="small" .actions=${this.actions(a)}></resource-actions>` : nothing}`
        }
        ${r.workstation_fingerprint && this.features.fleet_coverage && this.can('view_device_fleet') ? html`<a href=${'/console/devices/' + r.workstation_fingerprint}>Device</a>` : nothing}
        ${this.can('manage_agents') ? html`<a href=${typeReview(r.agent_kind)}>Review type</a>` : nothing}
      </section>`,
    };
  };
  render(): unknown {
    if (!this.live || !this.directory) return this.unavailable;
    const d = this.directory,
      f = this.filters,
      opts = d.totals as unknown as Options | undefined;
    const columns = this.columns;
    return html`<div
      class="page inventory"
      ?data-reading=${this.reading}
      @list-scroll=${this.readingDown}
      style=${`--agent-columns: ${columns.map((c) => c.width).join(' ')} 5rem`}
    >
      <view-header
        directory
        headerText="Agents"
        description=${agentsRoute.state}
        width="extra-wide"
      >
        <div class="actions" slot="main-column">
          ${this.more()}
          ${this.can('manage_own_agents') ? html`<sl-button size="small" variant="primary" @click=${() => this.emit('add')}>Add an agent</sl-button>` : nothing}
        </div>
      </view-header>
      ${this.review()}
      <div class="bar page-bar">
        ${this.search(agentsRoute.filters[0])}
        ${this.filterButton([f.kind, f.owner, f.seen, f.source, f.coverage, f.state].filter(Boolean).length)}
        <div class="quick" ?data-open=${this.filtersOpen}>
          ${this.pick('state', 'All states', [
            ['active', 'Active'],
            ['suspended', 'Paused'],
            ['decommissioned', 'Decommissioned'],
            ['discovered', 'Discovered'],
            ['onboarded', 'Onboarded, not managed'],
            ['ignored', 'Ignored'],
          ])}
          <sl-button
            size="small"
            @click=${() => this.change('group', f.group ? '' : 'true')}
            >${f.group ? 'Ungroup' : 'Group by kind'}</sl-button
          >
        </div>
        ${pinControl('agents', { ...f, query: undefined, kind: undefined, kinds: f.kind })}
        ${this.count('agents', 'agent')}
        <column-picker
          compact
          .columns=${this.offered.map((c) => ({
            id: c.id,
            label: c.label,
            visible: this.isShown(c),
            hideable: c.id !== 'name',
          }))}
          ?can-reset=${Object.keys(this.shown).length > 0}
          @column-toggle=${(e: CustomEvent) => this.showColumn(e.detail.id, e.detail.visible)}
          @columns-reset=${this.resetColumns}
        ></column-picker>
        ${disclose(
          this.filtersOpen,
          () =>
            html`<div class="extra">
              ${this.pick(
                'kind',
                'All kinds',
                (opts?.kinds || []).map((k) => [k, agentKindLabel(k)])
              )}
              ${this.pick(
                'source',
                'All sources',
                (opts?.sources || []).map((k) => [k, k.replace(/_/g, ' ')])
              )}
              <sl-input
                clearable
                size="small"
                placeholder="Owner name or email"
                aria-label="Owner name or email"
                .value=${f.owner}
                @sl-change=${(e: Event) => this.change('owner', (e.target as HTMLInputElement).value)}
              ></sl-input>
              ${this.seen('Last seen')}
              ${this.pick('coverage', 'Coverage', [
                ['reported', 'Reported in 7 days'],
                ['missing', 'No recent report'],
              ])}
              ${this.phoneSort(this.offered)}
              <small class="help"
                >Search by name, tags:team=build or owner:"Jane Doe".</small
              >
            </div>`
        )}
      </div>
      ${this.bulk()}${this.notice ? html`<p role="status">${this.notice}</p>` : nothing}
      ${d.render('Agents', columns, (r) => this.row(r), this.sort, this.empty(html`Add an agent to see what it can use and what it did. Apps signed in only for tools are under <a href=${connections}>Connections</a>.`))}
      ${this.features.copilot_seat_activity === true && opts?.copilot_seat_activity === true && this.can('view_cost') ? html`<copilot-activity-panel enabled inventory></copilot-activity-panel>` : nothing}
    </div>`;
  }
}
