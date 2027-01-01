import { notificationReceipts } from './notification-receipts';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { consoleHref } from '../console-route-aliases';
import { fetchWithAuth } from '../api';
import {
  pendingPolicyProposals,
  policyProposalsEndpoint as endpoint,
  type PolicyProposal,
} from '../policy-proposals-api';
import {
  invalidateInboxPolicies,
  refreshInboxPolicies,
} from '../console-inbox-item';
import { policyPreview } from '../console-inbox-policy';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { type ConsoleReadCache, SectionRefused } from '../console-read-cache';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';
import {
  readAttentionSummary,
  updatePolicyReviewCount,
} from '../utils/attention-summary';
import {
  formatFutureRelativeTime,
  formatRelativeTime,
  parseUtc,
} from '../utils/date';
import {
  branchText,
  replayText,
  copyId,
  people,
  proposalPrefix,
  receipt,
  riskLabel,
  ruleCount,
  scope,
  sentence,
} from './rule-proposal-summary';
import { confirmDialog } from './confirm-dialog';
import consoleStyles from '../styles/console-styles.css?inline';

type Submission = Pick<
  PolicyProposal,
  | 'kind'
  | 'id'
  | 'expires_at'
  | 'status'
  | 'summary'
  | 'reviewer_notified'
  | 'can_withdraw'
  | 'rule_changed'
  | 'rule_unavailable'
  | 'reopen_rule'
  | 'can_resubmit'
  | 'resubmitted_as'
  | 'reason'
  | 'effect'
> & { targets: string[]; submitted_at: string };
type Proposal = PolicyProposal | Submission;
function ownReview(row: Proposal): boolean {
  return 'own_proposal' in row && !!row.own_proposal;
}
type Decision = 'apply' | 'decline' | 'withdraw' | 'resubmit';

const missingRule =
  'The original rule is no longer available. Check the current rules and propose a new rule if needed.';
const unavailable = 'This rule proposal is unavailable.';
const denied =
  'You cannot review rule changes here. An account admin can check your access.';

/** The route grants access to the page. A separate grant opens reviews. */
export function policyReviews(
  cache: ConsoleReadCache,
  focusId: string | null,
  allowed: boolean | 'mine',
  onApplied?: () => void,
  query = '',
  onMatches?: (event: CustomEvent<ProposalMatches>) => void
): unknown {
  if (!allowed)
    return focusId === null ? nothing : html`<p role="status">${denied}</p>`;
  return keyed(
    cache,
    keyed(
      JSON.stringify([allowed, focusId, proposalPrefix(query)]),
      html`<policy-proposals
        .mine=${allowed === 'mine'}
        scoped
        .cache=${cache}
        .focusId=${focusId}
        .prefix=${proposalPrefix(query)}
        @proposal-matches=${onMatches ?? nothing}
        @policy-applied=${onApplied ?? nothing}
      ></policy-proposals>`
    )
  );
}

export interface ProposalMatches {
  prefix: string;
  count: number;
  more: boolean;
}

/** Policy reviews never participate in tool-call bulk actions. */
function comparison(before: string, after: string): string {
  if (before === 'Allowed by default' && after.startsWith('Ask '))
    return 'Currently allowed by default → will ask ' + after.slice(4);
  return before + ' → ' + after;
}

@customElement('policy-proposals')
export class PolicyProposals extends LitElement {
  /** The attention inbox supplies one review and owns its refresh cycle. */
  @property({ attribute: false }) proposal?: Proposal;
  @property({ type: Boolean }) expanded = false;
  @property({ type: Boolean }) mine = false;
  @property() prefix = '';
  @state() private result?: Proposal;
  @state() private conflict?: Proposal;
  @state() private problem = '';
  @state() private problemId = '';
  @state() private comparing = '';
  @state() private searches: Record<string, string> = {};
  @property({ attribute: false }) cache?: ConsoleReadCache;
  @property({ attribute: false }) focusId = new URLSearchParams(
    location.search
  ).get('proposal');
  @state() private rows: Proposal[] = [];
  @state() private busy?: Proposal;
  @state() private loading = false;
  /** This scope's answer is already known from an earlier visit. */
  @state() private known = false;
  @state() private retry = false;
  @state() private error = '';
  @state() private more = false;
  private confirming?: {
    row: Proposal;
    action: Decision;
    trigger: HTMLElement;
    controller: AbortController;
  };
  private expiryTimer?: number;
  private now = 0;
  private lifetime!: AbortController;
  private identity: string | null = null;
  private bellRefresh = 0;
  private unsubscribe?: () => void;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        font-size: var(--console-text-body);
      }
      :host(:not([visible])) {
        display: none;
      }
      sl-card {
        display: block;
        width: 100%;
        overflow-wrap: anywhere;
      }
      sl-skeleton {
        max-width: 24rem;
        margin-block: var(--sl-spacing-small);
      }
      sl-skeleton + sl-skeleton {
        max-width: 16rem;
      }
      summary {
        cursor: pointer;
        padding: 12px 0;
        overflow-wrap: anywhere;
      }
      summary strong {
        margin-right: 12px;
        font-size: var(--console-text-card-title);
      }
      .branch,
      .replay,
      .headline,
      code {
        overflow-wrap: anywhere;
        min-width: 0;
      }
      .branch,
      .replay {
        padding-block: 0.75rem;
        border-top: 1px solid var(--console-hairline);
      }
      .branch p,
      .replay p {
        margin: 0.35rem 0;
      }
      .branch code {
        white-space: pre-wrap;
      }
      details + details,
      .diff {
        border-top: 1px solid var(--console-hairline);
      }
      .diff {
        padding: 16px 0;
        overflow-wrap: anywhere;
      }
      .columns {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 16px;
        margin-top: 12px;
      }
      pre {
        margin: 8px 0 0;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        unicode-bidi: plaintext;
      }
      .meta,
      .columns {
        font-size: var(--console-text-meta);
      }
      .meta {
        color: var(--console-meta-color);
        margin: 8px 0;
        overflow-wrap: anywhere;
      }
      sl-card::part(base) {
        overflow: visible;
      }
      sl-card::part(body) {
        min-width: 0;
      }
      details {
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .headline,
      .actions {
        position: sticky;
        z-index: 1;
        background: var(--console-surface, var(--sl-panel-background-color));
        padding: 12px 0;
      }
      .headline {
        top: 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      .actions {
        bottom: 0;
        border-top: 1px solid var(--console-hairline);
      }
      .actions sl-button {
        max-width: 100%;
      }
      .actions sl-button::part(label) {
        white-space: normal;
        line-height: 1.4;
        overflow-wrap: anywhere;
      }
      .actions sl-button::part(base) {
        align-items: center;
        height: auto;
      }
      .copy-id,
      a {
        color: var(--sl-color-primary-600);
      }
      .copy-id {
        font: inherit;
        border: 0;
        background: none;
        cursor: pointer;
        padding: 6px;
      }
      .comparison,
      .receipt {
        padding: 12px 0;
      }
      .comparison strong {
        display: block;
        margin-bottom: 6px;
      }
      .tools {
        margin: 0;
        padding: 0;
        list-style: none;
      }
      .tools li {
        border-top: 1px solid var(--console-hairline);
        padding: 9px 0;
      }
      input[type='search'] {
        box-sizing: border-box;
        font: inherit;
        color: inherit;
        width: 100%;
        padding: 10px;
        background: var(--sl-input-background-color);
        border: 1px solid var(--sl-input-border-color);
        border-radius: 6px;
      }
      .actions [role='alert'] {
        flex: 1 0 100%;
        color: var(--sl-color-warning-700);
      }
      .receipt {
        padding: 18px;
        border-left: 3px solid var(--sl-color-success-600);
        background: var(--console-surface, var(--sl-panel-background-color));
        border-radius: var(--sl-border-radius-medium);
        overflow-wrap: anywhere;
      }
      .actions {
        display: flex;
        gap: 8px;
        margin-top: 16px;
        flex-wrap: wrap;
      }
      :host(.attention-row) .counts,
      :host([scoped]) .counts {
        display: inline-block;
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host(.attention-row) sl-button::part(base),
        :host([scoped]) sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
      @media (max-width: 640px) {
        .columns {
          grid-template-columns: minmax(0, 1fr);
        }
      }
    `,
  ];

  private recheck = (): void => {
    this.requestUpdate();
  };

  protected willUpdate(): void {
    window.clearTimeout(this.expiryTimer);
    if (!this.current(this.lifetime.signal)) return;

    // Use one instant for the rendered choices and the next wake-up. Timers
    // can be delayed in background tabs or capped for distant deadlines.
    this.now = Date.now();
    const rows = this.proposal ? [this.conflict ?? this.proposal] : this.rows;
    let next = Infinity;
    for (const row of rows) {
      const deadline = this.activeDeadline(row, this.now);
      if (deadline !== undefined) next = Math.min(next, deadline);
    }
    if (next !== Infinity)
      this.expiryTimer = window.setTimeout(
        this.recheck,
        Math.min(next - this.now, 0x7fffffff)
      );

    const question = this.confirming;
    let trigger = this.shadowRoot?.activeElement;
    if (
      question &&
      (!rows.includes(question.row) ||
        (question.action !== 'resubmit' &&
          this.activeDeadline(question.row, this.now) === undefined))
    ) {
      trigger = question.trigger;
      question.controller.abort();
    }
    const details = trigger?.closest('.actions')?.closest('details');
    if (details) this.restoreSummaryFocus(details);
  }

  private restoreSummaryFocus(details: HTMLDetailsElement): void {
    void this.updateComplete.then(() => {
      if (details.isConnected && !details.querySelector('.actions'))
        details.querySelector('summary')?.focus({ preventScroll: true });
    });
  }

  protected updated(): void {
    if (
      this.prefix &&
      this.focusId === null &&
      !this.loading &&
      this.isConnected
    ) {
      this.dispatchEvent(
        new CustomEvent<ProposalMatches>('proposal-matches', {
          detail: {
            prefix: this.prefix,
            count: this.rows.length,
            more: this.more,
          },
        })
      );
    }
    this.toggleAttribute(
      'visible',
      Boolean(
        (this.proposal && !this.lifetime.signal.aborted) ||
        this.result ||
        this.error ||
        this.rows.length ||
        (this.cache && this.loading && !this.known)
      )
    );
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.lifetime = new AbortController();
    this.identity = getConsoleReaderIdentity();
    const scope = this.cache ?? currentConsoleSession()?.cache;
    this.unsubscribe = scope?.onDispose(() => this.reset());
    const { signal } = this.lifetime;
    document.addEventListener('visibilitychange', this.recheck, { signal });
    window.addEventListener('focus', this.recheck, { signal });
    window.addEventListener('pageshow', this.recheck, { signal });
    if (!this.proposal) void this.load();
  }

  disconnectedCallback(): void {
    this.unsubscribe?.();
    this.reset();
    super.disconnectedCallback();
  }

  private reset(): void {
    this.lifetime.abort();
    window.clearTimeout(this.expiryTimer);
    this.confirming?.controller.abort();
    this.confirming = undefined;
    this.busy = undefined;
    this.rows = [];
    this.conflict = this.result = undefined;
    this.problem = this.problemId = this.comparing = '';
    this.searches = {};
    this.error = '';
    this.loading = this.retry = this.more = this.known = false;
    this.requestUpdate();
  }

  private current(signal: AbortSignal): boolean {
    if (signal.aborted || !this.isConnected) return false;
    const session = currentConsoleSession();
    if (
      !this.identity ||
      this.identity !== getConsoleReaderIdentity() ||
      (this.cache && this.cache !== session?.cache) ||
      (session &&
        !hasPermission(
          session.permissions,
          this.mine ? 'view_policies' : 'manage_policies'
        ))
    ) {
      this.reset();
      return false;
    }
    return true;
  }

  private get reviewNext(): boolean {
    return (
      !this.mine &&
      this.focusId === null &&
      new URLSearchParams(location.search).get('review') === 'next'
    );
  }

  private async read(offset: number, signal: AbortSignal): Promise<Proposal[]> {
    const id = this.focusId;
    if (id !== null && !id.trim()) return [];
    const query =
      id === null
        ? 'offset=' +
          offset +
          (this.reviewNext ? '&decidable=true' : '') +
          (this.prefix ? '&prefix=' + this.prefix : '')
        : 'proposal=' + encodeURIComponent(id);
    const resource = this.mine ? endpoint + '/mine' : endpoint;
    const response = await fetchWithAuth(resource + '?' + query, {
      signal,
      isCurrent: () => this.current(signal),
    });
    if (response.status === 403 || response.status === 401)
      throw new SectionRefused();
    if (id !== null && [404, 422].includes(response.status)) return [];
    if (!response.ok) throw new Error();
    const page: Proposal[] = await response.json();
    if (!Array.isArray(page)) {
      if (!this.cache) return [];
      throw new Error();
    }
    return page.filter(
      (row) =>
        row.kind === 'policy_change' &&
        (!this.reviewNext || !ownReview(row)) &&
        (!this.mine || ('targets' in row && Array.isArray(row.targets))) &&
        (id !== null
          ? row.id === id
          : row.id.replace(/-/g, '').toLowerCase().startsWith(this.prefix))
    );
  }

  private async load(append = false): Promise<void> {
    const { signal } = this.lifetime;
    if (!this.current(signal) || this.loading || this.busy) return;
    this.loading = true;
    this.error = '';
    this.retry = false;
    let savedAt: number | undefined;
    try {
      // Only the first page (or the exact link) is reusable. Later offsets
      // depend on which pending decisions have since left this queue.
      const read =
        this.cache && !append
          ? this.cache.read(
              {
                resource: endpoint,
                filters: this.mine
                  ? {
                      mine: true,
                      proposal: this.focusId ?? '',
                      prefix: this.prefix,
                    }
                  : this.focusId === null
                    ? this.reviewNext
                      ? { decidable: true, prefix: this.prefix }
                      : this.prefix
                        ? { prefix: this.prefix }
                        : {}
                    : { proposal: this.focusId },
              },
              (request) => this.read(0, request),
              signal
            )
          : undefined;
      if (read?.hit) {
        // A repeat visit that had none leaves no room for a skeleton.
        this.known = true;
        this.rows = read.hit.value;
        savedAt = read.hit.savedAt;
      }
      const page = await (read?.refresh ??
        this.read(append ? this.rows.length : 0, signal));
      if (!this.current(signal)) return;
      this.rows = append ? [...this.rows, ...page] : page;
      this.more = this.focusId === null && page.length === 50;
      if (this.focusId !== null && !page.length) this.error = unavailable;
      if (
        !append &&
        this.focusId === null &&
        !page.length &&
        new URLSearchParams(location.search).get('review') === 'next'
      )
        this.error = 'No more rule proposals to review.';
      if (this.prefix && !this.rows.length)
        this.error = 'No rule proposals match this ID.';
    } catch (error) {
      if (!this.current(signal)) return;
      if (error instanceof SectionRefused) {
        if (this.cache) invalidateInboxPolicies(this.cache);
        this.rows = [];
        this.more = false;
        if (this.cache && (this.focusId !== null || append))
          this.error = denied;
        return;
      }
      this.retry = true;
      this.error = 'Could not load rule proposals.';
      if (savedAt && this.rows.length)
        this.error +=
          ' Last checked ' +
          formatRelativeTime(new Date(savedAt).toISOString()) +
          '.';
    } finally {
      if (!signal.aborted) this.loading = false;
    }
  }

  private get disabled(): boolean {
    return !!this.busy || this.loading || this.retry;
  }

  private activeDeadline(row: Proposal, now: number): number | undefined {
    if (
      this.result?.id === row.id ||
      !['pending', 'conflict'].includes(row.status)
    )
      return;
    const deadline = parseUtc(row.expires_at);
    if (deadline !== null && deadline > now) return deadline;
  }

  private canDecide(
    row: Proposal,
    signal: AbortSignal,
    action: Decision
  ): boolean {
    if (
      !this.current(signal) ||
      (this.proposal
        ? (this.conflict ?? this.proposal) !== row
        : !this.rows.includes(row))
    )
      return false;
    if (action === 'resubmit') return !!row.can_resubmit;
    if (this.activeDeadline(row, Date.now()) !== undefined) return true;
    this.requestUpdate();
    return false;
  }

  private async refreshClassicBell(signal: AbortSignal): Promise<void> {
    if (!readAttentionSummary()) return;
    const refresh = ++this.bellRefresh;
    updatePolicyReviewCount(0);
    try {
      const page = await pendingPolicyProposals(signal);
      if (refresh === this.bellRefresh && this.current(signal))
        updatePolicyReviewCount(page.length);
    } catch {
      // The next Attention snapshot can restore this optional subtotal.
    }
  }

  private async decide(
    row: Proposal,
    action: Decision,
    trigger: HTMLElement
  ): Promise<void> {
    const { signal } = this.lifetime;
    if (
      this.confirming ||
      this.disabled ||
      !this.canDecide(row, signal, action)
    )
      return;
    // Keep the trigger focusable until the dialog has returned focus on Escape.
    const controller = new AbortController();
    this.confirming = { row, action, trigger, controller };
    const apply = action === 'apply',
      withdraw = action === 'withdraw';
    const resubmit = action === 'resubmit';
    const decline = action === 'decline';
    const updating = decline && row.status === 'conflict';
    const label = resubmit
      ? 'Resubmit'
      : withdraw
        ? 'Withdraw'
        : apply
          ? 'Apply'
          : updating
            ? 'Request an update'
            : 'Decline';
    const reason = document.createElement('textarea');
    reason.rows = 3;
    reason.required = true;
    reason.maxLength = 1000;
    reason.placeholder = 'Explain what should change';
    if (updating)
      reason.value = row.rule_unavailable
        ? missingRule
        : row.rule_changed
          ? 'Please reopen the rule, check your proposed change against the current rule and submit it for review.'
          : 'Please check the current rules and resubmit your proposal for review.';
    const content = document.createElement('label');
    content.textContent =
      'Reason shared with the proposer and recorded in audit';
    content.append(reason);
    try {
      const confirmed = await confirmDialog({
        signal: controller.signal,
        consoleForm: true,
        returnFocusOnCancel: trigger,
        title: withdraw
          ? 'Withdraw this proposal?'
          : updating
            ? 'Decline and request an update?'
            : label + ' this rule proposal?',
        message: resubmit
          ? 'Send the same change for a new review against the current rules. The rules will stay unchanged until another reviewer approves.'
          : withdraw
            ? 'Reviewers will be notified. Your active rules will stay unchanged.'
            : sentence(row),
        content: !decline ? undefined : content,
        validate: !decline
          ? undefined
          : () => {
              reason.setCustomValidity(
                reason.value.trim() ? '' : 'Enter a reason.'
              );
              return reason.reportValidity();
            },
        detail:
          apply && riskLabel(row) === 'May loosen access'
            ? 'This change may loosen access.'
            : undefined,
        confirmLabel:
          apply && row.effect?.caller
            ? 'Apply ' + ruleCount(row) + ' for ' + row.effect.caller
            : label,
        variant: apply || resubmit ? 'primary' : 'danger',
      });
      // Recheck even on cancel: the timer may not have run while away.
      if (controller.signal.aborted) return;
      if (!this.canDecide(row, signal, action)) {
        await this.updateComplete;
        return;
      }
      if (!confirmed) return;
      this.confirming = undefined;
      this.busy = row;
      this.cache?.invalidate(endpoint);
      const response = await fetchWithAuth(
        endpoint + '/' + encodeURIComponent(row.id) + '/' + action,
        {
          method: 'POST',
          ...(!decline
            ? {}
            : {
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ reason: reason.value.trim() }),
              }),
          signal,
          noReplay: true,
          isCurrent: () => this.current(signal),
        }
      );
      if (!this.current(signal)) return;
      if (!response.ok) {
        if (this.cache && response.status >= 500) throw new Error();
        if (this.cache && [401, 403, 404].includes(response.status)) {
          invalidateInboxPolicies(this.cache);
          this.rows = [];
          this.more = false;
          this.error =
            response.status === 404
              ? unavailable
              : 'You cannot ' +
                label.toLowerCase() +
                ' this rule proposal. Check your access and reload the review.';
          this.retry = response.status !== 404;
          return;
        }
        const body = await response.json().catch(() => ({}));
        if (!this.current(signal)) return;
        this.problemId = row.id;
        this.problem =
          typeof body.detail === 'string'
            ? body.detail
            : 'Could not record this decision.';
        if (
          !resubmit &&
          response.status === 409 &&
          !response.headers.has('Retry-After')
        ) {
          if (this.cache) {
            invalidateInboxPolicies(this.cache);
            void refreshInboxPolicies(this.cache);
          }
          const terminal =
            /^(?:Proposal already |Proposal )(applied|declined|expired|withdrawn)$/.exec(
              this.problem
            );
          const changed = {
            ...row,
            rule_unavailable:
              response.headers.get('X-Rule-Unavailable') === 'true',
            rule_changed: response.headers.get('X-Rule-Changed') === 'true',
            status: terminal?.[1] ?? 'conflict',
          };
          if (this.proposal) this.conflict = changed;
          this.rows = this.rows.map((r) => (r === row ? changed : r));
        }
        await this.focusResult('[data-decision-error]');
        return;
      }
      if (resubmit) {
        const replacement = await response.json();
        if (!this.current(signal)) return;
        if (!replacement.id || replacement.status !== 'pending')
          throw new Error();
        this.result = {
          ...row,
          resubmitted_as: replacement.id,
          status: 'resubmitted',
        };
      } else {
        this.result = {
          ...row,
          status: withdraw ? 'withdrawn' : apply ? 'applied' : 'declined',
          reason: decline ? reason.value.trim() : undefined,
        };
      }
      this.problemId = this.problem = '';
      this.rows = this.rows.filter((r) => r !== row);
      this.error = '';
      if (this.cache) {
        invalidateInboxPolicies(this.cache);
        void refreshInboxPolicies(this.cache).then(() => {
          if (this.current(signal)) this.requestUpdate();
        });
      } else if (!this.proposal) void this.refreshClassicBell(signal);
      if (this.proposal || this.prefix) {
        this.dispatchEvent(
          new CustomEvent('policy-decided', { detail: this.result })
        );
      }
      if (apply) this.dispatchEvent(new CustomEvent('policy-applied'));
      await this.focusResult('.receipt');
    } catch {
      if (!this.current(signal)) return;
      if (this.cache) {
        invalidateInboxPolicies(this.cache);
        this.more = false;
        this.retry = true;
      }
      this.error =
        'Could not verify the decision. Refresh before trying again.';
    } finally {
      if (!signal.aborted) {
        this.confirming = undefined;
        this.busy = undefined;
      }
    }
  }

  private async focusResult(selector: string): Promise<void> {
    await this.updateComplete;
    const target = Array.from(
      this.shadowRoot?.querySelectorAll<HTMLElement>(selector) ?? []
    ).find((el) => !el.closest('details:not([open])'));
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: 'nearest' });
  }

  private async compare(row: PolicyProposal): Promise<void> {
    this.comparing = row.id;
    if (!row.current_effect) {
      const { signal } = this.lifetime;
      try {
        const response = await fetchWithAuth(
          endpoint + '?proposal=' + encodeURIComponent(row.id),
          { signal, isCurrent: () => this.current(signal) }
        );
        if (!response.ok) throw new Error();
        const [fresh] = (await response.json()) as Proposal[];
        if (
          !this.current(signal) ||
          fresh?.id !== row.id ||
          this.result?.id === row.id
        )
          return;
        if (this.proposal) this.conflict = fresh;
        this.rows = this.rows.map((r) => (r === row ? fresh : r));
      } catch {
        if (!signal.aborted)
          this.problem = 'Could not check the current rules.';
      }
    }
    await this.focusResult('.versions');
  }

  private updateGuidance(row: Proposal): string {
    if (row.rule_unavailable)
      return 'Select “Request an update” to let the proposer know the original rule is unavailable.';
    const next = row.rule_changed
      ? 'Ask the proposer to reopen the rule and check their proposed change.'
      : 'Ask the proposer to check the current rules and resubmit.';
    return next + ' Select “Request an update” to send them a message.';
  }

  private resubmitAction(row: Proposal, problem: string): unknown {
    if (row.reopen_rule) {
      const params = new URLSearchParams({
        editor: 'advanced',
        intent: 'propose',
        rule: row.reopen_rule.rule_id,
        reopen: row.id,
      });
      return html`<div class="actions">
        <span
          >The rule changed. Check your proposed change against the current rule
          before submitting it again.</span
        >
        <sl-button
          variant="primary"
          ?disabled=${this.disabled}
          href=${consoleHref('/console/rules/edit?' + params)}
          >Reopen the rule</sl-button
        >
      </div>`;
    }
    return html`<div class="actions">
      ${problem ? html`<div data-decision-error tabindex="-1" role="alert">${problem}</div>` : nothing}
      <span
        >Check the current rules. If the same change still fits, resubmit it for
        a new review.</span
      >
      <sl-button
        variant="primary"
        ?disabled=${this.disabled}
        @click=${(event: Event) => this.decide(row, 'resubmit', event.currentTarget as HTMLElement)}
        >Resubmit for review</sl-button
      >
    </div>`;
  }

  private withdrawButton(row: Proposal): unknown {
    return html`<sl-button
      variant="danger"
      outline
      ?disabled=${this.disabled}
      @click=${(event: Event) => this.decide(row, 'withdraw', event.currentTarget as HTMLElement)}
      >Withdraw</sl-button
    >`;
  }

  private condition(expression: string, description?: string): unknown {
    return html`<div class="branch">
      ${description ? html`<p>Proposer’s description · <bdi>${description}</bdi></p>` : nothing}
      <details>
        <summary>Exact condition</summary>
        <code>${expression}</code>
      </details>
    </div>`;
  }

  private replay(simulation: PolicyProposal['simulation']): unknown {
    const labels: Record<string, string> = {
      require_approval: 'Ask',
      deny: 'Block',
      allow: 'Allow',
    };
    const changes = simulation.changes || [];
    const call = (item: (typeof changes)[number]) =>
      html`<p>
        ${item.tool} · ${labels[item.before] || item.before} →
        ${labels[item.after] || item.after}
        ${item.event_id ? html`<span class="meta"> · Event ${item.event_id.slice(0, 8)}</span>` : nothing}
      </p>`;
    return html`<section class="replay">
      <strong>Recent calls</strong>
      <div class="meta">${replayText(simulation)}</div>
      ${changes.slice(0, 3).map(call)}
      ${
        changes.length > 3
          ? html`<details>
              <summary>Show ${changes.length - 3} more calls</summary>
              ${changes.slice(3).map(call)}
            </details>`
          : nothing
      }
      ${Object.entries(simulation.skipped || {}).map(([reason, n]) => html`<div class="meta">${n} skipped · ${reason}</div>`)}
    </section>`;
  }

  private review(row: Proposal): unknown {
    const { effect } = row;
    const active = this.activeDeadline(row, this.now) !== undefined;
    const conflict = row.status === 'conflict';
    const status = active
      ? (conflict ? 'Conflict · ' : '') +
        'Expires ' +
        formatFutureRelativeTime(row.expires_at, new Date(this.now))
      : this.busy?.id === row.id
        ? 'Recording decision…'
        : conflict
          ? 'Conflict'
          : row.status === 'pending'
            ? 'Review expired'
            : row.status;
    const problem = this.problemId === row.id ? this.problem : '';
    const expanded =
      this.expanded ||
      row.id === this.focusId ||
      (this.prefix && this.rows.length === 1) ||
      (new URLSearchParams(location.search).get('review') === 'next' &&
        row === this.rows[0]);
    const notice =
      active && row.reviewer_notified === false
        ? html`<div>No reviewer was notified. Ask a reviewer directly.</div>`
        : nothing;
    if ('targets' in row)
      return html`<details ?open=${expanded}>
        <summary>
          <strong>Your rule proposal</strong>${copyId(row.id)}
          <span class="counts">${ruleCount(row)}</span>
          <div class="meta">
            Submitted ${formatRelativeTime(row.submitted_at)} · ${status}
          </div>
          ${notice}
        </summary>
        ${row.reason ? html`<p>Reason · ${row.reason}</p>` : nothing}
        <details>
          <summary>Technical details</summary>
          <p>${row.id}</p>
          ${row.targets.map((t) => html`<p>${t}</p>`)}
        </details>
        ${row.rule_unavailable ? html`<p>${missingRule}</p>` : nothing}
        ${row.reopen_rule || row.can_resubmit ? this.resubmitAction(row, problem) : problem ? html`<div data-decision-error tabindex="-1" role="alert">${problem}</div>` : nothing}
        ${active && row.can_withdraw ? html`<div class="actions">${this.withdrawButton(row)}</div>` : nothing}
      </details>`;
    const { simulation, checks } = row;
    const search = this.searches[row.id] ?? '';
    const tools =
      effect?.groups.flatMap((g) =>
        g.tools.map((name) => ({ name, server: g.server }))
      ) ?? [];
    const matches = tools.filter((t) =>
      t.name.toLowerCase().includes(search.toLowerCase())
    );
    const risk = riskLabel(row);
    return html`<details ?open=${expanded}>
      <summary>
        <strong
          >${effect?.branches?.length ? 'Change approval conditions · ' + scope(effect) : effect ? effect.decision + ' · ' + scope(effect) : 'Rule proposal · ' + ruleCount(row)}</strong
        >
        Rule proposal ${copyId(row.id)}
        <span class="counts" role="status" title=${row.expires_at}
          >${status}</span
        >
        <div class="meta">${people(row)}</div>
        ${notice}
      </summary>
      <div class="headline">
        <strong>${sentence(row)}</strong>
        <div>
          ${
            risk === 'May loosen access' || risk.startsWith('Impact')
              ? html`<sl-badge class="chip" pill variant="warning"
                  >${risk}</sl-badge
                >`
              : html`<sl-badge class="chip" pill variant="neutral"
                  >${risk}</sl-badge
                >`
          }
        </div>
      </div>
      ${effect?.branches?.map(
        (branch) =>
          html`<div class="branch">
            ${tools.length > 1 ? html`<strong>${branchText(branch)}</strong>` : nothing}
            <p>Current rule · ${branch.before}</p>
            ${branch.otherwise.startsWith('Ask ') && branch.before !== branch.otherwise ? html`<p>Other calls · ${branch.otherwise}</p>` : nothing}
            ${this.condition(branch.condition, branch.description)}
          </div>`
      )}
      ${effect?.condition && effect.condition !== 'true' ? this.condition(effect.condition, effect.description) : effect?.description ? html`<p>Proposer’s description · <bdi>${effect.description}</bdi></p>` : nothing}
      ${this.replay(simulation)} ${notificationReceipts(row)}
      ${effect?.groups
        .filter(
          (g) =>
            !(effect.branches?.length && g.after === 'Depends on arguments')
        )
        .map(
          (group) =>
            html`<div class="comparison">
              <strong
                >${group.server} · ${comparison(group.before, group.after)} ·
                ${group.tools.length}</strong
              >
              ${group.tools.slice(0, 3).join(', ')}${group.tools.length > 3 ? ' …' : ''}
            </div>`
        )}
      ${
        this.comparing === row.id
          ? html`<div class="versions" tabindex="-1">
              <strong>Current rules compared with the proposal</strong>
              ${
                row.current_effect?.groups.map(
                  (g) =>
                    html`<p>
                      ${g.server} · ${comparison(g.before, g.after)} ·
                      ${g.tools.join(', ')}
                    </p>`
                ) ??
                html`<p>
                  The original change can no longer be evaluated.
                  <a
                    href=${currentConsoleSession()?.enabled ? '/console/rules' : '/console/policies'}
                    >View current rules</a
                  >
                </p>`
              }
            </div>`
          : nothing
      }
      ${checks.warnings.map((w) => html`<p>${w}</p>`)}
      ${
        tools.length
          ? html`<details>
              <summary>Show all ${tools.length} tools</summary>
              <input
                type="search"
                aria-label="Search tools"
                placeholder="Search tools"
                .value=${search}
                @input=${(event: Event) => {
                  this.searches = {
                    ...this.searches,
                    [row.id]: (event.target as HTMLInputElement).value,
                  };
                }}
              />
              <ul class="tools">
                ${matches.map((t) => html`<li>${t.server} · ${t.name}</li>`)}
              </ul>
              ${matches.length ? nothing : 'No matching tools'}
            </details>`
          : nothing
      }
      <details>
        <summary>Technical details</summary>
        <p>Rule proposal · ${row.id}</p>
        <pre>
${JSON.stringify({ proposer: row.proposer, decided_by: row.decided_by }, null, 2)}</pre>
        <strong>Schema ${checks.schema}</strong>
        ${checks.examples.map((e) => html`<p>${e.label} · ${e.before} → ${e.after}</p>`)}
        <details>
          <summary>Raw diff</summary>
          ${row.diff.changes.map(
            (c) =>
              html`<div class="diff">
                <strong>${c.path}</strong>
                <div class="columns">
                  <div>
                    Current
                    <pre>${JSON.stringify(c.old_value, null, 2) ?? '—'}</pre>
                  </div>
                  <div>
                    Proposed
                    <pre>${JSON.stringify(c.new_value, null, 2) ?? '—'}</pre>
                  </div>
                </div>
              </div>`
          )}
        </details>
      </details>
      ${row.reason ? html`<p>Reason · ${row.reason}</p>` : nothing}
      ${
        row.reopen_rule || row.can_resubmit
          ? this.resubmitAction(row, problem)
          : active && ownReview(row)
            ? html`<p>
                  You submitted this proposal. Another reviewer must decide it.
                </p>
                ${row.can_withdraw ? html`<div class="actions">${this.withdrawButton(row)}</div>` : nothing}`
            : active || problem
              ? html`<div class="actions">
                  ${conflict || problem ? html`<div tabindex="-1" role="alert" ?data-decision-error=${!!problem}>${problem || 'This proposal is out of date.'} ${conflict && active ? this.updateGuidance(row) : nothing}</div>` : nothing}
                  ${
                    active
                      ? html`${
                            conflict
                              ? html`<sl-button
                                  ?disabled=${this.disabled}
                                  @click=${() => this.compare(row)}
                                  >Compare</sl-button
                                >`
                              : html`<sl-button
                                  variant="primary"
                                  ?disabled=${this.disabled}
                                  @click=${(event: Event) => this.decide(row, 'apply', event.currentTarget as HTMLElement)}
                                  >Apply</sl-button
                                >`
                          }
                          <sl-button
                            variant="danger"
                            outline
                            ?disabled=${this.disabled}
                            @click=${(event: Event) => this.decide(row, 'decline', event.currentTarget as HTMLElement)}
                            >${conflict ? 'Request an update' : 'Decline with reason'}</sl-button
                          >
                          ${row.can_withdraw && !conflict ? this.withdrawButton(row) : nothing}`
                      : nothing
                  }
                </div>`
              : nothing
      }
    </details>`;
  }

  private groups(): unknown {
    const list = (rows: Proposal[]) =>
      repeat(
        rows,
        (row) => row.id,
        (row) => this.review(row)
      );
    if (this.mine || this.focusId !== null) return list(this.rows);
    const own = this.rows.filter((row) => ownReview(row));
    return html`${list(this.rows.filter((row) => !ownReview(row)))}
    ${
      own.length
        ? html`<details ?open=${!!this.prefix}>
            <summary>Your proposals (${own.length})</summary>
            ${list(own)}
          </details>`
        : nothing
    }`;
  }
  render(): unknown {
    if (this.lifetime.signal.aborted) return nothing;
    const queue = this.result ? policyPreview(this.cache) : undefined;
    return html`${
      this.error
        ? html`<p role="alert">
            ${this.error}
            ${this.retry ? html`<sl-button size="small" @click=${() => this.load(this.more)}>Reload review</sl-button>` : nothing}
          </p>`
        : nothing
    }
    ${
      this.loading && this.cache && !this.known && !this.rows.length
        ? html`<sl-card
            role="status"
            aria-busy="true"
            aria-label="Loading rule proposals"
          >
            <sl-skeleton effect="none" aria-hidden="true"></sl-skeleton>
            <sl-skeleton effect="none" aria-hidden="true"></sl-skeleton>
          </sl-card>`
        : nothing
    }
    ${
      this.result
        ? receipt(
            this.result,
            !!currentConsoleSession()?.enabled,
            queue && !queue.failed && !queue.partial && queue.count === 0
              ? null
              : this.rows.find((row) => !ownReview(row))?.id
          )
        : nothing
    }
    ${
      this.proposal
        ? this.result
          ? nothing
          : this.review(this.conflict ?? this.proposal)
        : this.rows.length
          ? html`<sl-card>
              ${this.prefix ? html`<div role="status">${this.more ? 'At least ' : ''}${this.rows.length} ${this.rows.length === 1 ? 'proposal' : 'proposals'}</div>` : nothing}
              ${this.rows.some((r) => r.status === 'conflict') ? html`<strong>${this.rows.filter((r) => r.status === 'conflict').length} in conflict</strong>` : nothing}
              ${this.groups()}
              ${this.more && !this.retry ? html`<sl-button ?disabled=${this.disabled} @click=${() => this.load(true)}>Load more proposals</sl-button>` : nothing}</sl-card
            >`
          : nothing
    }`;
  }
}
