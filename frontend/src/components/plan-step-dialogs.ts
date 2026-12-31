import { presetStyles } from './read-only-preset';
import { disclose } from '../console-motion';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/drawer/drawer.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import {
  announcePlanChange,
  changeStep,
  type ConsolePlan,
  type PlanStep,
  type TargetOption,
} from '../console-plan-api';
import type { ConsoleReadCache } from '../console-read-cache';
import { hasPermission } from '../permissions';
import { getConsoleAuthIdentity } from '../utils/console-auth-identity';
import { subscribeConsolePreferences } from '../utils/console-preferences';
import { ServerRuleReview, ruleReviewAvailable } from './plan-rule-review';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import './plan-handoff';
import './plan-target';
import './plan-skip';
import './plan-handback';

type Open = 'handoff' | 'handback' | 'skip' | 'controls' | 'invite' | null;

const CONTROLS = [
  {
    id: 'rule',
    title: 'Rules preset',
    need: 'Review which tools can run, need approval or are blocked.',
    action: 'Choose rules',
  },
  {
    id: 'budget',
    title: 'Budget',
    need: 'A soft and hard limit on spend for the account.',
    action: 'Set a budget',
    permission: 'manage_budgets',
  },
  {
    id: 'check',
    title: 'Compliance check',
    need: 'Agents and extensions checked against what is approved.',
    action: 'Set up check',
    permission: 'view_agents',
  },
] as const;

/**
 * Hosts the step dialogs for slotted plan rows: Hand off, Skip, Restore
 * and the Controls sheet. One host per page; dialogs open in place and
 * focus returns to the row that opened them.
 */
@customElement('plan-step-dialogs')
export class PlanStepDialogs extends LitElement {
  @property({ attribute: false }) steps: PlanStep[] = [];
  @state() private open: Open = null;
  @state() private step?: PlanStep;
  @state() private restoreError = '';
  @state() private control?: (typeof CONTROLS)[number]['id'];
  @state() private rules?: ServerRuleReview;
  private cache?: ConsoleReadCache;
  private reviewer: string | null = null;
  private address = '';
  private unsubscribe?: () => void;
  @state() private recovering = false;
  private recover?: AbortController;
  private opener?: HTMLElement | null;
  private email = '';
  private invitation?: { id: string; email: string; changed?: boolean };
  private release?: () => void;

  private get canInvite(): boolean {
    const session = currentConsoleSession();
    return (
      !!session?.enabled &&
      this.step?.facts.can_invite !== false &&
      hasPermission(session.permissions, 'invite_users')
    );
  }

  static styles = [
    unsafeCSS(consoleStyles),
    presetStyles,
    css`
      :host {
        display: block;
      }
      /* A closed dialog takes no room: Home lays these out in a column with
         gaps, and each empty box added one. */
      plan-handoff,
      plan-handback,
      plan-skip {
        display: contents;
      }
      sl-drawer {
        --size: 44rem;
      }
      sl-drawer::part(panel) {
        max-width: 100vw;
      }
      .control {
        padding: var(--sl-spacing-medium) 0;
        display: grid;
        grid-template-columns: 24px minmax(0, 1fr) auto;
        gap: var(--sl-spacing-small);
        align-items: start;
      }
      .rule-review {
        padding-bottom: var(--sl-spacing-medium);
        font-size: var(--console-text-body);
        line-height: var(--sl-line-height-dense);
        overflow-wrap: anywhere;
      }
      .rule-review:focus {
        outline: none;
      }
      .rule-review a {
        display: inline-block;
        color: var(--console-link-color);
        font-size: var(--console-text-meta);
        margin-top: var(--sl-spacing-small);
      }
      .rule-review sl-button + a {
        margin-inline-start: var(--sl-spacing-medium);
      }
      .rule-review p {
        margin-block: var(--sl-spacing-small);
      }
      .read-preset,
      .optional {
        margin-top: var(--sl-spacing-medium);
      }
      .read-preset summary {
        cursor: pointer;
        color: var(--console-link-color);
        padding-block: var(--sl-spacing-x-small);
      }
      .read-preset ul {
        max-height: 10rem;
        overflow: auto;
        padding-inline-start: var(--sl-spacing-large);
        margin-block: var(--sl-spacing-x-small);
      }
      .access-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-small);
      }
      .optional {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        padding-top: var(--sl-spacing-small);
      }
      .optional p {
        flex: 1 1 16rem;
        margin: 0;
      }
      .optional,
      .rule-review + .control,
      .control + .control {
        border-top: 1px solid var(--console-hairline);
      }
      .title {
        font-weight: 600;
      }
      .need,
      .evidence {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .ok {
        color: var(--sl-color-success-600);
      }
      .error {
        color: var(--sl-color-danger-600);
        margin: var(--sl-spacing-small) 0;
      }
      @media (max-width: 767px) {
        sl-drawer {
          --size: 100vw;
        }
        .rule-review a,
        .rule-review summary,
        .rule-review sl-button::part(base),
        .control sl-button::part(base) {
          box-sizing: border-box;
          align-content: center;
          min-height: 44px;
          align-items: center;
        }
        .control {
          grid-template-columns: 24px minmax(0, 1fr);
        }
        .control sl-button {
          grid-column: 2;
        }
        .control.rule-open {
          grid-template-columns: 24px minmax(0, 1fr) auto;
        }
        .control.rule-open sl-button {
          grid-column: 3;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.addEventListener('plan-handoff', this.onRow as EventListener);
    this.addEventListener('plan-skip', this.onRow as EventListener);
    this.addEventListener('plan-handback', this.onRow as EventListener);
    this.addEventListener('plan-controls', this.onRow as EventListener);
    this.addEventListener('plan-restore', this.onRestore);
    this.cache = currentConsoleSession()?.cache;
    this.unsubscribe = subscribeConsolePreferences(this.checkRules);
    window.addEventListener('popstate', this.checkRules);
    this.release = this.cache?.onDispose(() => this.close());
    this.addEventListener('plan-invite', this.onInvite as EventListener);
  }

  disconnectedCallback(): void {
    this.unsubscribe?.();
    window.removeEventListener('popstate', this.checkRules);
    this.release?.();
    this.close(false);
    super.disconnectedCallback();
  }

  private onRow = (event: CustomEvent<PlanStep>): void => {
    const source = event.composedPath()[0] as HTMLElement;
    this.restoreError = '';
    this.opener =
      source.shadowRoot
        ?.getElementById(event.detail.key)
        ?.querySelector<HTMLElement>(
          event.type === 'plan-controls'
            ? '.action sl-button'
            : '.menu sl-icon-button'
        ) ?? source;
    this.clearRules();
    if (event.type === 'plan-controls') {
      this.address = location.href;
      this.reviewer = getConsoleAuthIdentity();
    }
    this.step = event.detail;
    this.open =
      event.type === 'plan-handoff'
        ? 'handoff'
        : event.type === 'plan-handback'
          ? 'handback'
          : event.type === 'plan-skip'
            ? 'skip'
            : 'controls';
    if (this.open === 'handoff' && this.canInvite) void this.resumeInvitation();
  };

  /** Only the opaque ID returned by People and the original revision survive reload. */
  private get pendingKey(): string {
    const scope = currentConsoleSession()?.cache.scope;
    return scope && this.step
      ? ['plan.invite', scope.scope, scope.accessRevision, this.step.key].join(
          '.'
        )
      : '';
  }

  private rememberInvitation(id?: string): void {
    const key = this.pendingKey;
    if (!key) return;
    try {
      if (id)
        sessionStorage.setItem(
          key,
          JSON.stringify({ id, revision: this.step?.revision })
        );
      else sessionStorage.removeItem(key);
    } catch {
      /* Memory-only when storage is disabled. */
    }
  }

  private async resumeInvitation(): Promise<void> {
    const step = this.step;
    let pending;
    try {
      pending = JSON.parse(sessionStorage.getItem(this.pendingKey) ?? 'null');
    } catch {
      return;
    }
    if (!pending || !step || typeof pending.id !== 'string') return;
    if (step.invitation?.id === pending.id) {
      this.rememberInvitation();
      return;
    }
    this.recovering = true;
    const { signal } = (this.recover = new AbortController());
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/invitations/' + encodeURIComponent(pending.id),
        { signal, cache: 'no-store' }
      );
      const result = response.ok ? await response.json() : undefined;
      if (signal.aborted || this.step !== step) return;
      if (
        result?.id === pending.id &&
        result.email &&
        result.status === 'pending' &&
        this.canInvite
      ) {
        this.invitation = {
          id: result.id,
          email: result.email,
          changed: pending.revision !== step.revision,
        };
      } else {
        this.restoreError =
          'Could not confirm the pending invitation. Check People before inviting again.';
        if (response.status === 404 || response.ok) this.rememberInvitation();
        this.close(false);
      }
    } catch {
      if (!signal.aborted) {
        this.restoreError =
          'Could not confirm the invitation. Reopen Hand off to retry.';
        this.close(false);
      }
    } finally {
      if (!signal.aborted) this.recovering = false;
    }
  }

  private onInvite = (
    event: CustomEvent<{ step: PlanStep; email: string }>
  ): void => {
    if (
      !this.canInvite ||
      event.detail.step !== this.step ||
      this.open !== 'handoff'
    )
      return;
    this.email = event.detail.email;
    this.open = 'invite';
  };

  private onRestore = async (event: Event): Promise<void> => {
    const step = (event as CustomEvent<PlanStep>).detail;
    this.restoreError = '';
    try {
      const plan = await changeStep(step.key, {
        action: 'restore',
        revision: step.revision ?? 1,
      });
      this.saved(plan);
    } catch (error) {
      this.restoreError =
        (error as { status?: number }).status === 409
          ? 'This step changed. Review it again.'
          : 'Could not restore the step.';
      announcePlanChange(currentConsoleSession()?.cache);
    }
  };

  private saved(plan: ConsolePlan): void {
    if (!this.isConnected) return;
    this.dispatchEvent(
      new CustomEvent('plan-updated', {
        detail: plan,
        bubbles: true,
        composed: true,
      })
    );
    announcePlanChange(currentConsoleSession()?.cache);
  }

  private close(forget: boolean | Event = true): void {
    this.recover?.abort();
    this.recovering = false;
    if (forget !== false && this.invitation) this.rememberInvitation();
    this.control = undefined;
    this.clearRules();
    this.reviewer = null;
    this.open = null;
    this.email = '';
    this.invitation = undefined;
    this.step = undefined;
    const opener = this.opener;
    this.opener = null;
    requestAnimationFrame(() => opener?.focus?.());
  }

  private get canChooseRules(): boolean {
    const step = this.steps.find((s) => s.key === 'controls');
    return (
      this.isConnected &&
      this.open === 'controls' &&
      this.step?.key === 'controls' &&
      !!step &&
      step.revision === this.step.revision &&
      step.state !== 'skipped' &&
      step.facts.reason !== 'no_access' &&
      location.href === this.address &&
      ruleReviewAvailable(this.cache, this.reviewer, 'plan')
    );
  }

  private clearRules(): void {
    this.rules?.dispose();
    this.rules = undefined;
    if (this.control === 'rule') this.control = undefined;
  }

  private checkRules = (): void => {
    if (this.open === 'controls') this.requestUpdate();
  };

  private toggleControl(id: (typeof CONTROLS)[number]['id']): void {
    const closing = this.control === id;
    this.clearRules();
    this.control =
      closing || (id === 'rule' && !this.canChooseRules) ? undefined : id;
  }

  private pickServer(event: CustomEvent<TargetOption>): void {
    if (
      this.control !== 'rule' ||
      !this.canChooseRules ||
      !event.detail?.id ||
      !event.detail.name
    )
      return;
    this.rules?.dispose();
    const review: ServerRuleReview = new ServerRuleReview(
      { ...event.detail, source: 'plan' },
      () =>
        this.rules === review && this.control === 'rule' && this.canChooseRules,
      (focus) => {
        if (this.rules !== review) return;
        this.requestUpdate();
        if (focus)
          void this.updateComplete.then(() => {
            if (this.rules !== review) return;
            const panel =
              this.renderRoot.querySelector<HTMLElement>('.rule-review');
            panel?.focus({ preventScroll: true });
            panel?.scrollIntoView({ block: 'start' });
          });
      },
      (saved) => {
        if (this.rules !== review) return;
        this.clearRules();
        if (saved) this.refresh();
        void this.updateComplete.then(() =>
          this.renderRoot
            .querySelector<HTMLElement>('.control sl-button')
            ?.focus()
        );
      }
    );
    this.rules = review;
    void review.load();
  }

  private renderEditor(): unknown {
    if (this.control === 'budget')
      return html`<budget-policy-editor
        @budget-policies-changed=${this.refresh}
      ></budget-policy-editor>`;
    if (this.control === 'check')
      return html`<compliance-policy-settings
        @compliance-settings-changed=${this.refresh}
      ></compliance-policy-settings>`;
    if (this.control !== 'rule' || !this.canChooseRules) return nothing;
    return html`<plan-target
        pickOnly
        .rail=${{
          outcome: 'approve',
          steps: [],
          progress: { total: 0, verified: 0, skipped: 0 },
          target: {
            key: 'server_id',
            label: 'Server',
            revision: '',
            ...this.rules?.target,
          },
        }}
        @target-picked=${this.pickServer}
      ></plan-target>
      <div class="rule-review" tabindex="-1">
        ${this.rules ? this.rules.render() : html`<p class="need">Choose a connected server to review its rules.</p>`}
      </div>`;
  }

  private refresh(): void {
    announcePlanChange(currentConsoleSession()?.cache);
  }

  private renderControls(): unknown {
    const step = this.steps.find((s) => s.key === 'controls') ?? this.step;
    const have = (step?.facts?.controls ?? {}) as Record<string, boolean>;
    return html`<sl-drawer
      label="Controls"
      placement="end"
      ?open=${this.open === 'controls'}
      @sl-request-close=${(event: CustomEvent) => {
        if ((event.target as Element).localName === 'sl-drawer') this.close();
      }}
    >
      <p class="need">
        Set each control here. Progress updates when there is evidence.
      </p>
      ${CONTROLS.map(
        (control) =>
          html`<div
              class=${control.id === 'rule' && this.control === 'rule' ? 'control rule-open' : 'control'}
            >
              <sl-icon
                class=${have[control.id] ? 'ok' : ''}
                name=${have[control.id] ? 'check-lg' : 'circle'}
                aria-hidden="true"
              ></sl-icon>
              <div>
                <div class="title">${control.title}</div>
                <div class="need">${control.need}</div>
                <div class="evidence">
                  ${
                    have[control.id] === undefined
                      ? 'Cannot tell yet.'
                      : have[control.id]
                        ? 'In place.'
                        : 'Not in place yet.'
                  }
                </div>
              </div>
              ${
                (
                  control.id === 'rule'
                    ? this.canChooseRules
                    : hasPermission(
                        currentConsoleSession()?.permissions,
                        control.permission
                      )
                )
                  ? html`<sl-button
                      size="small"
                      aria-expanded=${this.control === control.id ? 'true' : 'false'}
                      @click=${() => this.toggleControl(control.id)}
                    >
                      ${this.control === control.id ? 'Close' : control.action}
                    </sl-button>`
                  : html`<span class="need">Ask an admin</span>`
              }
            </div>
            ${disclose(this.control === control.id, () => this.renderEditor())}`
      )}
    </sl-drawer>`;
  }

  render() {
    return html`<slot></slot>
      ${
        this.restoreError
          ? html`<div class="error" role="alert">${this.restoreError}</div>`
          : nothing
      }
      ${this.recovering ? html`<p role="status">Checking the invitation…</p>` : nothing}
      <plan-handoff
        .canInvite=${this.canInvite}
        .invitation=${this.invitation}
        @plan-stale=${() => announcePlanChange(currentConsoleSession()?.cache)}
        .step=${this.step}
        ?open=${this.open === 'handoff' && !this.recovering}
        @plan-dialog-close=${(event: CustomEvent) => this.close(!event.detail?.preserve)}
        @plan-saved=${(e: CustomEvent<ConsolePlan>) => {
          // The dialog shows its receipt; Done closes it and returns focus.
          this.saved(e.detail);
        }}
      ></plan-handoff>
      <plan-handback
        .step=${this.step}
        ?open=${this.open === 'handback'}
        @plan-stale=${this.refresh}
        @plan-dialog-close=${this.close}
        @plan-saved=${(e: CustomEvent<ConsolePlan>) => {
          this.saved(e.detail);
          this.close();
        }}
      ></plan-handback>
      <plan-skip
        .step=${this.step}
        ?open=${this.open === 'skip'}
        @plan-stale=${this.refresh}
        @plan-dialog-close=${this.close}
        @plan-saved=${(e: CustomEvent<ConsolePlan>) => {
          this.saved(e.detail);
          this.close();
        }}
      ></plan-skip>
      ${this.renderControls()}
      ${
        this.open === 'invite' && this.canInvite
          ? html`<invite-person
              open
              .initialEmail=${this.email}
              .handoffPermission=${this.step?.facts.handoff_permission}
              .handoffStep=${this.step?.key}
              @invite-person-sent=${(
                event: CustomEvent<{ id: string; email: string }>
              ) => {
                const { id, email } = event.detail;
                if (
                  this.open === 'invite' &&
                  !this.invitation &&
                  id &&
                  email &&
                  this.canInvite
                ) {
                  this.invitation = { id, email };
                  this.rememberInvitation(id);
                }
              }}
              @invite-person-closed=${() => {
                this.email = '';
                if (this.open === 'invite') this.open = 'handoff';
              }}
            ></invite-person>`
          : nothing
      }`;
  }

  protected willUpdate(): void {
    if (this.control === 'rule' && !this.canChooseRules) this.clearRules();
  }

  protected updated(): void {
    if (this.control === 'budget') void import('./budget-policy-editor');
    if (this.control === 'check') void import('./compliance-policy-settings');
    if (this.open === 'invite') void import('./invite-person');
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'plan-step-dialogs': PlanStepDialogs;
  }
}
