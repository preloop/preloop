import { memberName } from '../utils/member-name';
import { saveGovernanceChange } from '../utils/governance-change';
import type { SubjectGovernanceResponse } from '../types';
import { ESTIMATE_BASIS, ESTIMATE_LABEL } from '../utils/budget-basis';
import { disclose } from '../console-motion';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/menu-label/menu-label.js';
import { isCliOnboardableAgentKind } from '../utils/agent-kinds';
import { shellQuote } from '../utils/shell';
import { sessionCaseHref, sessionHref } from '../utils/session-window';
import {
  getAgentGovernance,
  getAIModel,
  getFlowGovernance,
  removeAccountAgent,
  updateAgentGovernance,
  updateFlowGovernance,
} from '../api';
import type { AIModel } from '../types';
import {
  SESSION_SUMMARIES_HREF,
  updateSessionSummarySetting,
} from '../session-summary-api';
import {
  callersText,
  causeText,
  dismissChoices,
  statusText,
  type DismissReason,
  type FailureCaller,
  type FailureGroup,
} from '../utils/inbox-wording';
import './budget-limits-dialog';
import './inbox-price-form';
import type { InboxPriceForm, PriceSetDetail } from './inbox-price-form';
import { confirmAgentRemoval } from './agent-remove-dialog';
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
import { Router } from '../router';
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
import {
  formatFutureRelativeTime,
  formatLocalDateTime,
  formatRelativeTime,
  parseUTCDate,
} from '../utils/date';
import { formatUsd, formatUsdExact } from '../utils/money';
import {
  announcePlanChange,
  type PlanStep,
  type StepState,
} from '../console-plan-api';
import { consoleHref } from '../console-route-aliases';
import {
  limitAdvice,
  limitPredicate,
  limitSettingHref,
  type RunLimit,
} from '../utils/run-limit';
import type { AllowanceWay } from '../allowance-api';
import { failedRunsHref } from '../utils/failure-category';
import './codex-sign-in';
import './plan-handback';
import { STATE_LABEL, TEAM_STEPS } from '../utils/plan-catalogue';

export type NoticeDismissal = DismissReason;

export interface NoticeDismissDetail {
  row: InboxRow;
  reason: NoticeDismissal;
  /** What was done, when the person fixed it here instead of dismissing. */
  text?: string;
  /** Take back what was done, besides showing the row again. */
  undo?: () => Promise<void>;
}

/** The parts every notice has, in the order they are read. */
interface NoticeParts {
  /** What happened, to whom, and the likely cause. */
  text: unknown;
  /** The one thing to do about it, done here. */
  primary?: unknown;
  /** Where the evidence is. */
  evidence?: { href: string; label: string };
  /** Facts for the Inbox. Home leaves them out. */
  details?: unknown;
  /** Other ways to settle it, in the Inbox. */
  more?: unknown;
  /** Offer the dismissal choices. */
  dismiss?: boolean;
}

type Fact = [label: unknown, value: unknown];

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
  // A minute of slack, so a clock that runs ahead never puts news in the future.
  const coming = parseUTCDate(at).getTime() > Date.now() + 60_000;
  return html`<time datetime=${at} title=${formatLocalDateTime(at)}
    >${coming ? formatFutureRelativeTime(at) : formatRelativeTime(at)}</time
  >`;
}

/** An ISO time, or now when none was recorded. */
function known(at: unknown): string {
  return typeof at === 'string' && Number.isFinite(Date.parse(at))
    ? at
    : new Date().toISOString();
}

/** "in 3 days" for a coming time, so a sentence can end on it. */
function until(at: unknown): unknown {
  return typeof at === 'string' && at ? when(at) : '';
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
  /** Which fix is open for this row. */
  @state() private fixing: '' | 'price' | 'limit' | 'repair' | 'key' = '';
  /** The model whose key is being replaced. */
  @state() private keyModel?: AIModel;
  @state() private copied = false;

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
      /* Home: the same two columns on every row. Title and sentence on the
         left, everything to press on the right; on narrow the links stack
         under the sentence. */
      :host([compact]) {
        container-type: inline-size;
      }
      /* Not hoisted: a size container is no longer the containing block of
         fixed content, and Shoelace's own maths still assumes it is, which
         puts a hoisted menu far from its button. */
      sl-dropdown {
        position: relative;
      }
      .head {
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        grid-template-areas: 'title links' 'short links';
        align-items: center;
        column-gap: var(--sl-spacing-medium);
      }
      .head > ::slotted(*) {
        grid-area: title;
        min-width: 0;
      }
      .title-line {
        display: flex;
        align-items: baseline;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
      }
      .head .actions {
        grid-area: links;
        justify-content: flex-end;
        margin-top: 0;
        gap: 0 var(--sl-spacing-medium);
        font-size: var(--console-text-meta);
      }
      p.short {
        grid-area: short;
        margin: 0;
        line-height: 1.25;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      @container (max-width: 36rem) {
        .head {
          grid-template-columns: minmax(0, 1fr);
          grid-template-areas: 'title' 'short' 'links';
        }
        .head .actions {
          justify-content: flex-start;
        }
      }
      .counted {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .counted summary {
        cursor: pointer;
        color: var(--console-link-color);
      }
      .counted p {
        font-size: inherit;
        margin: var(--sl-spacing-x-small) 0 0;
      }
      inbox-price-form {
        margin-top: var(--sl-spacing-small);
      }
      sl-menu-label::part(base) {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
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
      const before = changed.get('row') as InboxRow;
      this.error = '';
      if (before.id !== this.row?.id) {
        this.dismissed = false;
        this.fixing = '';
        this.keyModel = undefined;
        this.saved = '';
        this.copied = false;
      }
    }
  }

  private get evidence(): Record<string, unknown> {
    return (this.row?.evidence ?? {}) as Record<string, unknown>;
  }

  private dismiss(
    reason: NoticeDismissal,
    done?: { text: string; undo?: () => Promise<void> }
  ): void {
    this.dispatchEvent(
      new CustomEvent<NoticeDismissDetail>('inbox-notice-dismiss', {
        detail: { row: this.row, reason, ...done },
        bubbles: true,
        composed: true,
      })
    );
  }

  /** Say what was fixed: in place of the row when it can leave the list. */
  private settled(text: string, undo?: () => Promise<void>): void {
    if (this.canDismiss) this.dismiss('fixed', { text, undo });
    else {
      this.saved = text;
      currentConsoleSession()?.cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
    }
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

  /** The person may settle this notice for the account. */
  private get canDismiss(): boolean {
    return (
      !!this.row.fingerprint &&
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'manage_agents')
    );
  }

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
      const confirmed = await confirmAgentRemoval(
        row.title,
        String(row.evidence.agent_kind)
      );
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
    return html`<sl-dropdown placement="bottom-end">
      <sl-button slot="trigger" size="small" caret>Dismiss</sl-button>
      <sl-menu
        @sl-select=${(event: CustomEvent<{ item: { value: NoticeDismissal } }>) => this.dismiss(event.detail.item.value)}
      >
        <sl-menu-label>For everyone in this account</sl-menu-label>
        ${dismissChoices(this.row).map(
          ([reason, label]) =>
            html`<sl-menu-item value=${reason}>${label}</sl-menu-item>`
        )}
      </sl-menu>
    </sl-dropdown>`;
  }

  /**
   * One layout for every notice: what happened, one button that fixes it
   * here, one link to the evidence. Home shows the same text and the same
   * button; the Inbox adds the facts and the ways to settle it.
   */
  private notice(parts: NoticeParts): unknown {
    const { evidence } = parts;
    const link = evidence
      ? html`<a href=${evidence.href}>${evidence.label}</a>`
      : nothing;
    const error = this.error
      ? html`<p role="alert">${this.error}</p>`
      : nothing;
    const saved = this.saved
      ? html`<p role="status">${this.saved}</p>`
      : nothing;
    const primary = this.saved ? nothing : (parts.primary ?? nothing);
    if (this.compact)
      return html`<div class="head">
          <slot name="title"></slot>
          <p class="short">${parts.text}</p>
          <div
            class="actions"
            role="group"
            aria-label=${`${this.row.title}: actions`}
          >
            ${primary} ${link}
            <slot name="own"></slot>
          </div>
        </div>
        ${saved} ${error} ${this.renderFix()}`;
    return html`<p>${parts.text}</p>
      ${parts.details ?? nothing}
      <div class="actions">
        ${primary} ${link} ${parts.more ?? nothing}
        ${parts.dismiss === false ? nothing : this.renderDismiss()}
      </div>
      ${saved} ${error} ${this.renderFix()}`;
  }

  /** Home's title line, for the notices that keep a layout of their own. */
  private titleSlot(): unknown {
    return this.compact
      ? html`<div class="title-line">
          <slot name="title"></slot><slot name="own"></slot>
        </div>`
      : nothing;
  }

  /** Close the open fix and put focus back on the button that opened it. */
  private closeFix = (): void => {
    this.fixing = '';
    this.keyModel = undefined;
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>('[data-fix]')?.focus()
    );
  };

  private async openPrice(): Promise<void> {
    this.fixing = 'price';
    await this.updateComplete;
    await this.renderRoot
      .querySelector<InboxPriceForm>('inbox-price-form')
      ?.focusFirst();
  }

  /** The dialog or form behind the notice's button. */
  private renderFix(): unknown {
    return html`${disclose(this.fixing === 'price', () => this.renderPriceForm())}${this.renderFixDialog()}`;
  }

  private renderPriceForm(): unknown {
    const e = this.evidence;
    return html`<inbox-price-form
      .subject=${{
        alias: String(e.model ?? ''),
        modelId: typeof e.ai_model_id === 'string' ? e.ai_model_id : null,
        provider:
          Array.isArray(e.providers) && e.providers.length === 1
            ? String(e.providers[0])
            : null,
        firstAt: known(e.first_at),
        lastAt: known(e.newest_at ?? e.last_at),
        onlyUnpriced: e.source !== 'zero_price',
      }}
      @price-cancel=${this.closeFix}
      @price-set=${(event: CustomEvent<PriceSetDetail>) => {
        this.fixing = '';
        this.settled(event.detail.text, event.detail.undo);
      }}
    ></inbox-price-form>`;
  }

  private renderFixDialog(): unknown {
    const e = this.evidence;
    switch (this.fixing) {
      case 'limit':
        return html`<budget-limits-dialog
          open
          billingEnabled
          .policyId=${typeof e.policy_id === 'string' ? e.policy_id : undefined}
          @budget-policies-changed=${() => window.dispatchEvent(new Event(INBOX_CHANGED_EVENT))}
          @budget-limits-hide=${() => {
            this.closeFix();
            window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
          }}
        ></budget-limits-dialog>`;
      case 'repair':
        return html`<run-repair
          open
          .executionId=${String(e.execution_id)}
          .flowId=${String(e.flow_id)}
          .errorLine=${`${this.row.title}. Cause: ${this.row.detail.toLowerCase()}.`}
          .failureCategory=${String(e.cause ?? '')}
          .limit=${(e.limit as RunLimit | null) ?? null}
          .canEditFlows=${this.may('edit_flows')}
          .canEditRules=${this.may('manage_policies')}
          .canEditTrackers=${this.may('edit_trackers')}
          .canViewCost=${this.may('view_cost')}
          .signinHref=${'/console/trackers'}
          .ruleHref=${'/console/rules'}
          .flowEditHref=${`/console/flows/${encodeURIComponent(String(e.flow_id))}?edit=true`}
          @repair-close=${this.closeFix}
          @repair-inspect=${() => Router.go(`/console/runs/${encodeURIComponent(String(e.execution_id))}`)}
        ></run-repair>`;
      case 'key':
        return this.keyModel
          ? html`<add-ai-model-modal
              open
              .model=${this.keyModel}
              @close-modal=${this.closeFix}
              @model-updated=${() => {
                this.fixing = '';
                this.keyModel = undefined;
                this.settled(
                  `${this.evidence.model}: the model was saved with the new key. It comes back if a request fails again.`
                );
              }}
            ></add-ai-model-modal>`
          : nothing;
      default:
        return nothing;
    }
  }

  private may(permission: string): boolean {
    return (
      this.permissions !== undefined &&
      hasPermission(this.permissions, permission)
    );
  }

  /** Dialogs with a heavy import load when they are first asked for. */
  private async openRepair(): Promise<void> {
    this.error = '';
    try {
      await import('./run-repair');
      this.fixing = 'repair';
    } catch {
      this.error = 'Could not open the repair. Try again.';
    }
  }

  private async openKey(id: string): Promise<void> {
    if (this.busy) return;
    const row = this.row;
    this.busy = true;
    this.error = '';
    try {
      const [model] = await Promise.all([
        getAIModel(id),
        import('./add-ai-model-modal'),
      ]);
      if (!this.isConnected || this.row.id !== row.id) return;
      this.keyModel = model;
      this.fixing = 'key';
    } catch {
      if (this.row.id === row.id)
        this.error = 'Could not open this model. Try again.';
    } finally {
      this.busy = false;
    }
  }

  private async copyCommand(command: string): Promise<void> {
    this.error = '';
    try {
      await navigator.clipboard.writeText(command);
      this.copied = true;
    } catch {
      this.error = 'Could not copy. Select the command and copy it.';
    }
  }

  private renderAgent(): unknown {
    const e = this.evidence;
    const id = String(e.agent_id);
    const incomplete = e.onboarding_state === 'incomplete';
    const cli = isCliOnboardableAgentKind(String(e.agent_kind));
    const command =
      'preloop agents onboard ' + shellQuote(this.row.title || id);
    const settle = e.can_manage === true && this.mayDismiss;
    const text: unknown[] = [];
    if (e.live_validation_status === 'failed')
      text.push(
        html`The live check failed ${when(e.last_validated_at)}: the agent could
        not complete a call through the gateway.`
      );
    if (incomplete)
      text.push(
        cli
          ? 'Setup was not finished, so its calls are not checked yet. Run this command on the machine where it runs, or remove the agent if it is gone.'
          : 'This custom agent has not connected yet. Start it on the machine where it runs, or remove it if it is gone.'
      );
    if (e.failed)
      text.push(
        !e.started_at
          ? html`${e.failed} of ${e.total} requests failed in its last session.`
          : isOld(e.started_at)
            ? html`${e.failed} of ${e.total} requests failed. Its last session
              started ${when(e.started_at)}.`
            : html`${e.failed} of ${e.total} requests failed in the session
              started ${when(e.started_at)}.`
      );
    const session =
      !!e.failed && !!e.session_id && this.may('view_runtime_sessions');
    return this.notice({
      text: text.map((part, i) => html`${i ? ' ' : ''}${part}`),
      details:
        incomplete && cli
          ? html`<div class="command"><code>${command}</code></div>`
          : nothing,
      primary:
        incomplete && cli
          ? html`${this.compact ? html`<code>${command}</code>` : nothing}<sl-button
                size="small"
                variant=${this.compact ? 'default' : 'primary'}
                data-fix
                @click=${() => void this.copyCommand(command)}
                >${this.copied ? 'Copied' : 'Copy command'}</sl-button
              >`
          : undefined,
      evidence: session
        ? { href: sessionHref(String(e.session_id)), label: 'Open session' }
        : {
            href: '/console/agents/' + encodeURIComponent(id),
            label: 'Open agent',
          },
      more:
        incomplete && settle
          ? html`<sl-button
              variant="danger"
              outline
              size="small"
              ?loading=${this.busy}
              @click=${this.removeAgent}
              >Remove agent</sl-button
            >`
          : nothing,
      dismiss: settle,
    });
  }

  private renderFlow(): unknown {
    const e = this.evidence;
    const count = Number(e.count ?? 0);
    const limit = (e.limit as RunLimit | null | undefined) ?? null;
    const budget = limit?.key === 'limit_budget' && e.can_edit_limits === true;
    const repair =
      !budget && typeof e.execution_id === 'string' && this.may('edit_flows');
    const place = limit && limitSettingHref(limit, String(e.flow_id ?? ''));
    const advice = limit && limitAdvice(limit);
    const cause = this.row.detail.toLowerCase();
    // Scheduled reports are one row for every failure since the last success.
    const streak = Number(e.scheduled_streak ?? 0);
    return this.notice({
      text: limit
        ? html`${e.flow} ${limitPredicate(limit)}
          ${count === 1 ? 'once' : `${count} times`} in the last 7 days, last
          ${when(e.newest_at)}.${advice ? ` ${advice}` : ''}${
            place && !this.compact
              ? html` <a href=${consoleHref(place.href)}>${place.label}</a>`
              : nothing
          }`
        : streak
          ? html`${e.flow} failed on
            ${streak === 1 ? 'its last scheduled run' : `its last ${streak} scheduled runs in a row`},
            last ${when(e.newest_at)}. ${this.row.detail}`
          : html`${e.flow} failed ${count === 1 ? 'once' : `${count} times`} in
            the last 7 days, last ${when(e.newest_at)}. Cause: ${cause}.`,
      primary: budget
        ? html`<sl-button
            size="small"
            variant=${this.compact ? 'default' : 'primary'}
            data-fix
            @click=${() => (this.fixing = 'limit')}
            >Raise limit</sl-button
          >`
        : repair
          ? html`<sl-button
              size="small"
              variant=${this.compact ? 'default' : 'primary'}
              data-fix
              @click=${() => void this.openRepair()}
              >${limit?.setting ? 'Raise limit' : 'Repair flow'}</sl-button
            >`
          : undefined,
      // The failed runs list covers seven days, a weekly streak more.
      evidence:
        e.builtin || streak
          ? {
              href: `/console/runs/${encodeURIComponent(String(e.execution_id))}`,
              label: 'Open latest run',
            }
          : {
              href: failedRunsHref(
                String(e.flow_id ?? ''),
                String(e.cause ?? '')
              ),
              label: 'Open failed runs',
            },
    });
  }

  private renderBudget(): unknown {
    const e = this.evidence;
    // Usage at API prices: an estimate that includes subscriptions, no bill.
    const estimate = e.basis === ESTIMATE_BASIS;
    const spent =
      typeof e.spent_usd !== 'number'
        ? nothing
        : estimate
          ? html`${usd(e.spent_usd)} of estimated usage at API prices in this
            period. `
          : html`${usd(e.spent_usd)} est. is
            spent${typeof e.hard_limit_usd === 'number' ? html` of ${usd(e.hard_limit_usd)}` : nothing}
            in this period. `;
    const text = e.test
      ? 'This is a test. No spend changed.'
      : html`${spent}${
          e.refused
            ? 'The projected call was refused.'
            : e.stopped
              ? html`Requests in this scope are stopped until the limit changes
                or the period ends ${until(e.reset)}.`
              : estimate
                ? 'This is an estimate, not a bill. This budget only alerts.'
                : e.hard_limit_usd == null
                  ? 'This budget only warns.'
                  : 'New priced calls above the limit are refused.'
        }`;
    return this.notice({
      text,
      details: this.facts([
        ['Scope', String(e.scope ?? '')],
        [
          estimate ? 'Estimated usage this period' : 'Spent this period (est.)',
          usd(e.spent_usd),
        ],
        ...(estimate ? [['Basis', ESTIMATE_LABEL] as Fact] : []),
        ['Projected spend', usd(e.projected)],
        ['Resets', when(e.reset)],
        ['Warning at', usd(e.soft_limit_usd)],
        ...(estimate ? [] : [['Stop at', usd(e.hard_limit_usd)] as Fact]),
        ['Period', String(e.period ?? '')],
      ]),
      primary:
        e.can_edit && !e.test
          ? html`<sl-button
              size="small"
              variant=${this.compact ? 'default' : 'primary'}
              data-fix
              @click=${() => (this.fixing = 'limit')}
              >${e.hard_limit_usd == null ? 'Change budget' : 'Raise limit'}</sl-button
            >`
          : undefined,
      evidence: e.policy_id
        ? {
            href:
              '/console/spend/budgets?policy=' +
              encodeURIComponent(String(e.policy_id)),
            label: 'Open budget',
          }
        : { href: '/console/spend', label: 'Open Spend' },
    });
  }

  /** Is $0 right for this model? Both answers are given here. */
  private renderZeroPrice(): unknown {
    const e = this.evidence;
    const model = String(e.model ?? '');
    const requests = Number(e.requests ?? 0);
    const priced = e.can_set_price === true && this.may('edit_ai_models');
    const free = e.can_accept === true && this.canDismiss;
    const small = this.compact ? 'default' : 'primary';
    return this.notice({
      text: html`${requests.toLocaleString()}
      request${requests === 1 ? '' : 's'} to ${model} in the last 7 days
      ${requests === 1 ? 'was' : 'were'} recorded at $0. Is ${model} free for
      you?`,
      primary:
        this.fixing === 'price'
          ? undefined
          : html`${
              free
                ? html`<sl-button
                    size="small"
                    variant=${small}
                    @click=${() =>
                      this.dismiss('expected', {
                        text: `${model} is free. You will not be asked about it again.`,
                      })}
                    >Yes, it is free</sl-button
                  >`
                : nothing
            }${
              priced
                ? html`<sl-button
                    size="small"
                    data-fix
                    @click=${() => void this.openPrice()}
                    >No, set a price</sl-button
                  >`
                : nothing
            }`,
      details: html`<details class="counted">
        <summary>How this is counted</summary>
        <p>
          Only requests that used tokens are counted. Requests paid for by a
          subscription, and requests the caller cancelled, are left out.
          ${priced ? nothing : 'An admin with model and budget access can set a price.'}
        </p>
      </details>`,
      evidence: {
        href: e.ai_model_id
          ? '/console/models/' + encodeURIComponent(String(e.ai_model_id))
          : '/console/spend?group=model',
        label: e.ai_model_id ? 'Open model' : 'Open Spend',
      },
      dismiss: false,
    });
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
        return `Spend for ${alias} reads low until it has a price.`;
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

  /** Set the price here. A model priced since only needs its price checked. */
  private priceButton(): unknown {
    const editor = this.priceEditor();
    if (!editor || this.fixing === 'price' || this.saved) return nothing;
    if (this.evidence.cause === 'priced_since')
      return html`<a href=${editor}>Review price</a>`;
    return html`<sl-button
      size="small"
      variant=${this.compact ? 'default' : 'primary'}
      data-fix
      @click=${() => void this.openPrice()}
      >Set price</sl-button
    >`;
  }

  private priceActions(): unknown {
    const e = this.evidence;
    // Both can apply: the model's own price for later requests, and a price
    // for exactly the past period.
    const past = this.mayPricePast;
    return html`${this.priceButton()}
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
   * Home shows the same button as the Inbox under one sentence with the
   * cause, and Dismiss for me. The facts stay in the Inbox.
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
        <p class="short">${this.priceCause()}</p>
        <nav class="actions" aria-label=${`${this.row.title}: actions`}>
          ${editor ? this.priceButton() : html`<a href=${inbox}>Open in Inbox</a>`}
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
      ${this.saved ? html`<p role="status">${this.saved}</p>` : nothing}
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${this.renderFix()}`;
  }

  private renderPriceGap(): unknown {
    if (this.compact) return this.renderPriceGapCompact();
    if (this.dismissed) return this.renderDismissed();
    const editor = this.priceEditor();
    // The row already says how many requests have no price.
    return html`${this.saved ? nothing : html`<p>${this.priceCause()}</p>`}
      ${
        !editor && !this.mayPricePast
          ? html`<p class="note">${this.priceUnavailable()}</p>`
          : nothing
      }
      <div class="actions">
        ${this.priceActions()}
        <a href="/console/spend?group=model">Open Spend</a>
      </div>
      ${this.saved ? html`<p role="status">${this.saved}</p>` : nothing}
      ${this.renderFix()}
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
    const spent =
      typeof d.spend_usd === 'number'
        ? html` ${usd(d.spend_usd)} ${session ? 'in one session' : 'that day'}.`
        : nothing;
    return this.notice({
      text: html`${e.rule_label} for ${e.user_name}.${spent}`,
      details: this.facts(rows),
      primary:
        e.can_edit && !this.compact
          ? html`<sl-button size="small" @click=${this.openSpendAlerts}
              >Spend alerts</sl-button
            >`
          : undefined,
      evidence: session
        ? {
            href: `/console/runtime-sessions?sessionId=${encodeURIComponent(String(e.session_id))}`,
            label: 'Open session',
          }
        : { href: '/console/spend', label: 'Open Spend' },
    });
  }

  private renderAllowance(): unknown {
    const e = this.evidence;
    const ways = ((e.ways ?? []) as AllowanceWay[]).filter(
      // A way this reader may not take has no address.
      (way): way is AllowanceWay & { path: string } => !!way.path
    );
    return this.notice({
      text: this.row.detail,
      details: html`<p>${e.at_limit} ${e.renewal}</p>`,
      primary: html`${ways.map(
        (way) =>
          html`<sl-button size="small" href=${consoleHref(way.path)}
            >${way.label}</sl-button
          >`
      )}`,
      evidence: {
        href: consoleHref('/console/spend/allowance'),
        label: 'See where it went',
      },
    });
  }

  private renderPolicy(): unknown {
    const e = this.evidence;
    const count = Number(e.count ?? 0);
    const target = TARGETS[String(e.target)] ?? 'activity';
    const latency =
      typeof e.last_latency_ms === 'number'
        ? `${Math.round(e.last_latency_ms)} ms${e.last_cache_hit === true ? ' (cached)' : e.last_cache_hit === false ? ' (fresh)' : ''}`
        : null;
    const lastBy = memberName({
      display_name: e.last_display_name as string | null,
      username: e.last_username as string | null,
    });
    const rows: Fact[] = [
      ['Rule', html`<code>${e.rule_id}</code>`],
      ['Matches in the last 7 days', count.toLocaleString()],
      [
        'Last match',
        html`${when(e.last_at)}${lastBy ? html` by ${lastBy}` : nothing}`,
      ],
      [
        'Latest excerpt (secrets redacted)',
        e.last_excerpt ? html`<code>${e.last_excerpt}</code>` : 'Not available',
      ],
    ];
    if (latency) rows.push(['Last verdict', latency]);
    return this.notice({
      text: html`This notify rule matched ${target}
      ${count === 1 ? 'once' : `${count} times`}. Nothing was held; the rule
      only tells you.`,
      details: this.facts(rows),
      evidence: { href: POLICY_NOTICE_HREF, label: 'Review rule' },
    });
  }

  /** The first cause a person can fix here, newest group first. */
  private modelFix(groups: FailureGroup[]): unknown {
    const e = this.evidence;
    const variant = this.compact ? 'default' : 'primary';
    for (const group of groups) {
      if (group.cause === 'model_not_allowed') {
        const caller = (group.callers ?? []).find((item) =>
          item.type === 'flow'
            ? this.may('edit_flows')
            : hasAnyPermission(this.permissions, [
                'manage_agents',
                'manage_own_agents',
              ]) && this.permissions !== undefined
        );
        if (caller)
          return html`<sl-button
            size="small"
            variant=${variant}
            data-fix
            ?loading=${this.busy}
            @click=${() => void this.allowModel(caller)}
            >Allow model</sl-button
          >`;
      }
      if (group.cause === 'budget' && this.may('manage_budgets'))
        return html`<sl-button
          size="small"
          variant=${variant}
          data-fix
          @click=${() => (this.fixing = 'limit')}
          >Raise limit</sl-button
        >`;
      if (
        (group.cause === 'credential' || group.cause === 'quota') &&
        typeof e.ai_model_id === 'string' &&
        this.may('edit_ai_models')
      )
        return html`<sl-button
          size="small"
          variant=${variant}
          data-fix
          ?loading=${this.busy}
          @click=${() => void this.openKey(String(e.ai_model_id))}
          >Replace key</sl-button
        >`;
    }
    return undefined;
  }

  /** Add this model to one caller's list, after naming both. */
  private async allowModel(caller: FailureCaller): Promise<void> {
    if (this.busy) return;
    const row = this.row;
    const model = String(this.evidence.model);
    const flow = caller.type === 'flow';
    const current = () => this.isConnected && this.row.id === row.id;
    this.busy = true;
    this.error = '';
    try {
      const confirmed = await confirmDialog({
        title: `Allow ${model} for ${caller.name}?`,
        message: `${caller.name} may use ${model} from its next request. Its budgets and rules stay as they are.`,
        confirmLabel: 'Allow model',
        variant: 'primary',
      });
      if (!confirmed || !current()) return;
      const change = async (
        edit: (allowed: string[]) => string[]
      ): Promise<void> => {
        const read = (): Promise<SubjectGovernanceResponse> =>
          flow ? getFlowGovernance(caller.id) : getAgentGovernance(caller.id);
        const base = await read();
        await saveGovernanceChange({
          base,
          mine: {
            ...base.config,
            allowed_models: edit(base.config.allowed_models ?? []),
          },
          read,
          write: (next, revision) =>
            flow
              ? updateFlowGovernance(caller.id, next, revision)
              : updateAgentGovernance(caller.id, next, revision),
        });
      };
      let changed = false;
      await change((allowed) => {
        // An empty list allows every model: adding one would narrow it.
        changed = allowed.length > 0 && !allowed.includes(model);
        return changed ? [...allowed, model] : allowed;
      });
      if (!current()) return;
      this.settled(
        changed
          ? `${caller.name} may now use ${model}. This comes back if a request fails again.`
          : `${caller.name} may already use ${model}. This comes back if a request fails again.`,
        changed
          ? () => change((allowed) => allowed.filter((name) => name !== model))
          : undefined
      );
    } catch {
      if (current())
        this.error = `Could not change the models ${caller.name} may use. Nothing was changed.`;
    } finally {
      this.busy = false;
    }
  }

  private renderModel(): unknown {
    const e = this.evidence;
    const model = String(e.model ?? '');
    const groups = (e.failures ?? []) as FailureGroup[];
    const count = Number(e.count ?? 0);
    // The largest group is what the sentence is about.
    const main = groups.reduce<FailureGroup | undefined>(
      (best, group) =>
        !best || (group.count ?? 1) > (best.count ?? 1) ? group : best,
      undefined
    );
    const from = main ? callersText(main) : '';
    const all = !!main && (main.count ?? 0) === count;
    return this.notice({
      text: html`${count.toLocaleString()} request${count === 1 ? '' : 's'} to
      ${model} failed in the last 7
      days${from ? html`, ${all ? '' : 'most '}from ${from}` : nothing}.
      ${main ? causeText(main, model) : nothing}`,
      details: this.facts(
        groups.map((group): Fact => {
          const times = group.count ?? 1;
          const who = callersText(group);
          return [
            html`${statusText(group.status_code, group.cause)}${times > 1 ? html` · ${times.toLocaleString()} times` : nothing}`,
            html`${who ? html`${who} · ` : nothing}${group.provider ? html`${group.provider} · ` : nothing}${
              times > 1 && group.first_at
                ? html`first ${when(group.first_at)}, last ${when(group.at)}`
                : when(group.at)
            }${group !== main && group.cause ? html`<br />${causeText(group, model)}` : nothing}`,
          ];
        })
      ),
      primary: this.modelFix(groups),
      evidence: {
        href: e.ai_model_id
          ? `/console/models/${encodeURIComponent(String(e.ai_model_id))}`
          : `/console/models?search=${encodeURIComponent(model)}`,
        label: 'Open model',
      },
    });
  }

  /** A Codex login ended; its failures and waiting flows are counted here. */
  private renderSignIn(): unknown {
    const e = this.evidence;
    const waiting = Number(e.waiting_flows ?? 0);
    const failed = Number(e.failed_runs ?? 0);
    const requests = Number(e.failed_requests ?? 0);
    const models = (e.models ?? []) as string[];
    return this.notice({
      text: html`${this.summaryInHeader ? nothing : html`${this.row.detail} `}${waiting ? 'Waiting runs start by themselves after the sign-in.' : 'New runs work again after the sign-in.'}`,
      details: this.facts([
        ['Expired', dated(this.row.requested_at)],
        ['Models', models.join(', ') || 'None'],
        ['Flows waiting', waiting.toLocaleString()],
        [
          'Failed because of it',
          `${failed.toLocaleString()} run${failed === 1 ? '' : 's'}, ${requests.toLocaleString()} request${requests === 1 ? '' : 's'}`,
        ],
      ]),
      primary: this.may('edit_ai_models')
        ? html`<codex-sign-in
            login-id=${String(e.login_id)}
            @signed-in=${() => {
              this.saved = 'Signed in. Waiting runs start in a few minutes.';
              this.inboxChanged();
            }}
          ></codex-sign-in>`
        : nothing,
      evidence: {
        href: '/console/settings/subscriptions',
        label: 'Open subscriptions',
      },
    });
  }

  private inboxChanged(): void {
    currentConsoleSession()?.cache?.invalidate(
      'console.inbox',
      'console.inbox.count',
      'console.home.inbox'
    );
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    void refreshInboxCount();
  }

  /** Repeated failures turned the account's session summaries off. */
  private renderSummariesOff(): unknown {
    const e = this.evidence;
    const detail = this.row.detail.replace(/\.$/, '');
    return this.notice({
      text: `${this.summaryInHeader ? '' : `${detail}. `}New sessions get no summary until someone turns them back on.`,
      details: this.facts([
        ['Off since', dated(e.off_since)],
        ['Model', e.model ? String(e.model) : 'None'],
      ]),
      primary: this.may('edit_ai_models')
        ? html`<sl-button
            size="small"
            ?loading=${this.busy}
            @click=${() => void this.turnSummariesOn()}
            >Turn on</sl-button
          >`
        : nothing,
      evidence: { href: SESSION_SUMMARIES_HREF, label: 'Open setting' },
    });
  }

  private async turnSummariesOn(): Promise<void> {
    if (this.busy) return;
    this.busy = true;
    this.error = '';
    try {
      await updateSessionSummarySetting({ enabled: true });
      this.saved = 'Session summaries are on.';
      this.inboxChanged();
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not save the setting.';
    } finally {
      this.busy = false;
    }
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
    return this.notice({
      text: 'A delivery report proposes changes that wait for a person. Decide each on the report.',
      evidence: { href, label: 'Open report' },
      details: html` <ul>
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
      </ul>`,
    });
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
        return this.notice({
          text: this.row.detail,
          evidence: { href, label: 'Open conversation' },
          more: release
            ? html`<a
                href=${'https://github.com/preloop/preloop/releases/tag/' + encodeURIComponent(String(release))}
                rel="noreferrer"
                >View release</a
              >`
            : nothing,
        });
      }
      case 'steps':
      case 'assignments': {
        const report = this.row.evidence.report_id;
        if (typeof report === 'string' && report)
          return this.notice({
            text: this.row.detail,
            evidence: {
              href: '/console/reports/delivery/' + encodeURIComponent(report),
              label: 'Open delivery report',
            },
            dismiss: false,
          });
        return html`${this.titleSlot()}${this.renderPlanStep()}`;
      }
      case 'governor': {
        const { flow_id, execution_id, held_since } = this.evidence;
        return this.notice({
          text: html`${this.row.detail} Waiting since ${when(held_since)}.`,
          primary: html`<a
            href=${'/console/flows/settings?flow_id=' + encodeURIComponent(String(flow_id))}
            >Flow settings</a
          >`,
          evidence: {
            href: '/console/runs/' + encodeURIComponent(String(execution_id)),
            label: 'Open run',
          },
          more: html`<a
            href=${'/console/flows/' + encodeURIComponent(String(flow_id))}
            >Open flow</a
          >`,
        });
      }
      case 'agent':
        return this.renderAgent();
      case 'flow':
        return this.renderFlow();
      case 'budget':
        return this.renderBudget();
      case 'price_gap':
        return this.renderPriceGap();
      case 'zero_price':
        return this.renderZeroPrice();
      case 'spend_outlier':
        return this.renderSpendOutlier();
      case 'allowance':
        return this.renderAllowance();
      case 'policy':
        return this.renderPolicy();
      case 'model':
        return this.renderModel();
      case 'sign_in':
        return this.renderSignIn();
      case 'session_summaries':
        return this.renderSummariesOff();
      case 'delivery_report':
        return this.renderReport();
      case 'mcp':
        return html`${this.titleSlot()}${this.renderMcp()}`;
      default:
        return this.notice({
          text: this.row.detail,
          evidence: this.compact
            ? {
                href: '/console/inbox?item=' + encodeURIComponent(this.row.id),
                label: 'Open in Inbox',
              }
            : undefined,
        });
    }
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-notice': InboxNotice;
  }
}
