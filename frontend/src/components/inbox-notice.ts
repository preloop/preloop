import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import type { InboxRow } from '../console-inbox-item';
import { confirmDialog } from './confirm-dialog';
import { decideMCPFinding, type MCPFinding } from '../mcp-findings-api';
import { hasPermission, type UserPermissions } from '../permissions';
import consoleStyles from '../styles/console-styles.css?inline';
import { POLICY_NOTICE_HREF } from '../utils/attention-policy';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import { formatUsd, formatUsdExact } from '../utils/money';

/** What a dismissal records: the same three reasons as everywhere else. */
export type NoticeDismissal = 'expected' | 'snoozed' | 'fixed';

export interface NoticeDismissDetail {
  row: InboxRow;
  reason: NoticeDismissal;
}

type Fact = [label: string, value: unknown];

const TARGETS: Record<string, string> = {
  tool_args: 'tool arguments',
  prompt: 'prompts',
  completion: 'model output',
  response: 'model output',
};

function when(at: unknown): unknown {
  if (typeof at !== 'string' || !at) return 'Unknown';
  return html`<time datetime=${at} title=${formatLocalDateTime(at)}
    >${formatRelativeTime(at)}</time
  >`;
}

function usd(value: unknown): unknown {
  if (typeof value !== 'number') return 'Not measured';
  return html`<span title=${formatUsdExact(value)}>${formatUsd(value)}</span>`;
}

function percent(value: unknown): string {
  return typeof value === 'number' ? `${Math.round(value * 100)}%` : 'n/a';
}

/** The evidence source a notice row carries, or the row kind for core rows. */
export function noticeSource(row: InboxRow): string {
  const evidence = row.evidence as { source?: string; price_gap?: boolean };
  if (evidence.source) return evidence.source;
  if (row.kind === 'limits') return evidence.price_gap ? 'price_gap' : 'budget';
  return row.kind === 'failures' ? 'flow' : row.kind;
}

/**
 * The facts and repair links of one advisory row in the Inbox: failed runs,
 * budgets, prices, spend outliers, policy notices, model failures, report
 * proposals and server findings. One sentence of consequence first, then the
 * facts, then the actions; the dismissal itself is written by the Inbox.
 */
@customElement('inbox-notice')
export class InboxNotice extends LitElement {
  @property({ attribute: false }) row!: InboxRow;
  @property({ attribute: false }) finding?: MCPFinding;
  /** The caller's permissions, `null` when access control is off. */
  @property({ attribute: false }) permissions: UserPermissions = null;

  @state() private busy = false;
  @state() private error = '';
  @state() private saved = '';

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      p {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-body);
      }
      dl {
        margin: 0;
      }
      .fact {
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      dt {
        font-size: var(--console-text-body);
        color: var(--sl-color-neutral-900);
      }
      dd {
        margin: 2px 0 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      code {
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        white-space: pre-wrap;
      }
      ul {
        margin: 0;
        padding: 0;
        list-style: none;
      }
      li + li {
        margin-top: 4px;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        align-items: center;
        margin-top: var(--sl-spacing-small);
      }
      a {
        color: var(--console-link-color);
      }
      [role='alert'] {
        font-size: var(--console-text-meta);
        color: var(--sl-color-danger-700);
      }
      @media (max-width: 767px) {
        .actions sl-button,
        .actions a {
          min-height: 44px;
          display: inline-flex;
          align-items: center;
        }
      }
    `,
  ];

  private get evidence(): Record<string, unknown> {
    return (this.row?.evidence ?? {}) as Record<string, unknown>;
  }

  private dismiss(reason: NoticeDismissal): void {
    this.dispatchEvent(
      new CustomEvent<NoticeDismissDetail>('inbox-notice-dismiss', {
        detail: { row: this.row, reason },
        bubbles: true,
        composed: true,
      })
    );
  }

  private openSpendAlerts(): void {
    this.dispatchEvent(
      new CustomEvent('inbox-spend-alerts', { bubbles: true, composed: true })
    );
  }

  private facts(rows: Fact[]): unknown {
    return html`<dl>
      ${rows.map(
        ([label, value]) =>
          html`<div class="fact">
            <dt>${label}</dt>
            <dd>${value}</dd>
          </div>`
      )}
    </dl>`;
  }

  private renderDismiss(): unknown {
    if (!this.row.fingerprint) return nothing;
    return html`<sl-button size="small" @click=${() => this.dismiss('expected')}
        >Expected</sl-button
      >
      <sl-button size="small" @click=${() => this.dismiss('snoozed')}
        >Snooze 7 days</sl-button
      >
      <sl-button size="small" @click=${() => this.dismiss('fixed')}
        >Fixed</sl-button
      >`;
  }

  private renderFlow(): unknown {
    const e = this.evidence;
    const flowId = encodeURIComponent(String(e.flow_id ?? ''));
    const count = Number(e.count ?? 0);
    return html`<p>
        ${e.flow} failed ${count} time${count === 1 ? '' : 's'} in the last 7
        days. Cause: ${this.row.detail.toLowerCase()}.
      </p>
      ${this.facts([['Newest failure', when(e.newest_at)]])}
      <div class="actions">
        <a href=${`/console/flows/executions?flow_id=${flowId}&status=failed`}
          >Open failed runs</a
        >
        <a href=${`/console/flows/${flowId}`}>Open flow</a>
        ${this.renderDismiss()}
      </div>`;
  }

  private renderBudget(): unknown {
    const e = this.evidence;
    return html`<p>
        ${
          e.stopped
            ? 'Requests in this scope are stopped until the period ends or the limit changes.'
            : 'Requests still run. They stop at the limit.'
        }
      </p>
      ${this.facts([
        ['Scope', String(e.scope ?? '')],
        ['Spent this period (est.)', usd(e.spent_usd)],
        ['Warning at', usd(e.soft_limit_usd)],
        ['Stop at', usd(e.hard_limit_usd)],
        ['Period', String(e.period ?? '')],
      ])}
      <div class="actions">
        <a href="/console/spend">Open Spend</a>
        ${
          e.policy_id
            ? html`<a
                href=${'/console/spend/budgets?policy=' + encodeURIComponent(String(e.policy_id))}
                >${e.can_edit ? 'Edit budget' : 'Open budget'}</a
              >`
            : e.can_edit
              ? html`<a href="/console/settings/budgets">Edit limit</a>`
              : nothing
        }
        ${this.renderDismiss()}
      </div>`;
  }

  private renderPriceGap(): unknown {
    const e = this.evidence;
    const model = encodeURIComponent(String(e.model));
    const back = encodeURIComponent('/console/spend?group=model');
    const target = e.ai_model_id
      ? `/console/models/${encodeURIComponent(String(e.ai_model_id))}?pricing=edit&back=${back}`
      : `/console/models?search=${model}&back=${back}`;
    const requests = Number(e.requests ?? 0);
    return html`<p>
        ${requests.toLocaleString()}
        request${requests === 1 ? ' has' : 's have'} no price, so spend for
        ${e.model} reads low. A measured zero is not listed here. Set a price,
        then apply it to past usage on the model.
      </p>
      ${this.facts([
        ['Model', String(e.model ?? '')],
        ['Unpriced requests', requests.toLocaleString()],
        ['First unpriced', when(e.first_at)],
        ['Latest unpriced', when(e.last_at)],
      ])}
      <div class="actions">
        <a href=${target}>Set price</a>
        <a href="/console/spend?group=model">Open Spend</a>
      </div>`;
  }

  private renderSpendOutlier(): unknown {
    const e = this.evidence;
    const d = (e.details ?? {}) as Record<string, unknown>;
    const rows: Fact[] = [
      ['Developer', String(e.user_name ?? '')],
      ['Day (UTC)', String(e.day ?? '')],
    ];
    if (e.rule === 'daily_spend') {
      rows.push(
        ['Spend that day', usd(d.spend_usd)],
        ['28-day median', usd(d.median_usd)],
        [
          'Multiple',
          typeof d.multiple === 'number'
            ? `${d.multiple.toFixed(1)}x (alert at ${d.threshold_multiple ?? 'n/a'}x)`
            : 'n/a',
        ]
      );
    } else if (e.rule === 'model_mix') {
      rows.push(
        ['Model', String(d.model ?? 'n/a')],
        ['Share that day', percent(d.share)],
        ['Share the day before', percent(d.previous_share)],
        ['Alert above', percent(d.threshold_share)],
        ['Spend that day', usd(d.spend_usd)]
      );
    } else {
      rows.push(
        ['Session', String(e.session_title ?? e.session_id ?? 'n/a')],
        ['Session cost', usd(d.spend_usd)],
        ['Threshold', usd(d.threshold_usd)]
      );
    }
    const imported = Number(d.imported_usd ?? 0);
    if (imported > 0) {
      const sources = Array.isArray(d.imported_sources)
        ? d.imported_sources.join(', ')
        : '';
      rows.push([
        'Imported spend',
        html`${usd(imported)} from ${sources || 'another source'}, not metered
        by the gateway`,
      ]);
    }
    const session = e.rule === 'session_cost' && e.session_id;
    return html`<p>${e.rule_label} for ${e.user_name}.</p>
      ${this.facts(rows)}
      <div class="actions">
        <a
          href=${
            session
              ? `/console/runtime-sessions?sessionId=${encodeURIComponent(String(e.session_id))}`
              : '/console/cost/spend'
          }
          >${session ? 'Open session' : 'Open Spend'}</a
        >
        ${
          e.can_edit
            ? html`<sl-button size="small" @click=${this.openSpendAlerts}
                >Spend alerts</sl-button
              >`
            : nothing
        }
        ${this.renderDismiss()}
      </div>`;
  }

  private renderPolicy(): unknown {
    const e = this.evidence;
    const count = Number(e.count ?? 0);
    const target = TARGETS[String(e.target)] ?? 'activity';
    const latency =
      typeof e.last_latency_ms === 'number'
        ? `${Math.round(e.last_latency_ms)} ms${e.last_cache_hit === true ? ' (cached)' : e.last_cache_hit === false ? ' (fresh)' : ''}`
        : null;
    const rows: Fact[] = [
      ['Rule', html`<code>${e.rule_id}</code>`],
      ['Matches in the last 7 days', count.toLocaleString()],
      [
        'Last match',
        html`${when(e.last_at)}${e.last_username ? html` by ${e.last_username}` : nothing}`,
      ],
      [
        'Latest excerpt (secrets redacted)',
        e.last_excerpt ? html`<code>${e.last_excerpt}</code>` : 'Not available',
      ],
    ];
    if (latency) rows.push(['Last verdict', latency]);
    return html`<p>
        This notify rule matched ${target}
        ${count === 1 ? 'once' : `${count} times`}. Nothing was held; the rule
        only tells you.
      </p>
      ${this.facts(rows)}
      <div class="actions">
        <a href=${POLICY_NOTICE_HREF}>Review rule</a>
        ${this.renderDismiss()}
      </div>`;
  }

  private renderModel(): unknown {
    const e = this.evidence;
    const failures = (e.failures ?? []) as Array<Record<string, unknown>>;
    const count = Number(e.count ?? 0);
    const target = e.ai_model_id
      ? `/console/models/${encodeURIComponent(String(e.ai_model_id))}`
      : `/console/models?search=${encodeURIComponent(String(e.model))}`;
    return html`<p>
        ${count.toLocaleString()} request${count === 1 ? '' : 's'} to ${e.model}
        failed in the last 7 days. Newest first:
      </p>
      ${this.facts(
        failures.map((failure): Fact => [
          `${failure.status_code ?? 'n/a'} · ${failure.error_class || 'No error class recorded'}`,
          html`${when(failure.at)}${failure.provider ? html` · ${failure.provider}` : nothing}`,
        ])
      )}
      <div class="actions">
        <a href=${target}>Open model</a>
        ${this.renderDismiss()}
      </div>`;
  }

  private renderReport(): unknown {
    const e = this.evidence;
    const proposals = (e.proposals ?? []) as Array<{
      key: string;
      title: string;
      reason?: string | null;
      stale_reason?: string | null;
      unconfirmed?: boolean;
    }>;
    const href = `/console/delivery-reports/${encodeURIComponent(String(e.report_id))}#needs-you`;
    return html`<p>
        A delivery report proposes changes that wait for a person. Decide each
        on the report.
      </p>
      <ul>
        ${proposals.map(
          (proposal) =>
            html`<li>
              <a href=${href}>${proposal.title}</a>
              ${
                proposal.stale_reason
                  ? html`<sl-badge
                      class="chip"
                      pill
                      variant="neutral"
                      title=${proposal.stale_reason}
                      >Stale</sl-badge
                    >`
                  : nothing
              }
              ${
                proposal.unconfirmed
                  ? html`<sl-badge class="chip" pill variant="warning"
                      >Check tracker</sl-badge
                    >`
                  : nothing
              }
              ${
                proposal.reason
                  ? html`<div class="meta">${proposal.reason}</div>`
                  : nothing
              }
            </li>`
        )}
      </ul>
      <div class="actions">
        <a href=${href}>Open report</a>
        ${this.renderDismiss()}
      </div>`;
  }

  private async decideMcp(
    finding: MCPFinding,
    action: 'approve' | 'ignore'
  ): Promise<void> {
    if (this.busy) return;
    this.busy = true;
    this.error = '';
    try {
      const approve = action === 'approve';
      const confirmed = await confirmDialog({
        title: approve
          ? 'Approve inventory route?'
          : 'Ignore finding for 7 days?',
        message: approve
          ? 'Only this account registry revision will be approved. Execution permissions, enrollment and OAuth access stay the same.'
          : 'The evidence will stay recorded. The finding returns in 7 days unless resolved.',
        confirmLabel: approve ? 'Approve inventory' : 'Ignore for 7 days',
      });
      if (
        !confirmed ||
        !this.isConnected ||
        finding !== (this.finding ?? this.evidence.finding) ||
        !hasPermission(
          this.permissions,
          approve ? 'approve_mcp_servers' : 'ignore_mcp_findings'
        )
      )
        return;
      await decideMCPFinding(finding.id, action);
      this.saved =
        action === 'approve'
          ? 'Saved. This registry revision is approved.'
          : 'Ignored for 7 days. The evidence stays recorded.';
      this.dispatchEvent(
        new CustomEvent('inbox-decided', { bubbles: true, composed: true })
      );
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not save the decision.';
    } finally {
      this.busy = false;
    }
  }

  private renderMcp(): unknown {
    const finding =
      this.finding ?? (this.evidence.finding as MCPFinding | undefined);
    if (!finding) return html`<p>${this.row.detail}</p>`;
    const open = finding.state === 'open' && !this.saved;
    return html`<p>${finding.limitation}</p>
      ${this.facts([
        ['Registry ID', html`<code>${finding.server_id}</code>`],
        [
          'Evidence',
          finding.evidence_class === 'observed_call'
            ? 'Completed routed call'
            : 'Configuration only',
        ],
        ['Approval', finding.approval_state],
        ['Person', finding.person_id || 'Unknown'],
        ['Last seen', when(finding.last_seen_at)],
      ])}
      ${this.saved ? html`<p role="status">${this.saved}</p>` : nothing}
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <div class="actions">
        ${
          open && hasPermission(this.permissions, 'approve_mcp_servers')
            ? html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => this.decideMcp(finding, 'approve')}
                >Approve inventory</sl-button
              >`
            : nothing
        }
        ${
          open && hasPermission(this.permissions, 'ignore_mcp_findings')
            ? html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => this.decideMcp(finding, 'ignore')}
                >Ignore for 7 days</sl-button
              >`
            : nothing
        }
        <a href="/console/tools?tab=mcp">Open servers</a>
      </div>`;
  }

  render(): unknown {
    if (this.finding) return this.renderMcp();
    if (!this.row) return nothing;
    switch (noticeSource(this.row)) {
      case 'assignments': {
        const { step } = this.row.evidence as { step: string };
        return html`<p>${this.row.detail}</p>
          <div class="actions">
            <a href=${`/console/plan#${encodeURIComponent(step)}`}>Open step</a>
          </div>`;
      }
      case 'governor': {
        const { flow_id, execution_id, held_since } = this.evidence;
        return html`${this.facts([['Waiting since', when(held_since)]])}
          <div class="actions">
            <a
              href=${'/console/flows/settings?flow_id=' + encodeURIComponent(String(flow_id))}
              >Flow settings</a
            >
            <a href=${'/console/flows/' + encodeURIComponent(String(flow_id))}
              >Open flow</a
            >
            <a
              href=${'/console/runs/' + encodeURIComponent(String(execution_id))}
              >Open case</a
            >
            ${this.renderDismiss()}
          </div>`;
      }
      case 'flow':
        return this.renderFlow();
      case 'budget':
        return this.renderBudget();
      case 'price_gap':
        return this.renderPriceGap();
      case 'spend_outlier':
        return this.renderSpendOutlier();
      case 'policy':
        return this.renderPolicy();
      case 'model':
        return this.renderModel();
      case 'delivery_report':
        return this.renderReport();
      case 'mcp':
        return this.renderMcp();
      default:
        return html`<p>${this.row.detail}</p>
          <div class="actions">${this.renderDismiss()}</div>`;
    }
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-notice': InboxNotice;
  }
}
