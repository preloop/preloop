import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { extensionAccess } from '../extension-inventory-api';
import { customElement, property, state } from 'lit/decorators.js';
import { getNavigation } from '../utils/console-preferences';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { complianceSectionHref } from '../compliance-settings';
import type {
  BriefingSection,
  ComplianceDetails,
  ComplianceItem,
} from '../console-briefing-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { auditHref } from '../utils/audit-link';
import {
  CHECK_FIX,
  CHECK_NAME,
  checkLine,
  COVERAGE_WORDS,
  inRange,
  sentenceCase,
} from '../utils/briefing-format';
import { briefingBodyStyles } from './briefing-trend';

type ComplianceRead = BriefingSection<ComplianceDetails, ComplianceItem>;

/**
 * The remediation for one check, from the server's target token. Budgets
 * open the limits dialog (an event), the period checks open the audit log
 * filtered to the same window, and the rest open their list.
 */
export function checkTarget(
  item: ComplianceItem,
  read: Pick<ComplianceRead, 'since' | 'until'>
): { href?: string; action?: 'configure-limits' } {
  switch (item.target) {
    case 'agents':
      return { href: '/console/agents#not-yet-governed' };
    case 'runners':
      return { href: '/console/flows/runners' };
    case 'extensions':
      return { href: complianceSectionHref('outOfPolicy') };
    case 'budgets':
      return { action: 'configure-limits' };
    case 'policy_deny':
    case 'redaction_applied':
      return {
        href: auditHref({
          eventType: item.target,
          since: read.since,
          until: read.until,
        }),
      };
    default:
      return {};
  }
}

/**
 * Compliance, expanded: what needs attention now (discovered agents waiting
 * for onboarding, agents outside a required runner, unapproved extensions,
 * agents over budget), then what happened in the period (redactions and
 * policy blocks). Clear checks are named; unmeasured, partial and failed
 * checks say so and are never counted as clean.
 */
@customElement('briefing-compliance')
export class BriefingCompliance extends LitElement {
  @property({ attribute: false }) data?: ComplianceRead;
  /** Budget remediation needs the limits dialog, which the host owns. */
  @property({ type: Boolean, attribute: 'can-manage-budgets' })
  canManageBudgets = false;

  @state() private access?: { view: boolean; manage: boolean };

  connectedCallback(): void {
    super.connectedCallback();
    const session = currentConsoleSession();
    const permissions = session?.permissions;
    if (permissions === null) {
      // In an installation without RBAC the inventory checks ownership.
      // Resolve the same cached profile before offering its controls.
      this.access = undefined;
      void extensionAccess()
        .then((access) => {
          if (
            this.isConnected &&
            session?.cache === currentConsoleSession()?.cache
          )
            this.access = access;
        })
        .catch(() => undefined);
    } else {
      this.access = {
        view: hasPermission(permissions, 'view_agents'),
        manage: hasPermission(permissions, 'manage_agents'),
      };
    }
  }

  static styles = [
    unsafeCSS(consoleStyles),
    briefingBodyStyles,
    css`
      h3 {
        margin: 0 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        font-weight: 600;
        color: var(--console-meta-color);
      }
      section + section {
        margin-top: var(--sl-spacing-large);
      }
      ul.list > li {
        padding-block: var(--sl-spacing-x-small);
        min-height: 2rem;
        align-items: center;
      }
      li {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: 0 var(--sl-spacing-medium);
      }
      li.finding .what::before {
        content: '';
        display: inline-block;
        inline-size: 6px;
        block-size: 6px;
        border-radius: 50%;
        background: var(--sl-color-warning-500);
        margin-inline-end: var(--sl-spacing-x-small);
        vertical-align: middle;
      }
    `,
  ];

  private line(
    item: ComplianceItem,
    read: ComplianceRead,
    showTarget: boolean
  ) {
    const target = showTarget ? checkTarget(item, read) : {};
    if (
      showTarget &&
      item.target === 'budgets' &&
      !this.canManageBudgets &&
      hasPermission(currentConsoleSession()?.permissions, 'view_cost')
    )
      target.href = '/console/spend/budgets';
    if (item.target === 'extensions' && !this.access?.view) delete target.href;
    const finding = (item.value ?? 0) > 0;
    const action =
      target.action && this.canManageBudgets
        ? html`<button
            class="link"
            @click=${() =>
              this.dispatchEvent(
                new CustomEvent('configure-limits', {
                  bubbles: true,
                  composed: true,
                })
              )}
          >
            ${finding ? 'Raise limit' : 'Configure limits'}
          </button>`
        : target.href
          ? html`<a href=${target.href}
              >${finding ? (CHECK_FIX[item.id] ?? 'Open audit log') : 'Open'}</a
            >`
          : nothing;
    return html`<li class=${finding ? 'finding' : ''} data-check=${item.id}>
      <span class="what"
        >${checkLine(item)}${
          item.state !== 'measured' && item.value != null
            ? html` <span class="meta"
                >· ${COVERAGE_WORDS[item.state] ?? item.state}</span
              >`
            : nothing
        }</span
      >
      ${action}
    </li>`;
  }

  /** Findings and anything not measured get a row; clean checks are named once. */
  private group(title: string, items: ComplianceItem[], read: ComplianceRead) {
    if (!items.length) return nothing;
    const open = items.filter(
      (i) => (i.value ?? 0) > 0 || i.state !== 'measured'
    );
    const budget = open.find((item) => item.target === 'budgets');
    const clear = items.filter((i) => i.value === 0 && i.state === 'measured');
    return html`<section>
      <h3>${title}</h3>
      ${
        open.length
          ? html`<ul class="list">
              ${open.map((item) => this.line(item, read, item.target !== 'budgets' || item === budget))}
            </ul>`
          : nothing
      }
      ${
        clear.length
          ? html`<p class="note" data-clear>
              Clear:
              ${[...new Set(clear.map((c) => CHECK_NAME[c.id] ?? c.id))].join(', ')}.
            </p>`
          : nothing
      }
    </section>`;
  }

  render() {
    const read = this.data;
    if (!read) return nothing;
    const now = read.items.filter((i) => i.scope === 'now');
    const period = read.items.filter((i) => i.scope === 'period');
    return html`${this.group('Now', now, read)}
      ${this.group(sentenceCase(inRange(read.range)), period, read)}
      <div class="bar" style="margin: var(--sl-spacing-small) 0 0">
        <span class="meta">
          ${
            read.details.partial
              ? 'Partial or unmeasured checks are not counted as clean.'
              : nothing
          }
        </span>
        <span class="end">
          ${
            this.access?.view &&
            (!getNavigation() ||
              getNavigation()?.children.reports?.includes('compliance'))
              ? html`<a href="/console/reports/compliance?inventory=1"
                  >${this.access.manage ? 'Manage compliance' : 'View compliance'}</a
                >`
              : nothing
          }
        </span>
      </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'briefing-compliance': BriefingCompliance;
  }
}
