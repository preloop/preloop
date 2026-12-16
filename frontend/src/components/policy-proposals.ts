import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { formatFutureRelativeTime } from '../utils/date';
import { confirmDialog, showToast } from './confirm-dialog';
import consoleStyles from '../styles/console-styles.css?inline';

interface Proposal {
  kind: 'policy_change';
  id: string;
  proposer: Record<string, string>;
  expires_at: string;
  status: string;
  summary: {
    added: number;
    changed: number;
    removed: number;
    loosens: boolean;
  };
  diff: {
    changes: Array<{ path: string; old_value: unknown; new_value: unknown }>;
  };
  checks: {
    schema: string;
    examples: Array<{ label: string; before: string; after: string }>;
    warnings: string[];
  };
  simulation: {
    days: number;
    sampled: number;
    compared: number;
    changed: number;
  };
}

const endpoint = REST_API_PREFIX + '/policies/proposals';

/** Policy reviews never participate in tool-call bulk actions. */
@customElement('policy-proposals')
export class PolicyProposals extends LitElement {
  @state() private rows: Proposal[] = [];
  @state() private busy = false;
  @state() private error = '';
  @state() private more = false;
  private focusId = new URLSearchParams(location.search).get('proposal');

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
      @media (max-width: 640px) {
        .columns {
          grid-template-columns: minmax(0, 1fr);
        }
      }
    `,
  ];

  protected updated(): void {
    this.toggleAttribute('visible', Boolean(this.error || this.rows.length));
  }

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  private async load(): Promise<void> {
    this.error = '';
    const query = this.focusId
      ? 'proposal=' + encodeURIComponent(this.focusId)
      : 'offset=' + this.rows.length;
    try {
      const response = await fetchWithAuth(endpoint + '?' + query);
      if (response.status === 403) return;
      if (!response.ok) throw new Error();
      const page: Proposal[] = await response.json();
      if (!Array.isArray(page)) return;
      this.rows = [
        ...this.rows,
        ...page.filter((row) => row.kind === 'policy_change'),
      ];
      this.more = !this.focusId && page.length === 50;
      if (this.focusId && !page.length)
        this.error = 'This policy proposal is unavailable.';
    } catch {
      this.error = 'Could not load policy proposals.';
    }
  }

  private async decide(row: Proposal, apply: boolean): Promise<void> {
    if (this.busy || !this.isConnected) return;
    this.busy = true;
    const label = apply ? 'Apply' : 'Decline';
    try {
      if (
        !(await confirmDialog({
          title: label + ' this policy change?',
          message: apply
            ? 'This will update the live policy.'
            : 'The live policy will stay unchanged.',
          detail:
            apply && row.summary.loosens
              ? 'This change may loosen access.'
              : undefined,
          confirmLabel: label,
          variant: apply ? 'primary' : 'danger',
        }))
      )
        return;
      // A confirmation can outlive the account or the review surface.
      if (!this.isConnected || !this.rows.includes(row)) return;
      const response = await fetchWithAuth(
        endpoint +
          '/' +
          encodeURIComponent(row.id) +
          (apply ? '/apply' : '/decline'),
        { method: 'POST' }
      );
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        this.error =
          typeof body.detail === 'string'
            ? body.detail
            : 'Could not record this decision.';
        if (response.status === 409 && !response.headers.has('Retry-After'))
          this.rows = this.rows.map((r) =>
            r === row ? { ...row, status: 'Conflict' } : r
          );
        return;
      }
      this.rows = this.rows.filter((r) => r !== row);
      this.error = '';
      showToast(
        apply ? 'Policy change applied' : 'Policy change declined',
        'success'
      );
      if (apply) this.dispatchEvent(new CustomEvent('policy-applied'));
    } catch {
      this.error =
        'Could not verify the decision. Refresh before trying again.';
    } finally {
      this.busy = false;
    }
  }

  private review(row: Proposal) {
    const { summary, simulation, checks } = row;
    const pending = row.status === 'pending';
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
    return html`<details ?open=${row.id === this.focusId}>
      <summary>
        <strong>Policy change</strong>
        ${summary.loosens ? html`<sl-badge class="chip" pill variant="warning">May loosen access</sl-badge>` : nothing}
        ${summary.added} rules added · ${summary.changed} changed ·
        ${summary.removed} removed
        <div class="meta">
          ${principal} ${identity?.slice(0, 8)} ·
          ${pending ? html`<span title=${row.expires_at}>Expires ${formatFutureRelativeTime(row.expires_at)}</span>` : row.status}
        </div>
      </summary>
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
      ${
        pending
          ? html`<div class="actions">
              <sl-button
                variant="primary"
                ?disabled=${this.busy}
                @click=${() => this.decide(row, true)}
                >Apply</sl-button
              >
              <sl-button
                variant="danger"
                outline
                ?disabled=${this.busy}
                @click=${() => this.decide(row, false)}
                >Decline</sl-button
              >
            </div>`
          : nothing
      }
    </details>`;
  }

  render() {
    return html`${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
    ${
      this.rows.length
        ? html`<sl-card
            >${repeat(
              this.rows,
              (row) => row.id,
              (row) => this.review(row)
            )}
            ${this.more ? html`<sl-button @click=${() => this.load()}>Load more proposals</sl-button>` : nothing}</sl-card
          >`
        : nothing
    }`;
  }
}
