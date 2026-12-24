/** A plan is always read from the owner journal. No transcript text is parsed. */
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import { statusBadge } from '../utils/status-badge';
import { formatRelativeTime } from '../utils/date';
import { recordRead } from '../views/authed/record-list';
import { auditHref, type AgentChange } from './agent-receipt';
import { type HeldCard, type HeldChange } from './agent-approval';
import { sampleSentence, outcomeLabel } from './what-this-allows';
import { outcomeSentence } from './effective-access-preview';
import { confirmDialog } from './confirm-dialog';
import './agent-receipt';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';

interface PlanRow extends HeldChange {
  effect: string;
  method: string;
  last_run: string | null;
  rule: string;
  held: boolean;
  outcome: string;
  audit_id: string | null;
}
interface Plan {
  id: string;
  digest: string;
  conversation_id: string;
  status: string;
  condition: string;
  source: string;
  created_at: string;
  expires_at: string;
  total: number;
  applied: number;
  decision_audit_id?: string | null;
  held: number;
  retires?: boolean;
  effect: string;
  review: {
    revision: string;
    workflow: boolean;
    workflow_status?: 'none' | 'waiting' | 'approved' | 'unavailable';
    cases?: string[];
    samples: { preview: HeldCard['preview'] }[];
  } | null;
  items: PlanRow[];
}
type Action = 'apply' | 'approve' | 'deny';
const pageSize = 6;
const labels: Record<string, string> = {
  empty: 'No changes',
  preview: 'Dry run',
  awaiting: 'Approval needed',
  applying: 'Applying',
  applied: 'Applied',
  denied: 'Denied',
  expired: 'Expired',
  stopped: 'Stopped',
  stale: 'Review again',
  refused: 'Refused',
  unknown: 'Unknown',
  skipped: 'Skipped',
};

function validWorkflow(review: NonNullable<Plan['review']>): boolean {
  const cases = review.cases ?? [];
  if (
    !Array.isArray(cases) ||
    cases.length > 200 ||
    !cases.every(
      (id) =>
        typeof id === 'string' &&
        /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id)
    )
  )
    return false;
  switch (review.workflow_status) {
    case undefined:
      return !cases.length;
    case 'none':
      return !review.workflow && !cases.length;
    case 'approved':
      return !review.workflow;
    case 'waiting':
    case 'unavailable':
      return review.workflow;
    default:
      return false;
  }
}

function value(input: unknown): string {
  if (typeof input === 'boolean') return input ? 'On' : 'Off';
  return typeof input === 'string' ? input : JSON.stringify(input);
}

@customElement('agent-plan')
export class AgentPlan extends LitElement {
  @property({ attribute: 'plan-id' }) planId = '';
  @property({ attribute: 'conversation-id' }) conversationId = '';
  @property({ attribute: false }) changes: AgentChange[] = [];
  @property({ type: Boolean, attribute: 'can-audit' }) canAudit = false;
  @state() private plan?: Plan;
  @state() private busy = false;
  @state() private error = '';
  @state() private retry = false;
  private reason = '';
  private offset = 0;
  private controller?: AbortController;
  private unsubscribe?: () => void;
  private expiry?: number;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
        line-height: 1.45;
        font-size: var(--console-text-body);
      }
      h3,
      p,
      pre {
        margin: 0;
      }
      h3 {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      section {
        padding-block: var(--sl-spacing-medium);
      }
      .row,
      footer,
      nav {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
      }
      .row > strong {
        flex: 1;
        min-width: 0;
      }
      .intro,
      details {
        margin-top: var(--sl-spacing-small);
      }
      .meta,
      pre,
      dl {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      input {
        width: 100%;
        box-sizing: border-box;
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-medium);
        background: var(--console-page);
        color: inherit;
        font: inherit;
        min-height: 44px;
        padding-inline: var(--sl-spacing-small);
      }
      summary,
      a,
      button {
        color: var(--console-link-color);
        cursor: pointer;
        text-decoration: none;
      }
      button {
        border: none;
        background: none;
        padding: 0;
        font: inherit;
      }
      button:disabled {
        color: var(--console-meta-color);
        cursor: default;
      }
      summary {
        padding-block: var(--sl-spacing-x-small);
      }
      article {
        padding-block: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
      }
      article a {
        color: inherit;
        font-weight: 600;
      }
      a:hover {
        text-decoration: underline;
      }
      nav {
        justify-content: space-between;
      }
      footer {
        position: sticky;
        bottom: var(--session-dock, 0px);
        padding-block: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
        background: var(--console-surface);
        justify-content: flex-end;
      }
      dl {
        display: grid;
        grid-template-columns: auto minmax(0, 1fr);
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        margin-block: var(--sl-spacing-x-small);
      }
      dd {
        margin: 0;
      }
      sl-skeleton {
        margin: var(--sl-spacing-medium) 0;
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        a,
        button,
        summary {
          display: inline-flex;
          min-height: 44px;
          align-items: center;
          box-sizing: border-box;
        }
        summary {
          display: list-item;
          line-height: 36px;
        }
        article {
          padding-top: 0;
        }
      }
    `,
  ];

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has('planId') || changed.has('conversationId')) {
      this.reset();
      this.error = '';
      this.retry = false;
      this.unsubscribe = currentConsoleSession()?.cache.onDispose(() =>
        this.lost()
      );
      void this.load(0);
    }
  }
  disconnectedCallback(): void {
    this.reset();
    super.disconnectedCallback();
  }
  private reset(): void {
    this.reason = '';
    this.unsubscribe?.();
    this.controller?.abort();
    clearTimeout(this.expiry);
    this.plan = undefined;
    this.busy = false;
  }
  private lost(): void {
    this.reset();
    this.error = 'This review is no longer available.';
    this.retry = false;
  }
  private get path(): string {
    return '/agent/plans/' + encodeURIComponent(this.planId);
  }
  private async load(offset: number, action?: Action): Promise<void> {
    if (!this.isConnected || !this.planId || !this.conversationId || this.busy)
      return;
    this.controller?.abort();
    const controller = (this.controller = new AbortController());
    const { signal } = controller;
    const previous = this.plan;
    this.busy = true;
    this.error = '';
    this.retry = false;
    try {
      if (action && previous) {
        const result = await recordRead<{ id: string; digest: string }>(
          this.path,
          signal,
          {
            action,
            digest: previous.digest,
            ...(action === 'deny' && this.reason.trim()
              ? { reason: this.reason.trim() }
              : {}),
            ...(action === 'apply'
              ? {}
              : { revision: previous.review?.revision }),
          }
        );
        if (signal.aborted) return;
        if (result.id !== this.planId || result.digest !== previous.digest)
          throw Error();
      }
      const plan = await recordRead<Plan>(
        this.path + '?offset=' + offset + '&limit=' + pageSize,
        signal
      );
      if (signal.aborted) return;
      if (
        plan.id !== this.planId ||
        plan.conversation_id !== this.conversationId ||
        !/^[0-9a-f]{64}$/.test(plan.digest) ||
        (previous && previous.digest !== plan.digest) ||
        !Number.isInteger(plan.total) ||
        plan.total > 200 ||
        plan.total < 0 ||
        !Array.isArray(plan.items) ||
        plan.items.length !== Math.min(pageSize, plan.total - offset) ||
        !plan.items.every(
          (item) =>
            item.id &&
            item.target &&
            item.method &&
            item.effect &&
            item.rule &&
            item.changes?.length &&
            item.changes.every(
              (field) => field.field && 'before' in field && 'after' in field
            )
        ) ||
        !Object.prototype.hasOwnProperty.call(labels, plan.status) ||
        (plan.review &&
          (!Array.isArray(plan.review.samples) ||
            typeof plan.review.workflow !== 'boolean' ||
            !validWorkflow(plan.review) ||
            !plan.review.samples.every(
              ({ preview }) =>
                !preview ||
                (preview.subject?.kind === 'invitee' &&
                  preview.subject.id &&
                  preview.invitee &&
                  Array.isArray(preview.samples) &&
                  preview.samples.length <= 5 &&
                  preview.samples.every(
                    (s) =>
                      s.tool_id &&
                      s.tool_name &&
                      s.preview?.scope === 'proposed' &&
                      s.preview.credential &&
                      outcomeLabel(s.preview.outcome)
                  ))
            ))) ||
        (plan.status === 'applied' && plan.applied !== plan.total) ||
        (plan.status === 'awaiting' &&
          !/^[0-9a-f]{64}$/.test(plan.review?.revision ?? ''))
      )
        throw Error();
      if (previous?.review?.revision !== plan.review?.revision)
        this.reason = '';
      this.plan = plan;
      this.offset = offset;
      clearTimeout(this.expiry);
      if (['preview', 'awaiting'].includes(plan.status)) {
        const expires = Date.parse(plan.expires_at) - Date.now();
        if (!Number.isFinite(expires) || expires <= 0)
          this.plan = { ...plan, status: 'expired' };
        else
          this.expiry = window.setTimeout(
            () => {
              if (this.plan === plan)
                this.plan = { ...plan, status: 'expired' };
            },
            Math.min(expires, 2147483647)
          );
      }
      if (action) {
        currentConsoleSession()?.cache.invalidate(
          'flows',
          'flows.groups',
          'flows.groups.count',
          'flows.group.flows',
          'agent.threads'
        );
        this.dispatchEvent(
          new CustomEvent('agent-changed', { bubbles: true, composed: true })
        );
      }
      if (previous) {
        await this.updateComplete;
        if (!signal.aborted)
          this.renderRoot.querySelector<HTMLElement>('h3')?.focus();
      }
    } catch (error) {
      if (signal.aborted) return;
      const status = (error as { status?: number }).status;
      if (status && [401, 403, 404].includes(status)) {
        this.lost();
        if (previous) await this.focusError();
        return;
      }
      this.error =
        status === 409
          ? 'Review the change again.'
          : action
            ? 'Could not verify yet. Check again.'
            : 'Could not load Review changes.';
      this.retry =
        !status ||
        status === 409 ||
        status === 408 ||
        status === 429 ||
        status >= 500;
      if (action || status === 409) this.plan = undefined;
      if (previous) await this.focusError();
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }

  private async focusError(): Promise<void> {
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('[role=alert]')?.focus();
  }

  private async decide(action: Action): Promise<void> {
    const plan = this.plan;
    if (!plan || this.busy || this.error) return;
    if (action === 'apply' && (plan.retires || plan.effect === 'Retire')) {
      if (
        !(await confirmDialog({
          title: 'Retire flows?',
          message:
            'Retiring stops new starts and retries. History stays. Restoring a flow leaves it paused.',
          confirmLabel: 'Retire flows',
          variant: 'danger',
        }))
      )
        return;
    }
    if (this.plan === plan) await this.load(0, action);
  }

  private row(item: PlanRow, index: number): unknown {
    const flow = ['Pause', 'Retire'].includes(item.effect);
    const change = this.changes.find(
      (c) =>
        c.plan_id === this.planId &&
        c.object_id === item.id &&
        (!item.audit_id || c.audit_id === item.audit_id)
    );
    const pending = item.outcome === 'pending';
    const title = this.offset + index + 1 + '. ' + item.target;
    return html`<article>
      <div class="row">
        <strong
          >${flow ? html`<a href=${'/console/flows/' + encodeURIComponent(item.id)}>${title}</a>` : title}</strong
        >
        ${pending ? statusBadge(item.held ? 'Held' : 'Allowed', item.held ? 'warning' : 'success') : statusBadge(labels[item.outcome] ?? 'Unknown', item.outcome === 'applied' ? 'success' : 'neutral')}
      </div>
      ${flow ? html`<p class="meta">${item.last_run ? 'Last run ' + formatRelativeTime(item.last_run) : 'Never run'} · ${item.effect === 'Pause' ? 'Active to paused' : 'Retire and keep history'}</p>` : nothing}
      ${!flow ? html`<p>${item.method} · ${item.effect}</p>` : nothing}
      ${!flow || item.held ? html`<p class="meta">${item.rule}${item.held ? ' · Requires approval' : ''}</p>` : nothing}
      ${item.changes.map((field) =>
        flow &&
        item.effect === 'Pause' &&
        field.field === 'is_enabled' &&
        field.before === true &&
        field.after === false
          ? nothing
          : html` <strong>${field.field.replace(/_/g, ' ')}</strong>
              <dl>
                <dt>Before</dt>
                <dd>${value(field.before)}</dd>
                <dt>After</dt>
                <dd>${value(field.after)}</dd>
              </dl>`
      )}
      ${change ? html`<agent-receipt .change=${change} conversation-id=${this.conversationId} ?can-audit=${this.canAudit}></agent-receipt>` : this.canAudit && item.audit_id ? html`<a href=${auditHref(item.audit_id)}>Audit log</a>` : nothing}
    </article>`;
  }

  private actions(plan: Plan): unknown {
    if (this.error) return nothing;
    if (plan.status === 'preview' && plan.total)
      return html`<footer>
        <sl-button
          size="small"
          variant="primary"
          ?loading=${this.busy}
          ?disabled=${this.busy}
          @click=${() => void this.decide('apply')}
          >Apply ${plan.total}
          ${plan.total === 1 ? 'change' : 'changes'}</sl-button
        >
      </footer>`;
    if (plan.status === 'awaiting' && plan.review)
      return html`<footer>
        ${plan.review.workflow ? html`<button ?disabled=${this.busy} @click=${() => void this.load(this.offset)}>Check again</button>` : html`<sl-button size="small" variant="primary" ?disabled=${this.busy} @click=${() => void this.decide('approve')}>Approve</sl-button>`}
        <sl-button
          size="small"
          ?disabled=${this.busy}
          @click=${() => void this.decide('deny')}
          >Deny</sl-button
        >
      </footer>`;
    if (['applying', 'unknown'].includes(plan.status))
      return html`<button
        ?disabled=${this.busy}
        @click=${() => void this.load(this.offset)}
      >
        Check again
      </button>`;
    return nothing;
  }

  render(): unknown {
    const plan = this.plan;
    const error = this.error
      ? html`<p role="alert" tabindex="-1">
          ${this.error}
          ${this.retry ? html`<button ?disabled=${this.busy} @click=${() => void this.load(this.offset)}>Retry</button>` : nothing}
        </p>`
      : nothing;
    if (!plan)
      return this.error
        ? error
        : html`<section aria-busy="true">
            <h3>Review changes</h3>
            <sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton>
          </section>`;
    if (!plan.total)
      return html`<section role="status">
        No flows match the requested condition. Review the condition and try
        again.
      </section>`;
    const action =
      plan.effect === 'Pause'
        ? 'pause'
        : plan.effect === 'Retire'
          ? 'retire'
          : 'change';
    const title =
      plan.status === 'preview'
        ? plan.effect === 'Pause' || plan.effect === 'Retire'
          ? 'Would ' +
            action +
            ' ' +
            plan.total +
            (plan.total === 1 ? ' flow' : ' flows')
          : 'Review ' + plan.total + (plan.total === 1 ? ' change' : ' changes')
        : plan.status === 'awaiting'
          ? plan.review?.workflow
            ? 'Review changes'
            : 'Approve changes'
          : plan.applied + ' of ' + plan.total + ' applied';
    const summary: Record<string, string> = {
      applying: 'Applying the reviewed changes in order.',
      preview:
        plan.effect === 'Pause'
          ? 'Nothing has changed. Pausing stops new starts. Active runs can finish.'
          : 'Nothing has changed. Applying stops at the first mismatch.',
      awaiting:
        plan.review?.workflow_status === 'unavailable'
          ? 'No changes yet. Preloop cannot verify an independent approval for this list. Deny it or revise your request.'
          : plan.review?.workflow
            ? 'No changes yet. Waiting for independent approval. Deny cancels the whole list.'
            : plan.review?.workflow_status === 'approved'
              ? 'Independent approval verified. Approve to apply this list or deny to cancel it.'
              : 'No changes yet. Denying a held change cancels the whole list.',
      applied: 'Each change has its own Audit log event.',
      denied: 'No changes were made.',
      expired: 'Start another dry run.',
      stale: 'The selection or access changed. Review the change again.',
      stopped:
        'The last change was verified. The remaining changes were skipped.',
      refused: 'Access changed. The remaining changes were skipped.',
      unknown:
        'Could not verify the last change. Check again before starting another request.',
    };
    return html`<section aria-label="Review changes" aria-busy=${this.busy}>
      <div class="row">
        ${statusBadge(labels[plan.status], plan.status === 'applied' ? 'success' : plan.status === 'awaiting' ? 'warning' : 'neutral')}
        <h3 tabindex="-1">${title}</h3>
      </div>
      <p class="intro" role="status">${summary[plan.status]}</p>
      ${
        plan.status === 'awaiting' && plan.review?.cases?.length
          ? html`<div class="row">
              ${plan.review.cases.map((id, index, cases) => html`<a href=${'/console/approvals/' + encodeURIComponent(id)}>Open approval case${cases.length > 1 ? ' ' + (index + 1) : ''}</a>`)}
            </div>`
          : nothing
      }
      ${['refused', 'stopped', 'unknown'].includes(plan.status) ? html`<p class="meta">${plan.total - plan.applied} changes remaining</p>` : nothing}
      ${plan.retires || plan.effect === 'Retire' ? html`<p>New starts and retries stop. History stays. Restoring returns the flow to Paused.</p>` : nothing}
      <p class="meta">
        ${plan.condition} · Snapshot
        ${new Date(plan.created_at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}
      </p>
      ${plan.held && ['preview', 'awaiting'].includes(plan.status) ? html`<p class="meta">${plan.held} held · Acting as you · Expires ${new Date(plan.expires_at).toLocaleTimeString()}</p>` : nothing}
      <details>
        <summary>View code</summary>
        <pre>${plan.source}</pre>
        ${plan.items.map((row, i) => html`<p class="meta">${this.offset + i + 1}. ${row.method} · ${row.target} · ${row.rule}</p>`)}
      </details>
      ${plan.review?.samples.map(
        ({ preview }) =>
          html`<h3>What this allows</h3>
            ${
              preview?.samples.length
                ? preview.samples.map((sample) => {
                    const { action, rest } = sampleSentence(
                      sample,
                      'the invitee'
                    );
                    const outcome = sample.preview.outcome;
                    return html`<div class="row">
                        <strong>${action}</strong>
                        ${statusBadge(outcomeLabel(outcome), outcome === 'allowed' ? 'success' : outcome === 'approval_required' ? 'warning' : 'neutral')}
                      </div>
                      <p class="meta">
                        ${outcome === 'indeterminate' ? outcomeSentence(sample.preview) : rest}
                      </p>`;
                  })
                : html`<p>Cannot tell yet. No sample calls are available.</p>`
            }
            <p class="meta">Upstream permissions are unknown.</p>
            ${
              preview
                ? html`<effective-access-preview
                    collapsed
                    .subject=${preview.subject}
                    .invitee=${preview.invitee}
                    .subjectName=${preview.subject.id}
                    .heldReview=${{ plan: true, request_id: plan.id, digest: plan.digest, revision: plan.review!.revision }}
                    @preview-denied=${this.lost}
                    @review-stale=${() => void this.load(this.offset)}
                  ></effective-access-preview>`
                : nothing
            }`
      )}
      ${
        plan.status === 'awaiting'
          ? html`<details>
              <summary>Reason for denying</summary>
              <input
                aria-label="Reason for denying (optional)"
                maxlength="500"
                .value=${this.reason}
                ?disabled=${this.busy}
                @input=${(event: Event) => {
                  this.reason = (event.target as HTMLInputElement).value;
                }}
              />
            </details>`
          : nothing
      }
      ${this.canAudit && plan.decision_audit_id ? html`<a href=${auditHref(plan.decision_audit_id)}>Decision details</a>` : nothing}
      ${plan.items.map((row, index) => this.row(row, index))}
      ${plan.total > pageSize ? html`<nav aria-label="Changes"><button ?disabled=${this.busy || this.offset === 0} @click=${() => void this.load(this.offset - pageSize)}>Previous</button><span class="meta">${this.offset + 1}–${this.offset + plan.items.length} of ${plan.total}</span><button ?disabled=${this.busy || this.offset + pageSize >= plan.total} @click=${() => void this.load(this.offset + pageSize)}>Next</button></nav>` : nothing}
      ${this.busy ? html`<p role="status">Checking changes…</p>` : nothing}
      ${error}${this.actions(plan)}
    </section>`;
  }
}
