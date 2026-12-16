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
import { hasPermission } from '../permissions';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import './plan-handoff';
import './plan-target';
import './plan-skip';

type Open = 'handoff' | 'skip' | 'controls' | 'invite' | null;

const CONTROLS = [
  {
    id: 'rule',
    title: 'Rules preset',
    need: 'Choose which tools may run, what is held and what is refused.',
    action: 'Choose rules',
    permission: 'manage_policies',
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
  @state() private server?: TargetOption;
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
    css`
      :host {
        display: block;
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
        .control sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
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
    this.step = event.detail;
    this.open =
      event.type === 'plan-handoff'
        ? 'handoff'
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
    this.server = undefined;
    this.open = null;
    this.email = '';
    this.invitation = undefined;
    this.step = undefined;
    const opener = this.opener;
    this.opener = null;
    requestAnimationFrame(() => opener?.focus?.());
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
    if (this.control !== 'rule') return nothing;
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
            ...this.server,
          },
        }}
        @target-picked=${(event: CustomEvent<TargetOption>) => (this.server = event.detail)}
      ></plan-target>
      ${
        this.server
          ? html`<server-rule-suggestions
              authoring
              .serverId=${this.server.id}
              .serverName=${this.server.name}
              @suggestions-done=${() => {
                this.control = undefined;
                this.refresh();
              }}
            ></server-rule-suggestions>`
          : html`<p class="need">
              Choose a connected server to review its rules.
            </p>`
      }`;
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
                hasPermission(
                  currentConsoleSession()?.permissions,
                  control.permission
                )
                  ? html`<sl-button
                      size="small"
                      aria-expanded=${this.control === control.id ? 'true' : 'false'}
                      @click=${() => (this.control = this.control === control.id ? undefined : control.id)}
                    >
                      ${this.control === control.id ? 'Close' : control.action}
                    </sl-button>`
                  : html`<span class="need">Ask an admin</span>`
              }
            </div>
            ${this.control === control.id ? this.renderEditor() : nothing}`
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
          this.saved(e.detail);
          this.close();
        }}
      ></plan-handoff>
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

  protected updated(): void {
    if (this.control === 'budget') void import('./budget-policy-editor');
    if (this.control === 'rule') void import('./server-rule-suggestions');
    if (this.control === 'check') void import('./compliance-policy-settings');
    if (this.open === 'invite') void import('./invite-person');
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'plan-step-dialogs': PlanStepDialogs;
  }
}
