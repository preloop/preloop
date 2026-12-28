/**
 * "In this case" blocks of a session: Asked by, Rules evaluated, Result, Cost
 * and Record. One read (`/cases/session/:id`) supplies all five; each block
 * names what is missing or hidden instead of guessing, and nothing here ever
 * shows held arguments or transcript text beyond the stored summary.
 *
 * The blocks render inside the case's "In this case" card (its
 * `case-blocks` slot), so they fold with the case's links below medium.
 */
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { costLabel } from '../utils/cost-label';
import consoleStyles from '../styles/console-styles.css?inline';
import type { SessionCase } from '../session-reader-api';
import {
  SESSION_SUMMARIES_HREF,
  summariesOffClause,
} from '../session-summary-api';
import { formatEstimate, retentionText } from '../work-case-api';
import { formatRelativeTime } from '../utils/date';
import { summaryRefusal } from '../utils/session-summary';
import { agentText } from '../utils/agent-text';
import {
  approvedCallLabel,
  LOCAL_PROMPT_LABELS,
  NO_LONGER_WAITING,
} from '../utils/approvals';
import { agentMarkdownCss } from '../utils/markdown';
import { visibleLine } from '../utils/visible-text';
import { readRunOutput } from '../utils/run-output';
import './session-model-spend';

const STATE_WORDS: Record<SessionCase['result']['state'], string> = {
  live: 'Running now.',
  idle: 'Idle, waiting for a prompt.',
  ended: 'Ended.',
};

const HELD_WORDS: Record<string, string> = {
  pending: 'Waiting',
  approved: 'Approved',
  declined: 'Denied',
  denied: 'Denied',
  expired: 'Not answered',
  cancelled: 'Cancelled',
};

/** Held-call chip; literal variants keep the chip palette reviewable. */
function heldChip(row: SessionCase['rules']['rows'][number]) {
  const { status } = row;
  const notRun = approvedCallLabel(row);
  if (notRun)
    return html`<sl-badge pill variant="warning">${notRun}</sl-badge>`;
  if (row.agent_gone)
    return html`<sl-badge pill variant="neutral"
      >${NO_LONGER_WAITING}</sl-badge
    >`;
  const label = row.local_prompt
    ? LOCAL_PROMPT_LABELS[row.local_prompt]
    : (HELD_WORDS[status] ?? status);
  if (status === 'approved')
    return html`<sl-badge pill variant="success">${label}</sl-badge>`;
  if (status === 'pending')
    return html`<sl-badge pill variant="warning">${label}</sl-badge>`;
  return html`<sl-badge pill variant="neutral">${label}</sl-badge>`;
}

function plural(count: number, one: string, many: string): string {
  return count.toLocaleString() + ' ' + (count === 1 ? one : many);
}

/** One name for "Claude Code", "Claude code" and "claude_code ". */
function plainName(name: string | null | undefined): string {
  return (name ?? '')
    .trim()
    .toLowerCase()
    .replace(/[\s_-]+/g, ' ');
}

/** "Example member · Claude Code · Agent sign-in", or what is missing. */
export function askedByText(data: SessionCase['asked_by']): string {
  if (data.missing) return 'Not recorded for this session.';
  const parts: string[] = [];
  if (data.person) parts.push(data.person);
  else if (data.person_hidden) parts.push('A member outside your view');
  if (data.connection) parts.push(data.connection);
  if (data.sign_in && plainName(data.sign_in) !== plainName(data.connection))
    parts.push(data.sign_in);
  return parts.join(' · ');
}

/** "3 held calls · 1 approved · 1 denied · 1 waiting". */
export function rulesText(rules: SessionCase['rules']): string {
  if (!rules.total) return 'No rule held a call in this session.';
  const parts = [plural(rules.total, 'held call', 'held calls')];
  if (rules.approved) parts.push(rules.approved.toLocaleString() + ' approved');
  if (rules.declined) parts.push(rules.declined.toLocaleString() + ' denied');
  if (rules.pending) parts.push(rules.pending.toLocaleString() + ' waiting');
  if (rules.agent_gone)
    parts.push(rules.agent_gone.toLocaleString() + ' no longer waiting');
  if (rules.other)
    parts.push(rules.other.toLocaleString() + ' not answered or cancelled');
  return parts.join(' · ');
}

/** Spend with its unit and coverage, or why it is not shown. */
export function costText(cost: SessionCase['cost']): string {
  if (!cost.visible) return 'Spend needs permission to view cost.';
  if (!cost.metered) return 'Not metered: no model requests were recorded.';
  const failed = cost.failed_requests ?? 0;
  const requests =
    plural(cost.requests, 'model request', 'model requests') +
    (failed && failed < cost.requests
      ? ` · ${failed.toLocaleString()} failed`
      : '');
  if (cost.currency === 'MIXED') return requests + ' · Multiple currencies';
  // List prices are in USD, and covered use has no currency of its own.
  const covered = !!cost.subscription?.request_count;
  const currency = cost.currency || (covered ? 'USD' : null);
  if (!currency || (cost.unpriced_requests == null && !covered))
    return requests + ' · No price is known for them.';
  const format = (value: number): string => formatEstimate(value, currency);
  const label = costLabel(
    {
      amount: cost.estimated_cost,
      requests: cost.requests,
      unpriced: cost.unpriced_requests,
      failed: cost.failed_requests,
      covered: cost.subscription,
    },
    format,
    format
  );
  if (label.kind === 'unknown') return requests + ' · No cost was recorded.';
  return [label.text + (label.note ? ', ' + label.note : ''), requests].join(
    ' · '
  );
}

@customElement('session-case-blocks')
export class SessionCaseBlocks extends LitElement {
  @property({ attribute: false }) data: SessionCase | null = null;
  @property({ type: Boolean }) loading = false;
  @property({ type: Boolean }) failed = false;
  @property({ attribute: false }) retry?: () => void;

  static styles = [
    unsafeCSS(consoleStyles),
    unsafeCSS(agentMarkdownCss),
    css`
      :host {
        display: block;
      }
      .blocks {
        padding-bottom: 12px;
        margin-bottom: 8px;
        border-bottom: var(--console-card-border);
      }
      section + section {
        margin-top: 12px;
      }
      /* In the wide sidebar keep the links below the facts still as the
         skeleton fills. Reserve a heading and two lines per short answer.
         Longer evidence and decision lists can still grow naturally. */
      @media (min-width: 1100px) {
        section {
          min-block-size: calc(3lh + 12px);
        }
        /* The split by model is one more line, a pointer target high. */
        section[data-block='cost'] {
          min-block-size: calc(3lh + 44px);
        }
        section[data-block='rules'] {
          min-block-size: calc(2lh + 4px);
        }
      }
      h3 {
        margin: 0 0 4px;
        font-size: inherit;
        font-weight: 600;
      }
      section > p:not(.meta),
      li {
        color: var(--console-meta-color);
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
        color: var(--console-meta-color);
        line-height: inherit;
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
      @media (max-width: 767px), (pointer: coarse) {
        li,
        button {
          min-height: 44px;
        }
      }
    `,
  ];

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
    const missing = summaryRefusal(
      result.summary_failure_reason,
      Boolean(result.summary)
    );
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
                          >${visibleLine(row.tool_name)}${row.rule_name ? ' · ' + row.rule_name : ''}</a
                        >
                        ${heldChip(row)}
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
              ? agentText(readRunOutput(result.summary).text, 'summary')
              : result.summaries_off_reason
                ? html`<p class="meta" data-testid="summaries-off">
                    No summary.
                    <a href=${SESSION_SUMMARIES_HREF}>Session summaries</a> are
                    ${summariesOffClause(
                      result.summaries_off_since,
                      result.summaries_off_reason
                    )}
                  </p>`
                : html`<p class="meta">
                    ${missing ?? 'No summary was recorded.'}
                  </p>`
          }
          ${result.summary && missing ? html`<p class="meta">${missing}</p>` : nothing}
          ${
            result.run_href
              ? html`<p class="meta">
                  <a href=${result.run_href}>Started by a run</a>${
                    result.run_status
                      ? html` ·
                        ${result.run_status.toLowerCase().replace(/_/g, ' ')}`
                      : nothing
                  }
                </p>`
              : nothing
          }`
      )}
      ${this.block(
        'cost',
        'Cost',
        html`<p>${costText(cost)}</p>
          ${cost.internal_cost ? html`<p class="meta" data-testid="session-internal-cost">Preloop’s own requests, such as the summary, cost ${formatEstimate(cost.internal_cost, 'USD')} more.</p>` : nothing}
          ${
            cost.visible &&
            cost.unpriced_requests &&
            cost.unpriced_requests < cost.requests
              ? html`<p class="meta">
                  ${plural(cost.unpriced_requests, 'request has', 'requests have')}
                  ${
                    cost.estimated_cost == null
                      ? 'no price.'
                      : 'no price, so the estimate is a lower bound.'
                  }
                </p>`
              : nothing
          }
          ${
            cost.visible && cost.metered
              ? html`<session-model-spend
                  .session=${data.id}
                ></session-model-spend>`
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
    return html`<div
      class="blocks"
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
