/**
 * "In this case" blocks of a session: Asked by, Rules evaluated, Result, Cost
 * and Record. One read (`/cases/session/:id`) supplies all five; each block
 * names what is missing or hidden instead of guessing, and nothing here ever
 * shows held arguments or transcript text beyond the stored summary.
 *
 * Below the medium breakpoint the blocks fold into one disclosure, like the
 * case's own links.
 */
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import consoleStyles from '../styles/console-styles.css?inline';
import type { SessionCase } from '../session-reader-api';
import { retentionText } from '../work-case-api';
import { formatRelativeTime } from '../utils/date';

const MEDIUM = '(max-width: 1099px)';

const STATE_WORDS: Record<SessionCase['result']['state'], string> = {
  live: 'Running now.',
  idle: 'Idle, waiting for a prompt.',
  ended: 'Ended.',
};

const HELD_WORDS: Record<string, string> = {
  pending: 'Waiting',
  approved: 'Approved',
  declined: 'Declined',
  denied: 'Declined',
  expired: 'Expired',
  cancelled: 'Cancelled',
};

/** Held-call chip; literal variants keep the chip palette reviewable. */
function heldChip(status: string) {
  const label = HELD_WORDS[status] ?? status;
  if (status === 'approved')
    return html`<sl-badge pill variant="success">${label}</sl-badge>`;
  if (status === 'pending')
    return html`<sl-badge pill variant="warning">${label}</sl-badge>`;
  return html`<sl-badge pill variant="neutral">${label}</sl-badge>`;
}

function plural(count: number, one: string, many: string): string {
  return count.toLocaleString() + ' ' + (count === 1 ? one : many);
}

/** "Jane Doe · Claude Code · Agent sign-in", or what is missing. */
export function askedByText(data: SessionCase['asked_by']): string {
  if (data.missing) return 'Not recorded for this session.';
  const parts: string[] = [];
  if (data.person) parts.push(data.person);
  else if (data.person_hidden) parts.push('A member outside your view');
  if (data.connection) parts.push(data.connection);
  if (data.sign_in) parts.push(data.sign_in);
  return parts.join(' · ');
}

/** "3 held calls · 1 approved · 1 declined · 1 waiting". */
export function rulesText(rules: SessionCase['rules']): string {
  if (!rules.total) return 'No rule held a call in this session.';
  const parts = [plural(rules.total, 'held call', 'held calls')];
  if (rules.approved) parts.push(rules.approved.toLocaleString() + ' approved');
  if (rules.declined) parts.push(rules.declined.toLocaleString() + ' declined');
  if (rules.pending) parts.push(rules.pending.toLocaleString() + ' waiting');
  if (rules.other)
    parts.push(rules.other.toLocaleString() + ' expired or cancelled');
  return parts.join(' · ');
}

/** Spend with its unit and coverage, or why it is not shown. */
export function costText(cost: SessionCase['cost']): string {
  if (!cost.visible) return 'Spend needs permission to view cost.';
  if (!cost.metered) return 'Not metered: no model requests were recorded.';
  const requests = plural(cost.requests, 'model request', 'model requests');
  if (cost.estimated_cost === null)
    return requests + ' · No price is known for them.';
  const amount =
    'Est. ' +
    cost.estimated_cost.toFixed(cost.estimated_cost < 1 ? 4 : 2) +
    ' ' +
    cost.currency;
  return amount + ' · ' + requests;
}

@customElement('session-case-blocks')
export class SessionCaseBlocks extends LitElement {
  @property({ attribute: false }) data: SessionCase | null = null;
  @property({ type: Boolean }) loading = false;
  @property({ type: Boolean }) failed = false;
  @property({ attribute: false }) retry?: () => void;
  @state() private medium = false;
  private media?: MediaQueryList;
  private readonly onMedia = (event: { matches: boolean }): void => {
    this.medium = event.matches;
  };

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      .card {
        padding: 12px 16px;
      }
      section + section {
        margin-top: 12px;
      }
      h3 {
        margin: 0 0 4px;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        font-weight: 600;
        text-transform: none;
      }
      p {
        margin: 0;
        overflow-wrap: anywhere;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      ul {
        list-style: none;
        margin: 6px 0 0;
        padding: 0;
      }
      li {
        display: flex;
        align-items: center;
        gap: 8px;
        min-height: 32px;
      }
      li a {
        flex: 1;
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .summary {
        margin-top: 4px;
        display: -webkit-box;
        -webkit-line-clamp: 4;
        -webkit-box-orient: vertical;
        overflow: hidden;
      }
      .stroke {
        display: block;
        height: 12px;
        width: 70%;
        border-radius: 6px;
        background: var(--console-skeleton, rgba(127, 127, 127, 0.12));
      }
      button {
        font: inherit;
        color: var(--sl-color-primary-600);
        background: none;
        border: none;
        cursor: pointer;
        padding: 0;
        min-height: 32px;
      }
      details > summary {
        cursor: pointer;
        min-height: 32px;
        display: flex;
        align-items: center;
      }
      @media (max-width: 767px), (pointer: coarse) {
        li,
        button,
        details > summary {
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.media = matchMedia(MEDIUM);
    this.medium = this.media.matches;
    this.media.addEventListener('change', this.onMedia);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.media?.removeEventListener('change', this.onMedia);
  }

  private block(id: string, title: string, body: unknown): unknown {
    return html`<section data-block=${id}>
      <h3>${title}</h3>
      ${body}
    </section>`;
  }

  private renderBlocks(): unknown {
    const data = this.data;
    if (!data) {
      if (this.failed)
        return html`<p class="meta" role="alert">
          Case details could not load.
          ${this.retry ? html`<button type="button" @click=${this.retry}>Retry</button>` : nothing}
        </p>`;
      return ['asked', 'rules', 'result', 'cost', 'record'].map((id) =>
        this.block(
          id,
          {
            asked: 'Asked by',
            rules: 'Rules evaluated',
            result: 'Result',
            cost: 'Cost',
            record: 'Record',
          }[id]!,
          html`<span class="stroke" data-skeleton-row></span>`
        )
      );
    }
    const { rules, result, cost, record } = data;
    return html`
      ${this.block('asked', 'Asked by', html`<p>${askedByText(data.asked_by)}</p>`)}
      ${this.block(
        'rules',
        'Rules evaluated',
        html`<p>${rulesText(rules)}</p>
          ${
            rules.total && !rules.can_open
              ? html`<p class="meta">
                  Which rules held them needs permission to view approvals.
                </p>`
              : nothing
          }
          ${
            rules.rows.length
              ? html`<ul>
                  ${rules.rows.map(
                    (row) =>
                      html`<li>
                        <a href=${row.href}
                          >${row.tool_name}${row.rule_name ? ' · ' + row.rule_name : ''}</a
                        >
                        ${heldChip(row.status)}
                      </li>`
                  )}
                </ul>`
              : nothing
          }
          ${
            rules.total > rules.rows.length && rules.href
              ? html`<p class="meta">
                  <a href=${rules.href}>All decisions</a>
                </p>`
              : nothing
          }`
      )}
      ${this.block(
        'result',
        'Result',
        html`<p>
            ${STATE_WORDS[result.state]}
            ${result.ended_at ? html`<span class="meta">${formatRelativeTime(result.ended_at)}</span>` : nothing}
          </p>
          ${result.stop_reason ? html`<p class="meta">Stopped: ${result.stop_reason.replace(/_/g, ' ')}</p>` : nothing}
          ${
            result.summary
              ? html`<p class="summary">${result.summary}</p>`
              : html`<p class="meta">No summary was recorded.</p>`
          }
          ${
            result.run_href
              ? html`<p class="meta">
                  <a href=${result.run_href}
                    >Run · ${result.run_status?.toLowerCase()}</a
                  >
                </p>`
              : nothing
          }`
      )}
      ${this.block(
        'cost',
        'Cost',
        html`<p>${costText(cost)}</p>
          ${
            cost.visible && cost.unpriced_requests
              ? html`<p class="meta">
                  ${plural(cost.unpriced_requests, 'request has', 'requests have')}
                  no price, so the estimate is a lower bound.
                </p>`
              : nothing
          }
          ${
            cost.visible && cost.metered && cost.spend_href
              ? html`<p class="meta"><a href=${cost.spend_href}>Spend</a></p>`
              : nothing
          }`
      )}
      ${this.block(
        'record',
        'Record',
        html`<p>${retentionText(record)}</p>
          ${
            !record.can_open
              ? html`<p class="meta">
                  Opening the record needs permission to view audit logs.
                </p>`
              : record.missing
                ? html`<p class="meta">
                    No audit events name this session yet.
                  </p>`
                : html`<ul>
                    ${record.events.slice(0, 3).map(
                      (event) =>
                        html`<li>
                          <a href=${event.href}
                            >${event.action.replace(/_/g, ' ')}</a
                          >
                          <span class="meta"
                            >${formatRelativeTime(event.timestamp)}</span
                          >
                        </li>`
                    )}
                  </ul>`
          }
          ${
            record.can_open && record.href
              ? html`<p class="meta">
                  <a href=${record.href} data-testid="session-record-link"
                    >Open in the audit log</a
                  >
                </p>`
              : nothing
          }`
      )}
    `;
  }

  render(): unknown {
    const body = this.renderBlocks();
    if (this.medium)
      return html`<details class="card" data-testid="session-case-blocks">
        <summary>Asked by, rules, result, cost and record</summary>
        ${body}
      </details>`;
    return html`<div
      class="card"
      data-testid="session-case-blocks"
      aria-busy=${String(this.loading && !this.data)}
    >
      ${body}
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'session-case-blocks': SessionCaseBlocks;
  }
}
