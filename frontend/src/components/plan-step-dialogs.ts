import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/drawer/drawer.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  announcePlanChange,
  changeStep,
  type ConsolePlan,
  type PlanStep,
} from '../console-plan-api';
import { hasPermission } from '../permissions';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import './plan-handoff';
import './plan-skip';

type Open = 'handoff' | 'skip' | 'controls' | 'invite' | 'budget' | null;

const CONTROLS = [
  {
    id: 'rule',
    title: 'Rules preset',
    need: 'Choose which tools may run, what is held and what is refused.',
    action: 'Choose rules',
    href: '/console/rules',
  },
  {
    id: 'budget',
    title: 'Budget',
    need: 'A soft and hard limit on spend for the account.',
    action: 'Set a budget',
    href: null,
  },
  {
    id: 'check',
    title: 'Compliance check',
    need: 'Agents and extensions checked against what is approved.',
    action: 'Open compliance',
    href: '/console/settings/compliance',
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
  private opener?: HTMLElement | null;
  private email = '';
  private invitation?: { id: string; email: string };
  private release?: () => void;

  private get canInvite(): boolean {
    const session = currentConsoleSession();
    return (
      !!session?.enabled && hasPermission(session.permissions, 'invite_users')
    );
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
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
      @media (max-width: 599px) {
        .control {
          grid-template-columns: 24px minmax(0, 1fr);
        }
        .control sl-button {
          grid-column: 2;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.addEventListener('plan-handoff', this.onRow as EventListener);
    this.addEventListener('plan-skip', this.onRow as EventListener);
    this.addEventListener('plan-controls', this.onRow as EventListener);
    this.addEventListener('plan-restore', this.onRestore);
    this.release = currentConsoleSession()?.cache.onDispose(() => this.close());
    this.addEventListener('plan-invite', this.onInvite as EventListener);
  }

  disconnectedCallback(): void {
    this.release?.();
    this.close();
    super.disconnectedCallback();
  }

  private onRow = (event: CustomEvent<PlanStep>): void => {
    this.opener = (event.composedPath()[0] as HTMLElement) ?? null;
    this.step = event.detail;
    this.open =
      event.type === 'plan-handoff'
        ? 'handoff'
        : event.type === 'plan-skip'
          ? 'skip'
          : 'controls';
  };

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

  private close(): void {
    this.open = null;
    this.email = '';
    this.invitation = undefined;
    this.step = undefined;
    const opener = this.opener;
    this.opener = null;
    requestAnimationFrame(() => opener?.focus?.());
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
        Set all three here. Each shows its own evidence; none depends on
        another.
      </p>
      ${CONTROLS.map(
        (control) =>
          html`<div class="control">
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
              control.href
                ? html`<sl-button size="small" href=${control.href}
                    >${control.action}</sl-button
                  >`
                : html`<sl-button
                    size="small"
                    @click=${() => (this.open = 'budget')}
                    >${control.action}</sl-button
                  >`
            }
          </div>`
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
      <plan-handoff
        .canInvite=${this.canInvite}
        .invitation=${this.invitation}
        @plan-stale=${() => announcePlanChange(currentConsoleSession()?.cache)}
        .step=${this.step}
        ?open=${this.open === 'handoff'}
        @plan-dialog-close=${this.close}
        @plan-saved=${(e: CustomEvent<ConsolePlan>) => {
          this.saved(e.detail);
          this.close();
        }}
      ></plan-handoff>
      <plan-skip
        .step=${this.step}
        ?open=${this.open === 'skip'}
        @plan-dialog-close=${this.close}
        @plan-saved=${(e: CustomEvent<ConsolePlan>) => {
          this.saved(e.detail);
          this.close();
        }}
      ></plan-skip>
      ${this.renderControls()}
      ${
        this.open === 'budget'
          ? html`<budget-limits-dialog
              open
              billingEnabled
              @budget-limits-hide=${() => {
                this.open = 'controls';
                announcePlanChange(currentConsoleSession()?.cache);
              }}
            ></budget-limits-dialog>`
          : nothing
      }
      ${
        this.open === 'invite' && this.canInvite
          ? html`<invite-person
              open
              .initialEmail=${this.email}
              @invite-person-sent=${(
                event: CustomEvent<{ id: string; email: string }>
              ) => {
                const { id, email } = event.detail;
                if (this.open === 'invite' && id && email && this.canInvite)
                  this.invitation = { id, email };
              }}
              @invite-person-closed=${() => {
                this.email = '';
                if (this.open === 'invite') this.open = 'handoff';
              }}
            ></invite-person>`
          : nothing
      }`;
  }

  protected updated(): void {
    if (this.open === 'budget') void import('./budget-limits-dialog');
    if (this.open === 'invite') void import('./invite-person');
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'plan-step-dialogs': PlanStepDialogs;
  }
}
