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
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import { recordRead } from '../views/authed/record-list';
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

export interface HeldCard {
  request_id: string;
  digest: string;
  expires_at: string;
  conversation_id: string;
  operation_id: string;
  changes: HeldChange[];
  workflows: string[];
}

export type Decision = 'committed' | 'cancelled';

/** The action a frozen operation performs, in the console's words. */
export function heldTitle(card: Pick<HeldCard, 'operation_id'>): string {
  if (card.operation_id.startsWith('update_flow')) return 'Pause a flow';
  if (card.operation_id.startsWith('create_invitation'))
    return 'Invite a person';
  return 'Agent change';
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
  /** Display name of the signed-in person, who is also the acting identity. */
  @property() person = '';

  @state() private card: HeldCard | null = null;
  @state() private loading = true;
  @state() private error = '';
  @state() private busy: 'approve' | 'deny' | '' = '';
  @state() private decided: Decision | null = null;
  @state() private changed = false;

  private generation = 0;

  static styles = css`
    :host {
      display: block;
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
  `;

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  updated(changed: Map<string, unknown>): void {
    if (changed.has('requestId') && changed.get('requestId') !== undefined)
      void this.load();
  }

  /** Read the frozen request again, e.g. after another view decided it. */
  async load(): Promise<void> {
    const generation = ++this.generation;
    this.loading = !this.card;
    try {
      const card = await recordRead<HeldCard>(
        '/agent/holds/' + encodeURIComponent(this.requestId)
      );
      if (generation !== this.generation) return;
      if (this.card && this.card.digest !== card.digest) this.changed = true;
      this.card = card;
      this.error = '';
    } catch (error) {
      if (generation !== this.generation) return;
      const status = (error as { status?: number }).status;
      this.card = null;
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

  private async decide(approve: boolean): Promise<void> {
    const card = this.card;
    if (!card || this.busy) return;
    this.busy = approve ? 'approve' : 'deny';
    this.error = '';
    try {
      const result = await recordRead<{ status?: string }>(
        '/agent/holds/' + encodeURIComponent(card.request_id),
        undefined,
        { digest: card.digest, approve }
      );
      const status: Decision = approve ? 'committed' : 'cancelled';
      if (result.status !== status) throw Error();
      this.decided = status;
      this.dispatchEvent(
        new CustomEvent('agent-decided', {
          detail: { request_id: card.request_id, status },
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      const status = (error as { status?: number }).status;
      if (status === 409) {
        this.changed = true;
        this.error =
          error instanceof Error && error.message
            ? error.message
            : 'This request changed. Review the new request.';
        void this.load();
      } else if (status === 404) {
        this.card = null;
        this.error = 'This request was already decided or expired.';
      } else this.error = 'Could not verify yet. Check again.';
    } finally {
      this.busy = '';
    }
  }

  render() {
    if (this.decided && this.card)
      return html`<section data-testid="approval-decided">
        <p>
          ${
            this.decided === 'committed'
              ? `Approved: ${heldTitle(this.card).toLowerCase()}.`
              : `Denied: ${heldTitle(this.card).toLowerCase()}. Nothing changed.`
          }
        </p>
      </section>`;
    if (this.loading)
      return html`<section class="slot" aria-busy="true">
        <div class="head">${statusBadge('Held', 'warning')} Approve change</div>
      </section>`;
    const card = this.card;
    if (!card)
      return html`<section role="status">
        <p class="meta">${this.error}</p>
      </section>`;
    const extra = card.workflows.length > 0;
    const now = Date.now();
    return html`<section
      aria-labelledby="title-${card.request_id}"
      data-testid="approval-card"
    >
      <div class="head" id="title-${card.request_id}">
        ${statusBadge('Held', 'warning')} ${heldTitle(card)}
      </div>
      <p>
        Acts as ${this.person || 'you'}, within your access. Agent changes to
        people, rules, credentials and limits need your OK.
      </p>
      <p class="meta">
        Waiting for you · expires in ${minutesLeft(card.expires_at, now)} min ·
        if nobody decides, nothing changes.
      </p>
      ${
        this.changed
          ? html`<p role="alert">
              This request changed. Review the new request.
            </p>`
          : nothing
      }
      <dl>
        ${card.changes.map(
          (object) =>
            html`<div class="object">
              <dt>${object.target}</dt>
              ${object.changes.map(
                (item) =>
                  html`<dd>
                    ${item.field}: ${shown(item.before)} → ${shown(item.after)}
                  </dd>`
              )}
            </div>`
        )}
      </dl>
      ${
        extra
          ? html`<p class="meta" data-testid="approval-workflows">
              This request also waits for
              ${
                card.workflows.length === 1
                  ? 'an approval workflow'
                  : `${card.workflows.length} approval workflows`
              }.
              Their approvers decide in Inbox; your OK cannot replace theirs.
            </p>`
          : nothing
      }
      ${
        this.error && !this.changed
          ? html`<p role="alert">${this.error}</p>`
          : nothing
      }
      <div class="actions">
        <sl-button
          variant="primary"
          size="small"
          data-testid="approval-approve"
          ?disabled=${extra || !!this.busy}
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
        >
        <a
          href=${
            '/console/audit?conversation_id=' +
            encodeURIComponent(card.conversation_id)
          }
          >Details</a
        >
      </div>
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-approval': AgentApproval;
  }
}
