import { disclose } from '../../console-motion';
import { readPinOptions, pinControl } from '../../components/pin-view';
import {
  mountReports,
  reportStyles,
  ReportsPage,
  selectField,
  facts,
  warm,
} from './reports-page';
import { badge, recordRead } from './record-list';
import type { ConsoleSession } from '../../console-session';
import { isNewConsole } from '../../utils/console-preferences';
import { consoleHref } from '../../console-route-aliases';
import { auditActor, auditHref } from '../../utils/audit-link';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '../../components/view-header';
import '../../components/resource-actions';
import '../../components/list-toolbar';
import '../../components/weekly-value-section';
import {
  loadViewMode,
  saveViewMode,
  type ListViewMode,
} from '../../utils/view-mode';
import type { ResourceAction } from '../../components/resource-actions';
import {
  getFeatures,
  getGovernanceReviewSettings,
  getUserProfile,
  hasPermission,
  updateGovernanceReviewSettings,
  type UserPermissions,
} from '../../api';
import { hasCapability } from '../../capabilities';
import { ConsoleStatus } from '../../controllers/console-status';
import { showToast } from '../../components/confirm-dialog';
import { formatRelativeTime, formatLocalDateTime } from '../../utils/date';
import { formatUsdExact } from '../../utils/money';
import { tableScrollStyles } from '../../styles/table-scroll';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  acknowledgeWeeklyException,
  dismissGovernanceFinding,
  getGovernanceFinding,
  getGovernanceFindings,
  getGovernanceRuns,
  restoreGovernanceFinding,
  updateWeeklyReportPreferences,
  type DismissReason,
  type GovernanceFinding,
  type GovernanceRun,
  type SpendEvidence,
  type ToolEvidence,
} from '../../governance-api';
import { LAST_ON_MODE_KEY } from '../../components/governance-policy-panel';

const REASONS: Record<DismissReason, string> = {
  expected: 'Expected',
  fixed: 'Fixed',
  not_applicable: 'Not applicable',
};
const humanize = (value: string) =>
  value.replace(/_/g, ' ').replace(/^./, (s) => s.toUpperCase());
const stopReason = (value: string): string =>
  ({
    governance_hard_cap: 'Run spending limit reached',
    governance_allowance_exhausted: 'Model allowance exhausted',
    governance_allowance_unknown: 'Model allowance unavailable',
    governance_price_unknown: 'Model pricing unavailable',
  })[value] ?? humanize(value);
/** Plain words for a rule ref; the ref itself stays in `title`. */
export function ruleLabel(ref: string | null | undefined): string {
  if (!ref) return 'Not a policy rule';
  const [prefix, ...rest] = ref.split('.');
  if (prefix === 'policy_notice') return `Policy rule ${rest.join('.')}`;
  const cls =
    prefix === 'must' ? 'requirement' : prefix === 'prefer' ? 'preference' : '';
  if (!cls) return ref;
  if (rest[0] === 'account') return `Your policy (${cls})`;
  return `${humanize(rest.join(' '))} (${cls})`;
}
const KIND_HELP: Record<string, string> = {
  violation: 'Broke a requirement in your policy.',
  inefficiency: 'Missed a preference. Costs time or money, never blocks.',
  anomaly: 'Unusual activity your policy does not cover yet.',
};
const EVIDENCE_SOURCES: Record<string, string> = {
  weekly_signals: 'Weekly usage counts',
  governance_session_digest: 'Session summary',
  summary: 'Session summary',
  metadata: 'Gateway usage data',
  policy_notice_hit: 'Policy rule match',
  spend_outlier_finding: 'Spend outlier',
};
/** Plain words for the kinds a first-seen finding names. */
const FIRST_SEEN_KINDS: Record<string, string> = {
  discovered_agent: 'agent',
  mcp_tool: 'tool',
  cli_client: 'client',
  gateway_subject: 'gateway identity',
};
/**
 * A finding title as people read it. The review names first-seen items by
 * their internal kind ("First seen discovered_agent: …"); say the kind in
 * words and keep the item's own label untouched.
 */
export function findingTitle(title: string): string {
  return title.replace(
    /^First seen ([a-z][a-z0-9_]*): /,
    (_, kind: string) =>
      `First seen ${FIRST_SEEN_KINDS[kind] ?? kind.replace(/_/g, ' ')}: `
  );
}
/** `section` deep links from the weekly email, by finding category. */
export const SECTIONS: Record<string, string> = {
  spend_outlier: 'Spend spikes',
  tool_hygiene: 'Tool hygiene',
  first_seen: 'First seen this week',
};
const money = (value: number) => formatUsdExact(value);
const tokens = (value: number) =>
  value >= 1_000_000
    ? `${(value / 1_000_000).toFixed(1)}M`
    : value >= 1_000
      ? `${(value / 1_000).toFixed(1)}K`
      : String(Math.round(value));
const weekday = (value: string) =>
  new Date(value).toLocaleDateString(undefined, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    timeZone: 'UTC',
  });
/** A session named by its title, else its agent and start time. */
export function sessionName(row: {
  title?: string | null;
  agent_name?: string | null;
  started_at?: string | null;
  runtime_session_id: string;
}): string {
  if (row.title) return row.title;
  const when = row.started_at ? formatLocalDateTime(row.started_at) : '';
  if (row.agent_name)
    return when ? `${row.agent_name}, ${when}` : row.agent_name;
  return `Session ${row.runtime_session_id.slice(0, 8)}`;
}
const evidenceSource = (value: string) =>
  EVIDENCE_SOURCES[value] ?? humanize(value);
const day = (value: string) =>
  new Date(value).toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  });

/** Weekly findings and evidence, gated by the governance_review capability. */
@customElement('governance-view')
export class GovernanceView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  private reports?: WeeklyFindings;
  static styles = [
    reportStyles,
    unsafeCSS(consoleStyles),
    tableScrollStyles,
    css`
      :host {
        display: block;
      }
      .filters,
      .pager,
      .summary {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-medium);
        align-items: end;
        margin: var(--sl-spacing-medium) 0;
      }
      label {
        display: grid;
        gap: 4px;
        font-size: 13px;
      }
      input,
      select {
        color: var(--sl-color-neutral-900);
        background: var(--sl-input-background-color);
        border: 1px solid var(--sl-input-border-color);
        border-radius: 4px;
        padding: 8px;
        max-width: 100%;
        font: inherit;
      }
      input {
        width: 230px;
      }
      .muted,
      dt,
      time {
        color: var(--console-meta-color);
      }
      .empty {
        min-height: 72px;
        display: grid;
        place-items: center;
      }
      .warning {
        padding: var(--sl-spacing-medium);
        border-left: 3px solid var(--sl-color-warning-600);
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 10%,
          transparent
        );
      }
      .error {
        color: var(--sl-color-danger-600);
      }
      h2,
      h3 {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      table {
        width: 100%;
        border-collapse: collapse;
        font-size: 14px;
      }
      th,
      td {
        text-align: left;
        padding: 8px;
        border-bottom: 1px solid var(--console-hairline);
        vertical-align: middle;
      }
      th button {
        font: inherit;
        color: inherit;
        background: none;
        border: 0;
        cursor: pointer;
        padding: 0;
      }
      .number {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      .actions {
        width: 72px;
        min-width: 72px;
        box-sizing: border-box;
        overflow: visible;
      }
      resource-actions::part(container) {
        overflow: visible;
      }
      details {
        margin: var(--sl-spacing-large) 0;
      }
      summary {
        cursor: pointer;
        font-weight: 500;
      }
      .kinds {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        gap: 2px 16px;
      }
      .evidence {
        margin: 0;
        border-left: 2px solid var(--sl-color-neutral-300);
        padding-left: var(--sl-spacing-medium);
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      dl {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr);
        gap: 8px 24px;
      }
      dd {
        margin: 0;
        overflow-wrap: anywhere;
      }
      .cards {
        display: none;
      }
      .cards-active .finding-table {
        display: none;
      }
      .cards-active .cards {
        display: block;
      }
      .collection {
        margin-top: var(--sl-spacing-large);
      }
      list-toolbar {
        margin-bottom: var(--sl-spacing-medium);
      }
      .finding-card {
        padding: var(--sl-spacing-medium) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      .notice {
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
        margin: var(--sl-spacing-medium) 0;
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      .notice p {
        margin: 0 0 var(--sl-spacing-small);
      }
      .section-filter {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .spend-chart {
        width: 100%;
        max-width: 640px;
        height: auto;
        display: block;
      }
      .spend-chart .bar {
        fill: color-mix(in srgb, var(--sl-color-neutral-500) 45%, transparent);
      }
      .spend-chart .bar.outlier {
        fill: var(--sl-color-warning-500);
      }
      .spend-chart .baseline {
        stroke: var(--console-meta-color);
        stroke-dasharray: 4 4;
      }
      .spend-chart text {
        fill: var(--console-meta-color);
        font-size: 12px;
        font-variant-numeric: tabular-nums;
      }
      .spend-chart text.value {
        fill: var(--sl-color-neutral-900);
      }
      .lead {
        font-size: var(--console-text-card-title);
        margin: var(--sl-spacing-small) 0 var(--sl-spacing-medium);
      }
      .detail-actions {
        display: flex;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
      }
      @media (max-width: 639px) {
        .finding-table {
          display: none;
        }
        .cards {
          display: block;
        }
      }
    `,
  ];
  @state() private loading = true;
  @state() private busy = false;
  @state() private error = '';
  @state() private enabled = false;
  @state() private permissions: UserPermissions = [];
  @state() private runs: GovernanceRun[] = [];
  @state() private findings: GovernanceFinding[] = [];
  @state() private dismissed: GovernanceFinding[] = [];
  @state() private detail: GovernanceFinding | null = null;
  @state() private findingId = '';
  @state() private kind = '';
  @state() private severity = '';
  @state() private userId = '';
  @state() private runId = '';
  @state() private offset = 0;
  @state() private runOffset = 0;
  @state() private dismissedOffset = 0;
  @state() private loadingDismissed = false;
  @state() private search = '';
  @state() private sort: 'title' | 'severity' | 'created_at' = 'severity';
  @state() private descending = false;
  @state() private viewMode: ListViewMode = loadViewMode(
    'preloop.governance.view_mode'
  );
  @state() private developers: Record<string, string> = {};
  @state() private dismissedBudgetBanner = false;
  private generation = 0;
  @state() private dismissedOpen = false;
  /** A finding category from a `section` deep link, or '' for all. */
  @state() private section = '';
  /** The review mode, null when unreadable (no view_policies, old server). */
  @state() private reviewMode: string | null = null;
  @state() private modelAnalysisEnabled = true;
  @state() private unsubscribe: '' | 'ask' | 'done' = '';
  @state() private acknowledge: '' | 'ask' | 'done' = '';
  private digestDelivery = '';
  private exceptionKey = '';
  private scrollToSection = false;
  @state() private weeklyValueEnabled = false;
  private valueStart = '';
  private valueEnd = '';
  private valueDeepLink = false;
  private valueSectionLink = false;

  connectedCallback(): void {
    super.connectedCallback();
    this.startWeekly();
  }
  private weeklyPath = '';
  onAfterEnter(): void {
    if (this.weeklyPath !== location.href && this.isConnected) {
      this.reports?.disconnect();
      this.reports = undefined;
      this.unsubscribe = '';
      this.acknowledge = '';
      this.startWeekly();
    }
  }
  private startWeekly(): void {
    this.weeklyPath = location.href;
    this.readQuery();
    mountReports(
      this,
      (session) => {
        this.permissions = session.permissions;
        this.loading = false;
        if (this.unsubscribe) return;
        this.reports = new WeeklyFindings(
          this,
          session,
          this.findingId,
          () => this.notices(),
          (s) => this.spendEvidence(s),
          (t) => this.toolEvidence(t)
        );
      },
      () => void this.load()
    );
  }
  /** Email links carry the run, the section and the unsubscribe intent. */
  private readQuery(): void {
    const params = new URLSearchParams(window.location.search);
    const saved = history.state?.weeklyFilters;
    this.kind = saved?.kind ?? '';
    this.severity = saved?.severity ?? '';
    this.userId = auditActor(saved?.userId);
    this.runId = saved?.runId ?? params.get('run_id') ?? this.runId;
    this.runOffset = saved?.runOffset ?? 0;
    const section = params.get('section') ?? '';
    this.valueSectionLink = section === 'valuable_work';
    this.section = section in SECTIONS ? section : '';
    this.scrollToSection = !!section;
    this.valueStart = params.get('start') ?? '';
    this.valueEnd = params.get('end') ?? '';
    this.valueDeepLink =
      section === 'valuable_work' && !!this.valueStart && !!this.valueEnd;
    if (params.get('unsubscribe') === 'weekly-report') this.unsubscribe = 'ask';
    this.digestDelivery = params.get('digest_delivery') ?? '';
    this.exceptionKey = params.get('ack_exception') ?? '';
    if (
      /^[a-f0-9-]{36}$/i.test(this.digestDelivery) &&
      /^[a-f0-9]{64}$/i.test(this.exceptionKey)
    ) {
      this.acknowledge = 'ask';
    }
  }
  protected updated(): void {
    if (!this.scrollToSection || this.loading) return;
    this.scrollToSection = false;
    this.renderRoot
      .querySelector(
        this.valueSectionLink
          ? 'weekly-value-section'
          : '[aria-label="Findings"]'
      )
      ?.scrollIntoView({ block: 'start' });
  }
  private async stopEmails(): Promise<void> {
    this.busy = true;
    try {
      const updated = await updateWeeklyReportPreferences({
        user_enabled: false,
      });
      if (updated.user_enabled !== false)
        throw new Error('Could not verify yet. Check again.');
      this.unsubscribe = 'done';
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'Could not stop the emails.',
        'danger'
      );
    } finally {
      this.busy = false;
    }
  }
  private async acknowledgeException(): Promise<void> {
    this.busy = true;
    try {
      await acknowledgeWeeklyException(this.digestDelivery, this.exceptionKey);
      this.acknowledge = 'done';
    } catch (error) {
      showToast(
        error instanceof Error
          ? error.message
          : 'Could not mark the exception reviewed.',
        'danger'
      );
    } finally {
      this.busy = false;
    }
  }
  private async turnReviewOn(): Promise<void> {
    this.busy = true;
    try {
      const settings = await updateGovernanceReviewSettings({
        mode:
          localStorage.getItem(LAST_ON_MODE_KEY) === 'on_own_model'
            ? 'on_own_model'
            : 'on_platform',
      });
      this.reviewMode = settings.mode;
      showToast('The AI usage policy review is on.', 'success');
    } catch (error) {
      showToast(
        error instanceof Error
          ? error.message
          : 'Could not turn the review on.',
        'danger'
      );
    } finally {
      this.busy = false;
    }
  }
  disconnectedCallback(): void {
    this.reports?.disconnect();
    this.reports = undefined;
    this.generation++;
    super.disconnectedCallback();
  }
  onBeforeEnter(location: { params: { findingId?: string } }): void {
    this.findingId = location.params.findingId ?? '';
    if (this.isConnected && !this.reports && !this.unsubscribe)
      void this.load();
  }
  private get canManage(): boolean {
    return hasPermission(this.permissions, 'manage_policies');
  }
  private get canCost(): boolean {
    return hasPermission(this.permissions, 'view_cost');
  }
  private get selectedRun(): GovernanceRun | undefined {
    return this.runs.find((r) => r.id === this.runId) ?? this.runs[0];
  }
  private async load(): Promise<void> {
    const generation = ++this.generation;
    this.loading = true;
    this.error = '';
    this.detail = null;
    try {
      const [features, profile] = await Promise.all([
        getFeatures(),
        getUserProfile(),
      ]);
      if (generation !== this.generation) return;
      this.enabled = hasCapability(features.features, 'governance_review');
      this.permissions = profile.permissions;
      this.weeklyValueEnabled = features.features?.weekly_work_value === true;
      if (!this.enabled) return;
      if (hasPermission(this.permissions, 'view_policies'))
        getGovernanceReviewSettings()
          .then((settings) => {
            if (generation === this.generation) {
              this.reviewMode = settings.mode;
              this.modelAnalysisEnabled =
                settings.model_analysis_enabled !== false;
            }
          })
          .catch(() => undefined);
      if (!hasPermission(this.permissions, 'view_policies') && !this.canCost)
        throw new Error(
          'Governance review requires View policies or View cost permission.'
        );
      const detail = this.findingId
        ? await getGovernanceFinding(this.findingId)
        : null;
      const runs = await getGovernanceRuns(this.runOffset, detail?.run_id);
      if (generation !== this.generation) return;
      if (!this.runId && runs.length) this.runId = runs[0].id;
      const findings = this.findingId
        ? []
        : await getGovernanceFindings(this.filters(false));
      if (generation !== this.generation) return;
      this.runs = runs;
      this.findings = findings;
      this.detail = detail;
      const developers = { ...this.developers };
      for (const row of findings)
        if (row.user_id)
          developers[row.user_id] =
            row.user_name || `Member ${row.user_id.slice(0, 8)}`;
      if (this.userId && !developers[this.userId]) {
        developers[this.userId] = `Member ${this.userId.slice(0, 8)}`;
      }
      this.developers = developers;
      if (this.dismissedOpen && !this.findingId) {
        const dismissed = await getGovernanceFindings(this.filters(true));
        if (generation === this.generation) this.dismissed = dismissed;
      }
    } catch (error) {
      if (generation === this.generation)
        this.error =
          error instanceof Error
            ? error.message
            : 'Could not load governance review.';
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }
  private filters(dismissed: boolean) {
    return {
      kind: this.kind,
      severity: this.severity,
      user_id: this.userId,
      run_id: this.runId,
      category: this.section || undefined,
      dismissed,
      offset: dismissed ? this.dismissedOffset : this.offset,
    };
  }
  /** Keep list selections on this history entry, separate from evidence URLs. */
  private rememberFilters(): void {
    const { kind, severity, userId, runId, runOffset } = this;
    history.replaceState(
      {
        ...history.state,
        weeklyFilters: { kind, severity, userId, runId, runOffset },
      },
      ''
    );
  }
  private changeFilter(event: Event): void {
    const target = event.target as HTMLInputElement;
    if (target.name === 'kind') this.kind = target.value;
    if (target.name === 'severity') this.severity = target.value;
    if (target.name === 'user_id') this.userId = target.value.trim();
    if (target.name === 'run_id') {
      this.runId = target.value;
      this.valueDeepLink = false;
    }
    this.offset = 0;
    this.dismissedOffset = 0;
    this.dismissed = [];
    this.rememberFilters();
    void this.load();
  }
  private toggleDismissed(event: Event): void {
    this.dismissedOpen = (event.target as HTMLDetailsElement).open;
    if (this.dismissedOpen) void this.loadDismissed();
  }
  private async loadDismissed(): Promise<void> {
    const generation = this.generation;
    this.loadingDismissed = true;
    try {
      const rows = await getGovernanceFindings(this.filters(true));
      if (generation === this.generation) this.dismissed = rows;
    } catch (error) {
      if (generation === this.generation)
        this.error =
          error instanceof Error
            ? error.message
            : 'Could not load dismissed findings.';
    } finally {
      if (generation === this.generation) this.loadingDismissed = false;
    }
  }
  private async act(
    row: GovernanceFinding,
    reason?: DismissReason
  ): Promise<void> {
    if (this.busy) return;
    this.busy = true;
    this.error = '';
    try {
      const updated = reason
        ? await dismissGovernanceFinding(row.id, reason)
        : await restoreGovernanceFinding(row.id);
      if (this.findingId === row.id) this.detail = updated;
      else await this.load();
      showToast(reason ? 'Finding dismissed.' : 'Finding restored.', 'success');
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not update finding.';
    } finally {
      this.busy = false;
    }
  }
  private actions(row: GovernanceFinding): ResourceAction[] {
    if (!this.canManage) return [];
    if (row.dismissed_at)
      return [
        {
          id: 'restore',
          label: 'Restore',
          disabled: this.busy,
          onClick: () => void this.act(row),
        },
      ];
    return (Object.entries(REASONS) as [DismissReason, string][]).map(
      ([reason, label]) => ({
        id: reason,
        label: `Dismiss: ${label}`,
        disabled: this.busy,
        onClick: () => void this.act(row, reason),
      })
    );
  }
  /** Unsubscribe confirmation and the review-off state, above everything. */
  private notices() {
    const acknowledgment =
      this.acknowledge === 'ask'
        ? html`<div class="notice" data-acknowledge>
            <p>
              <strong>Mark the emailed exception reviewed?</strong> It stays
              quiet unless the recorded condition changes materially or resolves
              and recurs.
            </p>
            <sl-button
              variant="primary"
              ?loading=${this.busy}
              @click=${() => void this.acknowledgeException()}
              >Mark reviewed</sl-button
            ><sl-button @click=${() => (this.acknowledge = '')}
              >Cancel</sl-button
            >
          </div>`
        : this.acknowledge === 'done'
          ? html`<div class="notice" data-acknowledged role="status">
              Exception marked reviewed.
            </div>`
          : nothing;
    const unsubscribe =
      this.unsubscribe === 'ask'
        ? html`<div class="notice" data-unsubscribe>
            <p>
              <strong>Stop the weekly report email?</strong> You can turn it
              back on in ${isNewConsole() ? 'Rules' : 'Policies'}, AI usage
              policy.
            </p>
            <div class="detail-actions">
              <sl-button
                variant="primary"
                size="small"
                ?loading=${this.busy}
                @click=${() => void this.stopEmails()}
                >Stop my weekly emails</sl-button
              ><sl-button
                size="small"
                href=${consoleHref('/console/governance')}
                >Keep them</sl-button
              >
            </div>
          </div>`
        : this.unsubscribe === 'done'
          ? html`<div class="notice" data-unsubscribed role="status">
              <p>
                You will no longer get the weekly report email. This does not
                change your independent AI review setting.
              </p>
            </div>`
          : nothing;
    const off =
      this.modelAnalysisEnabled && this.reviewMode === 'off'
        ? html`<div class="notice" data-review-off>
            <p>
              <strong>The AI usage policy review is off.</strong> No sessions
              are read, no review runs and nothing is spent. Findings below are
              from earlier weeks.
            </p>
            ${
              this.canManage
                ? html`<sl-button
                    variant="primary"
                    size="small"
                    ?loading=${this.busy}
                    @click=${() => void this.turnReviewOn()}
                    >Turn it on</sl-button
                  >`
                : html`<p class="muted">
                    Ask someone who manages policies to turn it on.
                  </p>`
            }
          </div>`
        : nothing;
    return html`${acknowledgment}${unsubscribe}${off}`;
  }
  private coverage(run?: GovernanceRun) {
    if (!run)
      return html`<p class="empty">
        No review runs yet. The first scheduled review runs on Monday after
        enablement.
      </p>`;
    return html`<div class="summary" data-coverage>
        <p>
          Week of ${day(run.window_start)} to ${day(run.window_end)} (UTC).
          ${
            run.model_analysis_enabled === false
              ? `Deterministic checks cover ${run.sessions_considered} sessions.`
              : `Reviewed ${run.sessions_summarized} of ${run.sessions_considered} sessions.`
          }
        </p>
        <sl-badge
          class="chip"
          pill
          variant=${run.status === 'failed' ? 'danger' : run.status === 'partial' ? 'warning' : 'neutral'}
          >${humanize(run.status)}</sl-badge
        >
        ${this.canCost && run.platform_cost !== undefined ? html`<span>Spend est. ${formatUsdExact(run.platform_cost + (run.account_cost ?? 0))}</span>` : nothing}
      </div>
      ${run.model_analysis_enabled === false ? html`<p class="muted">Model analysis is not enabled.</p>` : run.sessions_summarized === 0 ? html`<p class="muted">Not yet reviewed. Session summaries start with the first hourly sweep after the review is turned on, and next week's review includes them. Findings from usage counts still appear below.</p>` : html`<p class="muted">Findings from summaries cover the ${run.sessions_summarized} reviewed sessions only.</p>`}
      ${run.status === 'partial' || run.stop_reason ? html`<sl-alert variant="warning" open class="partial"><sl-icon slot="icon" name="exclamation-triangle"></sl-icon>Partial review: ${run.stop_reason ? stopReason(run.stop_reason) : 'the run did not finish the full week'}. Findings cover only what was reviewed.</sl-alert>` : nothing}
      ${
        // Only the newest run says what the review is doing now.
        this.runOffset === 0 &&
        run.id === this.runs[0]?.id &&
        run.model_analysis_enabled !== false &&
        run.mode_after === 'off_over_budget' &&
        !this.dismissedBudgetBanner
          ? html`<sl-alert
              variant="warning"
              open
              closable
              class="over-budget"
              @sl-after-hide=${() => {
                this.dismissedBudgetBanner = true;
              }}
            >
              <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
              The weekly review is off: it used up the free analysis allowance.
              ${this.canManage && hasPermission(this.permissions, 'view_policies') ? html`<a href=${consoleHref('/console/policies?tab=governance')}>Keep it on with your own model</a>.` : 'Ask someone who manages policies to keep it on with your own model.'}
            </sl-alert>`
          : nothing
      }`;
  }
  private sortHeader(key: 'title' | 'severity' | 'created_at', label: string) {
    return html`<th
      aria-sort=${this.sort === key ? (this.descending ? 'descending' : 'ascending') : 'none'}
    >
      <button
        @click=${() => {
          this.descending = this.sort === key ? !this.descending : false;
          this.sort = key;
        }}
      >
        ${label}
      </button>
    </th>`;
  }
  private findingList(rows: GovernanceFinding[], dismissed = false) {
    const filtered = rows.filter((row) =>
      `${row.title} ${row.rule_ref ?? ''} ${row.suggestion}`
        .toLowerCase()
        .includes(this.search.toLowerCase())
    );
    const rank = { high: 0, medium: 1, low: 2 };
    filtered.sort(
      (a, b) =>
        (this.sort === 'severity'
          ? rank[a.severity] - rank[b.severity]
          : a[this.sort].localeCompare(b[this.sort])) *
        (this.descending ? -1 : 1)
    );
    if (!filtered.length)
      return html`<p class="empty">
        ${dismissed ? 'No dismissed findings match these filters.' : this.search || this.kind || this.severity || this.userId ? 'No findings match these filters.' : this.selectedRun?.model_analysis_enabled === false ? 'No findings from deterministic checks this week.' : !this.selectedRun || this.selectedRun.sessions_summarized === 0 ? 'Not yet reviewed. No findings from usage counts this week.' : 'No findings in the reviewed data.'}
      </p>`;
    return html`<div class="table-scroll finding-table">
        <table
          data-findings
          aria-label=${dismissed ? 'Dismissed findings' : 'Governance findings'}
        >
          <thead>
            <tr>
              ${this.sortHeader('title', 'Finding')}
              <th>Kind</th>
              ${this.sortHeader('severity', 'Severity')}
              <th>Policy rule</th>
              <th>Developer</th>
              ${dismissed ? html`<th>Dismissal</th>` : nothing}
              ${this.sortHeader('created_at', 'Found')}${this.canManage ? html`<th class="actions">Actions</th>` : nothing}
            </tr>
          </thead>
          <tbody>
            ${filtered.map(
              (row) =>
                html`<tr>
                  <td>
                    <a
                      href=${consoleHref(`/console/governance/findings/${encodeURIComponent(row.id)}`)}
                      >${row.title}</a
                    >
                  </td>
                  <td title=${KIND_HELP[row.kind] ?? ''}>
                    ${humanize(row.kind)}
                  </td>
                  <td>
                    <sl-badge
                      class="chip"
                      pill
                      variant=${row.severity === 'high' ? 'warning' : 'neutral'}
                      >${humanize(row.severity)}</sl-badge
                    >
                  </td>
                  <td title=${row.rule_ref ?? ''}>
                    ${ruleLabel(row.rule_ref)}
                  </td>
                  <td title=${row.user_id ?? ''}>
                    ${row.user_name ?? (row.user_id ? `Member ${row.user_id.slice(0, 8)}` : 'Whole account')}
                  </td>
                  ${
                    dismissed
                      ? html`<td>
                          ${REASONS[row.dismissed_reason as DismissReason] ?? row.dismissed_reason}<br /><span
                            class="muted"
                            >${row.dismissed_by_name ?? 'Former member'} ·
                            <time
                              title=${formatLocalDateTime(row.dismissed_at!)}
                              >${formatRelativeTime(row.dismissed_at!)}</time
                            ></span
                          >
                        </td>`
                      : nothing
                  }
                  <td>
                    <time title=${formatLocalDateTime(row.created_at)}
                      >${formatRelativeTime(row.created_at)}</time
                    >
                  </td>
                  ${this.canManage ? html`<td class="actions"><resource-actions menu-only .actions=${this.actions(row)}></resource-actions></td>` : nothing}
                </tr>`
            )}
          </tbody>
        </table>
      </div>
      <div class="cards">
        ${filtered.map(
          (row) =>
            html`<article class="finding-card">
              <a
                href=${consoleHref(`/console/governance/findings/${encodeURIComponent(row.id)}`)}
                >${row.title}</a
              >
              <p>
                ${humanize(row.kind)} · ${humanize(row.severity)} ·
                ${ruleLabel(row.rule_ref)}
              </p>
              ${dismissed ? html`<p class="muted">${REASONS[row.dismissed_reason as DismissReason] ?? row.dismissed_reason} · ${row.dismissed_by_name ?? 'Former member'} · ${formatRelativeTime(row.dismissed_at!)}</p>` : nothing}${this.canManage ? html`<resource-actions menu-only .actions=${this.actions(row)}></resource-actions>` : nothing}
            </article>`
        )}
      </div>`;
  }
  private history() {
    return html`<details data-history>
      <summary>Run history</summary>
      ${
        this.runs.length
          ? html`<div class="table-scroll">
              <table aria-label="Review run history">
                <thead>
                  <tr>
                    <th>Week (UTC)</th>
                    <th>Status</th>
                    <th>Started</th>
                    <th>Finished</th>
                    <th class="number">Segments</th>
                    ${this.canCost ? html`<th class="number">Spend est.</th>` : nothing}
                    <th>Stop reason</th>
                  </tr>
                </thead>
                <tbody>
                  ${this.runs.map(
                    (run) =>
                      html`<tr>
                        <td>
                          <button
                            @click=${() => {
                              this.runId = run.id;
                              this.offset = 0;
                              this.rememberFilters();
                              void this.load();
                            }}
                          >
                            ${day(run.window_start)}
                          </button>
                        </td>
                        <td>
                          <sl-badge
                            class="chip"
                            pill
                            variant=${run.status === 'failed' ? 'danger' : run.status === 'partial' ? 'warning' : 'neutral'}
                            >${humanize(run.status)}</sl-badge
                          >
                        </td>
                        <td>
                          <time title=${formatLocalDateTime(run.started_at)}
                            >${formatRelativeTime(run.started_at)}</time
                          >
                        </td>
                        <td>
                          ${run.finished_at ? html`<time title=${formatLocalDateTime(run.finished_at)}>${formatRelativeTime(run.finished_at)}</time>` : run.status === 'running' ? 'In progress' : 'Not recorded'}
                        </td>
                        <td class="number">${run.segments}</td>
                        ${this.canCost ? html`<td class="number">${run.platform_cost !== undefined ? formatUsdExact(run.platform_cost + (run.account_cost ?? 0)) : 'Unavailable'}</td>` : nothing}
                        <td>
                          ${run.stop_reason ? stopReason(run.stop_reason) : ''}
                        </td>
                      </tr>`
                  )}
                </tbody>
              </table>
            </div>`
          : html`<p class="empty">No runs yet.</p>`
      }
      <div class="pager">
        <sl-button
          ?disabled=${this.runOffset === 0 || this.loading}
          @click=${() => {
            this.runOffset -= 25;
            this.runId = '';
            this.offset = 0;
            this.rememberFilters();
            void this.load();
          }}
          >Newer runs</sl-button
        ><sl-button
          ?disabled=${this.runs.length < 25 || this.loading}
          @click=${() => {
            this.runOffset += 25;
            this.runId = '';
            this.offset = 0;
            this.rememberFilters();
            void this.load();
          }}
          >Older runs</sl-button
        >
      </div>
    </details>`;
  }
  /** The outlier day against the rest of the window, then who spent it. */
  private spendEvidence(spend: SpendEvidence) {
    const series = spend.daily_series ?? [];
    const sessions = spend.contributing_sessions ?? [];
    const sentence =
      spend.ratio != null && spend.baseline != null
        ? `${weekday(spend.day)} cost ${money(spend.cost)}, ${spend.ratio.toFixed(1)}x your usual ${money(spend.baseline)} a day.`
        : `${weekday(spend.day)} cost ${money(spend.cost)}.`;
    const width = 640;
    const height = 200;
    const top = 20;
    const bottom = 24;
    const max = Math.max(
      spend.cost,
      spend.baseline ?? 0,
      ...series.map((d) => d.cost),
      0.01
    );
    const step = series.length ? width / series.length : width;
    const y = (value: number) =>
      top + (height - top - bottom) * (1 - value / max);
    return html`<p class="lead" data-spend-sentence>${sentence}</p>
      ${
        series.length
          ? html`<svg
              class="spend-chart"
              data-spend-chart
              viewBox="0 0 ${width} ${height}"
              role="img"
              aria-label=${`Daily spend: ${series.map((d) => `${weekday(d.day)} ${money(d.cost)}`).join(', ')}`}
            >
              ${series.map(
                (d, index) =>
                  html`<rect
                      class=${d.is_outlier ? 'bar outlier' : 'bar'}
                      x=${index * step + step * 0.2}
                      y=${y(d.cost)}
                      width=${step * 0.6}
                      height=${Math.max(0, height - bottom - y(d.cost))}
                      rx="2"
                    ></rect>
                    ${d.is_outlier ? html`<text class="value" x=${index * step + step / 2} y=${y(d.cost) - 6} text-anchor="middle">${money(d.cost)}</text>` : nothing}
                    <text
                      x=${index * step + step / 2}
                      y=${height - 6}
                      text-anchor="middle"
                      >${weekday(d.day)}</text
                    >`
              )}
              ${
                spend.baseline != null
                  ? html`<line
                        class="baseline"
                        x1="0"
                        x2=${width}
                        y1=${y(spend.baseline)}
                        y2=${y(spend.baseline)}
                      ></line>
                      <text
                        x=${width}
                        y=${y(spend.baseline) - 4}
                        text-anchor="end"
                        >usual ${money(spend.baseline)}</text
                      >`
                  : nothing
              }
            </svg>`
          : nothing
      }
      <h3>Sessions that drove it</h3>
      ${
        sessions.length
          ? html`<div class="table-scroll">
              <table
                data-contributing-sessions
                aria-label="Sessions that drove the spend"
              >
                <thead>
                  <tr>
                    <th>Session</th>
                    <th>Agent or flow</th>
                    <th>Started</th>
                    ${this.canCost ? html`<th class="number">Spend est.</th>` : nothing}
                  </tr>
                </thead>
                <tbody>
                  ${sessions.map(
                    (session) =>
                      html`<tr>
                        <td>
                          <a
                            href=${consoleHref(session.href ?? `/console/runtime-sessions?sessionId=${encodeURIComponent(session.runtime_session_id)}`)}
                            >${sessionName(session)}</a
                          >
                        </td>
                        <td>
                          ${
                            session.flow_href
                              ? html`Flow
                                  <a href=${session.flow_href}
                                    >${session.flow_name ?? 'Open flow'}</a
                                  >`
                              : session.agent_href
                                ? html`<a href=${session.agent_href}
                                    >${session.agent_name ?? 'Open agent'}</a
                                  >`
                                : (session.agent_name ??
                                  html`<span class="muted">Unattributed</span>`)
                          }
                        </td>
                        <td>
                          ${session.started_at ? html`<time title=${formatLocalDateTime(session.started_at)}>${formatRelativeTime(session.started_at)}</time>` : ''}
                        </td>
                        ${this.canCost ? html`<td class="number">${session.cost != null ? money(session.cost) : ''}</td>` : nothing}
                      </tr>`
                  )}
                </tbody>
              </table>
            </div>`
          : html`<p class="muted">
              No session-level spend was recorded for that day.
            </p>`
      }`;
  }
  /** What keeping a tool costs against what detaching it takes away. */
  private toolEvidence(tool: ToolEvidence) {
    const unused = tool.sessions_used === 0;
    return html`<p class="lead" data-tool-sentence>
        ${tool.name} was used in ${tool.sessions_used} of
        ${tool.sessions_attached} sessions it was attached to.
      </p>
      <dl data-tool-tradeoff>
        <dt>Schema cost</dt>
        <dd>
          ${tool.schema_tokens_per_request != null ? `About ${tokens(tool.schema_tokens_per_request)} tokens on every request` : 'Not measured'}
        </dd>
        <dt>Saving if detached</dt>
        <dd>
          ${tool.estimated_weekly_tokens != null ? `About ${tokens(tool.estimated_weekly_tokens)} tokens a week` : 'Not measured'}${this.canCost && tool.estimated_weekly_savings != null ? `, about ${money(tool.estimated_weekly_savings)} est.` : ''}
        </dd>
        <dt>What the agent loses</dt>
        <dd>
          ${tool.capability ? tool.capability.replace(/^./, (c) => c.toUpperCase()) : 'Not described'}
        </dd>
      </dl>
      <p class="muted">
        ${unused ? 'Unused this week, so detaching it costs nothing observed. Keep it if the capability matters for rare work.' : 'Rarely used but used: this is a trade-off, not a fix. Detach it only if the saving is worth more than the capability.'}
      </p>`;
  }
  private detailView(row: GovernanceFinding) {
    const week = this.runs.find((run) => run.id === row.run_id);
    return html`<a href=${consoleHref('/console/governance')}>All findings</a>
      <h2>${row.title}</h2>
      ${week ? html`<p class="muted">Week of ${day(week.window_start)} to ${day(week.window_end)} (UTC)</p>` : nothing}
      <dl>
        <dt>Kind</dt>
        <dd>
          ${humanize(row.kind)}
          <span class="muted">${KIND_HELP[row.kind] ?? ''}</span>
        </dd>
        <dt>Severity</dt>
        <dd>${humanize(row.severity)}</dd>
        <dt>Rule</dt>
        <dd>
          ${ruleLabel(row.rule_ref)}
          ${row.rule_ref ? html`<code class="muted">${row.rule_ref}</code>` : nothing}
          ${hasPermission(this.permissions, 'view_policies') ? html`<a href=${consoleHref('/console/policies?tab=governance')}>Open the policy</a>` : nothing}
        </dd>
        ${
          row.agent_ref
            ? html`<dt>Agent</dt>
                <dd>${row.agent_ref}</dd>`
            : nothing
        }${
          row.user_id
            ? html`<dt>Developer</dt>
                <dd title=${row.user_id}>
                  ${row.user_name ?? `Member ${row.user_id.slice(0, 8)}`}
                </dd>`
            : nothing
        }${
          this.canCost && row.estimated_weekly_savings != null
            ? html`<dt>Estimated weekly savings</dt>
                <dd>${formatUsdExact(row.estimated_weekly_savings)}</dd>`
            : nothing
        }
      </dl>
      <h3>Suggestion</h3>
      <p>${row.suggestion}</p>
      <h3>Evidence</h3>
      ${
        row.evidence.length
          ? row.evidence.map((evidence) =>
              evidence.spend
                ? this.spendEvidence(evidence.spend)
                : evidence.tool
                  ? this.toolEvidence(evidence.tool)
                  : html`<blockquote class="evidence">
                        ${evidence.excerpt}
                      </blockquote>
                      <p class="muted">
                        ${evidenceSource(evidence.source)}
                        ${
                          evidence.audit_event_id &&
                          hasPermission(this.permissions, 'view_audit_logs')
                            ? html`<a
                                href=${auditHref({
                                  event: evidence.audit_event_id,
                                  userId: row.user_id,
                                  since: week?.window_start,
                                  until: week?.window_end,
                                })}
                                >Open in audit</a
                              >`
                            : nothing
                        }
                      </p>`
            )
          : html`<p>No excerpts recorded.</p>`
      }
      <h3>Sessions</h3>
      ${
        row.session_ids.length
          ? html`<ul>
              ${row.session_ids.map((id) => html`<li><a href=${consoleHref(`/console/runtime-sessions?sessionId=${encodeURIComponent(id)}`)}>Session ${id.slice(0, 8)}</a></li>`)}
            </ul>`
          : html`<p>Account-wide finding.</p>`
      }
      ${row.dismissed_at ? html`<p>Dismissed: ${REASONS[row.dismissed_reason as DismissReason] ?? row.dismissed_reason} · ${formatLocalDateTime(row.dismissed_at)}${row.dismissed_by_id ? html` · by ${row.dismissed_by_name ?? `Member ${row.dismissed_by_id.slice(0, 8)}`}` : nothing}</p>` : nothing}
      ${this.canManage ? html`<div class="detail-actions">${row.dismissed_at ? html`<sl-button data-restore ?disabled=${this.busy} @click=${() => void this.act(row)}>Restore</sl-button>` : (Object.entries(REASONS) as [DismissReason, string][]).map(([reason, label]) => html`<sl-button data-dismiss=${reason} ?disabled=${this.busy} @click=${() => void this.act(row, reason)}>Dismiss: ${label}</sl-button>`)}</div>` : nothing}`;
  }
  render() {
    if (this.reports) return this.reports.render();
    if (this.unsubscribe && (!this.enabled || this.loading))
      return html`<view-header headerText="Weekly report emails"></view-header>
        ${this.notices()}`;
    if (!this.enabled && !this.loading && !this.error) return nothing;
    return html`<view-header
        headerText="Weekly review"
        description="Each Monday, last week's agent sessions are checked against your AI usage policy. The review reports; it never blocks work."
      >
        ${hasPermission(this.permissions, 'view_policies') ? html`<a slot="main-column" href=${consoleHref('/console/policies?tab=governance')}>Edit the policy</a>` : nothing}
      </view-header>
      ${
        this.error
          ? html`<p class="error" role="alert">${this.error}</p>
              <sl-button @click=${() => void this.load()}>Retry</sl-button>`
          : nothing
      }
      ${
        this.loading
          ? html`<p role="status">Loading governance review…</p>`
          : this.error && !this.runs.length && !this.detail
            ? nothing
            : this.findingId
              ? this.detail
                ? this.detailView(this.detail)
                : nothing
              : html` ${this.notices()} ${this.coverage(this.selectedRun)}
                  ${
                    this.weeklyValueEnabled && this.canCost
                      ? html`<weekly-value-section
                          .start=${this.valueDeepLink ? this.valueStart : (this.selectedRun?.window_start ?? '')}
                          .end=${this.valueDeepLink ? this.valueEnd : (this.selectedRun?.window_end ?? '')}
                        ></weekly-value-section>`
                      : nothing
                  }
                  <dl class="kinds" data-kind-legend>
                    ${Object.entries(KIND_HELP).map(
                      ([kind, help]) =>
                        html`<dt>${humanize(kind)}</dt>
                          <dd>${help}</dd>`
                    )}
                  </dl>
                  <section
                    class=${`collection ${this.viewMode === 'cards' ? 'cards-active' : ''}`}
                    aria-label="Findings"
                  >
                    <list-toolbar
                      .search=${this.search}
                      searchPlaceholder="Search this page"
                      toggleLabel="Findings view"
                      .view=${this.viewMode}
                      .views=${['list', 'cards']}
                      @search-change=${(
                        event: CustomEvent<{ value: string }>
                      ) => {
                        this.search = event.detail.value;
                      }}
                      @view-change=${(
                        event: CustomEvent<{ value: ListViewMode }>
                      ) => {
                        this.viewMode = event.detail.value;
                        saveViewMode(
                          'preloop.governance.view_mode',
                          this.viewMode
                        );
                      }}
                    >
                      <label
                        >Kind<select
                          name="kind"
                          .value=${this.kind}
                          @change=${this.changeFilter}
                        >
                          <option value="">All kinds</option>
                          ${
                            hasPermission(this.permissions, 'view_policies')
                              ? html`<option
                                    value="violation"
                                    ?selected=${this.kind === 'violation'}
                                  >
                                    Violations
                                  </option>
                                  <option
                                    value="anomaly"
                                    ?selected=${this.kind === 'anomaly'}
                                  >
                                    Anomalies
                                  </option>`
                              : nothing
                          }${this.canCost ? html`<option value="inefficiency" ?selected=${this.kind === 'inefficiency'}>Inefficiencies</option>` : nothing}
                        </select></label
                      >
                      <label
                        >Severity<select
                          name="severity"
                          .value=${this.severity}
                          @change=${this.changeFilter}
                        >
                          <option value="">All severities</option>
                          <option value="high">High</option>
                          <option value="medium">Medium</option>
                          <option value="low">Low</option>
                        </select></label
                      >
                      <label
                        >Developer<select
                          name="user_id"
                          .value=${this.userId}
                          @change=${this.changeFilter}
                        >
                          <option value="">All developers</option>
                          ${Object.entries(this.developers).map(([id, name]) => html`<option value=${id} ?selected=${id === this.userId}>${name}</option>`)}
                        </select></label
                      >
                      <label
                        >Week (UTC)<select
                          name="run_id"
                          .value=${this.runId}
                          @change=${this.changeFilter}
                        >
                          <option value="" disabled>Select a week</option>
                          ${this.runs.map((run) => html`<option value=${run.id} ?selected=${run.id === this.selectedRun?.id}>${day(run.window_start)}</option>`)}
                        </select></label
                      >
                      <span slot="count"
                        >${!this.findings.length && this.selectedRun?.model_analysis_enabled !== false && (!this.selectedRun || this.selectedRun.sessions_summarized === 0) ? 'Not yet reviewed' : `${this.findings.filter((row) => `${row.title} ${row.rule_ref ?? ''} ${row.suggestion}`.toLowerCase().includes(this.search.toLowerCase())).length} of ${this.findings.length} findings on this page`}${this.offset ? ` · starting at ${this.offset + 1}` : ''}</span
                      >
                    </list-toolbar>
                    ${
                      this.section
                        ? html`<p class="section-filter" data-section>
                            Showing ${SECTIONS[this.section]}.
                            <a
                              href=${consoleHref('/console/governance')}
                              @click=${(event: Event) => {
                                event.preventDefault();
                                this.section = '';
                                history.replaceState(
                                  history.state,
                                  '',
                                  consoleHref(
                                    `/console/governance${this.runId ? `?run_id=${encodeURIComponent(this.runId)}` : ''}`
                                  )
                                );
                                void this.load();
                              }}
                              >Show all findings</a
                            >
                          </p>`
                        : nothing
                    }
                    ${this.findingList(this.findings)}
                    <div class="pager">
                      <sl-button
                        ?disabled=${this.offset === 0 || this.loading}
                        @click=${() => {
                          this.offset -= 50;
                          void this.load();
                        }}
                        >Previous findings</sl-button
                      ><sl-button
                        ?disabled=${this.findings.length < 50 || this.loading}
                        @click=${() => {
                          this.offset += 50;
                          void this.load();
                        }}
                        >Next findings</sl-button
                      >
                    </div>
                    <details
                      data-dismissed
                      .open=${this.dismissedOpen}
                      @toggle=${this.toggleDismissed}
                    >
                      <summary>Dismissed findings</summary>
                      ${disclose(this.dismissedOpen, () => this.findingList(this.dismissed, true))}${disclose(
                        this.dismissedOpen,
                        () =>
                          html`<div class="pager">
                            <sl-button
                              ?disabled=${this.dismissedOffset === 0 || this.loadingDismissed}
                              @click=${() => {
                                this.dismissedOffset -= 50;
                                void this.loadDismissed();
                              }}
                              >Previous dismissed</sl-button
                            ><sl-button
                              ?disabled=${this.dismissed.length < 50 || this.loadingDismissed}
                              @click=${() => {
                                this.dismissedOffset += 50;
                                void this.loadDismissed();
                              }}
                              >Next dismissed</sl-button
                            >
                          </div>`
                      )}
                    </details>
                  </section>
                  ${this.history()}`
      }`;
  }
}

import type { GovernanceReviewSettings } from '../../api';

interface WeeklyRow extends GovernanceFinding {
  week?: string;
  state: 'Open' | 'Reviewed' | 'Dismissed';
  revision: string;
  history: { decision: string; at: string; reviewer: string; reason: string }[];
}
const FINDINGS = '/weekly-findings';
const WEEKLY = '/console/reports/weekly-review';
class WeeklyFindings extends ReportsPage<WeeklyRow, WeeklyRow> {
  private tab = 'Evidence';
  private runs: GovernanceRun[] = [];
  private offset = 0;
  private settings?: GovernanceReviewSettings;
  private prices = false;
  private value = false;
  private runError = false;
  private owners: Record<string, string> = {};
  private ownerCursor: string | null = null;
  private loadingOwners = false;
  private ownerError = false;

  private loadOwners = async (): Promise<void> => {
    if (!this.active || this.loadingOwners) return;
    this.loadingOwners = true;
    this.changed();
    try {
      const cursor = this.ownerCursor
        ? '&cursor=' + encodeURIComponent(this.ownerCursor)
        : '';
      const page = await recordRead<{
        items: { id: string; name: string }[];
        nextCursor: string | null;
      }>(FINDINGS + '/owners?limit=50' + cursor);
      if (!this.active) return;
      this.owners = {
        ...this.owners,
        ...Object.fromEntries(page.items.map(({ id, name }) => [id, name])),
      };
      this.ownerCursor = page.nextCursor;
      this.ownerError = false;
    } catch {
      this.ownerError = true;
    } finally {
      this.loadingOwners = false;
      if (this.active) this.changed();
    }
  };
  private params = new URLSearchParams(location.search);
  constructor(
    host: LitElement,
    session: ConsoleSession,
    private findingId: string,
    private notices: () => unknown,
    private spend: (record: SpendEvidence) => unknown,
    private tool: (record: ToolEvidence) => unknown
  ) {
    super(host, session, findingId ? 'Finding' : 'Weekly review');
    const run = this.params.get('run_id'),
      category = this.params.get('section');
    if (findingId)
      void this.read(FINDINGS + '/' + encodeURIComponent(findingId));
    else {
      this.bind(
        FINDINGS,
        {
          ...readPinOptions('weekly'),
          ...(run ? { run_id: run } : {}),
          ...(category && category in SECTIONS
            ? {
                category:
                  category === 'tool_hygiene' ? 'unused_tools' : category,
              }
            : {}),
        },
        'preloop.governance.view_mode'
      );
      void this.loadRuns();
      void this.loadOwners();
    }
    void getFeatures()
      .then((response) => {
        this.prices = response.features?.model_price_overrides === true;
        this.value = response.features?.weekly_work_value === true;
        this.changed();
      })
      .catch(() => undefined);
    if (this.can('view_policies'))
      void getGovernanceReviewSettings()
        .then((result) => {
          this.settings = result;
          this.changed();
        })
        .catch(() => undefined);
  }
  private loadRuns = async (): Promise<void> => {
    const offset = this.offset;
    try {
      const runs = await getGovernanceRuns(offset);
      if (this.active && this.offset === offset) {
        this.runs = runs;
        this.runError = false;
      }
    } catch {
      this.runError = true;
    }
    this.changed();
  };
  private enable = (): void => {
    const mode =
      localStorage.getItem(LAST_ON_MODE_KEY) === 'on_own_model'
        ? 'on_own_model'
        : 'on_platform';
    this.open({
      title: 'Turn on weekly review',
      action: 'Turn on weekly review',
      body: () =>
        html`<p>
            Check visible activity against your rules each Monday at 07:00 UTC.
            ${this.settings?.privacy_line}
          </p>
          <p>
            ${mode === 'on_own_model' ? 'Use your configured model.' : 'Use the platform model.'}
            Model calls can cost money.
          </p>`,
      submit: async () => {
        await updateGovernanceReviewSettings({ mode });
        this.settings = await getGovernanceReviewSettings();
        if (this.settings.mode !== mode)
          throw Error('Could not verify yet. Check again.');
        return 'Weekly review is on. The next check is Monday at 07:00 UTC.';
      },
    });
  };
  private review = (row: WeeklyRow, initial = '', reason = ''): void => {
    let decision =
      initial ||
      (row.state === 'Dismissed'
        ? 'restore'
        : row.state === 'Reviewed'
          ? 'reopen'
          : 'acknowledge');
    const choices: Record<string, string> =
      row.state === 'Dismissed'
        ? { restore: 'Restore' }
        : row.state === 'Reviewed'
          ? { reopen: 'Reopen', dismiss: 'Dismiss' }
          : { acknowledge: 'Acknowledge', dismiss: 'Dismiss' };
    const edit = () =>
      this.open({
        title: 'Review finding',
        action: 'Review decision',
        body: () =>
          html` <p>${findingTitle(row.title)}</p>
            <label
              >Decision
              ${selectField('Decision', decision, choices, (v) => {
                decision = v;
                this.changed();
              })}</label
            >
            <label
              >Reason<textarea
                rows="4"
                maxlength="2000"
                placeholder="Explain what you checked."
                .value=${reason}
                @input=${(e: Event) => (reason = (e.target as HTMLTextAreaElement).value)}
              ></textarea>
            </label>
            ${
              decision === 'dismiss'
                ? selectField(
                    'Suggested reason',
                    '',
                    { '': 'Choose a reason', ...REASONS },
                    (v) => {
                      reason = REASONS[v as DismissReason] ?? '';
                      this.changed();
                    }
                  )
                : nothing
            }
            <p>The exception remains until the underlying check passes.</p>`,
        submit: () => {
          if (!reason.trim()) throw Error('Explain what you checked.');
          this.open({
            title: 'Review decision',
            action: choices[decision],
            body: () =>
              html`<p>${choices[decision]} · ${findingTitle(row.title)}</p>
                <p>${reason}</p>
                <p>
                  Record the decision and reason with your identity and time.
                  Rules stay unchanged.
                </p>
                ${
                  this.data && this.data.revision !== row.revision
                    ? html`<button
                        @click=${() => this.data && this.review(this.data, '', reason)}
                      >
                        Review updated finding
                      </button>`
                    : html`<button @click=${edit}>Edit decision</button>`
                }`,
            submit: async () => {
              const path = FINDINGS + '/' + encodeURIComponent(row.id);
              if (this.data?.revision !== row.revision)
                throw Error('Review the change again.');
              let receipt: { revision: string };
              try {
                receipt = await recordRead(path + '/decisions', undefined, {
                  decision,
                  reason,
                  revision: row.revision,
                });
              } finally {
                this.invalidate();
                await this.read(path);
              }
              if (
                this.data?.revision !== receipt.revision ||
                this.data.history[this.data.history.length - 1]?.decision !==
                  decision
              )
                throw Error('Could not verify yet. Check again.');
              this.tab = 'History';
              return 'Decision recorded. Rules stay unchanged.';
            },
          });
        },
      });
    edit();
  };
  private focused(): unknown {
    const row = this.data;
    const evidence = row?.evidence ?? [];
    const price =
      this.can('edit_ai_models') &&
      this.can('view_cost') &&
      this.prices &&
      /price|rate/.test(row?.category ?? '');
    const manage = this.can('manage_policies');
    const body = !row
      ? this.skeleton()
      : this.tab === 'Evidence'
        ? html` <section class="record-panel">
            <h2>Evidence</h2>
            ${
              evidence.length
                ? evidence.map(
                    (e) =>
                      html`<article>
                        <strong>${evidenceSource(e.source)}</strong>
                        <p>${e.excerpt}</p>
                        ${e.spend ? this.spend(e.spend) : e.tool ? this.tool(e.tool) : nothing}
                        ${e.audit_event_id && this.can('view_audit_logs') ? html`<a href=${auditHref({ event: e.audit_event_id })}>Open event</a>` : nothing}
                        ${e.api_usage_id && this.can('view_cost') ? html`<a href=${'/console/spend/gateway?request=' + encodeURIComponent(e.api_usage_id)}>Gateway request</a>` : nothing}
                        ${price && e.source ? html`<a href=${e.ai_model_id ? '/console/models/' + encodeURIComponent(e.ai_model_id) + '?pricing=edit&back=' + encodeURIComponent(WEEKLY + '/findings/' + encodeURIComponent(row.id)) : '/console/models'}>Fix price</a>` : nothing}
                      </article>`
                  )
                : html`<p>Evidence unavailable</p>`
            }
            ${row.session_ids.map((id) => html`<article><a href=${'/console/sessions/' + encodeURIComponent(id)}>Session ${id.slice(0, 8)}</a></article>`)}
          </section>`
        : html`<section class="record-panel">
            <h2>History</h2>
            ${
              row.history.length
                ? [...row.history].reverse().map(
                    (h) =>
                      html`<article>
                        <strong>${humanize(h.decision)}</strong> ·
                        ${new Date(h.at).toLocaleString()} · Member
                        ${h.reviewer.slice(0, 8)}
                        <p>${h.reason}</p>
                      </article>`
                  )
                : html`<p>
                    ${row.dismissed_at ? row.dismissed_reason : 'No decisions yet.'}
                  </p>`
            }
          </section>`;
    return this.shell(
      (row && findingTitle(row.title)) ||
        'Review the exception and its evidence.',
      manage
        ? this.primary('Review finding', () => row && this.review(row), !row)
        : nothing,
      body,
      html`<h2>Recommendation</h2>
        <p>${row?.suggestion}</p>
        ${row?.rule_ref ? html`<a href="/console/rules?tab=governance">${ruleLabel(row.rule_ref)}</a>` : nothing}
        ${row?.agent_ref ? html`<p>Agent · ${row.agent_ref}</p>` : nothing}
        ${row?.estimated_weekly_savings != null ? html`<p>Weekly savings · ${money(row.estimated_weekly_savings)} est.</p>` : nothing}
        <a href=${WEEKLY}>Weekly review</a>
        ${this.can('view_cost') ? html`<a href="/console/spend/gateway">Gateway traffic</a>` : nothing}
        ${
          row && manage
            ? html`<details>
                <summary>More</summary>
                <button
                  @click=${() => this.review(row, row.state === 'Dismissed' ? 'restore' : 'dismiss')}
                >
                  ${row.state === 'Dismissed' ? 'Restore' : 'Dismiss'}
                </button>
              </details>`
            : nothing
        }`,
      ['Evidence', 'History'],
      this.tab,
      (v) => {
        this.tab = v;
        this.changed();
      },
      facts({
        State: row?.state,
        Kind: row ? humanize(row.kind) : '',
        Severity: row ? humanize(row.severity) : '',
        Week: row ? day(row.week ?? row.created_at) : '',
      })
    );
  }
  render(): unknown {
    if (this.findingId) return this.focused();
    const policy = this.can('view_policies'),
      cost = this.can('view_cost'),
      run = this.runs.find((r) => r.id === this.filters.run_id) ?? this.runs[0];
    const filter = (
      label: string,
      key: string,
      options: Record<string, string>
    ) =>
      selectField(label, String(this.filters[key] ?? ''), options, (v) =>
        this.filter(key, v)
      );
    const filters = html`${pinControl('weekly', { ...this.filters, q: undefined })}${filter('State', 'state', { '': 'Any state', open: 'Open', reviewed: 'Reviewed', dismissed: 'Dismissed' })}
      <details class="advanced">
        <summary>Filters</summary>
        <div class="actions">
          ${filter('Kind', 'kind', { '': 'All kinds', anomaly: 'Anomalies', ...(policy ? { violation: 'Violations' } : {}), ...(cost ? { inefficiency: 'Inefficiencies' } : {}) })}
          ${filter('Week', 'run_id', { '': 'All weeks', ...Object.fromEntries(this.runs.map((r) => [r.id, day(r.window_start)])) })}
          ${filter('Severity', 'severity', { '': 'All severities', high: 'High', medium: 'Medium', low: 'Low' })}
          ${filter('Owner', 'user_id', { '': 'All owners', ...this.owners })}
          ${this.ownerCursor || this.ownerError ? html`<button ?disabled=${this.loadingOwners} @click=${this.loadOwners}>${this.ownerError ? 'Retry owners' : 'More owners'}</button>` : nothing}
          ${filter('Sort', 'sort', { '': 'Newest first', oldest: 'Oldest first', title: 'Finding', severity: 'Severity' })}
        </div>
      </details>`;
    const first = this.list?.pager?.rows[0];
    const off =
      this.settings?.mode === 'off' &&
      this.settings.model_analysis_enabled !== false &&
      this.can('manage_policies');
    return this.shell(
      'Review changes and exceptions across the week.',
      off
        ? this.primary('Turn on weekly review', this.enable)
        : this.primary(
            'Review findings',
            () => {
              if (first)
                this.host.renderRoot
                  .querySelector('console-windowed-list')
                  ?.shadowRoot?.querySelector<HTMLAnchorElement>('td a')
                  ?.click();
            },
            !first
          ),
      html`${this.notices()}
      ${this.table(
        'Findings',
        ['Finding', 'State', 'Week'],
        (r) => ({
          id: r.id,
          name: findingTitle(r.title),
          href: WEEKLY + '/findings/' + r.id,
          warm: () => warm(this.session, FINDINGS + '/' + r.id),
          facts: [
            badge(r.state, r.state === 'Reviewed' ? 'success' : 'neutral'),
            day(
              r.week ??
                this.runs.find((run) => run.id === r.run_id)?.window_start ??
                r.created_at
            ),
          ],
          actions: html`<p>
              ${humanize(r.kind)} · ${r.severity} · ${humanize(r.category)} ·
              ${r.user_name ?? 'No owner'}
            </p>
            ${r.rule_ref && policy ? html`<a href="/console/rules?tab=governance">${ruleLabel(r.rule_ref)}</a>` : nothing}`,
        }),
        'A weekly review highlights changes that deserve a look.',
        filters
      )}
      ${this.value && cost ? html`<weekly-value-section .start=${this.params.get('start') ?? run?.window_start ?? ''} .end=${this.params.get('end') ?? run?.window_end ?? ''}></weekly-value-section>` : nothing}`,
      html`<h2>In this account</h2>
        <p>Totals include only findings you can see.</p>
        ${this.runError ? html`<p role="alert">Could not load weeks. <button @click=${this.loadRuns}>Retry</button></p>` : nothing}
        ${
          run
            ? html`<p>
                  Last run · ${day(run.started_at)} · ${humanize(run.status)}
                </p>
                <p>
                  ${run.sessions_summarized} of ${run.sessions_considered}
                  sessions reviewed
                </p>
                ${run.stop_reason ? html`<p>${stopReason(run.stop_reason)}</p>` : nothing}
                ${cost && run.account_cost != null ? html`<p>Account · ${money(run.account_cost)} est.</p>` : nothing}`
            : nothing
        }
        <p>
          ${this.settings?.model_analysis_enabled === false ? 'Model analysis is off. Usage checks run Mondays at 07:00 UTC.' : off ? 'Model review is off.' : 'Next review · Monday at 07:00 UTC'}
        </p>
        ${policy ? html`<a href="/console/rules?tab=governance">AI usage policy</a>` : nothing}
        <details>
          <summary>More</summary>
          ${
            run
              ? html`<p>
                    Week of ${day(run.window_start)} to ${day(run.window_end)} ·
                    ${run.segments} segments
                  </p>
                  ${cost && run.platform_cost !== undefined ? html`<p>Platform · ${money(run.platform_cost)} est.</p>` : nothing}
                  ${run.mode_after === 'off_over_budget' ? html`<p>Review paused after reaching its spending limit.</p>` : nothing}
                  ${this.runs.map((r) => html`<button @click=${() => this.filter('run_id', r.id)}>${day(r.window_start)} · ${humanize(r.status)}</button>`)}`
              : nothing
          }
          <a href=${WEEKLY + '?unsubscribe=weekly-report'}>Stop weekly email</a>
          ${Object.entries(KIND_HELP).map(([k, v]) => html`<p>${humanize(k)} · ${v}</p>`)}
          ${
            this.offset
              ? html`<button
                  @click=${() => {
                    this.offset -= 25;
                    void this.loadRuns();
                  }}
                >
                  Newer weeks
                </button>`
              : nothing
          }
          ${
            this.runs.length === 25
              ? html`<button
                  @click=${() => {
                    this.offset += 25;
                    void this.loadRuns();
                  }}
                >
                  Older weeks
                </button>`
              : nothing
          }
        </details>`
    );
  }
}
