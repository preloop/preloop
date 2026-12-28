/**
 * A trusted held-call card: decide one request the server is holding.
 *
 * Everything on the card is read from the server's frozen request by id:
 * the exact targets, every changed field before and after, the acting
 * person, the other approvals it waits for and when it expires. Text in a
 * model reply that looks like a card is only ever rendered as text, and
 * typing "approve" never decides anything. Approve sends the digest of what
 * was shown, from the person's own signed-in session; a changed request is
 * refused by the server and has to be reviewed again.
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  outcomeLabel,
  sampleSentence,
  type AccessSample,
  type PlannedAccess,
} from './what-this-allows';
import { outcomeSentence } from './effective-access-preview';
import { customElement, property, state } from 'lit/decorators.js';

import { recordRead } from '../views/authed/record-list';
import { approvalStatusLabel } from '../utils/approvals';
import { statusBadge } from '../utils/status-badge';

interface FieldChange {
  field: string;
  before: unknown;
  after: unknown;
}

export interface HeldChange {
  id: string;
  target: string;
  version: string;
  changes: FieldChange[];
}

/** Outside content the agent had read, as the server recorded it. */
export interface HeldRead {
  operation_id: string;
  title: string;
  path: Record<string, string>;
}

export interface HeldCard {
  request_id: string;
  digest: string;
  expires_at: string;
  conversation_id: string;
  operation_id: string;
  /** Who thought of the change: the person in their words, or the agent. */
  proposer: 'person' | 'agent';
  /** The reviewed name of the operation, from the server. */
  title?: string | null;
  read: HeldRead[];
  changes: HeldChange[];
  workflows: string[];
  workflow_required: boolean;
  can_approve: boolean;
  can_decide: boolean;
  can_audit: boolean;
  revision: string;
  actor: string;
  preview: {
    subject: { kind: 'invitee'; id: string };
    invitee: PlannedAccess;
    samples: AccessSample[];
  } | null;
}

export type Decision = 'committed' | 'cancelled';

const UPDATE_FLOW = 'update_flow_api_v1_flows__flow_id__put';
const INVITE = 'create_invitation_api_v1_invitations_post';

/** Whether a card turns exactly one flow off or on, and nothing else. */
function flowSwitch(
  card: Pick<HeldCard, 'operation_id' | 'changes'>
): 'pause' | 'resume' | null {
  const fields = card.changes?.[0]?.changes;
  if (
    card.operation_id !== UPDATE_FLOW ||
    card.changes.length !== 1 ||
    fields?.length !== 1 ||
    fields[0].field !== 'is_enabled'
  )
    return null;
  if (fields[0].before === true && fields[0].after === false) return 'pause';
  if (fields[0].before === false && fields[0].after === true) return 'resume';
  return null;
}

/**
 * The action a frozen operation performs. A pause, a resume and an
 * invitation have the console's own words. Any other change is named by the
 * server's reviewed title of the operation, never by the agent.
 */
export function heldTitle(
  card: Pick<HeldCard, 'operation_id' | 'changes' | 'title'>
): string {
  const flow = flowSwitch(card);
  if (flow) return flow === 'pause' ? 'Pause a flow' : 'Resume a flow';
  if (card.operation_id === INVITE) return 'Invite a person';
  return card.title?.trim() || 'Agent change';
}

/** How many of the agent's reads a card names before folding the rest. */
const READS_SHOWN = 8;

/** One thing the agent had read, by the operation's name and its ids. */
export function readLabel(read: HeldRead): string {
  const ids = Object.values(read.path ?? {}).join(', ');
  return ids ? `${read.title} · ${ids}` : read.title;
}

function shown(value: unknown): string {
  if (value === null || value === undefined || value === 'Absent') return '—';
  if (typeof value === 'boolean') return value ? 'On' : 'Off';
  if (Array.isArray(value)) return value.map(shown).join(', ') || '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function minutesLeft(expires: string, now: number): number {
  return Math.max(0, Math.ceil((Date.parse(expires) - now) / 60000));
}

@customElement('agent-approval')
export class AgentApproval extends LitElement {
  @property({ attribute: 'request-id' }) requestId = '';
  @property({ attribute: 'conversation-id' }) conversationId = '';

  @state() private card: HeldCard | null = null;
  @state() private loading = true;
  @state() private error = '';
  @state() private busy: 'approve' | 'deny' | '' = '';
  @state() private decided: Decision | null = null;
  private auditId = '';
  @state() private reason = '';
  @state() private expired = false;
  @state() private retry = false;
  private timer?: number;
  private detach?: () => void;

  private generation = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        overflow-wrap: anywhere;
      }
      section {
        padding: 12px 0;
        border-top: 1px solid var(--console-hairline);
      }
      .head {
        display: flex;
        align-items: center;
        gap: 10px;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      p {
        margin: 6px 0;
        font-size: var(--console-text-body);
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      dl {
        margin: 8px 0 0;
      }
      .object {
        padding: 6px 0;
        border-top: 1px solid var(--console-hairline);
      }
      dt {
        font-weight: 600;
        overflow-wrap: anywhere;
      }
      dd {
        margin: 2px 0 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        overflow-wrap: anywhere;
      }
      .actions {
        display: flex;
        gap: 8px;
        margin-top: 10px;
        flex-wrap: wrap;
        align-items: center;
      }
      .slot {
        min-height: 120px;
      }
      a {
        color: var(--console-link-color);
        text-decoration: none;
      }
      a:hover {
        text-decoration: underline;
      }

      .sample {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: flex-start;
        padding-block: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
      }
      .sample > div {
        flex: 1;
        min-width: 0;
      }
      .sample p {
        margin: 2px 0 0;
      }
      .actions {
        position: sticky;
        /* Above a message box that sticks to the same edge. */
        bottom: var(--session-dock, 0px);
        background: var(--console-surface);
        padding-block: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
      }
      .actions a {
        margin-inline-start: auto;
      }
      h3 {
        font-size: var(--console-text-card-title);
        margin: var(--sl-spacing-medium) 0 var(--sl-spacing-x-small);
      }
      summary {
        cursor: pointer;
        padding-block: var(--sl-spacing-x-small);
      }
      textarea {
        display: block;
        width: 100%;
        box-sizing: border-box;
        font: inherit;
        color: var(--sl-input-color);
        background: var(--sl-input-background-color);
        padding: var(--sl-spacing-small);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-border-radius-medium);
        resize: vertical;
      }
      .stroke {
        background: var(--console-hairline);
        height: 1em;
        margin: var(--sl-spacing-small) 0;
        border-radius: var(--sl-border-radius-small);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button,
        effective-access-preview {
          --sl-input-height-small: 44px;
        }
        summary {
          line-height: 44px;
          padding-block: 0;
        }
        a {
          display: flex;
          align-items: center;
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.detach = currentConsoleSession()?.cache.onDispose(this.lost);
    void this.load();
  }

  disconnectedCallback(): void {
    this.detach?.();
    this.clear();
    super.disconnectedCallback();
  }

  protected updated(changed: Map<string, unknown>): void {
    if (
      ['requestId', 'conversationId'].some(
        (key) => changed.has(key) && changed.get(key) !== undefined
      )
    ) {
      this.clear();
      void this.load();
    }
  }

  private clear(): void {
    this.generation++;
    clearTimeout(this.timer);
    this.card = this.decided = null;
    this.auditId = '';
    this.busy = this.reason = this.error = '';
    this.expired = this.retry = this.loading = false;
  }

  private lost = (): void => {
    this.clear();
    this.error = 'You are not a current decider for this request.';
  };

  private stale = (): void => {
    this.clear();
    this.error = 'This request changed. Review the new request.';
    this.retry = true;
  };

  private tick = (): void => {
    if (!this.card) return;
    const remaining = Date.parse(this.card.expires_at) - Date.now();
    this.expired = !(remaining > 0);
    this.requestUpdate();
    if (!this.expired)
      this.timer = window.setTimeout(this.tick, Math.min(remaining, 60000));
  };

  /** Only a fresh read can restore controls after an uncertain decision. */
  async load(): Promise<void> {
    const generation = ++this.generation;
    this.loading = !this.card;
    this.retry = false;
    try {
      const card = await recordRead<HeldCard>(
        '/agent/holds/' + encodeURIComponent(this.requestId)
      );
      if (generation !== this.generation) return;
      if (
        card.request_id !== this.requestId ||
        !card.conversation_id ||
        (this.conversationId && card.conversation_id !== this.conversationId) ||
        !card.actor ||
        typeof card.can_decide !== 'boolean' ||
        typeof card.can_approve !== 'boolean' ||
        typeof card.workflow_required !== 'boolean' ||
        !Number.isFinite(Date.parse(card.expires_at)) ||
        !/^[a-f0-9]{64}$/.test(card.digest) ||
        !/^[a-f0-9]{64}$/.test(card.revision) ||
        !card.changes?.length ||
        !card.changes.every(
          (change) =>
            change.id &&
            change.target &&
            change.version &&
            change.changes?.length &&
            change.changes.every(
              (item) => item.field && 'before' in item && 'after' in item
            )
        ) ||
        !Array.isArray(card.workflows) ||
        !['person', 'agent'].includes(card.proposer) ||
        !Array.isArray(card.read) ||
        !card.read.every(
          (read) =>
            read &&
            typeof read.title === 'string' &&
            read.title &&
            Object.values(read.path ?? {}).every(
              (value) => typeof value === 'string'
            )
        ) ||
        (card.preview &&
          (card.preview.subject?.kind !== 'invitee' ||
            card.preview.subject.id !== card.changes[0].id ||
            !card.preview.invitee ||
            !Array.isArray(card.preview.samples) ||
            card.preview.samples.length > 5 ||
            !card.preview.samples.every(
              (s) =>
                s.tool_id &&
                s.tool_name &&
                s.preview?.scope === 'proposed' &&
                s.preview.credential &&
                outcomeLabel(s.preview.outcome)
            )))
      )
        throw Error();
      if (!card.can_decide) return this.lost();
      this.card = card;
      this.error = '';
      clearTimeout(this.timer);
      this.tick();
    } catch (error) {
      if (generation !== this.generation) return;
      const status = (error as { status?: number }).status;
      if (status === 401 || status === 403) return this.lost();
      this.card = null;
      this.retry = status !== 404;
      this.error =
        status === 404
          ? 'No changes are waiting for your decision.'
          : status === 409
            ? 'This request changed. Review the new request.'
            : 'Could not load Approve change.';
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private canApprove(card: HeldCard): boolean {
    if (!card.can_approve || card.workflow_required || card.workflows.length)
      return false;
    // An invitation is approved only beside its access preview. Every other
    // card shows its whole effect in the fields above.
    if (card.operation_id === INVITE)
      return !!card.preview && card.changes.length === 1;
    return true;
  }

  private async decide(approve: boolean): Promise<void> {
    const card = this.card;
    if (
      !card?.can_decide ||
      this.busy ||
      this.expired ||
      Date.parse(card.expires_at) <= Date.now() ||
      (approve && !this.canApprove(card))
    )
      return;
    const generation = this.generation;
    this.busy = approve ? 'approve' : 'deny';
    this.error = '';
    try {
      const result = await recordRead<{
        request_id: string;
        conversation_id: string;
        digest: string;
        revision: string;
        status: Decision;
        decision: string;
        audit_id?: string;
        receipts: { object_id: string; audit_id: string }[];
      }>('/agent/holds/' + encodeURIComponent(card.request_id), undefined, {
        digest: card.digest,
        revision: card.revision,
        approve,
        ...(!approve && this.reason.trim()
          ? { reason: this.reason.trim() }
          : {}),
      });
      if (generation !== this.generation) return;
      const status: Decision = approve ? 'committed' : 'cancelled';
      if (
        result.request_id !== card.request_id ||
        result.conversation_id !== card.conversation_id ||
        result.digest !== card.digest ||
        result.revision !== card.revision ||
        result.status !== status ||
        result.decision !== (approve ? 'approved' : 'denied') ||
        !Array.isArray(result.receipts) ||
        (approve
          ? result.receipts.length !== card.changes.length ||
            new Set(result.receipts.map((r) => r.audit_id)).size !==
              card.changes.length ||
            !card.changes.every(
              (c, i) =>
                result.receipts[i].object_id === c.id &&
                result.receipts[i].audit_id
            )
          : !result.audit_id || !!result.receipts.length)
      )
        throw Error();
      this.auditId = approve ? result.receipts[0].audit_id : result.audit_id!;
      this.decided = status;
      clearTimeout(this.timer);
      this.dispatchEvent(
        new CustomEvent('agent-decided', {
          detail: { request_id: card.request_id, status },
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      if (generation !== this.generation) return;
      const status = (error as { status?: number }).status;
      if (status === 401 || status === 403) return this.lost();
      if (status === 409) return this.stale();
      this.clear();
      this.retry = status !== 404;
      this.error =
        status === 404
          ? 'This request was already decided or expired.'
          : 'Could not verify yet. Check again.';
    } finally {
      if (generation === this.generation) this.busy = '';
    }
  }

  private renderPreview(card: HeldCard): unknown {
    const flow = flowSwitch(card);
    if (flow)
      return html`<p>
        ${flow === 'pause' ? 'New runs will pause.' : 'New runs can start again.'}
        Access stays the same.
      </p>`;
    if (card.operation_id !== INVITE)
      return html`<p data-testid="approval-effect">
        Approving sends exactly the fields shown above. What follows from them
        is not listed here.
      </p>`;
    const draft = card.preview;
    return html`<h3>What this allows</h3>
      ${
        draft &&
        draft.subject.kind === 'invitee' &&
        draft.subject.id === card.changes[0].id
          ? html`${
                draft.samples.length
                  ? draft.samples.map((sample) => {
                      const { action, rest } = sampleSentence(
                        sample,
                        'the invitee'
                      );
                      const outcome = sample.preview.outcome;
                      return html`<div class="sample">
                        <div>
                          <strong>${action}</strong>
                          <p class="meta">
                            ${outcome === 'indeterminate' ? outcomeSentence(sample.preview) : rest}
                          </p>
                        </div>
                        ${statusBadge(outcomeLabel(outcome), outcome === 'allowed' ? 'success' : outcome === 'approval_required' ? 'warning' : 'neutral')}
                      </div>`;
                    })
                  : html`<p class="meta">
                      Cannot tell yet. No sample calls are available.
                    </p>`
              }
              <p class="meta">Upstream permissions are unknown.</p>
              <effective-access-preview
                collapsed
                .subject=${draft.subject}
                .invitee=${draft.invitee}
                .subjectName=${draft.subject.id}
                .heldReview=${{ request_id: card.request_id, digest: card.digest, revision: card.revision }}
                @preview-denied=${this.lost}
                @review-stale=${this.stale}
              ></effective-access-preview>`
          : html`<p class="meta">
              Cannot tell yet. An account admin can check the proposed access.
            </p>`
      } `;
  }

  render() {
    if (this.decided && this.card)
      return html`<section role="status" data-testid="approval-decided">
        <p>
          ${this.decided === 'committed' ? 'Approved and applied.' : 'Denied. Nothing changed.'}
          ${this.card.can_audit ? html`<a href=${'/console/audit?entry=' + encodeURIComponent(this.auditId)}>Details</a>` : nothing}
        </p>
      </section>`;
    if (this.loading)
      return html`<section class="slot" aria-busy="true">
        <div class="head">Approve change</div>
        <div class="stroke"></div>
        <div class="stroke"></div>
      </section>`;
    const card = this.card;
    if (!card)
      return html`<section role="status">
        <p class="meta">${this.error}</p>
        ${this.retry ? html`<sl-button size="small" @click=${() => void this.load()}>Check again</sl-button>` : nothing}
      </section>`;
    const extra = card.workflow_required || card.workflows.length > 0;
    return html`<section
      aria-labelledby="title-${card.request_id}"
      data-testid="approval-card"
    >
      <div class="head" id="title-${card.request_id}">
        ${statusBadge(this.expired ? approvalStatusLabel('expired') : 'Held', this.expired ? 'neutral' : 'warning')}
        ${heldTitle(card)}
      </div>
      <p class="meta">
        Acts as ${card.actor} ·
        ${this.expired ? approvalStatusLabel('expired') : 'Waiting for you · expires in ' + minutesLeft(card.expires_at, Date.now()) + ' min'}.
        The built-in rule needs your OK. Otherwise nothing changes.
      </p>
      <p data-testid="approval-proposer">
        ${card.proposer === 'agent' ? 'Proposed by the agent.' : 'You asked for this.'}
        ${
          card.read.length
            ? html`<span data-testid="approval-read"
                  >The agent had read:
                  ${card.read.slice(0, READS_SHOWN).map(readLabel).join('; ')}${
                    card.read.length > READS_SHOWN ? ';' : '.'
                  }</span
                >${
                  card.read.length > READS_SHOWN
                    ? html`<details data-testid="approval-read-more">
                        <summary>
                          and ${card.read.length - READS_SHOWN} more
                        </summary>
                        ${card.read.slice(READS_SHOWN).map(readLabel).join('; ')}.
                      </details>`
                    : nothing
                }`
            : nothing
        }
      </p>
      <dl>
        ${card.changes.map(
          (object) =>
            html`<div class="object">
              <dt>${object.target}</dt>
              ${object.changes.map((item) => html`<dd>${item.field} · ${shown(item.before)} → ${shown(item.after)}</dd>`)}
            </div>`
        )}
      </dl>

      ${
        extra
          ? html`<p data-testid="approval-workflows">
              Waiting for independent approval. This card cannot verify the
              other approvers’ decisions and your OK cannot replace theirs.
            </p>`
          : nothing
      }
      ${this.expired ? nothing : this.renderPreview(card)}
      <details class="meta">
        <summary>Request details</summary>
        ${
          card.preview
            ? html`<p>
                ${card.preview.invitee.no_tools ? 'No tools.' : card.preview.invitee.tool_set_id ? 'Tool set ' + card.preview.invitee.tool_set_id : 'No direct tool set.'}
                New invitees have no calls in the last 30 days. Examples use
                current rules and tools.
              </p>`
            : nothing
        }
        <p>Request ${card.request_id}</p>
        <p>Expires ${new Date(card.expires_at).toLocaleString()}</p>
        ${card.changes.map((change) => html`<p>${change.target} · ${change.version}</p>`)}
      </details>
      ${
        !this.expired
          ? html`<details class="meta">
              <summary>Reason for denying (optional)</summary>
              <label
                >Reason<textarea
                  rows="2"
                  maxlength="500"
                  .value=${this.reason}
                  ?disabled=${!!this.busy}
                  @input=${(event: Event) => (this.reason = (event.target as HTMLTextAreaElement).value)}
                ></textarea>
              </label>
            </details>`
          : nothing
      }
      <div class="actions">
        ${
          this.expired
            ? nothing
            : html` <sl-button
                  variant="primary"
                  size="small"
                  data-testid="approval-approve"
                  ?disabled=${!this.canApprove(card) || !!this.busy}
                  ?loading=${this.busy === 'approve'}
                  @click=${() => void this.decide(true)}
                  >Approve</sl-button
                >
                <sl-button
                  size="small"
                  data-testid="approval-deny"
                  ?disabled=${!!this.busy}
                  ?loading=${this.busy === 'deny'}
                  @click=${() => void this.decide(false)}
                  >Deny</sl-button
                >`
        }
        ${card.can_audit ? html`<a href=${'/console/audit?conversation_id=' + encodeURIComponent(card.conversation_id)}>Details</a>` : nothing}
      </div>
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-approval': AgentApproval;
  }
}
