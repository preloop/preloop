import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import '../../components/inbox-needs-you';
import '../../components/outcome-rail';
import '../../components/plan-card';
import type {
  ConsolePlan,
  OutcomeRail,
  PlanStep,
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
  @property({ type: Boolean }) loading = false;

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

  private renderAllows(steps: PlanStep[]): unknown {
    const missing = missingSignIns(steps);
    const signed = steps
      .filter((s) => s.key.startsWith('sign_in:') && s.state === 'done')
      .map((s) => String(s.facts.provider ?? ''));
    if (!missing.length && !signed.length) return nothing;
    return html`<section class="allows" aria-label="What this allows">
      <h2>What this allows</h2>
      ${
        missing.length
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
        signed.length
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
    const assigned = this.plan?.team?.steps.length ? this.plan.team : null;
    const rail = personal
      ? ({
          outcome: 'approve',
          steps: personal.steps,
          progress: personal.progress,
        } as OutcomeRail)
      : undefined;
    return html`<inbox-needs-you></inbox-needs-you> ${
        this.loading && !this.plan
          ? html`<div class="slot" aria-busy="true"></div>`
          : nothing
      }
      ${
        rail
          ? html`<outcome-rail
              .rail=${rail}
              heading="Your connections"
              scope=${this.scope}
            ></outcome-rail>`
          : nothing
      }
      ${personal ? this.renderAllows(personal.steps) : nothing}
      ${
        assigned
          ? html`<plan-card .plan=${assigned} scope=${this.scope}></plan-card>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'member-home': MemberHome;
  }
}
