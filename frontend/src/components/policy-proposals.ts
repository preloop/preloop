import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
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
import { confirmDialog, showToast } from './confirm-dialog';
import consoleStyles from '../styles/console-styles.css?inline';

type Submission = Pick<
  PolicyProposal,
  'kind' | 'id' | 'expires_at' | 'status' | 'summary' | 'can_withdraw'
> & { targets: string[]; submitted_at: string };
type Proposal = PolicyProposal | Submission;
type Decision = 'apply' | 'decline' | 'withdraw';

const unavailable = 'This rule proposal is unavailable.';
const denied =
  'You cannot review rule changes here. An account admin can check your access.';

/** The route grants access to the page. A separate grant opens reviews. */
export function policyReviews(
  cache: ConsoleReadCache,
  focusId: string | null,
  allowed: boolean | 'mine',
  onApplied?: () => void
): unknown {
  if (!allowed)
    return focusId === null ? nothing : html`<p role="status">${denied}</p>`;
  return keyed(
    cache,
    keyed(
      JSON.stringify([allowed, focusId]),
      html`<policy-proposals
        .mine=${allowed === 'mine'}
        scoped
        .cache=${cache}
        .focusId=${focusId}
        @policy-applied=${onApplied ?? nothing}
      ></policy-proposals>`
    )
  );
}

/** Policy reviews never participate in tool-call bulk actions. */
@customElement('policy-proposals')
export class PolicyProposals extends LitElement {
  /** The attention inbox supplies one review and owns its refresh cycle. */
  @property({ attribute: false }) proposal?: Proposal;
  @property({ type: Boolean }) expanded = false;
  @property({ type: Boolean }) mine = false;
  @state() private finalStatus = '';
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
      .actions {
        display: flex;
        gap: var(--sl-spacing-large);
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
    const rows = this.proposal ? [this.proposal] : this.rows;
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
        this.activeDeadline(question.row, this.now) === undefined)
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
    this.toggleAttribute(
      'visible',
      Boolean(
        (this.proposal && !this.lifetime.signal.aborted) ||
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

  private async read(offset: number, signal: AbortSignal): Promise<Proposal[]> {
    const id = this.focusId;
    if (id !== null && !id.trim()) return [];
    const query =
      id === null ? 'offset=' + offset : 'proposal=' + encodeURIComponent(id);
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
        (id === null || row.id === id) &&
        (!this.mine || ('targets' in row && Array.isArray(row.targets)))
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
                  ? { mine: true, proposal: this.focusId ?? '' }
                  : this.focusId === null
                    ? {}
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
    if (this.finalStatus || row.status !== 'pending') return;
    const deadline = parseUtc(row.expires_at);
    if (deadline !== null && deadline > now) return deadline;
  }

  private canDecide(row: Proposal, signal: AbortSignal): boolean {
    if (
      !this.current(signal) ||
      (this.proposal ? this.proposal !== row : !this.rows.includes(row))
    )
      return false;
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
    if (this.confirming || this.disabled || !this.canDecide(row, signal))
      return;
    // Keep the trigger focusable until the dialog has returned focus on Escape.
    const controller = new AbortController();
    this.confirming = { row, trigger, controller };
    const apply = action === 'apply';
    const label = { apply: 'Apply', decline: 'Decline', withdraw: 'Withdraw' }[
      action
    ];
    const outcome = {
      apply: 'Applied',
      decline: 'Declined',
      withdraw: 'Withdrawn',
    }[action];
    try {
      const confirmed = await confirmDialog({
        signal: controller.signal,
        consoleForm: !!this.cache,
        returnFocusOnCancel: trigger,
        title:
          action === 'withdraw'
            ? 'Withdraw this proposal?'
            : label + ' this rule change?',
        message:
          action === 'withdraw'
            ? 'Reviewers will be notified. Your active rules will stay unchanged.'
            : apply
              ? 'This will update the active rules.'
              : 'The active rules will stay unchanged.',
        detail:
          apply && row.summary.loosens
            ? 'This change may loosen access.'
            : undefined,
        confirmLabel: label,
        variant: apply ? 'primary' : 'danger',
      });
      // Recheck even on cancel: the timer may not have run while away.
      if (controller.signal.aborted) return;
      if (!this.canDecide(row, signal)) {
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
                ' this rule change. Check your access and reload the review.';
          this.retry = response.status !== 404;
          return;
        }
        const body = await response.json().catch(() => ({}));
        if (!this.current(signal)) return;
        this.error =
          typeof body.detail === 'string'
            ? body.detail
            : 'Could not record this decision.';
        if (response.status === 409 && !response.headers.has('Retry-After')) {
          if (this.cache) invalidateInboxPolicies(this.cache);
          if (this.proposal) this.finalStatus = 'Conflict';
          this.rows = this.rows.map((r) =>
            r === row ? { ...row, status: 'Conflict' } : r
          );
        }
        return;
      }
      this.rows = this.rows.filter((r) => r !== row);
      this.error = '';
      if (this.cache) {
        invalidateInboxPolicies(this.cache);
        void refreshInboxPolicies(this.cache);
      } else if (!this.proposal) void this.refreshClassicBell(signal);
      showToast('Rule change ' + outcome.toLowerCase(), 'success');
      if (this.proposal) {
        this.finalStatus = outcome;
        this.dispatchEvent(new CustomEvent('policy-decided'));
      }
      if (apply) this.dispatchEvent(new CustomEvent('policy-applied'));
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

  private review(row: Proposal): unknown {
    const { summary } = row;
    const status = this.finalStatus || row.status;
    const pending = this.activeDeadline(row, this.now) !== undefined;
    const timing = pending
      ? 'Expires ' +
        formatFutureRelativeTime(row.expires_at, new Date(this.now))
      : this.busy?.id === row.id
        ? 'Recording decision…'
        : 'Review expired';
    return html`<details ?open=${this.expanded || row.id === this.focusId}>
      <summary>
        <strong
          >${'targets' in row ? 'Your rule proposal' : 'Rule change'}</strong
        >
        ${summary.loosens ? html`<sl-badge class="chip" pill variant="warning">May loosen access</sl-badge>` : nothing}
        <span class="counts"
          >${summary.added} ${summary.added === 1 ? 'rule' : 'rules'} added ·
          ${summary.changed} changed · ${summary.removed} removed</span
        >
        <div class="meta">
          ${'targets' in row ? 'Submitted ' + formatRelativeTime(row.submitted_at) : this.proposer(row)}
          ·
          ${status === 'pending' ? html`<span role="status" title=${row.expires_at}>${timing}</span>` : status}
        </div>
      </summary>
      ${
        'targets' in row
          ? row.targets.map((target) => html`<p>${target}</p>`)
          : this.evidence(row)
      }
      ${
        pending && !('targets' in row) && row.own_proposal
          ? html`<p>
              You submitted this proposal. Another reviewer must decide it.
            </p>`
          : nothing
      }
      ${pending ? this.actions(row) : nothing}
    </details>`;
  }

  private actions(row: Proposal): unknown {
    const review = !this.mine && !('targets' in row) && !row.own_proposal;
    if (!review && !row.can_withdraw) return nothing;
    return html`<div class="actions">
      ${
        review
          ? html`
              <sl-button
                variant="primary"
                ?disabled=${this.disabled}
                @click=${(event: Event) => this.decide(row, 'apply', event.currentTarget as HTMLElement)}
                >Apply</sl-button
              >
              <sl-button
                variant="danger"
                outline
                ?disabled=${this.disabled}
                @click=${(event: Event) => this.decide(row, 'decline', event.currentTarget as HTMLElement)}
                >Decline</sl-button
              >
            `
          : nothing
      }
      ${
        row.can_withdraw
          ? html`
              <sl-button
                variant="danger"
                outline
                ?disabled=${this.disabled}
                @click=${(event: Event) => this.decide(row, 'withdraw', event.currentTarget as HTMLElement)}
                >Withdraw</sl-button
              >
            `
          : nothing
      }
    </div>`;
  }

  private proposer(row: PolicyProposal): string {
    const principal = row.proposer.managed_agent_id
      ? 'Managed agent'
      : row.proposer.oauth_client_id
        ? 'Connected client'
        : row.proposer.api_key_id
          ? 'API key'
          : 'Member';
    const identity =
      row.proposer.managed_agent_id ||
      row.proposer.oauth_client_id ||
      row.proposer.api_key_id ||
      row.proposer.user_id;
    return principal + ' ' + (identity?.slice(0, 8) ?? '');
  }

  private evidence(row: PolicyProposal): unknown {
    const { simulation, checks } = row;
    return html`
      ${row.diff.changes.map(
        (change) =>
          html`<div class="diff">
            <strong>${change.path}</strong>
            <div class="columns">
              <div>
                Current
                <pre>${JSON.stringify(change.old_value, null, 2) ?? '—'}</pre>
              </div>
              <div>
                Proposed
                <pre>${JSON.stringify(change.new_value, null, 2) ?? '—'}</pre>
              </div>
            </div>
          </div>`
      )}
      <strong>Schema ${checks.schema}</strong> · ${checks.examples.length}
      ${checks.examples.length === 1 ? 'example call' : 'example calls'}
      ${checks.examples.map((e) => html`<p class="meta">${e.label} · ${e.before} → ${e.after}</p>`)}
      ${checks.warnings.map((w) => html`<p>${w}</p>`)}
      <div class="meta">
        Last ${simulation.days} days · ${simulation.changed} of
        ${simulation.compared} decisions would change ·
        ${simulation.sampled - simulation.compared} skipped
      </div>
    `;
  }

  render(): unknown {
    if (this.lifetime.signal.aborted) return nothing;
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
      this.proposal
        ? this.review(this.proposal)
        : this.rows.length
          ? html`<sl-card
              >${repeat(
                this.rows,
                (row) => row.id,
                (row) => this.review(row)
              )}
              ${this.more && !this.retry ? html`<sl-button ?disabled=${this.disabled} @click=${() => this.load(true)}>Load more proposals</sl-button>` : nothing}</sl-card
            >`
          : nothing
    }`;
  }
}
