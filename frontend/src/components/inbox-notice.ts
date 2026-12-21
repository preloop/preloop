import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import { isCliOnboardableAgentKind } from '../utils/agent-kinds';
import { shellQuote } from '../utils/shell';
import { sessionCaseHref, sessionHref } from '../utils/session-window';
import { removeAccountAgent } from '../api';
import { REMOVE_AGENT_CONSEQUENCE } from '../utils/agent-display';
import { confirmDialog } from './confirm-dialog';
import { decideMCPFinding, type MCPFinding } from '../mcp-findings-api';
import {
  dismissPriceGap,
  PriceGapError,
  restorePriceGap,
  type PriceGapCause,
} from '../price-gap-api';
import './price-gap-repair';
import type { PriceGapRepair } from './price-gap-repair';
import { currentConsoleSession } from '../console-session';
import {
  INBOX_CHANGED_EVENT,
  refreshInboxCount,
  type InboxRow,
} from '../console-inbox-item';
import {
  hasAnyPermission,
  hasPermission,
  type UserPermissions,
} from '../permissions';
import consoleStyles from '../styles/console-styles.css?inline';
import { POLICY_NOTICE_HREF } from '../utils/attention-policy';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import { formatUsd, formatUsdExact } from '../utils/money';
import {
  announcePlanChange,
  type PlanStep,
  type StepState,
} from '../console-plan-api';
import './plan-handback';
import { STATE_LABEL, TEAM_STEPS } from '../utils/plan-catalogue';

/** What a dismissal records: the same three reasons as everywhere else. */
export type NoticeDismissal = 'expected' | 'snoozed' | 'fixed';

export interface NoticeDismissDetail {
  row: InboxRow;
  reason: NoticeDismissal;
}

type Fact = [label: string, value: unknown];

/** Causes whose past period may be priced with a scoped account override. */
const HISTORICAL_CAUSES = new Set([
  'retired',
  'disabled',
  'renamed',
  'built_in',
]);

/** The longest window one reviewed recalculation accepts. */
const REPRICE_WINDOW_MS = 92 * 24 * 3600 * 1000;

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

/** A local date and time with its age: historical gaps need the date. */
function dated(at: unknown): unknown {
  if (typeof at !== 'string' || !at) return 'Unknown';
  return html`<time datetime=${at}
    >${formatLocalDateTime(at)} · ${formatRelativeTime(at)}</time
  >`;
}

/** A week: older failures read as the agent's last session, not as news. */
export const STALE_FAILURE_MS = 7 * 24 * 3600 * 1000;

/** True when an ISO time is known and older than a week. */
export function isOld(at: unknown, now = Date.now()): boolean {
  const t = typeof at === 'string' ? Date.parse(at) : NaN;
  return Number.isFinite(t) && now - t > STALE_FAILURE_MS;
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
  @property({ type: Boolean }) compact = false;
  /** The expanded Inbox row already renders the summary in its header. */
  @property({ type: Boolean }) summaryInHeader = false;
  @property({ attribute: false }) row!: InboxRow;
  @property({ attribute: false }) finding?: MCPFinding;
  /** The caller's permissions, `null` when access control is off. */
  @property({ attribute: false }) permissions: UserPermissions = null;

  @state() private busy = false;
  @state() private error = '';
  @state() private saved = '';
  /** The Hand back dialog of a rollout step row is open. */
  @state() private handingBack = false;
  /** This person dismissed the price notice; shown until they move on. */
  @state() private dismissed = false;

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
      .command {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        background: var(--console-page);
        border-radius: var(--sl-border-radius-medium);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-copy-button::part(button) {
          min-height: 44px;
          min-width: 44px;
          justify-content: center;
        }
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
      button.link {
        font: inherit;
        padding: 0;
        border: 0;
        background: none;
        color: var(--console-link-color);
        text-decoration: underline;
        cursor: pointer;
      }
      button.link:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      button.link[disabled],
      button.link[aria-disabled='true'] {
        opacity: 0.6;
        cursor: default;
      }
      .head .dismissed {
        margin: 0;
      }
      p.note,
      .dismissed {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .dismissed {
        margin-top: var(--sl-spacing-x-small);
      }
      .dismissed:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      [role='alert'] {
        font-size: var(--console-text-meta);
        color: var(--sl-color-danger-700);
      }
      .undo-error {
        margin: var(--sl-spacing-x-small) 0 0;
      }
      /* Home: title and links share one line on wide, one meta sentence
         below; on narrow the links stack under the sentence. */
      :host([compact]) {
        container-type: inline-size;
      }
      .head {
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        grid-template-areas: 'title links' 'short short';
        align-items: baseline;
        column-gap: var(--sl-spacing-medium);
      }
      .head ::slotted(*) {
        grid-area: title;
        min-width: 0;
      }
      .head .actions {
        grid-area: links;
        margin-top: 0;
        gap: 0 var(--sl-spacing-medium);
        font-size: var(--console-text-meta);
      }
      p.short {
        grid-area: short;
        margin: 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      @container (max-width: 36rem) {
        .head {
          grid-template-columns: minmax(0, 1fr);
          grid-template-areas: 'title' 'short' 'links';
        }
      }
      .inventory {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
        column-gap: var(--sl-spacing-medium);
      }
      @media (max-width: 767px) {
        .inventory {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-menu-item::part(base) {
          min-height: 44px;
          align-items: center;
        }
        .actions sl-button {
          --sl-input-height-small: 44px;
        }
        .actions sl-button,
        .actions a {
          min-height: 44px;
          display: inline-flex;
          align-items: center;
        }
      }
    `,
  ];

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    // A different row is a different notice: drop the previous receipt.
    if (changed.has('row') && changed.get('row') !== undefined) {
      this.dismissed = false;
      this.error = '';
    }
  }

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

  private facts(rows: Fact[], style = ''): unknown {
    return html`<dl class=${style}>
      ${rows.map(
        ([label, value]) =>
          html`<div class="fact">
            <dt>${label}</dt>
            <dd>${value}</dd>
          </div>`
      )}
    </dl>`;
  }

  /**
   * A rollout step handed to this person or back to them, or a hand-off
   * that did not land. The step rows leave by themselves; only the two
   * notices for the editor can be dismissed.
   */
  private renderPlanStep(): unknown {
    const e = this.row.evidence as {
      step: string;
      number?: number;
      state?: StepState | null;
      sentence?: string | null;
      back?: boolean;
      reason?: string | null;
      notice?: string;
      can_hand_back?: boolean;
      sender?: string;
      revision?: number;
    };
    const open = html`<a href=${`/console/plan#${encodeURIComponent(e.step)}`}
      >Open step</a
    >`;
    if (e.notice)
      return html`${this.summaryInHeader ? nothing : html`<p>${this.row.detail}</p>`}
        <div class="actions">
          ${open}
          ${
            this.mayDismiss && this.row.fingerprint
              ? html`<sl-button
                  size="small"
                  @click=${() => this.dismiss('expected')}
                  >Dismiss</sl-button
                >`
              : nothing
          }
        </div>`;
    const place = [
      `Step ${e.number ?? '?'} of 6`,
      ...(e.state ? [STATE_LABEL[e.state]] : []),
      ...(e.state && e.sentence ? [e.sentence] : []),
    ].join(' · ');
    const handBack = e.can_hand_back === true && !this.compact;
    return html`${
        e.back && e.reason
          ? html`<p class="reason">"${e.reason}"</p>`
          : html`<p>${TEAM_STEPS[e.step]?.need ?? ''}</p>`
      }
      <p class="place">${place}</p>
      <div class="actions">
        ${open}
        ${
          handBack
            ? html`<sl-button
                size="small"
                @click=${() => (this.handingBack = true)}
                >Hand back</sl-button
              >`
            : nothing
        }
      </div>
      ${
        handBack
          ? html`<plan-handback
              .step=${this.handBackStep(e)}
              ?open=${this.handingBack}
              @plan-dialog-close=${this.closeHandBack}
              @plan-stale=${() => announcePlanChange(currentConsoleSession()?.cache)}
              @plan-saved=${() => {
                this.closeHandBack();
                announcePlanChange(currentConsoleSession()?.cache);
              }}
            ></plan-handback>`
          : nothing
      }`;
  }

  /** The step as the dialog needs it, from this row's own evidence. */
  private handBackStep(e: Record<string, unknown>): PlanStep {
    return {
      key: String(e.step),
      state: (e.state as StepState | null) ?? 'unknown',
      evidence: String(e.sentence ?? ''),
      href: null,
      facts: {},
      revision: Number(e.revision ?? 1),
      assigned: {
        by: String(e.sender ?? ''),
        by_you: false,
        to_you: true,
        at: this.row.requested_at,
        back: false,
        reason: null,
      },
      can_hand_back: true,
    };
  }

  private closeHandBack = (): void => {
    this.handingBack = false;
    void this.updateComplete.then(() =>
      [...this.renderRoot.querySelectorAll<HTMLElement>('.actions sl-button')]
        .find((b) => b.textContent?.trim() === 'Hand back')
        ?.focus()
    );
  };

  private get mayDismiss(): boolean {
    return (
      !this.compact &&
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'manage_agents')
    );
  }

  private async removeAgent(): Promise<void> {
    const row = this.row;
    const cache = currentConsoleSession()?.cache;
    const current = () =>
      this.isConnected &&
      this.row === row &&
      !cache?.disposed &&
      currentConsoleSession()?.cache === cache &&
      this.mayDismiss &&
      row.evidence.can_manage === true;
    if (this.busy || !current()) return;
    this.busy = true;
    this.error = '';
    try {
      const confirmed = await confirmDialog({
        title: 'Remove agent',
        message: `Remove ${row.title} from the managed agents list?`,
        detail: REMOVE_AGENT_CONSEQUENCE,
        confirmLabel: 'Remove agent',
        variant: 'danger',
      });
      if (!confirmed || !current()) return;
      await removeAccountAgent(String(row.evidence.agent_id), {
        detachSubscriptions: true,
      });
      if (!current()) return;
      cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
      window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    } catch {
      if (current())
        this.error =
          'Could not remove this agent. Check its state and try again.';
    } finally {
      this.busy = false;
    }
  }

  private renderDismiss(): unknown {
    if (!this.mayDismiss || !this.row.fingerprint) return nothing;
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

  private agentDismissal(): unknown {
    if (!this.row.fingerprint) return nothing;
    return html`<sl-dropdown hoist placement="bottom-end">
      <sl-button slot="trigger" size="small" caret>Dismiss</sl-button>
      <sl-menu
        @sl-select=${(event: CustomEvent<{ item: { value: NoticeDismissal } }>) => this.dismiss(event.detail.item.value)}
      >
        <sl-menu-item value="expected">Expected</sl-menu-item>
        <sl-menu-item value="snoozed">Snooze 7 days</sl-menu-item>
        <sl-menu-item value="fixed">Fixed</sl-menu-item>
      </sl-menu>
    </sl-dropdown>`;
  }

  /**
   * Home's form of an agent notice: the title (slotted by Needs you) and the
   * links on one line, then one short sentence. The setup command is not
   * shown or copied here; "Setup command" opens the Inbox item, where the
   * full command is visible before it is copied.
   */
  private renderAgentCompact(): unknown {
    const e = this.evidence;
    const id = String(e.agent_id);
    const incomplete = e.onboarding_state === 'incomplete';
    const cli = isCliOnboardableAgentKind(String(e.agent_kind));
    const inbox = '/console/inbox?item=' + encodeURIComponent(this.row.id);
    const facts: unknown[] = [];
    if (e.live_validation_status === 'failed')
      facts.push(html`Live check failed ${when(e.last_validated_at)}.`);
    if (incomplete)
      facts.push(
        cli
          ? 'Setup is not finished on its machine.'
          : 'Not started on its machine yet.'
      );
    if (e.failed) {
      const old = isOld(e.started_at);
      facts.push(
        old
          ? html`${e.failed} of ${e.total} requests failed. Last session started
            ${when(e.started_at)}.`
          : html`${e.failed} of ${e.total} requests failed in the session
            started ${when(e.started_at)}.`
      );
    }
    const session =
      e.session_id &&
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'view_runtime_sessions');
    return html`<div class="head">
      <slot name="title"></slot>
      ${facts.length ? html`<p class="short">${facts.map((f, i) => html`${i ? ' ' : ''}${f}`)}</p>` : nothing}
      <nav class="actions" aria-label=${`${this.row.title}: links`}>
        <a href=${'/console/agents/' + encodeURIComponent(id)}>Open agent</a>
        ${session ? html`<a href=${sessionHref(String(e.session_id))}>Open session</a>` : nothing}
        ${
          incomplete && cli
            ? html`<a
                href=${inbox}
                aria-label=${`Setup command for ${this.row.title}, shown in Inbox`}
                >Setup command</a
              >`
            : html`<a href=${inbox}>Open in Inbox</a>`
        }
      </nav>
    </div>`;
  }

  private renderAgent(): unknown {
    if (this.compact) return this.renderAgentCompact();
    const e = this.evidence;
    const id = String(e.agent_id);
    const incomplete = e.onboarding_state === 'incomplete';
    const cli = isCliOnboardableAgentKind(String(e.agent_kind));
    const command =
      'preloop agents onboard ' + shellQuote(this.row.title || id);
    const canDismiss = e.can_manage === true && this.mayDismiss;
    return html` ${e.live_validation_status === 'failed' ? html`<p>Live check failed ${when(e.last_validated_at)}. The agent could not complete a call through the gateway.</p>` : nothing}
      ${
        incomplete
          ? cli
            ? html`<p>Finish setup on the machine where the agent runs.</p>
                <div class="command">
                  <code>${command}</code
                  ><sl-copy-button
                    .value=${command}
                    copy-label="Copy command"
                  ></sl-copy-button>
                </div>`
            : html`<p>Start this custom agent on the machine where it runs.</p>`
          : nothing
      }
      ${e.failed ? html`<p>${e.failed} of ${e.total} requests failed in the session started ${when(e.started_at)}.</p>` : nothing}
      <div class="actions">
        <a href=${'/console/agents/' + encodeURIComponent(id)}>Open agent</a>
        ${e.session_id && this.permissions !== undefined && hasPermission(this.permissions, 'view_runtime_sessions') ? html`<a href=${sessionHref(String(e.session_id))}>Open session</a>` : nothing}
        ${this.compact ? html`<a href=${'/console/inbox?item=' + encodeURIComponent(this.row.id)}>Open in Inbox</a>` : canDismiss ? this.agentDismissal() : nothing}
        ${incomplete && !cli && canDismiss ? html`<sl-button variant="danger" outline size="small" ?loading=${this.busy} @click=${this.removeAgent}>Remove agent</sl-button>` : nothing}
      </div>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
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
          e.test
            ? 'Test only. No spend changed.'
            : e.refused
              ? 'The projected call was refused.'
              : e.stopped
                ? 'Requests in this scope are stopped until the period ends or the limit changes.'
                : e.hard_limit_usd == null
                  ? 'This budget only warns.'
                  : 'New priced calls above the limit are refused.'
        }
      </p>
      ${this.facts([
        ['Scope', String(e.scope ?? '')],
        ['Spent this period (est.)', usd(e.spent_usd)],
        ['Projected spend', usd(e.projected)],
        ['Reset', when(e.reset)],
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

  /** One sentence on why this model has no price, as the server traced it. */
  private priceCause(): string {
    const e = this.evidence;
    const alias = String(e.model ?? '');
    const name = String(e.model_name || alias);
    switch (e.cause as PriceGapCause | undefined) {
      case 'id_absent':
        return `These requests name no model, and no model you can open answers to ${alias}.`;
      case 'unavailable':
        return 'The model these requests used is not available to you. It may have been removed or be managed elsewhere.';
      case 'ambiguous':
        return `More than one provider or model answers to ${alias}, so no price is matched automatically.`;
      case 'retired':
        return `${name} is retired.`;
      case 'disabled':
        return `${name} has its gateway turned off.`;
      case 'renamed':
        return `${name} now answers to ${String(e.current_alias ?? '')}.`;
      case 'built_in':
        return `${name} is a built-in model, so its own price is not edited here.`;
      case 'priced_since':
        return `${name} has a price now. These requests came before it.`;
      default:
        return `${name} has no price.`;
    }
  }

  /** The model's own price editor, when this person may use it. */
  private priceEditor(): string | null {
    const e = this.evidence;
    // The server says whether this person may edit this model's price; the
    // console permission check only narrows it further.
    if (
      e.can_edit_model !== true ||
      typeof e.ai_model_id !== 'string' ||
      !e.ai_model_id ||
      this.permissions === undefined ||
      !hasPermission(this.permissions, 'edit_ai_models')
    )
      return null;
    // Models returns to a Spend link with Apply to past usage open once
    // the price is saved; that is where the historical repair happens.
    const back = encodeURIComponent('/console/spend?group=model');
    return `/console/models/${encodeURIComponent(e.ai_model_id)}?pricing=edit&back=${back}`;
  }

  /** Whether the exact past period can be priced here; the server decides. */
  private get mayPricePast(): boolean {
    const e = this.evidence;
    const providers = Array.isArray(e.providers) ? e.providers : [];
    const first = Date.parse(String(e.first_at ?? ''));
    const last = Date.parse(String(e.last_at ?? ''));
    return (
      HISTORICAL_CAUSES.has(String(e.cause)) &&
      // Only the account's own model, named by id in the requests: shared
      // models take no account price, and an alias match is not certain.
      e.past_price_target === true &&
      e.can_edit_model === true &&
      typeof e.ai_model_id === 'string' &&
      providers.length === 1 &&
      Number.isFinite(first) &&
      Number.isFinite(last) &&
      last - first <= REPRICE_WINDOW_MS &&
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'edit_ai_models') &&
      hasPermission(this.permissions, 'manage_budgets')
    );
  }

  /** Why neither the editor nor a past price is offered here. */
  private priceUnavailable(): string {
    const e = this.evidence;
    const cause = String(e.cause);
    if (cause === 'id_absent' || cause === 'unavailable')
      return 'Past requests without a model you can open cannot be re-estimated here. Dismiss this notice once you have checked it.';
    if (cause === 'ambiguous')
      return 'Give each model its own alias on Models. Past requests stay as they are.';
    if (cause === 'built_in')
      return 'Built-in model prices are set for the whole instance, not per account. Past estimates stay as they are; dismiss this notice once you have checked it.';
    if (HISTORICAL_CAUSES.has(cause) && e.past_price_target !== true)
      return 'These requests do not name their model record, so no price is matched to them with certainty. Dismiss this notice once you have checked it.';
    const first = Date.parse(String(e.first_at ?? ''));
    const last = Date.parse(String(e.last_at ?? ''));
    if (
      HISTORICAL_CAUSES.has(cause) &&
      Number.isFinite(first) &&
      last - first > REPRICE_WINDOW_MS
    )
      return 'These requests span more than 92 days. Apply prices in parts from Spend.';
    return 'An admin with model and budget access can set this price.';
  }

  /** Focus the receipt or the returning Dismiss button unless focus moved. */
  private async focusPriceResult(row: InboxRow): Promise<void> {
    await this.updateComplete;
    const active = document.activeElement;
    if (this.row !== row || (active && active !== document.body)) return;
    this.renderRoot
      .querySelector<HTMLElement>(
        this.dismissed ? '.dismissed' : '[data-dismiss-price]'
      )
      ?.focus();
  }

  private async dismissForMe(): Promise<void> {
    const row = this.row;
    const e = row.evidence as Record<string, unknown>;
    const fingerprint = e.gap_fingerprint;
    if (this.busy || typeof fingerprint !== 'string') return;
    const held = !!this.shadowRoot?.activeElement;
    this.busy = true;
    this.error = '';
    // Optimistic: the notice folds at once and unfolds if the write fails.
    this.dismissed = true;
    try {
      await dismissPriceGap({
        id: row.id,
        fingerprint,
        last_at: String(e.last_at ?? ''),
      });
      if (this.row !== row) return;
      currentConsoleSession()?.cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
      refreshInboxCount();
    } catch (error) {
      if (this.row !== row) return;
      this.dismissed = false;
      this.error =
        error instanceof PriceGapError && error.status === 409
          ? 'This price gap changed. Review it again.'
          : 'Could not dismiss this notice. Try again.';
      if (error instanceof PriceGapError && error.status === 409)
        window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    } finally {
      this.busy = false;
    }
    if (this.dismissed || held) await this.focusPriceResult(row);
  }

  private async undoDismiss(): Promise<void> {
    const row = this.row;
    if (this.busy) return;
    const cache = currentConsoleSession()?.cache;
    const current = () =>
      this.isConnected &&
      this.row === row &&
      currentConsoleSession()?.cache === cache;
    this.busy = true;
    this.error = '';
    // Undo leaves with its receipt: when it held focus, hand focus to the
    // Dismiss for me that comes back, never to the page.
    const held = !!this.shadowRoot?.activeElement;
    try {
      await restorePriceGap(row.id);
      if (!current()) return;
      this.dismissed = false;
      cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
      refreshInboxCount();
    } catch {
      if (current()) this.error = 'Could not restore this notice.';
    } finally {
      this.busy = false;
    }
    if (held && !this.dismissed) await this.focusPriceResult(row);
  }

  /** Tell the list the row is gone, once the person has seen the receipt. */
  private settle(): void {
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
  }

  private renderDismissed(): unknown {
    return html`<div class="dismissed" tabindex="-1" role="status">
        Dismissed for you. Others still see it, and a new unpriced request shows
        it again.
      </div>
      <div class="actions">
        <sl-button
          size="small"
          ?loading=${this.busy}
          @click=${() => void this.undoDismiss()}
          >Undo</sl-button
        >
        <sl-button size="small" ?disabled=${this.busy} @click=${this.settle}
          >Done</sl-button
        >
      </div>
      ${this.undoError()}`;
  }

  private undoError(): unknown {
    return this.error
      ? html`<p class="undo-error" role="alert">${this.error}</p>`
      : nothing;
  }

  private priceActions(): unknown {
    const editor = this.priceEditor();
    const e = this.evidence;
    // Both can apply: the model's own price for later requests, and a price
    // for exactly the past period.
    const past = this.mayPricePast;
    return html`${
      editor
        ? html`<a href=${editor}
            >${e.cause === 'priced_since' ? 'Review price' : 'Set price'}</a
          >`
        : nothing
    }
    ${
      past
        ? html`<sl-button
            size="small"
            @click=${() =>
              void this.renderRoot
                .querySelector<PriceGapRepair>('price-gap-repair')
                ?.show()}
            >Price past requests</sl-button
          >`
        : nothing
    }
    ${
      typeof e.gap_fingerprint === 'string'
        ? html`<sl-button
            size="small"
            data-dismiss-price
            ?loading=${this.busy}
            title="Hides this notice for you only"
            @click=${() => void this.dismissForMe()}
            >Dismiss for me</sl-button
          >`
        : nothing
    }`;
  }

  /**
   * Home keeps each notice to one line: the title with its count, the fix
   * or Inbox link, and Dismiss for me. The cause sentence stays in Inbox.
   */
  private renderPriceGapCompact(): unknown {
    if (this.dismissed)
      return html`<div class="head">
          <slot name="title"></slot>
          <nav class="actions" aria-label=${`${this.row.title}: actions`}>
            <span class="dismissed" tabindex="-1" role="status"
              >Dismissed for you</span
            >
            <button
              class="link"
              type="button"
              aria-disabled=${this.busy}
              @click=${() => void this.undoDismiss()}
            >
              Undo
            </button>
          </nav>
        </div>
        ${this.undoError()}`;
    const editor = this.priceEditor();
    const inbox = '/console/inbox?item=' + encodeURIComponent(this.row.id);
    return html`<div class="head">
        <slot name="title"></slot>
        <nav class="actions" aria-label=${`${this.row.title}: actions`}>
          ${
            editor
              ? html`<a href=${editor}
                  >${this.evidence.cause === 'priced_since' ? 'Review price' : 'Set price'}</a
                >`
              : html`<a href=${inbox}>Open in Inbox</a>`
          }
          ${
            typeof this.evidence.gap_fingerprint === 'string'
              ? html`<button
                  class="link"
                  type="button"
                  data-dismiss-price
                  title="Hides this notice for you only"
                  ?disabled=${this.busy}
                  @click=${() => void this.dismissForMe()}
                >
                  Dismiss for me
                </button>`
              : nothing
          }
        </nav>
      </div>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
  }

  private renderPriceGap(): unknown {
    if (this.compact) return this.renderPriceGapCompact();
    if (this.dismissed) return this.renderDismissed();
    const e = this.evidence;
    const requests = Number(e.requests ?? 0);
    const providers = Array.isArray(e.providers) ? e.providers.map(String) : [];
    const editor = this.priceEditor();
    return html`<p>
        ${requests.toLocaleString()}
        request${requests === 1 ? ' has' : 's have'} no price, so spend for
        ${e.model} reads low. A measured zero is not listed here.
        ${this.priceCause()}
      </p>
      ${this.facts([
        ['Model', String(e.model ?? '')],
        ['Provider', providers.length ? providers.join(', ') : 'Unknown'],
        ['Model record', String(e.model_name || 'None')],
        ['Unpriced requests', requests.toLocaleString()],
        ['First unpriced', dated(e.first_at)],
        ['Latest unpriced', dated(e.last_at)],
      ])}
      ${
        !editor && !this.mayPricePast
          ? html`<p class="note">${this.priceUnavailable()}</p>`
          : nothing
      }
      <div class="actions">
        ${this.priceActions()}
        <a href="/console/spend?group=model">Open Spend</a>
      </div>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <price-gap-repair .gapId=${this.row.id}></price-gap-repair>`;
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

  private canActOnFinding(
    finding: MCPFinding,
    action: 'approve' | 'ignore'
  ): boolean {
    return (
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'view_mcp_findings') &&
      hasPermission(
        this.permissions,
        action === 'approve' ? 'approve_mcp_servers' : 'ignore_mcp_findings'
      ) &&
      finding.state === 'open' &&
      !this.saved &&
      (this.finding
        ? this.finding === finding
        : this.row?.eligible === true &&
          this.row.state === 'waiting' &&
          this.row.id === 'mcp:' + finding.id &&
          this.evidence.finding === finding)
    );
  }

  private async decideMcp(
    finding: MCPFinding,
    action: 'approve' | 'ignore'
  ): Promise<void> {
    if (this.busy || !this.canActOnFinding(finding, action)) return;
    const cache = currentConsoleSession()?.cache;
    const current = () =>
      this.isConnected &&
      !cache?.disposed &&
      currentConsoleSession()?.cache === cache &&
      this.canActOnFinding(finding, action);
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
      if (!confirmed || !current()) return;
      const controller = new AbortController();
      const release = cache?.onDispose(() => controller.abort());
      try {
        await decideMCPFinding(finding.id, action, controller.signal);
      } finally {
        release?.();
      }
      if (!current()) return;
      this.saved =
        action === 'approve'
          ? 'Saved. This registry revision is approved.'
          : 'Ignored for 7 days. The evidence stays recorded.';
      this.dispatchEvent(
        new CustomEvent('inbox-decided', { bubbles: true, composed: true })
      );
      cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
      window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
      void refreshInboxCount();
    } catch (error) {
      if (!current()) return;
      this.error =
        error instanceof Error ? error.message : 'Could not save the decision.';
    } finally {
      this.busy = false;
    }
  }

  private renderMcp(): unknown {
    const finding =
      this.finding ?? (this.evidence.finding as MCPFinding | undefined);
    if (
      this.permissions === undefined ||
      !hasPermission(this.permissions, 'view_mcp_findings')
    )
      return nothing;
    if (!finding) return html`<p>${this.row.detail}</p>`;
    const status =
      finding.state === 'ignored' && finding.ignored_until
        ? html`Ignored until ${formatLocalDateTime(finding.ignored_until)}`
        : finding.state === 'ignored'
          ? 'Ignored'
          : finding.state === 'resolved'
            ? 'Resolved'
            : 'Open';
    return html`<p>${finding.limitation}</p>
      ${this.facts(
        [
          ['Status', status],
          ['Registry ID', html`<code>${finding.server_id}</code>`],
          [
            'Registry revision',
            html`<code>${finding.registry_revision}</code>`,
          ],
          [
            'Evidence',
            finding.evidence_class === 'observed_call'
              ? 'Completed routed call'
              : 'Configuration only',
          ],
          ['Approval', finding.approval_state],
          ['Person', finding.person_id || 'Unknown'],
          ...(finding.agent_id ? [['Agent', finding.agent_id] as Fact] : []),
          ['First seen', when(finding.first_seen_at)],
          ['Last seen', when(finding.last_seen_at)],
        ],
        'inventory'
      )}
      ${this.saved ? html`<p role="status">${this.saved}</p>` : nothing}
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <div class="actions">
        ${
          this.canActOnFinding(finding, 'approve')
            ? html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => this.decideMcp(finding, 'approve')}
                >Approve inventory</sl-button
              >`
            : nothing
        }
        ${
          this.canActOnFinding(finding, 'ignore')
            ? html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => this.decideMcp(finding, 'ignore')}
                >Ignore for 7 days</sl-button
              >`
            : nothing
        }
        ${
          hasAnyPermission(this.permissions, ['view_tools', 'view_policies']) &&
          hasPermission(this.permissions, 'view_mcp_servers')
            ? html`<a href="/console/tools?tab=mcp">Open servers</a>`
            : nothing
        }
      </div>`;
  }

  /** Focus the first way to act on the notice (a link before a dismissal). */
  focusDecision(options?: FocusOptions): boolean {
    const target =
      this.renderRoot.querySelector<HTMLElement>('a[href]') ??
      this.renderRoot.querySelector<HTMLElement>('sl-button:not([disabled])');
    target?.focus(options);
    return Boolean(target);
  }

  render(): unknown {
    if (this.finding) return this.renderMcp();
    if (!this.row) return nothing;
    switch (noticeSource(this.row)) {
      case 'contribution': {
        const { conversation_id, contribution_id, release } = this.row.evidence;
        const href =
          sessionCaseHref('thread-' + String(conversation_id)) +
          (contribution_id
            ? '&contribution=' + encodeURIComponent(String(contribution_id))
            : '');
        return html`<p>${this.row.detail}</p>
          <div class="actions">
            <a href=${href}>Open conversation</a>
            ${
              release
                ? html`<a
                    href=${'https://github.com/preloop/preloop/releases/tag/' + encodeURIComponent(String(release))}
                    rel="noreferrer"
                    >View release</a
                  >`
                : nothing
            }
            ${this.renderDismiss()}
          </div>`;
      }
      case 'assignments': {
        const report = this.row.evidence.report_id;
        if (typeof report === 'string' && report)
          return html`<p>${this.row.detail}</p>
            <div class="actions">
              <a
                href=${'/console/reports/delivery/' + encodeURIComponent(report)}
                >Open delivery report</a
              >
            </div>`;
        return this.renderPlanStep();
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
      case 'agent':
        return this.renderAgent();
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
