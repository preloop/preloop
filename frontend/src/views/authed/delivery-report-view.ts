import { disclose } from '../../console-motion';
import {
  estimated,
  partCost,
  subtotal,
  spendLink,
  caveats,
  type PullDetail,
} from '../../pull-request-cost';
import {
  mountReports,
  reportStyles,
  day,
  selectField,
  facts,
} from './reports-page';
import { badge } from './record-list';
import type { ConsoleSession } from '../../console-session';
import { consoleHref } from '../../console-route-aliases';
import { LitElement, html, css, unsafeCSS, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  actOnDeliveryReport,
  DeliveryReportActionError,
  getDeliveryReport,
  getDeliverySummary,
  rerunDeliveryReport,
  readDeliveryExport,
  getReviewerWeek,
  type ClosedIssue,
  type DeliveryReportAction,
  type Criterion,
  type DeliveryReportDetail,
  type FollowUp,
  type JiraVerdicts,
  type ProposalDecision,
  type ReopenRequest,
  type ShippedChange,
} from '../../delivery-reports-api';
import { PermissionError } from '../../permissions';
import { formatRelativeTime, parseUTCDate } from '../../utils/date';
import {
  collectionFailed,
  failureLabel,
  denominators,
  flagLabel,
  periodLabel,
  runLabel,
  sourceLabel,
  verdictChip,
  verdictCounts,
} from '../../utils/delivery-report';
import { isSafeSubjectUrl } from '../../utils/execution-subject';
import { downloadBlob } from '../../utils/records-format';
import { formatUsd } from '../../utils/money';
import { reportSpend, spendLabel } from './delivery-reports-view';
import { readStatus } from '../../console-read-cache';
import {
  ReportAccess,
  DeliveryPage,
  type ReportPrices,
} from './delivery-report-access';
import { reportPriceReadable, visibleDeliveryReport } from './execution-cost';
import '../../components/view-header';
import '../../components/permission-denied';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';

/** Why a proposal action is disabled on a server that cannot act on it. */
export const ACTIONS_UNAVAILABLE =
  'Not available: acting on proposals from the report is not supported by this server.';

/** Whether closed Jira tickets carry verdicts, and where to switch them on. */
function jiraVerdictLines(verdicts?: JiraVerdicts | null): unknown {
  const on = verdicts?.enabled ?? [];
  const off = verdicts?.not_enabled ?? [];
  const url = verdicts?.docs_url;
  return html`${
    on.length
      ? html`<p class="meta" data-testid="jira-verdicts">
          Jira verdicts (${on.join(', ')}): ${verdicts?.audited ?? 0} of
          ${verdicts?.closed ?? 0} closed tickets have an audit verdict.
        </p>`
      : nothing
  }${
    off.length
      ? html`<p class="meta" data-testid="jira-verdicts-off">
          Jira verdicts not enabled for ${off.join(', ')}.
          ${
            url && isSafeSubjectUrl(url)
              ? html`<a href=${url} target="_blank" rel="noopener noreferrer"
                  >Set up Jira verdicts</a
                >`
              : nothing
          }
        </p>`
      : nothing
  }`;
}

/** The decision's label in place of the buttons once a proposal is decided. */
export function decisionLabel(decision: ProposalDecision): string {
  if (decision.status === 'dismissed')
    return decision.reason ? `Dismissed: ${decision.reason}` : 'Dismissed';
  if (decision.status === 'pending') return 'In progress';
  if (decision.status === 'unconfirmed')
    return 'Not confirmed by the tracker: check it, then dismiss';
  return decision.kind === 'reopen' ? 'Reopened' : 'Issue opened';
}

type ChangeReply = { id: string } | { key: string; decision: ProposalDecision };

/** One submission on one mounted report. Only the read can be retried. */
class ReportChange {
  busy = true;
  reloadFailed = false;
  private uncertain = false;
  refusal?: string;
  private execution?: string;
  private receipt?: string;
  private permitted: () => boolean = () => false;
  message = 'Checking the result…';

  constructor(
    private readonly submitted: Set<string>,
    readonly permission: string,
    private readonly target: string,
    private readonly dismiss = false
  ) {}

  get key(): string | undefined {
    return this.permission === 'execute_flows' ? undefined : this.target;
  }

  get runId(): string | undefined {
    return !this.locked && this.permitted() ? this.execution : undefined;
  }

  get error(): string | undefined {
    return !this.busy && this.permitted() ? this.refusal : undefined;
  }

  get locked(): boolean {
    return this.busy || this.reloadFailed;
  }

  async submit(
    post: () => Promise<ChangeReply>,
    access: ReportAccess,
    reload: () => Promise<DeliveryReportDetail | undefined>
  ): Promise<void> {
    // A grant can return without proving that the earlier write failed.
    // Keep only its target, independent of the lifetime of the response.
    if (this.submitted.has(this.target)) return;
    this.submitted.add(this.target);
    this.permitted = access.trackAction(this.permission);
    try {
      const result = await post();
      if (
        'id' in result &&
        !this.key &&
        typeof result.id === 'string' &&
        result.id
      )
        this.execution = result.id;
      else if (
        'key' in result &&
        result.key === this.key &&
        result.decision &&
        ['applied', 'dismissed'].includes(result.decision.status)
      )
        this.receipt =
          result.decision.status === 'dismissed'
            ? 'Dismissed'
            : decisionLabel(result.decision);
    } catch (error) {
      // A transport failure can follow a committed write. Never display an
      // unverified response body or offer a second submit in the same form.
      if (
        error instanceof DeliveryReportActionError &&
        error.status >= 400 &&
        error.status < 500 &&
        error.status !== 408
      ) {
        this.refusal = [401, 403].includes(error.status)
          ? 'The server refused this change. Check your access.'
          : error.message;
      }
    }
    if (!(await access.verified())) return;
    await this.refresh(access, reload);
  }

  async refresh(
    access: ReportAccess,
    reload: () => Promise<DeliveryReportDetail | undefined>
  ): Promise<void> {
    this.busy = true;
    this.reloadFailed = false;
    const detail = await reload();
    if (!(await access.verified())) return;
    this.busy = false;
    if (!this.permitted()) {
      this.execution = undefined;
      this.receipt = undefined;
      this.refusal =
        'Your permissions changed. Check the report for the result.';
    }
    const stored = this.key
      ? detail?.report.proposal_actions?.[this.key]
      : undefined;
    // A pending tracker decision can predate our Dismiss request.
    const decision =
      this.dismiss &&
      stored &&
      ['pending', 'unconfirmed'].includes(stored.status)
        ? undefined
        : stored;
    if (detail && this.permitted() && (this.refusal || decision))
      this.submitted.delete(this.target);
    this.uncertain = !this.refusal && !this.execution && !decision;
    this.reloadFailed = !detail;
    if (decision)
      this.message =
        decision.status === 'dismissed' ? 'Dismissed' : decisionLabel(decision);
    else if (this.refusal) this.message = this.refusal;
    else if (this.execution) this.message = 'Report run started.';
    else if (this.receipt)
      this.message = this.receipt + '. Waiting for the updated report.';
    else
      this.message = this.key
        ? 'Could not confirm the change. Check the report and tracker before trying again.'
        : 'Could not confirm the run. Check Runs before starting another.';
    if (this.reloadFailed)
      this.message += ' Could not verify the updated report.';
  }

  get canRefresh(): boolean {
    return !this.busy && (this.reloadFailed || (this.uncertain && !!this.key));
  }

  notice(access: ReportAccess, retry: () => void): unknown {
    if (!access.can('view_flows')) return nothing;
    if (this.busy) return html`<p role="status">Checking the result…</p>`;
    return html`<p
      role=${this.locked || this.uncertain || this.refusal ? 'alert' : 'status'}
    >
      ${this.permitted() ? this.message : 'Your permissions changed. Check the report for the result.'}
      ${
        this.canRefresh
          ? html`<sl-button size="small" @click=${retry}
              >Retry report</sl-button
            >`
          : nothing
      }
    </p>`;
  }
}

/** An anchor id for a project or area name. */
export function anchorId(prefix: string, name: string): string {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return `${prefix}-${slug || 'none'}`;
}

/**
 * `/console/delivery-reports/:reportId`: one run's full report.
 *
 * Header, a hairline summary strip with four separate numbers (never one
 * score), then Needs you, Shipped by project, Closed issues, Open past the
 * window, Since the previous report, Open questions and What this run spent.
 * Every section and project has an anchor so a short update can link to it.
 */
@customElement('delivery-report-view')
export class DeliveryReportView extends LitElement {
  private access?: ReportAccess;
  private loadedId = '';
  private reports?: ReportWeek;
  static styles = [
    reportStyles,
    unsafeCSS(consoleStyles),
    css`
      .back {
        display: inline-flex;
        gap: 4px;
        align-items: center;
        margin-bottom: 8px;
        font-size: var(--console-text-meta);
      }
      a {
        color: var(--console-link-color);
        text-decoration: none;
      }
      a:hover,
      a:focus-visible {
        text-decoration: underline;
      }
      .header-actions {
        display: flex;
        gap: 8px;
        flex-wrap: wrap;
        align-items: center;
      }
      .header-actions sl-select {
        max-width: 100%;
        min-width: 0;
      }
      .header-actions sl-select::part(form-control) {
        display: flex;
        align-items: center;
        gap: 8px;
      }
      .header-actions sl-select::part(form-control-label) {
        margin: 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .summary-strip {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        padding: 12px 0;
        border-top: 1px solid var(--console-hairline);
        border-bottom: 1px solid var(--console-hairline);
        margin-bottom: 16px;
      }
      .strip-item {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 6px;
      }
      .strip-label,
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .strip-value {
        color: var(--sl-color-neutral-900);
        font-variant-numeric: tabular-nums;
      }
      .notice {
        margin: 0 0 16px;
        color: var(--console-meta-color);
      }
      .notice[role='status'] {
        background: var(--console-surface);
        padding: 1rem;
        border-radius: var(--sl-border-radius-large);
        overflow-wrap: anywhere;
      }
      .notice strong {
        display: block;
        color: var(--sl-color-neutral-900);
        margin-bottom: 0.75rem;
      }
      section {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        margin-bottom: 16px;
        padding: 4px 0 8px;
      }
      section > h2 {
        display: flex;
        align-items: center;
        gap: 8px;
        margin: 0;
        padding: 12px 16px;
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      section > h2 .meta {
        margin-left: auto;
        font-weight: 400;
      }
      h3 {
        margin: 12px 16px 4px;
        font-size: var(--console-text-meta);
        font-weight: 500;
        color: var(--console-meta-color);
        text-transform: uppercase;
        letter-spacing: 0.04em;
      }
      section > p.meta {
        margin: 0;
        padding: 0 16px 10px;
      }
      ul.rows {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      ul.rows > li {
        border-top: 1px solid var(--console-hairline);
        padding: 10px 16px;
      }
      .row-head {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 6px 12px;
      }
      .row-head .title {
        flex: 1 1 240px;
        min-width: 0;
      }
      .row-head .end {
        margin-left: auto;
        display: inline-flex;
        flex-wrap: wrap;
        gap: 8px;
        align-items: baseline;
        font-variant-numeric: tabular-nums;
      }
      .toggle {
        background: none;
        border: 0;
        padding: 0;
        cursor: pointer;
        color: var(--sl-color-neutral-700);
        display: inline-flex;
        align-items: center;
      }
      .ref {
        font-variant-numeric: tabular-nums;
        overflow-wrap: anywhere;
      }
      .detail {
        margin: 8px 0 0 22px;
        color: var(--sl-color-neutral-700);
        font-size: var(--console-text-meta);
      }
      .detail ul {
        margin: 4px 0;
        padding-left: 18px;
      }
      .proposal-actions {
        display: flex;
        gap: 8px;
        margin-left: auto;
      }
      .dismiss-form {
        display: flex;
        flex-wrap: wrap;
        align-items: flex-end;
        gap: 8px;
        margin: 8px 0 0 22px;
        font-size: var(--console-text-meta);
      }
      .dismiss-form label {
        display: flex;
        flex-direction: column;
        gap: 4px;
        flex: 1 1 240px;
      }
      .dismiss-form input {
        font: inherit;
        padding: 4px 8px;
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-medium);
      }
      .empty {
        padding: 12px 16px;
        color: var(--console-meta-color);
      }
      table {
        width: 100%;
        border-collapse: collapse;
      }
      th,
      td {
        text-align: left;
        padding: 8px 16px;
        border-top: 1px solid var(--console-hairline);
      }
      th {
        color: var(--console-meta-color);
        font-weight: 500;
      }
      .num {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      sl-badge.chip-warning::part(base) {
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 16%,
          transparent
        );
        color: var(--sl-color-warning-800);
        border: 0;
      }
      sl-badge.chip-success::part(base) {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 16%,
          transparent
        );
        color: var(--sl-color-success-800);
        border: 0;
      }
      sl-badge.chip-neutral::part(base) {
        background: color-mix(
          in srgb,
          var(--sl-color-neutral-500) 16%,
          transparent
        );
        color: var(--sl-color-neutral-800);
        border: 0;
      }
      @media (max-width: 640px) {
        section > h2 {
          flex-wrap: wrap;
        }
        section > h2 .meta {
          margin-left: 0;
        }
        .row-head .end,
        .proposal-actions {
          margin-left: 0;
        }
        .detail {
          margin-left: 0;
        }
      }
    `,
  ];

  @property({ type: String }) reportId = '';

  @state() private detail: DeliveryReportDetail | null = null;
  @state() private loading = true;
  @state() private error: string | null = null;
  @state() private permissionError: PermissionError | null = null;
  @state() private expanded = new Set<string>();
  private submitted = new Set<string>();
  @state() private submission?: ReportChange;
  /** The proposal whose Dismiss form is open, and its reason. */
  @state() private dismissKey: string | null = null;
  @state() private dismissReason = '';
  @state() private rerunProject = '';

  /** Vaadin Router hands the route params over before the view connects. */
  onBeforeEnter(location: { params: Record<string, unknown> }): void {
    const id = String(location.params.reportId ?? '');
    this.reportId = id;
  }

  onAfterEnter(): void {
    if (this.access?.active && this.loadedId !== this.reportId) {
      void this.load();
    } else if (this.reports && this.reports.address !== location.href) {
      const session = this.reports.session;
      this.reports.disconnect();
      this.reports = new ReportWeek(this, session, this.reportId);
      this.requestUpdate();
    }
  }

  connectedCallback(): void {
    super.connectedCallback();
    mountReports(
      this,
      (session) => {
        this.reports = new ReportWeek(this, session, this.reportId);
      },
      () => {
        window.addEventListener('hashchange', this.scrollToAnchor);
        this.access = new ReportAccess(
          this,
          () => this.withhold(),
          (error) => {
            this.clearReport();
            this.permissionError = error;
          }
        );
        void this.load();
      }
    );
  }

  disconnectedCallback(): void {
    this.access?.disconnect();
    this.access = undefined;
    this.clearReport();
    this.reports?.disconnect();
    this.reports = undefined;
    window.removeEventListener('hashchange', this.scrollToAnchor);
    super.disconnectedCallback();
  }

  /** Native fragment navigation cannot see the console view's shadow root. */
  private scrollToAnchor = (): void => {
    try {
      const id = decodeURIComponent(window.location.hash.slice(1));
      if (id)
        this.renderRoot.querySelector(`#${CSS.escape(id)}`)?.scrollIntoView();
    } catch {
      // A malformed fragment still opens the report normally.
    }
  };

  private withhold(): void {
    if (this.detail) this.detail = visibleDeliveryReport(this.detail, false);
    this.assessmentError = '';
  }

  private clearReport(): void {
    this.detail = null;
    this.expanded = new Set();
    this.dismissReason = '';
    this.dismissKey = null;
    this.submitted = new Set();
    this.submission = undefined;
    this.rerunProject = '';
    this.assessmentError = '';
    this.downloadingAssessment = false;
    this.loading = false;
  }

  async load(): Promise<void> {
    if (!this.access?.active) return;
    const id = this.reportId;
    if (this.loadedId !== id) this.clearReport();
    this.loadedId = id;
    if (!id) {
      this.error = 'No report selected.';
      this.loading = false;
      return;
    }
    this.loading = true;
    this.permissionError = null;
    this.error = null;
    await this.access.read(
      (signal) => getDeliveryReport(id, signal),
      (detail, priced) => {
        if (id !== this.reportId) return;
        if (detail.id !== id) throw new Error('Unexpected delivery report.');
        this.detail = visibleDeliveryReport(detail, priced);
        if (!this.detail.rerun_projects?.includes(this.rerunProject))
          this.rerunProject = this.detail.rerun_projects?.[0] ?? '';
        this.loading = false;
        void this.updateComplete.then(() => {
          if (this.isConnected && this.detail?.id === id) this.scrollToAnchor();
        });
      },
      (error) => {
        if (id !== this.reportId) return;
        this.loading = false;
        if (
          error instanceof PermissionError &&
          error.requiredPermission === 'view_cost' &&
          this.detail
        ) {
          this.withhold();
          if (this.submission?.busy)
            this.error = 'Could not refresh the report.';
          return;
        }
        if (
          this.submission?.busy &&
          !(error instanceof PermissionError) &&
          readStatus(error) !== 404
        ) {
          this.withhold();
          this.error = 'Could not refresh the report.';
          return;
        }
        this.clearReport();
        if (error instanceof PermissionError) this.permissionError = error;
        else this.error = 'Could not load this delivery report.';
      }
    );
  }

  private get mayDownload(): boolean {
    return (
      !this.loading &&
      !!this.detail &&
      this.detail.id === this.reportId &&
      reportPriceReadable(this.detail) &&
      !!this.access?.can('view_cost') &&
      this.access.can('view_projects') &&
      this.access.can('view_flows')
    );
  }

  @state() private downloadingAssessment = false;
  @state() private assessmentError = '';

  private async downloadReviewerWeek(): Promise<void> {
    const detail = this.detail;
    const ref = detail?.report.reviewer_week;
    const access = this.access;
    if (!access || !ref || !this.mayDownload || this.downloadingAssessment)
      return;
    const current = access.checkpoint();
    this.downloadingAssessment = true;
    this.assessmentError = '';
    try {
      const report = await getReviewerWeek(ref);
      if (!current() || detail !== this.detail || !this.mayDownload) return;
      downloadBlob(
        new Blob([JSON.stringify(report, null, 2)], {
          type: 'application/json',
        }),
        `reviewer-week-${ref.as_of.slice(0, 10)}.json`
      );
    } catch (error) {
      if (!current() || detail !== this.detail || !this.mayDownload) return;
      if (
        error instanceof PermissionError &&
        error.requiredPermission === 'view_cost'
      )
        this.withhold();
      this.assessmentError =
        error instanceof Error
          ? error.message
          : 'Could not load the reviewer assessment.';
    } finally {
      if (access === this.access) this.downloadingAssessment = false;
    }
  }

  private get changeLocked(): boolean {
    return this.loading || !!this.submission?.locked;
  }

  private async submit(
    change: ReportChange,
    post: () => Promise<ChangeReply>
  ): Promise<void> {
    const access = this.access;
    if (!access) return;
    this.submission = change;
    await change.submit(post, access, async () =>
      this.submission === change ? this.refreshReport() : undefined
    );
    if (change !== this.submission) return;
    if (!change.error) {
      this.dismissKey = null;
      this.dismissReason = '';
    }
    this.requestUpdate();
  }

  private refreshReport = async (): Promise<
    DeliveryReportDetail | undefined
  > => {
    if (this.loadedId !== this.reportId) return;
    await this.load();
    return this.error || this.loading ? undefined : (this.detail ?? undefined);
  };

  private retryReport = async (): Promise<void> => {
    const change = this.submission;
    if (!change?.canRefresh || !this.access?.can('view_flows')) return;
    await change.refresh(this.access, this.refreshReport);
    this.requestUpdate();
  };

  private rerun(): void {
    const detail = this.detail;
    const project = this.rerunProject;
    if (
      this.changeLocked ||
      detail?.id !== this.reportId ||
      this.submitted.has('run:' + project) ||
      !detail.rerun_projects?.includes(project) ||
      !this.access?.can('view_flows') ||
      !this.access.can('execute_flows')
    )
      return;
    void this.submit(
      new ReportChange(this.submitted, 'execute_flows', 'run:' + project),
      () => rerunDeliveryReport(detail, project)
    );
  }

  private act(key: string, action: DeliveryReportAction): void {
    const detail = this.detail;
    const permission =
      action.kind === 'open_issue' ? 'create_issues' : 'edit_issues';
    const decision = detail?.report.proposal_actions?.[key];
    if (
      this.changeLocked ||
      detail?.id !== this.reportId ||
      this.submitted.has(key) ||
      !detail.actions[action.kind] ||
      !this.access?.can('view_flows') ||
      !this.access.can(permission) ||
      (action.kind === 'reopen' &&
        detail.stale_reopen_requests?.[action.ref]) ||
      (decision &&
        (action.kind !== 'dismiss' ||
          !['unconfirmed', 'pending'].includes(decision.status)))
    )
      return;
    void this.submit(
      new ReportChange(
        this.submitted,
        permission,
        key,
        action.kind === 'dismiss'
      ),
      () => actOnDeliveryReport(detail.id, action)
    );
  }

  private toggle(key: string): void {
    const next = new Set(this.expanded);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    this.expanded = next;
  }

  private chip(variant: string, label: string, title = '') {
    return html`<sl-badge
      pill
      variant=${variant}
      class="chip-${variant}"
      title=${title}
      data-testid="chip"
      data-variant=${variant}
      >${label}</sl-badge
    >`;
  }

  private verdict(verdict: string | undefined) {
    const chip = verdictChip(verdict);
    return this.chip(chip.variant, chip.label, chip.title);
  }

  private time(value: string | null | undefined) {
    if (!value) return nothing;
    return html`<span class="meta" title=${parseUTCDate(value).toLocaleString()}
      >${formatRelativeTime(value, new Date(), { maxRelativeDays: 3650 })}</span
    >`;
  }

  private external(url: string | null | undefined, label: string) {
    // Report URLs come from the run's agent: only http(s) and console paths
    // become links, anything else (a javascript: URL) is plain text.
    if (!url || !isSafeSubjectUrl(url)) {
      return html`<span class="ref">${label}</span>`;
    }
    return html`<a
      class="ref"
      href=${url}
      target="_blank"
      rel="noopener noreferrer"
      >${label}<sl-icon
        name="box-arrow-up-right"
        label="Opens in a new tab"
      ></sl-icon
    ></a>`;
  }

  private expander(key: string, label: string) {
    const open = this.expanded.has(key);
    return html`<button
      class="toggle"
      aria-expanded=${open ? 'true' : 'false'}
      aria-controls="detail-${key}"
      aria-label="${open ? 'Hide' : 'Show'} evidence for ${label}"
      @click=${() => this.toggle(key)}
    >
      <sl-icon name=${open ? 'chevron-down' : 'chevron-right'}></sl-icon>
    </button>`;
  }

  private criteria(criteria: Criterion[] | undefined) {
    if (!criteria?.length) return html`<div>No criteria stated.</div>`;
    return html`<ul>
      ${criteria.map(
        (c) =>
          html`<li>
            ${c.met === true ? 'Met' : c.met === false ? 'Not met' : 'Not shown'}:
            ${c.text}
            ${
              c.evidence?.length
                ? html`<ul>
                    ${c.evidence.map((e) => html`<li>${e}</li>`)}
                  </ul>`
                : c.met !== true
                  ? html`<span class="meta">(evidence gap)</span>`
                  : nothing
            }
          </li>`
      )}
    </ul>`;
  }

  private actionButton(
    label: string,
    enabled: boolean,
    variant = 'default',
    onClick?: () => void,
    disabledTitle = ACTIONS_UNAVAILABLE
  ) {
    return html`<sl-button
      size="small"
      variant=${variant}
      ?disabled=${!enabled || this.changeLocked}
      title=${enabled ? label : disabledTitle}
      data-testid="action-${label.toLowerCase().replace(/\s+/g, '-')}"
      @click=${() => enabled && !this.changeLocked && onClick?.()}
      >${label}</sl-button
    >`;
  }

  /** Buttons for an open proposal, or its decision once it has one. */
  private proposalActions(
    key: string,
    decision: ProposalDecision | undefined,
    primary: {
      label: string;
      enabled: boolean;
      title?: string;
      run: () => void;
    },
    detail: DeliveryReportDetail
  ) {
    const available = !this.submitted.has(key);
    const dismiss =
      available && detail.actions.dismiss && !!this.access?.can('edit_issues');
    if (decision) {
      const label = decisionLabel(decision);
      const unconfirmed = decision.status === 'unconfirmed';
      return html`<span class="proposal-actions" data-testid="decision">
        ${this.chip(
          decision.status === 'applied'
            ? 'success'
            : unconfirmed
              ? 'warning'
              : 'neutral',
          label
        )}
        ${
          decision.issue_url
            ? this.external(decision.issue_url, 'View issue')
            : nothing
        }
        ${
          unconfirmed || decision.status === 'pending'
            ? this.actionButton('Dismiss', dismiss, 'default', () => {
                this.dismissKey = key;
                this.dismissReason = '';
              })
            : nothing
        }
      </span>`;
    }
    return html`<span class="proposal-actions">
      ${this.actionButton(
        primary.label,
        available && primary.enabled,
        'primary',
        primary.run,
        primary.title
      )}
      ${this.actionButton('Dismiss', dismiss, 'default', () => {
        this.dismissKey = key;
        this.dismissReason = '';
      })}
    </span>`;
  }

  /** The inline Dismiss form and any refusal for one proposal. */
  private proposalFooter(key: string) {
    const error =
      this.submission?.key === key && this.submission.error
        ? html`<div class="meta" role="alert" data-testid="action-error">
            ${this.submission.error}
          </div>`
        : nothing;
    if (this.dismissKey !== key) return error;
    return html`${error}
      <form
        class="dismiss-form"
        data-testid="dismiss-form"
        @submit=${(e: Event) => {
          e.preventDefault();
          const reason = this.dismissReason.trim();
          if (reason) void this.act(key, { kind: 'dismiss', key, reason });
        }}
      >
        <label
          >Why dismiss it?
          <input
            type="text"
            maxlength="2000"
            required
            .value=${this.dismissReason}
            @input=${(e: Event) => {
              this.dismissReason = (e.target as HTMLInputElement).value;
            }}
        /></label>
        <sl-button
          size="small"
          type="submit"
          ?disabled=${!this.dismissReason.trim() || this.changeLocked || this.submitted.has(key) || !this.access?.can('edit_issues')}
          data-testid="dismiss-confirm"
          >Dismiss</sl-button
        >
        <sl-button
          size="small"
          variant="text"
          @click=${() => {
            this.dismissKey = null;
          }}
          >Cancel</sl-button
        >
      </form>`;
  }

  private renderStrip(detail: DeliveryReportDetail) {
    const summary = detail.report.summary;
    return html`<div class="summary-strip" data-testid="summary-strip">
      <span class="strip-item"
        ><span class="strip-label">Shipped</span
        ><span class="strip-value">${summary?.shipped ?? 0}</span></span
      >
      <span class="strip-item"
        ><span class="strip-label">Closed</span
        ><span class="strip-value">${summary?.closed ?? 0}</span></span
      >
      ${denominators(summary).map(
        (d) =>
          html`<span
            class="strip-item"
            data-testid="denominator-${d.key}"
            title=${d.title}
            ><span class="strip-label">${d.label}</span
            ><span class="strip-value">${d.part} of ${d.total}</span></span
          >`
      )}
      <span class="strip-item" data-testid="verdict-counts"
        ><span class="strip-label">Closed issue verdicts</span
        ><span class="strip-value"
          >${verdictCounts(summary).map(
            (v, i) =>
              html`${i ? ' · ' : ''}<span title=${verdictChip(v.verdict).title}
                  >${verdictChip(v.verdict).label} ${v.count}</span
                >`
          )}</span
        ></span
      >
      <span class="strip-item"
        ><span class="strip-label">Spend</span
        ><span class="strip-value">${reportSpend(detail)}</span></span
      >
    </div>`;
  }

  private renderNeedsYou(detail: DeliveryReportDetail) {
    const reopens = detail.report.reopen_requests ?? [];
    const followUps = detail.report.follow_ups ?? [];
    const count = reopens.length + followUps.length;
    return html`<section id="needs-you" data-testid="needs-you">
      <h2>
        Needs you ${count ? this.chip('neutral', String(count)) : nothing}
        <span class="meta">Proposals; opening one is the approval</span>
      </h2>
      ${
        count === 0
          ? html`<div class="empty">Nothing proposed in this period.</div>`
          : nothing
      }
      ${
        count > 0 &&
        !(
          detail.actions.open_issue &&
          detail.actions.reopen &&
          detail.actions.dismiss
        )
          ? html`<p class="empty" data-testid="actions-note">
              ${ACTIONS_UNAVAILABLE}
            </p>`
          : nothing
      }
      ${
        reopens.length
          ? html`<h3>Reopen requests</h3>
              <ul class="rows">
                ${reopens.map((r) => this.renderReopen(r, detail))}
              </ul>`
          : nothing
      }
      ${
        followUps.length
          ? html`<h3>Proposed follow-ups</h3>
              <ul class="rows">
                ${followUps.map((f, i) => this.renderFollowUp(f, i, detail))}
              </ul>`
          : nothing
      }
    </section>`;
  }

  private renderReopen(request: ReopenRequest, detail: DeliveryReportDetail) {
    const stale = detail.stale_reopen_requests[request.ref];
    const key = `reopen:${request.ref}`;
    // A request the run reopened itself under the policy is already decided.
    const decision: ProposalDecision | undefined = request.applied
      ? { kind: 'reopen', status: 'applied', issue_url: request.url }
      : detail.report.proposal_actions?.[key];
    return html`<li
      data-testid="reopen-request"
      data-stale=${stale ? 'true' : 'false'}
    >
      <div class="row-head">
        <span class="title"
          >Reopen ${this.external(request.url, request.ref)}
          ${request.title ?? ''}</span
        >
        ${stale ? this.chip('neutral', 'Stale', stale) : nothing}
        ${this.proposalActions(
          key,
          decision,
          {
            label: 'Reopen',
            enabled:
              !stale &&
              detail.actions.reopen &&
              !!this.access?.can('edit_issues'),
            title: stale
              ? `${stale} Assess the issue again before reopening it.`
              : undefined,
            run: () => void this.act(key, { kind: 'reopen', ref: request.ref }),
          },
          detail
        )}
      </div>
      <div class="detail">
        ${request.reason ? html`<div>${request.reason}</div>` : nothing}
        <div class="meta">
          Assessed at
          ${request.revision.slice(0, 8)}${stale ? ` · ${stale}` : ''}
        </div>
        ${
          request.evidence?.length
            ? html`<ul>
                ${request.evidence.map((e) => html`<li>${e}</li>`)}
              </ul>`
            : nothing
        }
        ${this.proposalFooter(key)}
      </div>
    </li>`;
  }

  private renderFollowUp(
    item: FollowUp,
    index: number,
    detail: DeliveryReportDetail
  ) {
    const key = `follow_up:${index}`;
    // A follow-up the run opened itself under the policy is already decided.
    const decision: ProposalDecision | undefined = item.issue_url
      ? { kind: 'open_issue', status: 'applied', issue_url: item.issue_url }
      : detail.report.proposal_actions?.[key];
    return html`<li data-testid="follow-up">
      <div class="row-head">
        <span class="title">${item.title ?? 'Follow-up'}</span>
        ${this.proposalActions(
          key,
          decision,
          {
            label: 'Open issue',
            enabled:
              detail.actions.open_issue && !!this.access?.can('create_issues'),
            run: () => void this.act(key, { kind: 'open_issue', index }),
          },
          detail
        )}
      </div>
      ${
        item.reason || item.evidence?.length
          ? html`<div class="detail">
              ${item.reason ? html`<div>${item.reason}</div>` : nothing}
              ${
                item.evidence?.length
                  ? html`<ul>
                      ${item.evidence.map((e) => html`<li>${e}</li>`)}
                    </ul>`
                  : nothing
              }
            </div>`
          : nothing
      }
      ${this.proposalFooter(key)}
    </li>`;
  }

  private renderChange(change: ShippedChange, areaAnchor = '') {
    const key = `pr-${change.ref}`;
    const open = this.expanded.has(key);
    const flags = change.risk_flags ?? [];
    return html`<li data-testid="shipped-change" id=${areaAnchor || nothing}>
      <div class="row-head">
        ${this.expander(key, change.ref)}
        ${this.external(change.url, change.ref.split('#').length > 1 ? `#${change.ref.split('#').pop()}` : change.ref)}
        <span class="title">${change.title ?? ''}</span>
        <span class="meta">${change.area ?? ''}</span>
        <span class="end">
          ${this.verdict(change.purpose?.verdict)}
          ${flags.map((f) =>
            this.chip(
              'warning',
              flagLabel(f.flag),
              (f.evidence ?? []).join('\n')
            )
          )}
          ${
            change.evidence_gaps?.length
              ? this.chip(
                  'neutral',
                  `${change.evidence_gaps.length} not verified`,
                  'Evidence gaps the change itself names'
                )
              : nothing
          }
          ${
            Number.isFinite(change.cost_usd)
              ? html`<span class="meta">${spendLabel(change.cost_usd)}</span>`
              : nothing
          }
        </span>
      </div>
      ${disclose(
        open,
        () =>
          html`<div class="detail" id="detail-${key}">
            ${change.summary ? html`<div>${change.summary}</div>` : nothing}
            <div class="meta">
              Verdict
              ${sourceLabel(change.purpose?.source)}${
                change.author ? ` · by ${change.author}` : ''
              }${change.merged_at ? ' · merged ' : ''}${this.time(change.merged_at)}
            </div>
            ${this.criteria(change.purpose?.criteria)}
            ${
              flags.length
                ? html`<div>Risk</div>
                    <ul>
                      ${flags.map(
                        (f) =>
                          html`<li>
                            ${flagLabel(f.flag)}${
                              f.evidence?.length
                                ? `: ${f.evidence.join(', ')}`
                                : ''
                            }
                          </li>`
                      )}
                    </ul>`
                : nothing
            }
            ${
              change.evidence_gaps?.length
                ? html`<div>Not verified</div>
                    <ul>
                      ${change.evidence_gaps.map((g) => html`<li>${g}</li>`)}
                    </ul>`
                : nothing
            }
            ${
              change.metadata_only
                ? html`<div class="meta">
                    Reported from metadata: ${change.metadata_only}
                  </div>`
                : nothing
            }
          </div>`
      )}
    </li>`;
  }

  private renderShipped(detail: DeliveryReportDetail) {
    const shipped = detail.report.shipped ?? [];
    const byProject = new Map<string, ShippedChange[]>();
    for (const change of shipped) {
      const project = change.project || 'Other';
      byProject.set(project, [...(byProject.get(project) ?? []), change]);
    }
    return html`<section id="shipped" data-testid="shipped">
      <h2>
        Shipped ${this.chip('neutral', String(shipped.length))}
        <span class="meta">Merged ${periodLabel(detail.window)}</span>
      </h2>
      ${
        shipped.length === 0
          ? html`<div class="empty">Nothing merged in this period.</div>`
          : [...byProject.entries()].map(
              ([project, changes]) =>
                html`<h3 id=${anchorId('project', project)}>${project}</h3>
                  <ul class="rows">
                    ${changes.map((c, index) =>
                      this.renderChange(
                        c,
                        c.area &&
                          changes.findIndex(
                            (other) => other.area === c.area
                          ) === index
                          ? anchorId('area', `${project}-${c.area}`)
                          : ''
                      )
                    )}
                  </ul>`
            )
      }
    </section>`;
  }

  private renderClosed(detail: DeliveryReportDetail) {
    const closed = detail.report.closed_issues ?? [];
    const reopenRefs = new Set(
      (detail.report.reopen_requests ?? []).map((r) => r.ref)
    );
    return html`<section id="closed-issues" data-testid="closed-issues">
      <h2>Closed issues ${this.chip('neutral', String(closed.length))}</h2>
      ${jiraVerdictLines(detail.report.jira_verdicts)}
      ${
        closed.length === 0
          ? html`<div class="empty">No issues closed in this period.</div>`
          : html`<ul class="rows">
              ${closed.map((issue) => this.renderClosedIssue(issue, reopenRefs))}
            </ul>`
      }
    </section>`;
  }

  private renderClosedIssue(issue: ClosedIssue, reopenRefs: Set<string>) {
    const key = `issue-${issue.ref}`;
    const open = this.expanded.has(key);
    return html`<li data-testid="closed-issue">
      <div class="row-head">
        ${this.expander(key, issue.ref)} ${this.external(issue.url, issue.ref)}
        <span class="title">${issue.title ?? ''}</span>
        <span class="end">
          ${this.verdict(issue.purpose?.verdict)}
          ${
            reopenRefs.has(issue.ref)
              ? this.chip('warning', 'Reopen proposed')
              : nothing
          }
        </span>
      </div>
      ${disclose(
        open,
        () =>
          html`<div class="detail" id="detail-${key}">
            <div class="meta">
              Verdict
              ${sourceLabel(issue.purpose?.source)}${
                issue.closed_by?.length
                  ? ` · closed by ${issue.closed_by.join(', ')}`
                  : ''
              }
            </div>
            ${this.criteria(issue.purpose?.criteria)}
          </div>`
      )}
    </li>`;
  }

  private renderOpenItems(detail: DeliveryReportDetail) {
    const items = detail.report.open_past_window ?? [];
    return html`<section id="open-past-window">
      <h2>
        Open past the window ${this.chip('neutral', String(items.length))}
      </h2>
      ${
        items.length === 0
          ? html`<div class="empty">Nothing aged past the policy window.</div>`
          : html`<table>
              <thead>
                <tr>
                  <th>Item</th>
                  <th>Title</th>
                  <th class="num">Age</th>
                </tr>
              </thead>
              <tbody>
                ${items.map(
                  (i) =>
                    html`<tr>
                      <td>${this.external(i.url, i.ref)}</td>
                      <td>
                        ${i.title ?? ''}
                        ${i.draft ? this.chip('neutral', 'Draft') : nothing}
                      </td>
                      <td class="num">${i.age_days ?? '—'} days</td>
                    </tr>`
                )}
              </tbody>
            </table>`
      }
    </section>`;
  }

  private renderDelta(detail: DeliveryReportDetail) {
    const delta = detail.report.delta;
    const carried = delta?.open_questions ?? [];
    const asked = detail.report.open_questions ?? [];
    return html`<section id="delta">
        <h2>Since the previous report</h2>
        ${
          !delta?.previous_report
            ? html`<div class="empty">No previous report to compare with.</div>`
            : carried.length === 0
              ? html`<div class="empty">
                  The previous report left no open questions.
                </div>`
              : html`<ul class="rows">
                  ${carried.map(
                    (q) =>
                      html`<li>
                        <div class="row-head">
                          <span class="title">${q.question}</span>
                          ${this.chip(
                            q.status === 'answered' ? 'success' : 'neutral',
                            q.status === 'answered' ? 'Answered' : 'Still open'
                          )}
                        </div>
                      </li>`
                  )}
                </ul>`
        }
      </section>
      <section id="open-questions">
        <h2>Open questions ${this.chip('neutral', String(asked.length))}</h2>
        ${
          asked.length === 0
            ? html`<div class="empty">No open questions.</div>`
            : html`<ul class="rows">
                ${asked.map(
                  (q) =>
                    html`<li>
                      ${q.question}${q.ref ? html` <span class="meta">${q.ref}</span>` : nothing}
                    </li>`
                )}
              </ul>`
        }
      </section>`;
  }

  private renderSpend(detail: DeliveryReportDetail) {
    const spend = detail.report.spend ?? {};
    const skipped = spend.skipped_for_budget ?? [];
    return html`<section id="spend">
      <h2>
        What this run spent
        <span class="meta"
          >${
            Number.isFinite(spend.limit_usd)
              ? `Ceiling ${formatUsd(spend.limit_usd)} per run · `
              : ''
          }<a href=${consoleHref(`/console/flows/executions/${detail.id}`)}
            >Open execution</a
          ></span
        >
      </h2>
      <table>
        <tbody>
          <tr>
            <td>Cost</td>
            <td class="num">${reportSpend(detail)}</td>
          </tr>
          <tr>
            <td>Tokens</td>
            <td class="num">
              ${
                typeof spend.total_tokens === 'number'
                  ? spend.total_tokens.toLocaleString()
                  : '—'
              }
            </td>
          </tr>
        </tbody>
      </table>
      ${
        skipped.length
          ? html`<div class="empty">
              Skipped for budget: ${skipped.join(', ')}
            </div>`
          : nothing
      }
    </section>`;
  }

  private renderResults(detail: DeliveryReportDetail) {
    return html`
      ${this.renderStrip(detail)}
      ${
        detail.report.reviewer_week && this.mayDownload
          ? html`<sl-button
              size="small"
              data-testid="reviewer-week"
              ?loading=${this.downloadingAssessment}
              @click=${this.downloadReviewerWeek}
            >
              Download weekly reviewer assessment</sl-button
            >`
          : nothing
      }
      ${this.assessmentError ? html`<span role="alert">${this.assessmentError}</span>` : nothing}
      ${
        detail.report.summary?.assessments_skipped_for_budget
          ? html`<p class="notice" data-testid="budget-notice">
              Assessments were skipped for budget; this report is deterministic.
            </p>`
          : nothing
      }
      ${this.renderNeedsYou(detail)} ${this.renderShipped(detail)}
      ${this.renderClosed(detail)} ${this.renderOpenItems(detail)}
      ${this.renderDelta(detail)} ${this.renderSpend(detail)}
    `;
  }

  render() {
    if (this.reports)
      return this.reports.readable
        ? this.reports.render()
        : html`<p role="alert">An admin can grant the required access.</p>`;
    if (this.permissionError) {
      return html`<view-header
          headerText="Delivery report"
          width="wide"
          .crumbs=${[{ label: 'Delivery', href: consoleHref('/console/delivery-reports') }]}
        ></view-header>
        <div class="column-layout wide">
          <permission-denied
            required-permission=${
              this.permissionError.requiredPermission || 'view_flows'
            }
            message=${this.permissionError.message}
          ></permission-denied>
        </div>`;
    }
    const detail =
      this.detail && this.loadedId === this.reportId
        ? visibleDeliveryReport(
            this.detail,
            !this.loading && !!this.access?.can('view_cost')
          )
        : null;
    if (!detail) {
      return html`<div class="column-layout wide">
        <a class="back" href=${consoleHref('/console/delivery-reports')}
          ><sl-icon name="arrow-left"></sl-icon>All delivery reports</a
        >
        ${this.access?.notice}
        <div class="empty" role=${this.error ? 'alert' : 'status'}>
          ${this.error ?? 'Loading…'}
        </div>
      </div>`;
    }
    const projects = detail.projects.join(', ');
    const title = `Delivery report · ${periodLabel(detail.window)}${projects ? ` · ${projects}` : ''}`;
    const failed = collectionFailed(detail);
    return html`
      <view-header
        headerText=${title}
        width="wide"
        .crumbs=${[{ label: 'Delivery', href: consoleHref('/console/delivery-reports') }]}
      >
        <a
          slot="top"
          class="back"
          href=${consoleHref('/console/delivery-reports')}
          ><sl-icon name="arrow-left"></sl-icon>All delivery reports</a
        >
        <span slot="description"
          >${detail.flow_name ?? 'Delivery Report'} ·
          ${runLabel(detail.window, detail.started_at)} ·
          ${this.time(detail.started_at)}
          ${failed ? this.chip('neutral', failureLabel(detail)) : nothing}</span
        >
        <div slot="meta" class="header-actions">
          ${
            detail.rerun_projects?.length && this.access?.can('execute_flows')
              ? html`
                  <sl-select
                    size="small"
                    label="Project"
                    .value=${this.rerunProject}
                    ?disabled=${this.changeLocked}
                    @sl-change=${(event: Event) => {
                      this.rerunProject = (
                        event.target as HTMLSelectElement
                      ).value;
                    }}
                  >
                    ${detail.rerun_projects.map((project) => html`<sl-option value=${project}>${project}</sl-option>`)}
                  </sl-select>
                  <sl-button
                    size="small"
                    variant="primary"
                    data-testid="rerun"
                    ?loading=${this.submission?.busy && !this.submission.key}
                    ?disabled=${!this.rerunProject || this.changeLocked || this.submitted.has('run:' + this.rerunProject)}
                    @click=${() => void this.rerun()}
                    >Re-run project</sl-button
                  >
                `
              : nothing
          }
          ${this.submission?.runId ? html`<a data-testid="rerun-execution" href=${consoleHref(`/console/flows/executions/${encodeURIComponent(this.submission.runId)}`)}>Open new execution</a>` : nothing}
          <sl-button size="small" href="/console/flows/${detail.flow_id}"
            >Open flow</sl-button
          >
          <sl-button
            size="small"
            href=${consoleHref(`/console/flows/executions/${detail.id}`)}
            >Open execution</sl-button
          >
        </div>
      </view-header>
      <div class="column-layout wide">
        <div class="main-column">
          ${this.access?.notice}
          ${
            this.access &&
            this.submission?.notice(this.access, this.retryReport)
          }
          ${
            failed
              ? html`<div class="notice" role="status">
                  <strong>Unavailable · Collection failed</strong>
                  ${detail.report.reason ? html`<p>${detail.report.reason}</p>` : nothing}
                  <a
                    href=${consoleHref(`/console/flows/executions/${detail.id}`)}
                    >View collection failure</a
                  >
                </div>`
              : this.renderResults(detail)
          }
        </div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'delivery-report-view': DeliveryReportView;
  }
}

import { getDeliveryReportPolicy } from '../../delivery-report-policy-api';
import type { ConsoleRow } from '../../components/console-windowed-list';

const WORK_SECTIONS = {
  shipped: 'Pull requests',
  closed_issues: 'Closed issues',
  open_past_window: 'Open past the window',
  follow_ups: 'Follow-ups',
  reopen_requests: 'Reopen requests',
  open_questions: 'Open questions',
};
type WorkSection = keyof typeof WORK_SECTIONS;
type Week = DeliveryReportDetail & { sections: Record<WorkSection, number> };
interface Work extends ShippedChange, ReportPrices {
  parts?: PullDetail['parts'];
  cost_status?: string;
  sessions?: string;
  id: string;
  reason?: string;
  evidence?: string[];
  question?: string;
  closed_by?: string[];
  age_days?: number;
  draft?: boolean;
  applied?: boolean;
  issue_url?: string;
  revision?: string;
  updated_at?: string;
  unpriced?: number;
  runs?: {
    id: string;
    cost_withheld?: boolean;
    status: string;
    cost_usd?: number | null;
    retries: number;
    unpriced: boolean;
  }[];
}

export function csvCell(value: unknown): string {
  const text = String(value ?? '');
  return (
    '"' +
    (/^[\s]*[=+@-]/.test(text) ? "'" : '') +
    text.replace(/"/g, '""') +
    '"'
  );
}

function workRefused(row: Work): boolean {
  return !!row.cost_withheld || !!row.runs?.some((run) => run.cost_withheld);
}

function workPrice(amount?: number | null, missing?: boolean | number): string {
  if (!Number.isFinite(amount)) return missing ? 'Unpriced' : 'Unknown';
  return spendLabel(amount) + (missing ? ' · Partial' : '');
}

class ReportWeek extends DeliveryPage<Work, Week> {
  readonly address = location.href;
  private tab = 'Work';
  private section: WorkSection = 'shipped';
  private path: string;
  private readonly submitted = new Set<string>();
  private submission?: ReportChange;

  private refreshReport = async (): Promise<Week | undefined> => {
    if (!this.readable) return;
    // The summary owns decisions and stale markers. Do not replay a work
    // page POST or join a cached GET that predates the submission.
    this.session.cache.invalidate(
      'reports.detail',
      'console.home',
      'console.home.inbox',
      'console.inbox',
      'console.inbox.count'
    );
    this.readConfirmed = false;
    this.changed();
    await this.access.read(
      (signal) => getDeliverySummary<Week>(this.id, signal),
      (week, priced) => {
        if (week.id !== this.id) throw Error('Unexpected delivery report.');
        this.data = visibleDeliveryReport(week, priced);
        this.readConfirmed = true;
      },
      (error) => {
        if (
          error instanceof PermissionError &&
          error.requiredPermission === 'view_cost'
        )
          this.refused = true;
        else if ([401, 403, 404].includes(readStatus(error) ?? 0))
          this.disconnect();
      }
    );
    this.changed();
    return this.readConfirmed ? this.data : undefined;
  };

  private retryReport = async (): Promise<void> => {
    if (!this.submission?.canRefresh || !this.can('view_flows')) return;
    await this.submission.refresh(this.access, this.refreshReport);
    this.changed();
  };

  private async submitChange(
    change: ReportChange,
    post: () => Promise<ChangeReply>
  ): Promise<string> {
    this.submission = change;
    this.changed();
    await change.submit(post, this.access, this.refreshReport);
    this.changed();
    if (!this.readable || !this.can(change.permission))
      return 'Report access changed.';
    if (change.reloadFailed)
      return 'Close this dialog and retry the report to check the result.';
    // The shared dialog retains its completion text until closed. Keep
    // sensitive detail in the page, where it is gated on every render.
    if (change.refusal) return 'Change refused. Check the report for details.';
    return change.message;
  }

  constructor(
    host: LitElement,
    session: ConsoleSession,
    private id: string
  ) {
    super(host, session, 'Delivery report');
    this.path = '/delivery-reports/' + encodeURIComponent(id);
    if (!this.readable) return;
    const anchor = location.hash.slice(1).replace(/-/g, '_');
    if (anchor === 'spend') this.tab = 'Cost';
    if (
      anchor === 'needs_you' ||
      ['open_questions', 'follow_ups', 'reopen_requests'].includes(anchor)
    )
      this.tab = 'Questions';
    if (Object.prototype.hasOwnProperty.call(WORK_SECTIONS, anchor))
      this.section = anchor as WorkSection;
    if (anchor === 'needs_you') this.section = 'follow_ups';
    const fragment = location.hash.slice(1);
    this.bind(this.path + '/work', {
      section: this.section,
      ...(/^(area|project)-/.test(fragment) ? { anchor: fragment } : {}),
    });
    void this.read(this.path + '/summary', (d) => {
      if (
        anchor === 'needs_you' &&
        !d.sections.follow_ups &&
        d.sections.reopen_requests
      ) {
        this.change('reopen_requests');
      } else if (!d.sections[this.section] && !this.filters.q && !anchor) {
        const section = (Object.keys(WORK_SECTIONS) as WorkSection[]).find(
          (key) => d.sections[key]
        );
        if (section) {
          if (
            ['follow_ups', 'reopen_requests', 'open_questions'].includes(
              section
            )
          )
            this.tab = 'Questions';
          this.change(section);
        }
      }
    });
  }
  private change = (section: WorkSection): void => {
    this.section = section;
    delete this.filters.anchor;
    this.filter('section', section);
  };
  /** A work-page refusal invalidates a previously quoted summary, too. */
  private refused = false;

  private get withheld(): boolean {
    return (
      this.refused ||
      !this.mayReadCost ||
      !!this.data?.cost_withheld ||
      !!this.list?.pager?.rows.some(workRefused)
    );
  }

  private get cost(): boolean {
    return (
      !!this.data &&
      !collectionFailed(this.data) &&
      this.pageConfirmed &&
      this.readConfirmed &&
      !this.withheld &&
      reportPriceReadable(this.data)
    );
  }

  protected override filter(key: string, value: string, delay = false): void {
    // Changing sections discards the old pager. Never resurrect its summary
    // quote until both the summary and the new page have been checked.
    if (!this.readConfirmed && this.withheld) {
      this.refused = true;
    } else if (
      this.can('view_flows') &&
      !this.submission?.locked &&
      this.readConfirmed &&
      this.data &&
      (this.withheld || !reportPriceReadable(this.data))
    ) {
      this.refused = false;
      void this.read(this.path + '/summary');
    }
    super.filter(key, value, delay);
  }

  private async downloadRead<T>(url: string, body?: unknown): Promise<T> {
    const current = this.access.checkpoint();
    try {
      return await readDeliveryExport<T>(url, body);
    } catch (error) {
      if (current() && [401, 403, 404].includes(readStatus(error) ?? 0)) {
        this.disconnect();
        this.changed();
      }
      throw error;
    }
  }

  private reviewDownload(d: Week): void {
    const ref = d.report.reviewer_week;
    if (!ref || !this.cost || !this.can('view_projects')) return;
    this.open({
      title: 'Reviewer assessment',
      action: 'Download JSON',
      body: () => html`Save this reviewer week to your device.`,
      submit: async () => {
        const current = this.access.checkpoint();
        const open = this.dialogCurrent();
        const allowed = () =>
          current() &&
          open() &&
          this.data === d &&
          this.cost &&
          this.can('view_projects');
        if (!allowed()) throw Error('Review the report again.');
        const result = await getReviewerWeek(ref).catch((error: unknown) => {
          if (
            allowed() &&
            error instanceof PermissionError &&
            error.requiredPermission === 'view_cost'
          )
            this.refused = true;
          throw error;
        });
        if (!allowed()) throw Error('Review the report again.');
        downloadBlob(
          new Blob([JSON.stringify(result)], { type: 'application/json' }),
          'reviewer-week.json'
        );
        return 'Reviewer assessment downloaded.';
      },
    });
  }

  private exportWeek = (d: Week): void => {
    if (
      !this.readable ||
      !this.can('view_flows') ||
      !this.readConfirmed ||
      !this.pageConfirmed
    )
      return;
    const includeCost = this.cost;
    const header = [
      'Section',
      'Reference',
      'Title or question',
      'Review state',
      'Source',
      ...(includeCost ? ['USD est.', 'Unpriced runs'] : []),
    ];
    this.open({
      title: 'Download report',
      action: 'Download CSV',
      body: () =>
        includeCost && !this.cost
          ? html`Access changed. Review the report again.`
          : html`<p>
                Save the visible week (${periodLabel(d.window)}) to this device.
              </p>
              <p>${header.join(' · ')}</p>`,
      submit: async () => {
        const current = this.access.checkpoint();
        const open = this.dialogCurrent();
        const check = () => {
          if (
            !current() ||
            !open() ||
            !this.readable ||
            !this.can('view_flows') ||
            this.data !== d ||
            !this.readConfirmed ||
            (includeCost && !this.cost)
          )
            throw Error('Access changed. Review the report again.');
        };
        const rows: unknown[][] = [header];
        for (const [section, total] of Object.entries(d.sections)) {
          for (let cursor = 0; cursor < total; cursor += 50) {
            check();
            const result = await this.downloadRead<
              ReportPrices & { items: Work[] }
            >(this.path + '/work/page?cursor=' + cursor, { section });
            check();
            if (result.cost_withheld || result.items.some(workRefused))
              this.refused = true;
            check();
            if (result.items.length !== Math.min(total - cursor, 50))
              throw Error('Review the change again.');
            for (const row of result.items)
              rows.push([
                WORK_SECTIONS[section as WorkSection],
                row.ref,
                row.title ?? row.question,
                row.purpose?.verdict,
                row.url,
                ...(includeCost
                  ? [
                      Number.isFinite(row.cost_usd) ? row.cost_usd : '',
                      result.cost_withheld === false || reportPriceReadable(row)
                        ? row.unpriced
                        : '',
                    ]
                  : []),
              ]);
          }
        }
        // Verify even a non-monetary export against current report access.
        check();
        const latest = await this.downloadRead<Week>(this.path + '/summary');
        check();
        if (latest.id !== d.id) throw Error('Review the change again.');
        if (
          latest.status !== d.status ||
          latest.report_status !== d.report_status ||
          (includeCost && !reportPriceReadable(latest))
        ) {
          this.data = latest;
          throw Error('Review the change again.');
        }
        downloadBlob(
          new Blob(
            [rows.map((row) => row.map(csvCell).join(',')).join('\r\n')],
            { type: 'text/csv;charset=utf-8' }
          ),
          'delivery-' + this.id + '.csv'
        );
        return 'Downloaded ' + (rows.length - 1) + ' items.';
      },
    });
  };
  private availableProjects(d: Week): string[] {
    return (d.rerun_projects ?? []).filter(
      (p) => !this.submitted.has('run:' + p)
    );
  }

  private rerun = async (d: Week): Promise<void> => {
    const projects = this.availableProjects(d);
    let project = projects[0];
    if (!project || this.submission?.locked) return;
    if (!this.readable || !this.can('execute_flows') || this.data !== d) return;
    const policy = this.cost
      ? await getDeliveryReportPolicy().catch(() => null)
      : null;
    if (!this.readable || !this.can('execute_flows') || this.data !== d) return;
    this.open({
      title: 'Run again',
      action: 'Run again',
      body: () =>
        html`<label
            >Project
            ${selectField('Project', project, Object.fromEntries(projects.map((p) => [p, p])), (v) => (project = v))}</label
          >
          <p>
            Start another report for ${periodLabel(d.window)}. Model calls can
            cost money.
          </p>
          ${this.cost && this.data === d ? html`<p>Last estimate · ${reportSpend(d)} ${policy && Number.isFinite(policy.effective.per_run_usd) ? ' · Limit ' + spendLabel(policy.effective.per_run_usd) : ''}</p>` : nothing}`,
      submit: async () => {
        if (
          !this.readable ||
          !this.can('execute_flows') ||
          !this.readConfirmed ||
          this.data !== d ||
          this.submission?.locked
        )
          throw Error('Report access changed.');
        if (!project || !this.availableProjects(d).includes(project))
          throw Error('Choose a connected project.');
        return this.submitChange(
          new ReportChange(this.submitted, 'execute_flows', 'run:' + project),
          () => rerunDeliveryReport(d, project)
        );
      },
    });
  };
  private issue = (
    row: Work,
    key: string,
    kind: 'open_issue' | 'reopen' | 'dismiss'
  ): void => {
    const detail = this.data;
    const permission = kind === 'open_issue' ? 'create_issues' : 'edit_issues';
    let text = kind === 'open_issue' ? (row.title ?? '') : '';
    const action =
      kind === 'open_issue'
        ? 'Open issue'
        : kind === 'reopen'
          ? 'Reopen issue'
          : 'Dismiss';
    this.open({
      title: action,
      action: 'Review change',
      body: () =>
        html` <p>${row.ref ?? this.data?.projects.join(', ')} · ${row.title}</p>
          <label
            >${kind === 'open_issue' ? 'Title' : 'Reason'}<textarea
              rows="3"
              maxlength=${kind === 'open_issue' ? 255 : 2000}
              .value=${text}
              @input=${(e: Event) => (text = (e.target as HTMLTextAreaElement).value)}
            ></textarea>
          </label>`,
      submit: () => {
        if (!text.trim())
          throw Error(
            kind === 'open_issue'
              ? 'Enter an issue title.'
              : 'Explain what you checked.'
          );
        this.open({
          title: 'Review change',
          action,
          body: () =>
            html`<p>${row.ref ?? this.data?.projects.join(', ')}</p>
              <p>
                ${kind === 'dismiss' ? 'Keep this reason on the report. The tracker stays unchanged.' : 'The title or comment and supporting evidence will be visible to everyone who can read the linked tracker.'}
              </p>
              <p>${text}</p>
              <p>${row.reason}</p>
              ${row.evidence?.map((v) => html`<p>${v}</p>`)}`,
          submit: async () => {
            if (
              !this.can(permission) ||
              this.submission?.locked ||
              this.submitted.has(key) ||
              !this.pageConfirmed ||
              !this.readConfirmed ||
              !detail ||
              this.data !== detail ||
              !detail.actions[kind] ||
              !this.list?.pager?.rows.includes(row) ||
              (kind === 'reopen' && detail.stale_reopen_requests?.[row.ref])
            )
              throw Error('Review the report again.');
            const payload: DeliveryReportAction =
              kind === 'open_issue'
                ? { kind, index: Number(row.id), title: text }
                : kind === 'reopen'
                  ? { kind, ref: row.ref, reason: text }
                  : { kind, key, reason: text };
            return this.submitChange(
              new ReportChange(
                this.submitted,
                permission,
                key,
                kind === 'dismiss'
              ),
              () => actOnDeliveryReport(this.id, payload)
            );
          },
        });
      },
    });
  };
  private details = (row: Work, key: string, proposal: boolean): unknown => {
    const d = this.data,
      decision = d?.report.proposal_actions?.[key],
      stale = d?.stale_reopen_requests?.[row.ref];
    const url = decision?.issue_url ?? row.issue_url ?? row.url;
    return html` ${url && isSafeSubjectUrl(url) ? html`<a href=${url} target="_blank" rel="noopener noreferrer">Open tracker item</a>` : nothing}
      <p>
        ${[row.project, row.area, row.author, row.merged_at ? day(row.merged_at) : '', row.draft ? 'Draft' : '', row.age_days != null ? row.age_days + ' days open' : '', row.updated_at ? 'Updated ' + day(row.updated_at) : '', row.metadata_only, row.revision].filter(Boolean).join(' · ')}
      </p>
      ${[row.summary, row.reason, ...(row.evidence ?? []), ...(row.evidence_gaps ?? [])].filter(Boolean).map((line) => html`<p>${line}</p>`)}
      ${row.purpose?.source ? html`<p>${sourceLabel(row.purpose.source)}</p>` : nothing}
      ${row.purpose?.criteria?.map((c) => html`<p>${c.text} · ${c.met === null ? 'Unverified' : c.met ? 'Met' : 'Unmet'} · ${c.evidence?.join(', ')}</p>`)}
      ${row.risk_flags?.map((r) => html`<p>${flagLabel(r.flag)} · ${r.evidence?.join(', ')} · ${r.source}</p>`)}
      <p>${(row.issues ?? row.closed_by)?.join(', ')}</p>
      ${this.cost && row.parts ? html`<p>Review ${partCost(row.parts.review)} · Other runs ${partCost(row.parts.runs)} · Sessions ${row.sessions === 'left_out' ? 'not counted' : partCost(row.parts.sessions)}</p>` : nothing}
      ${this.cost && (this.pageGranted || reportPriceReadable(row)) ? row.runs?.map((run) => html`<p><a href=${'/console/runs/' + run.id}>Run ${run.id.slice(0, 8)}</a> · ${run.status} · ${workPrice(run.cost_usd, run.unpriced)} · ${run.retries} ${run.retries === 1 ? 'retry' : 'retries'}</p>`) : nothing}
      ${stale ? html`<p>${stale} · ${day(d?.started_at)}</p>` : nothing}
      ${
        proposal &&
        d &&
        this.readConfirmed &&
        this.pageConfirmed &&
        !this.submission?.locked &&
        !this.submitted.has(key) &&
        !row.applied &&
        !row.issue_url
          ? html`<div class="actions">
              ${decision ? decisionLabel(decision) : this.section === 'follow_ups' && d.actions.open_issue && this.can('create_issues') ? html`<button @click=${() => this.issue(row, key, 'open_issue')}>Open issue</button>` : this.section === 'reopen_requests' && d.actions.reopen && !stale && this.can('edit_issues') ? html`<button @click=${() => this.issue(row, key, 'reopen')}>Reopen issue</button>` : nothing}
              ${(!decision || decision.status === 'unconfirmed') && this.can('edit_issues') && d.actions.dismiss ? html`<button @click=${() => this.issue(row, key, 'dismiss')}>Dismiss</button>` : nothing}
            </div>`
          : nothing
      }`;
  };
  private present = (row: Work): ConsoleRow => {
    const proposal = ['follow_ups', 'reopen_requests'].includes(this.section);
    const key =
      this.section === 'follow_ups'
        ? 'follow_up:' + row.id
        : 'reopen:' + row.ref;
    const decision = this.data?.report.proposal_actions?.[key];
    const verdict = verdictChip(row.purpose?.verdict);
    const state = proposal
      ? badge(
          decision
            ? decisionLabel(decision)
            : row.applied || row.issue_url
              ? 'Applied'
              : 'Open'
        )
      : row.purpose
        ? badge(verdict.label, verdict.variant)
        : badge(this.section === 'shipped' ? 'Reported' : 'Open');
    return {
      id: this.section + row.id,
      name:
        [row.ref, row.title ?? row.question].filter(Boolean).join(' · ') ||
        'Report item',
      href: row.url && isSafeSubjectUrl(row.url) ? row.url : '#' + this.section,
      facts:
        this.tab === 'Cost' && this.cost && this.data?.report.pull_request_cost
          ? [
              row.parts ? partCost(row.parts.review) : '—',
              row.parts ? partCost(row.parts.runs) : '—',
              row.sessions === 'left_out'
                ? 'Not counted'
                : row.parts
                  ? partCost(row.parts.sessions)
                  : '—',
              row.cost_usd == null ? '—' : estimated(row.cost_usd),
              row.cost_status ?? 'Unpriced',
            ]
          : [
              state,
              this.cost && this.section === 'shipped'
                ? this.pageGranted || reportPriceReadable(row)
                  ? workPrice(row.cost_usd, row.unpriced)
                  : 'Unavailable'
                : (row.project ?? row.ref ?? '—'),
            ],
      actions: this.details(row, key, proposal),
    };
  };
  render(): unknown {
    if (this.holdResults)
      return this.shell(
        'Checking report access…',
        nothing,
        this.access.notice,
        nothing
      );
    const cost = this.cost;
    const d =
      this.data &&
      visibleDeliveryReport(
        this.data,
        this.readConfirmed &&
          this.pageConfirmed &&
          !this.withheld &&
          !collectionFailed(this.data)
      );
    const tab = this.tab === 'Cost' && !cost ? 'Work' : this.tab;
    const questions = tab === 'Questions';
    const sections: WorkSection[] = questions
      ? ['open_questions', 'follow_ups', 'reopen_requests']
      : tab === 'Cost'
        ? ['shipped']
        : ['shipped', 'closed_issues', 'open_past_window'];
    const snapshot = cost ? d?.report.pull_request_cost : undefined;
    const metric = snapshot?.per_pull_request;
    const spend = d?.report.spend;
    const filters = html`${this.filters.anchor ? html`<button @click=${() => this.filter('anchor', '')}>All work</button>` : nothing}
    ${selectField(
      'Report section',
      this.section,
      Object.fromEntries(
        sections.map((s) => [
          s,
          WORK_SECTIONS[s] + ' · ' + (d?.sections[s] ?? ''),
        ])
      ),
      (v) => this.change(v as WorkSection)
    )}`;
    const total = d ? Object.values(d.sections).reduce((a, b) => a + b, 0) : 0;
    const content = html`${this.access.notice}
    ${this.submission?.notice(this.access, this.retryReport)}
    ${d?.report.reason ? html`<p role="alert">${d.report.reason}</p>` : nothing}
    ${tab === 'Cost' && metric ? html`<div class="record-panel">${metric.mean == null ? subtotal(metric, 'delivered pull requests') : estimated(metric.mean) + ' per pull request · ' + metric.counted + ' of ' + metric.of + ' delivered'}${caveats(snapshot!)}</div>` : nothing}
    ${
      d && !total
        ? html`<p class="record-panel">
            Nothing was reported for this week.
            <a href="/console/reports/delivery">Open Delivery</a>
          </p>`
        : this.table(
            this.section === 'shipped'
              ? tab === 'Cost' && snapshot
                ? 'Delivered work'
                : 'Work this week'
              : WORK_SECTIONS[this.section],
            tab === 'Cost' && snapshot
              ? [
                  'Pull request',
                  'Review',
                  'Other runs',
                  'Sessions',
                  'Total est.',
                  'State',
                ]
              : [
                  this.section === 'shipped' ? 'Pull request' : 'Item',
                  'Review state',
                  this.section === 'shipped' && cost ? 'USD est.' : 'Tracker',
                ],
            this.present,
            'Nothing was reported for this section.',
            filters,
            { section: this.section }
          )
    }
    ${
      tab === 'Cost'
        ? html`<div class="record-panel">
            <h2>Report run</h2>
            ${snapshot ? nothing : html`<a href=${spendLink()}>See these pull requests in Spend</a>`}
            <p>
              ${d && reportSpend(d)} · ${spend?.total_tokens ?? 'Unknown'}
              tokens
              ${Number.isFinite(spend?.limit_usd) ? ' · Limit ' + formatUsd(spend?.limit_usd) : ''}
            </p>
            ${spend?.skipped_for_budget?.join(', ')}
          </div>`
        : nothing
    }
    ${
      d?.report.delta && tab === 'Work'
        ? html`<section class="record-panel">
            <h2>Changes since last week</h2>
            ${Object.entries(d.report.delta.previous_report ?? {}).map(([k, v]) => html`<p>${k.replace(/_/g, ' ')} · ${String(v)}</p>`)}
            ${d.report.delta.open_questions?.map((q) => html`<p>${q.question} · ${q.status}</p>`)}
          </section>`
        : nothing
    }`;
    return this.shell(
      d
        ? 'Week of ' +
            day(d.window.from ?? d.started_at) +
            ' · ' +
            d.projects.join(', ')
        : 'Work and evidence for this week.',
      this.primary(
        'Download report',
        () => this.data && this.exportWeek(this.data),
        !this.can('view_flows') ||
          !d ||
          !total ||
          !this.readConfirmed ||
          !this.pageConfirmed
      ),
      content,
      html`<h2>Related</h2>
        <a href="/console/reports/delivery">Delivery</a>
        ${d?.report.velocity_path?.startsWith('/console/reports/delivery?tab=velocity&') ? html`<a href=${d.report.velocity_path}>Weekly velocity</a>` : nothing}
        ${cost && d?.window.from && d.window.to ? html`<a href=${'/console/spend?' + new URLSearchParams({ start_date: d.window.from, end_date: d.window.to })}>Spend this week</a>` : nothing}
        ${d ? html`<a href=${'/console/flows/' + d.flow_id}>Open flow</a>` : nothing}
        <a href=${'/console/runs/' + this.id}>Report run</a>
        ${this.submission?.runId ? html`<a href=${'/console/runs/' + encodeURIComponent(this.submission.runId)}>Open new run</a>` : nothing}
        ${
          d
            ? html`<h2>Coverage</h2>
                ${denominators(d.report.summary).map((r) => html`<div title=${r.title}>${r.label} · ${r.part} of ${r.total}</div>`)}
                ${d.closed ? html`<div>Closed issue verdicts · ${verdictCounts(d.report.summary).map((v, i) => html`${i ? ' · ' : ''}${verdictChip(v.verdict).label} ${v.count}`)}</div>` : nothing}
                ${jiraVerdictLines(d.report.jira_verdicts)}
                ${d.report.summary?.assessments_skipped_for_budget ? html`<p>Some checks were skipped for budget.</p>` : nothing}
                <details>
                  <summary>More</summary>
                  ${this.readConfirmed && !this.submission?.locked && this.can('execute_flows') && this.availableProjects(d).length ? html`<button @click=${() => this.data && this.rerun(this.data)}>Run again</button>` : nothing}
                  ${
                    cost && this.can('view_projects') && d.report.reviewer_week
                      ? html`<button @click=${() => this.reviewDownload(d)}>
                          Download reviewer assessment
                        </button>`
                      : nothing
                  }
                </details>`
            : nothing
        }`,
      ['Work', ...(cost ? ['Cost'] : []), 'Questions'],
      tab,
      (tab) => {
        this.tab = tab;
        this.change(
          tab === 'Questions'
            ? ((
                [
                  'open_questions',
                  'follow_ups',
                  'reopen_requests',
                ] as WorkSection[]
              ).find((k) => d?.sections[k]) ?? 'open_questions')
            : 'shipped'
        );
      },
      d && !total
        ? nothing
        : facts({
            'Pull requests': d?.shipped,
            ...(metric
              ? {
                  'Cost per pull request': html`${metric.mean == null ? subtotal(metric, 'delivered pull requests') : estimated(metric.mean)}
                    <small>${metric.counted} of ${metric.of} delivered</small>`,
                }
              : {}),
            'Closed issues': d?.closed,
            'Questions and proposals': d
              ? d.sections.open_questions +
                d.sections.follow_ups +
                d.sections.reopen_requests
              : '',
            ...(!d ||
            collectionFailed(d) ||
            !this.readConfirmed ||
            !this.pageConfirmed
              ? {}
              : { 'Report run': reportSpend(d) }),
          })
    );
  }
}
