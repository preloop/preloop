import {
  mountReports,
  reportStyles,
  ReportsPage,
  day,
  selectField,
  facts,
} from './reports-page';
import { badge, recordRead } from './record-list';
import type { ConsoleSession } from '../../console-session';
import { consoleHref } from '../../console-route-aliases';
import { LitElement, html, css, unsafeCSS, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  actOnDeliveryReport,
  DeliveryReportActionError,
  getDeliveryReport,
  getReviewerWeek,
  type ClosedIssue,
  type DeliveryReportAction,
  type Criterion,
  type DeliveryReportDetail,
  type FollowUp,
  type ProposalDecision,
  type ReopenRequest,
  type ShippedChange,
} from '../../delivery-reports-api';
import { PermissionError } from '../../permissions';
import { fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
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
import { ClassicReportAccess, projectReport } from './delivery-report-access';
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

/** The decision's label in place of the buttons once a proposal is decided. */
export function decisionLabel(decision: ProposalDecision): string {
  if (decision.status === 'dismissed')
    return decision.reason ? `Dismissed: ${decision.reason}` : 'Dismissed';
  if (decision.status === 'pending') return 'In progress';
  if (decision.status === 'unconfirmed')
    return 'Not confirmed by the tracker: check it, then dismiss';
  return decision.kind === 'reopen' ? 'Reopened' : 'Issue opened';
}

type Outcome =
  | { status: 'confirmed'; execution?: string }
  | { status: 'refused'; message: string }
  | { status: 'uncertain' };

interface Submission {
  key: string;
  permission: string;
  outcome?: Outcome;
  withdrawn?: boolean;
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
        gap: 8px 28px;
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
  /** Hold the write lock until a subsequent report read succeeds. */
  @state() private submitting?: Submission;
  private readonly outcomes = new Map<string, Submission>();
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
    if (this.reports && this.reports.address !== location.href) {
      const session = this.reports.session;
      this.reports.disconnect();
      this.reports = new ReportWeek(this, session, this.reportId);
      this.requestUpdate();
    }
  }

  private access?: ClassicReportAccess;
  private loadedId?: string;

  onAfterEnter(): void {
    if (this.isConnected && this.loadedId !== this.reportId) void this.load();
  }

  private access?: ClassicReportAccess;
  private loadedId?: string;

  onAfterEnter(): void {
    if (this.isConnected && this.loadedId !== this.reportId) void this.load();
  }

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('hashchange', this.scrollToAnchor);
    this.access = new ClassicReportAccess(
      this,
      () => this.withhold(),
      (error) => {
        this.clearReport();
        this.permissionError = error;
      },
      () => this.checkActionPermissions()
    );
    void this.load();
  }

  disconnectedCallback(): void {
    this.access?.disconnect();
    this.access = undefined;
    this.clearReport();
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
    if (this.detail) this.detail = projectReport(this.detail, false);
    this.assessmentError = '';
  }

  private clearReport(): void {
    this.detail = null;
    this.expanded = new Set();
    this.dismissReason = '';
    this.dismissKey = null;
    this.submitting = undefined;
    this.outcomes.clear();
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
        this.detail = projectReport(detail, priced);
        this.reconcileSubmission(this.detail);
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
          if (this.submitting?.outcome)
            this.error = 'Could not refresh the report.';
          return;
        }
        if (
          !(error instanceof PermissionError) &&
          this.detail &&
          (this.submitting?.outcome || this.outcomes.size)
        ) {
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
      !this.error &&
      !!this.detail &&
      !this.detail.cost_withheld &&
      !!this.access?.can('view_cost') &&
      this.access.can('view_projects') &&
      this.access.can('view_flows')
    );
  }

  @state() private downloadingAssessment = false;
  @state() private assessmentError = '';

  private async downloadReviewerWeek(): Promise<void> {
    const ref = this.detail?.report.reviewer_week;
    const access = this.access;
    if (!access || !ref || !this.mayDownload || this.downloadingAssessment)
      return;
    const current = access.checkpoint();
    this.downloadingAssessment = true;
    this.assessmentError = '';
    try {
      const report = await getReviewerWeek(ref);
      if (!current() || !this.mayDownload) return;
      downloadBlob(
        new Blob([JSON.stringify(report, null, 2)], {
          type: 'application/json',
        }),
        `reviewer-week-${ref.as_of.slice(0, 10)}.json`
      );
    } catch (error) {
      if (!current() || !this.mayDownload) return;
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

  private get rerunKey(): string {
    return `rerun:${this.rerunProject}`;
  }

  private locked(key: string): boolean {
    const result = this.outcomes.get(key)?.outcome;
    return (
      this.loading ||
      !!this.error ||
      !!this.submitting ||
      (!!result && result.status !== 'refused')
    );
  }

  /** A later grant cannot release an old execution link or error message. */
  private checkActionPermissions(): void {
    for (const action of [this.submitting, ...this.outcomes.values()]) {
      if (!action || this.access?.can(action.permission)) continue;
      action.withdrawn = true;
      if (action.outcome) action.outcome = { status: 'uncertain' };
    }
  }

  private reconcileSubmission(detail: DeliveryReportDetail): void {
    const pending = this.submitting;
    if (pending?.outcome) {
      this.submitting = undefined;
      this.outcomes.set(pending.key, pending);
    }
    // A fresh decision supersedes even a lost POST response. In particular,
    // a pending or unconfirmed tracker operation can still be dismissed.
    const decisions = detail.report.proposal_actions ?? {};
    if (this.dismissKey) {
      const decision = decisions[this.dismissKey];
      if (
        decision?.status === 'applied' ||
        decision?.status === 'dismissed' ||
        this.outcomes.get(this.dismissKey)?.outcome?.status === 'confirmed'
      ) {
        this.dismissKey = null;
        this.dismissReason = '';
      }
    }
    for (const key of this.outcomes.keys()) {
      if (decisions[key]) this.outcomes.delete(key);
    }
  }

  /** Only the GET goes through renewed verification. The POST runs once. */
  private async submit(
    key: string,
    permission: string,
    send: () => Promise<Outcome>
  ): Promise<void> {
    const id = this.reportId;
    if (
      this.detail?.id !== id ||
      this.locked(key) ||
      !this.access?.can('view_flows') ||
      !this.access.can(permission)
    )
      return;
    const pending: Submission = { key, permission };
    this.submitting = pending;
    this.outcomes.delete(key);
    try {
      pending.outcome = await send();
    } catch (error) {
      pending.outcome =
        error instanceof DeliveryReportActionError &&
        error.code &&
        error.code !== 'tracker_error'
          ? { status: 'refused', message: error.message }
          : { status: 'uncertain' };
    }
    // Removal, access loss or a different routed report retires this write.
    if (this.submitting !== pending || this.reportId !== id) return;
    if (pending.withdrawn) pending.outcome = { status: 'uncertain' };
    await this.load();
  }

  private async rerun(): Promise<void> {
    const detail = this.detail;
    const project = this.rerunProject;
    if (!project || !detail?.rerun_projects?.includes(project)) return;
    await this.submit(this.rerunKey, 'execute_flows', async () => {
      // The shared manual trigger retries a POST on 401. This report must
      // never start a second execution while reconciling the first.
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/flows/${encodeURIComponent(detail.flow_id)}/trigger`,
        {
          method: 'POST',
          retryAuth: false,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            delivery_report_project: project,
            payload: { window: detail.window },
          }),
        }
      );
      if (!response.ok) {
        return response.status >= 500
          ? { status: 'uncertain' }
          : { status: 'refused', message: 'Could not start the report.' };
      }
      const execution = (await response.json()).id;
      return typeof execution === 'string' && execution
        ? { status: 'confirmed', execution }
        : { status: 'uncertain' };
    });
  }

  private async act(key: string, action: DeliveryReportAction): Promise<void> {
    if (!this.detail?.actions[action.kind]) return;
    const decision = this.detail.report.proposal_actions?.[key];
    if (
      decision &&
      (action.kind !== 'dismiss' ||
        (decision.status !== 'pending' && decision.status !== 'unconfirmed'))
    )
      return;
    const permission =
      action.kind === 'open_issue' ? 'create_issues' : 'edit_issues';
    await this.submit(key, permission, async () => {
      await actOnDeliveryReport(this.reportId, action);
      return { status: 'confirmed' };
    });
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
    key: string,
    label: string,
    enabled: boolean,
    variant = 'default',
    onClick?: () => void,
    disabledTitle = ACTIONS_UNAVAILABLE
  ) {
    return html`<sl-button
      size="small"
      variant=${variant}
      ?disabled=${!enabled || this.locked(key)}
      title=${enabled ? label : disabledTitle}
      data-testid="action-${label.toLowerCase().replace(/\s+/g, '-')}"
      @click=${() => onClick?.()}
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
    const dismiss = detail.actions.dismiss && !!this.access?.can('edit_issues');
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
            ? this.actionButton(key, 'Dismiss', dismiss, 'default', () => {
                this.dismissKey = key;
                this.dismissReason = '';
              })
            : nothing
        }
      </span>`;
    }
    return html`<span class="proposal-actions">
      ${this.actionButton(
        key,
        primary.label,
        primary.enabled,
        'primary',
        primary.run,
        primary.title
      )}
      ${this.actionButton(key, 'Dismiss', dismiss, 'default', () => {
        this.dismissKey = key;
        this.dismissReason = '';
      })}
    </span>`;
  }

  private outcomeFor(key: string): Outcome | undefined {
    const result = this.outcomes.get(key);
    return result && this.access?.can(result.permission)
      ? result.outcome
      : undefined;
  }

  private retryButton() {
    return html`<sl-button
      size="small"
      data-testid="retry-report"
      @click=${() => void this.load()}
      >Refresh report</sl-button
    >`;
  }

  private refreshError() {
    if (this.access?.needsRetry)
      return html`<div class="notice" role="alert">
        Could not verify report access. ${this.retryButton()}
      </div>`;
    if (!this.error) return nothing;
    const pending = this.submitting;
    const outcome =
      pending && this.access?.can(pending.permission)
        ? pending.outcome
        : undefined;
    return html`<div class="notice" role="alert">
      ${
        outcome?.status === 'confirmed'
          ? 'Action completed.'
          : outcome?.status === 'uncertain'
            ? 'Could not confirm the action.'
            : outcome?.message
      }
      ${this.error} ${this.reportId ? this.retryButton() : nothing}
    </div>`;
  }

  /** The inline Dismiss form and any refusal for one proposal. */
  private proposalFooter(key: string) {
    const result = this.outcomeFor(key);
    const error = result
      ? html`<div class="meta" role="alert" data-testid="action-error">
          ${
            result.status === 'refused'
              ? result.message
              : html`
                  ${result.status === 'confirmed' ? 'Action completed.' : 'Could not confirm the action.'}
                  ${this.retryButton()}
                `
          }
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
          ?disabled=${!this.dismissReason.trim() || this.locked(key) || !this.detail?.actions.dismiss || !this.access?.can('edit_issues')}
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
      ${
        open
          ? html`<div class="detail" id="detail-${key}">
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
          : nothing
      }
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
      ${
        open
          ? html`<div class="detail" id="detail-${key}">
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
          : nothing
      }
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
    if (this.reports) return this.reports.render();
    if (this.permissionError) {
      return html`<view-header
          headerText="Delivery report"
          width="wide"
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
      this.detail &&
      (this.loading || this.error || !this.access?.can('view_cost'))
        ? projectReport(this.detail, false)
        : this.detail;
    if (!detail) {
      return html`<div class="column-layout wide">
        <a class="back" href=${consoleHref('/console/delivery-reports')}
          ><sl-icon name="arrow-left"></sl-icon>All delivery reports</a
        >
        ${
          this.error || this.access?.needsRetry
            ? this.refreshError()
            : html`<div class="empty" role="status">Loading…</div>`
        }
      </div>`;
    }
    const rerun = this.outcomeFor(this.rerunKey);
    const rerunning =
      !this.error &&
      !this.access?.needsRetry &&
      this.submitting?.key === this.rerunKey;
    const projects = detail.projects.join(', ');
    const title = `Delivery report · ${periodLabel(detail.window)}${projects ? ` · ${projects}` : ''}`;
    const failed = collectionFailed(detail);
    return html`
      <view-header headerText=${title} width="wide">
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
                    ?disabled=${rerunning}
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
                    ?loading=${rerunning}
                    ?disabled=${!this.rerunProject || this.locked(this.rerunKey)}
                    @click=${() => void this.rerun()}
                    >Re-run project</sl-button
                  >
                `
              : nothing
          }
          ${
            rerun?.status === 'confirmed' && rerun.execution
              ? html`<a
                  data-testid="rerun-execution"
                  href=${consoleHref(`/console/flows/executions/${encodeURIComponent(rerun.execution)}`)}
                  >Open new execution</a
                >`
              : nothing
          }
          ${
            rerun?.status === 'refused'
              ? html`<span role="alert">${rerun.message}</span>`
              : rerun?.status === 'uncertain'
                ? html`<span role="alert"
                    >Could not confirm the run. Check the flow’s
                    executions.</span
                  >`
                : nothing
          }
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
          ${this.refreshError()}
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
interface Work extends ShippedChange {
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
    status: string;
    cost_usd?: number;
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

class ReportWeek extends ReportsPage<Work, Week> {
  readonly address = location.href;
  private tab = 'Work';
  private section: WorkSection = 'shipped';
  private path: string;
  private runId = '';
  constructor(
    host: LitElement,
    session: ConsoleSession,
    private id: string
  ) {
    super(host, session, 'Delivery report');
    this.path = '/delivery-reports/' + encodeURIComponent(id);
    const anchor = location.hash.slice(1).replace(/-/g, '_');
    if (anchor === 'spend' && this.can('view_cost')) this.tab = 'Cost';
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
  private exportWeek = (d: Week): void => {
    const header = [
      'Section',
      'Reference',
      'Title or question',
      'Review state',
      'Source',
      ...(this.can('view_cost') ? ['USD est.', 'Unpriced runs'] : []),
    ];
    this.open({
      title: 'Download report',
      action: 'Download CSV',
      body: () =>
        html`<p>
            Save the visible week (${periodLabel(d.window)}) to this device.
          </p>
          <p>${header.join(' · ')}</p>`,
      submit: async () => {
        const rows: unknown[][] = [header];
        for (const [section, total] of Object.entries(d.sections)) {
          for (let cursor = 0; cursor < total; cursor += 50) {
            const result = await recordRead<{ items: Work[] }>(
              this.path + '/work/page?cursor=' + cursor,
              undefined,
              { section }
            );
            if (!this.active) return;
            if (result.items.length !== Math.min(total - cursor, 50))
              throw Error('Review the change again.');
            for (const row of result.items)
              rows.push([
                WORK_SECTIONS[section as WorkSection],
                row.ref,
                row.title ?? row.question,
                row.purpose?.verdict,
                row.url,
                ...(header.length > 5 ? [row.cost_usd, row.unpriced] : []),
              ]);
          }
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
  private rerun = async (d: Week): Promise<void> => {
    let project = d.rerun_projects?.[0] ?? '';
    const policy = this.can('view_cost')
      ? await getDeliveryReportPolicy().catch(() => null)
      : null;
    this.open({
      title: 'Run again',
      action: 'Run again',
      body: () =>
        html`<label
            >Project
            ${selectField('Project', project, Object.fromEntries((d.rerun_projects ?? []).map((p) => [p, p])), (v) => (project = v))}</label
          >
          <p>
            Start another report for ${periodLabel(d.window)}. Model calls can
            cost money.
          </p>
          ${this.can('view_cost') ? html`<p>Last estimate · ${spendLabel(d.cost_usd)} ${policy ? ' · Limit ' + spendLabel(policy.effective.per_run_usd) : ''}</p>` : nothing}`,
      submit: async () => {
        if (!project) throw Error('Choose a connected project.');
        const execution = await triggerFlowExecution(d.flow_id, {
          delivery_report_project: project,
          payload: { window: d.window },
        });
        this.runId = execution.id;
        this.invalidate();
        return 'Report run started. Open the new run to check progress.';
      },
    });
  };
  private issue = (
    row: Work,
    key: string,
    kind: 'open_issue' | 'reopen' | 'dismiss'
  ): void => {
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
            const payload: DeliveryReportAction =
              kind === 'open_issue'
                ? { kind, index: Number(row.id), title: text }
                : kind === 'reopen'
                  ? { kind, ref: row.ref, reason: text }
                  : { kind, key, reason: text };
            try {
              const response = await actOnDeliveryReport(this.id, payload);
              if (response.key !== key)
                throw Error('Could not verify yet. Check again.');
              return decisionLabel(response.decision);
            } catch (error) {
              if (
                error instanceof DeliveryReportActionError &&
                error.code === 'stale'
              )
                throw Error('This issue changed. Review it again.');
              throw error;
            } finally {
              this.invalidate();
              await this.read(this.path + '/summary');
            }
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
      ${this.can('view_cost') ? row.runs?.map((run) => html`<p><a href=${'/console/runs/' + run.id}>Run ${run.id.slice(0, 8)}</a> · ${run.status} · ${run.unpriced ? 'Missing prices' : spendLabel(run.cost_usd)} · ${run.retries} retries</p>`) : nothing}
      ${stale ? html`<p>${stale} · ${day(d?.started_at)}</p>` : nothing}
      ${
        proposal && d && !row.applied && !row.issue_url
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
      facts: [
        state,
        this.can('view_cost') && this.section === 'shipped'
          ? row.unpriced
            ? 'Missing prices'
            : spendLabel(row.cost_usd)
          : (row.project ?? row.ref ?? '—'),
      ],
      actions: this.details(row, key, proposal),
    };
  };
  render(): unknown {
    const d = this.data;
    const questions = this.tab === 'Questions',
      cost = this.can('view_cost');
    const sections: WorkSection[] = questions
      ? ['open_questions', 'follow_ups', 'reopen_requests']
      : this.tab === 'Cost'
        ? ['shipped']
        : ['shipped', 'closed_issues', 'open_past_window'];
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
    const content = html`${d?.report.reason ? html`<p role="alert">${d.report.reason}</p>` : nothing}
    ${
      this.tab === 'Cost'
        ? html`<div class="record-panel">
            <h2>Report run</h2>
            <p>
              ${spendLabel(spend?.cost_usd)} ·
              ${spend?.total_tokens ?? 'Unknown'} tokens · Limit
              ${spendLabel(spend?.limit_usd)}
            </p>
            ${spend?.skipped_for_budget?.join(', ')}
          </div>`
        : nothing
    }
    ${
      d && !total
        ? html`<p class="record-panel">
            Nothing was reported for this week.
            <a href="/console/reports/delivery">Open Delivery</a>
          </p>`
        : this.table(
            this.section === 'shipped'
              ? 'Work this week'
              : WORK_SECTIONS[this.section],
            [
              this.section === 'shipped' ? 'Pull request' : 'Item',
              'Review state',
              this.section === 'shipped' && cost ? 'USD est.' : 'Tracker',
            ],
            this.present,
            'Nothing was reported for this section.',
            filters
          )
    }
    ${
      d?.report.delta && this.tab === 'Work'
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
        () => d && this.exportWeek(d),
        !d || !total
      ),
      content,
      html`<h2>Related</h2>
        <a href="/console/reports/delivery">Delivery</a>
        ${cost && d ? html`<a href=${'/console/spend?' + new URLSearchParams({ start_date: d.window.from?.slice(0, 10) ?? '', end_date: d.window.to?.slice(0, 10) ?? '' })}>Spend this week</a>` : nothing}
        ${d ? html`<a href=${'/console/flows/' + d.flow_id}>Open flow</a>` : nothing}
        <a href=${'/console/runs/' + this.id}>Report run</a>
        ${this.runId ? html`<a href=${'/console/runs/' + this.runId}>Open new run</a>` : nothing}
        ${
          d
            ? html`<h2>Coverage</h2>
                ${denominators(d.report.summary).map((r) => html`<div title=${r.title}>${r.label} · ${r.part} of ${r.total}</div>`)}
                ${d.closed ? html`<div>Closed issue verdicts · ${verdictCounts(d.report.summary).map((v, i) => html`${i ? ' · ' : ''}${verdictChip(v.verdict).label} ${v.count}`)}</div>` : nothing}
                ${d.report.summary?.assessments_skipped_for_budget ? html`<p>Some checks were skipped for budget.</p>` : nothing}
                <details>
                  <summary>More</summary>
                  ${this.can('execute_flows') && d.rerun_projects?.length ? html`<button @click=${() => this.rerun(d)}>Run again</button>` : nothing}
                  ${
                    cost && d.report.reviewer_week
                      ? html`<button
                          @click=${() =>
                            this.open({
                              title: 'Reviewer assessment',
                              action: 'Download JSON',
                              body: () =>
                                html`Save this reviewer week to your device.`,
                              submit: async () => {
                                const result = await getReviewerWeek(
                                  d.report.reviewer_week!
                                );
                                downloadBlob(
                                  new Blob([JSON.stringify(result)], {
                                    type: 'application/json',
                                  }),
                                  'reviewer-week.json'
                                );
                                return 'Reviewer assessment downloaded.';
                              },
                            })}
                        >
                          Download reviewer assessment
                        </button>`
                      : nothing
                  }
                </details>`
            : nothing
        }`,
      ['Work', ...(cost ? ['Cost'] : []), 'Questions'],
      this.tab,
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
            'Closed issues': d?.closed,
            'Questions and proposals': d
              ? d.sections.open_questions +
                d.sections.follow_ups +
                d.sections.reopen_requests
              : '',
            ...(cost ? { 'Report run': d ? spendLabel(d.cost_usd) : ' ' } : {}),
          })
    );
  }
}
