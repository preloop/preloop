import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '../../components/inbox-needs-you';
import '../../components/outcome-rail';
import '../../components/plan-card';
import '../../components/plan-step-dialogs';
import '../../components/server-asks';
import '../../components/upstream-connections';
import { knownState, signInError } from '../../utils/mcp-sign-in';
import { invalidateTools } from '../../components/tool-directory';
import { currentConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
import {
  outcomeLabel,
  outcomeVariant,
  actionPhrase,
} from '../../components/what-this-allows';
import {
  announcePlanChange,
  PLAN_CHANGED_EVENT,
  type PersonalPlan,
  type PersonalSample,
  type ConsolePlan,
  type OutcomeRail,
  type PlanStep,
} from '../../console-plan-api';
import consoleStyles from '../../styles/console-styles.css?inline';

/** Providers still waiting for this person's own sign-in. */
export function missingSignIns(steps: PlanStep[]): string[] {
  return steps
    .filter((s) => s.key.startsWith('sign_in:') && s.state !== 'done')
    .map((s) => String(s.facts.provider ?? ''))
    .filter(Boolean);
}

function list(names: string[]): string {
  if (names.length < 2) return names.join('');
  return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/**
 * The personal Home of an invited member, below the shared Home heading:
 * routed decisions, their own connection and sign-ins, what their access
 * allows, and only the rollout steps handed to them. No account setup.
 */
@customElement('member-home')
export class MemberHome extends LitElement {
  @property({ attribute: false }) plan?: ConsolePlan;
  @property() scope = '';
  @property({ attribute: false }) activeOutcome: string | null = null;
  @property({ type: Boolean }) loading = false;
  @property({ type: Boolean }) failed = false;
  @state() private provider?: string;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }
      .allows {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      h2 {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      .identity,
      .line,
      .allows {
        overflow-wrap: anywhere;
        min-width: 0;
      }
      .identity {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      button {
        font: inherit;
        border: none;
        background: none;
        color: var(--console-link-color);
        padding: 0;
        cursor: pointer;
        min-height: 44px;
      }
      .line {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        align-items: baseline;
        margin-top: var(--sl-spacing-x-small);
      }
      .chip {
        font-size: var(--console-text-meta);
        padding: 1px 8px;
        border-radius: 999px;
        background: var(--console-hover-tint);
        color: var(--console-meta-color);
        white-space: nowrap;
      }
      .slot {
        height: 120px;
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      a {
        color: var(--console-link-color);
      }
      .empty {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
      }
    `,
  ];

  private renderSample(sample: PersonalSample): unknown {
    const identity =
      sample.identity === 'member'
        ? 'Your own sign-in'
        : sample.identity === 'shared'
          ? 'Shared connection'
          : sample.identity === 'pending_signin'
            ? 'Sign in to check'
            : '';
    const label = outcomeLabel(sample.outcome);
    const variant = outcomeVariant(sample.outcome);
    const badge =
      variant === 'success'
        ? html`<sl-badge pill variant="success">${label}</sl-badge>`
        : variant === 'warning'
          ? html`<sl-badge pill variant="warning">${label}</sl-badge>`
          : html`<sl-badge pill variant="neutral">${label}</sl-badge>`;
    return html`<div class="line">
      ${badge}
      <span
        ><strong>${actionPhrase(sample.tool_name, sample.server_name)}</strong>
        ${[identity, sample.rule, sample.workflow && sample.outcome === 'approval_required' ? 'Asks ' + sample.workflow : null].filter(Boolean).join(' · ')}</span
      >
    </div>`;
  }

  private get mayAsk(): boolean {
    const permissions = currentConsoleSession()?.permissions;
    return (
      hasPermission(permissions, 'view_mcp_servers') &&
      !hasPermission(permissions, 'create_mcp_servers')
    );
  }

  private retry(): void {
    window.dispatchEvent(new CustomEvent(PLAN_CHANGED_EVENT));
  }

  private renderAllows(personal: PersonalPlan): unknown {
    const { steps, samples } = personal;
    const missing = missingSignIns(steps);
    const signed = steps
      .filter((s) => s.key.startsWith('sign_in:') && s.state === 'done')
      .map((s) => String(s.facts.provider ?? ''));
    if (!missing.length && !signed.length && samples === undefined)
      return nothing;
    return html`<section class="allows" aria-label="What this allows">
      <h2>What this allows</h2>
      ${
        samples === null
          ? html`<div role="alert">
              Could not check your access.
              <button @click=${this.retry}>Retry</button>
            </div>`
          : samples?.length
            ? samples.map((sample) => this.renderSample(sample))
            : !missing.length && !signed.length
              ? html`<div class="line">
                  <span
                    >No tools are ready for you yet. Ask an admin for
                    access${this.mayAsk ? html`, or <a href="/console/tools?dialog=ask">ask for a server</a>` : nothing}.</span
                  >
                </div>`
              : nothing
      }
      ${
        missing.length && !samples?.length
          ? html`<div class="line">
              <span class="chip">Cannot tell yet</span>
              <span
                >Sign in as yourself to verify your access to
                ${list(missing)}.</span
              >
            </div>`
          : nothing
      }
      ${
        signed.length && !samples?.length
          ? html`<div class="line">
              <span class="chip">Your sign-in</span>
              <span
                >Calls to ${list(signed)} use your own sign-in under the shared
                rules. A held or refused call opens its case, where you can ask
                for access.</span
              >
            </div>`
          : nothing
      }
    </section>`;
  }

  render() {
    const personal = this.plan?.personal;
    const role = personal?.role;
    const provider = personal?.steps.find(
      (s) => s.key === this.provider && s.state !== 'done'
    );
    const offset = personal?.provider_offset ?? 0;
    const total = (personal?.progress.total ?? 1) - 1;
    const page = (start: number): void => {
      this.provider = undefined;
      this.dispatchEvent(new CustomEvent('provider-page', { detail: start }));
    };
    const assigned = this.plan?.team?.steps.length ? this.plan.team : null;
    const chosen = this.plan?.can_edit
      ? this.plan.rails.filter(
          (r) => !assigned || this.activeOutcome === r.outcome
        )
      : [];
    const rail = personal
      ? ({
          outcome: 'approve',
          steps: personal.steps.map((step) =>
            step.key === 'connect' && step.state === 'todo'
              ? { ...step, href: '/console?dialog=connect' }
              : step
          ),
          progress: personal.progress,
        } as OutcomeRail)
      : undefined;
    return html`<inbox-needs-you></inbox-needs-you>
      ${this.mayAsk ? html`<server-asks news></server-asks>` : nothing}
      ${
        this.loading && !this.plan
          ? html`<div class="slot" aria-busy="true"></div>`
          : nothing
      }
      ${this.failed ? html`<div role="alert">Could not check your plan. <button @click=${this.retry}>Retry</button></div>` : nothing}
      ${
        role
          ? html`<div class="identity">
              ${role.enforced ? [role.label.charAt(0).toUpperCase() + role.label.slice(1), role.owner ? 'Owner' : '', ...role.extra].filter(Boolean).join(' · ') : 'Role controls are off. All members have admin access.'}
              ${personal?.sets?.length ? html` · ${list(personal.sets)}` : nothing}
            </div>`
          : nothing
      }
      ${
        rail
          ? html`<outcome-rail
              @plan-sign-in=${(event: CustomEvent<PlanStep>) => {
                this.provider = event.detail.key;
                void this.updateComplete.then(() => {
                  const panel =
                    this.renderRoot.querySelector<HTMLElement>('.provider');
                  panel?.scrollIntoView({ block: 'nearest' });
                  panel?.focus({ preventScroll: true });
                });
              }}
              .rail=${rail}
              heading="Your connections"
              scope=${this.scope}
            ></outcome-rail>`
          : nothing
      }
      ${
        provider
          ? html`<section class="allows provider" tabindex="-1">
              <h2>Sign in as yourself</h2>
              Calls use your sign-in under the shared rules.
              ${
                knownState(provider.facts.member_connection_state)
                  ? html`<upstream-connections
                      .personal=${{ server_id: String(provider.facts.server_id), name: String(provider.facts.provider), auth_type: String(provider.facts.auth_type), state: provider.facts.member_connection_state, sign_in_error: signInError(provider.facts.member_connection_state, provider.facts.member_sign_in_error) }}
                      @personal-connection-read=${() => {
                        currentConsoleSession()?.cache.invalidate(
                          'console.plan'
                        );
                        window.dispatchEvent(
                          new CustomEvent(PLAN_CHANGED_EVENT)
                        );
                      }}
                      @personal-connection-changed=${() => {
                        this.provider = undefined;
                        const cache = currentConsoleSession()?.cache;
                        if (cache) invalidateTools(cache);
                        announcePlanChange(cache);
                      }}
                    ></upstream-connections>`
                  : html`<a
                      href=${'/console/tools?connect=' + encodeURIComponent(String(provider.facts.server_id))}
                      >Check your provider sign-in</a
                    >`
              }
              <button @click=${() => (this.provider = undefined)}>
                Cancel
              </button>
            </section>`
          : nothing
      }
      ${
        total > 50 || offset
          ? html`<div class="line">
              ${offset ? html`<button @click=${() => page(Math.max(0, offset - 50))}>Previous</button>` : nothing}
              ${offset + 1}–${Math.min(offset + 50, total)} of ${total} sign-ins
              ${offset + 50 < total ? html`<button @click=${() => page(offset + 50)}>Next</button>` : nothing}
            </div>`
          : nothing
      }
      ${personal?.first_call ? html`<div class="line">First call · ${personal.first_call.status} <a href=${personal.first_call.href}>Open case</a></div>` : nothing}
      ${personal ? this.renderAllows(personal) : nothing}
      ${chosen.map((r) => html`<outcome-rail .rail=${r} scope=${this.scope} resume></outcome-rail>`)}
      ${assigned && chosen.length ? html`<a href="/console/plan">Back to rollout plan</a>` : nothing}
      ${
        assigned && !chosen.length
          ? html`<plan-step-dialogs .steps=${assigned.steps}
              ><plan-card
                .plan=${assigned}
                ?editor=${this.plan?.can_edit}
                scope=${this.scope}
              ></plan-card
            ></plan-step-dialogs>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'member-home': MemberHome;
  }
}
