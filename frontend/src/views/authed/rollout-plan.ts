import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '../../components/plan-card';
import '../../components/plan-step-dialogs';
import {
  memberSummary,
  planSummary,
  requiredSteps,
} from '../../components/plan-card';
import {
  PLAN_CHANGED_EVENT,
  readPlan,
  type ConsolePlan,
  type PlanStep,
} from '../../console-plan-api';
import { currentConsoleSession } from '../../console-session';
import { enterConsolePage } from '../../console-transition';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import { pageTitle } from '../../utils/page-title';
import { nextStep, stepAction } from '../../utils/plan-catalogue';

/** The page's single primary action, from the derived states only. */
export function primaryAction(all: PlanStep[]): {
  label: string;
  href: string | null;
  key?: string;
} {
  // Optional rows count for nothing, so they never decide the primary.
  const steps = requiredSteps(all);
  const verified = steps.filter((s) => s.state === 'done').length;
  const skipped = steps.filter((s) => s.state === 'skipped').length;
  if (steps.length && verified + skipped === steps.length) {
    const report = steps.find((s) => s.key === 'reports' && s.state === 'done');
    return report
      ? { label: 'Open report', href: report.href }
      : { label: 'Go Home', href: '/console' };
  }
  const actionable = steps.find(
    (s) => s.state === 'needs_you' || s.state === 'todo'
  );
  if (actionable)
    return {
      label: 'Continue',
      href: actionable.key === 'controls' ? null : stepAction(actionable).href,
      key: actionable.key,
    };
  const waiting = nextStep(steps.filter((s) => s.facts.reason !== 'no_access'));
  return {
    label: 'View evidence',
    href: waiting ? stepAction(waiting).href : null,
    key: waiting?.key,
  };
}

/**
 * Rollout plan: six ordered steps with their needs, derived states,
 * owners and one button each. Hand off, Skip and Restore sit in each
 * row's menu. Completion is never stored; every read rechecks evidence.
 */
@customElement('rollout-plan')
export class RolloutPlan extends LitElement {
  @state() private plan?: ConsolePlan;
  @state() private failed = false;
  @state() private loading = true;
  @state() private scopeLost = false;
  private abort = new AbortController();
  private cleanup: (() => void)[] = [];

  static styles = [
    unsafeCSS(consoleStyles),
    reducedMotionStyles,
    css`
      :host {
        display: block;
      }
      .page {
        padding: 0 0 var(--sl-spacing-3x-large);
      }
      header {
        display: flex;
        align-items: flex-start;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-medium);
      }
      h1 {
        margin: 0;
        font-size: var(--console-text-h1);
        font-weight: 600;
      }
      h1[tabindex='-1']:focus {
        outline: none;
      }
      .state {
        margin-top: 4px;
        min-height: 1.3em;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      .slots {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      .slot {
        height: 88px;
        box-sizing: border-box;
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      .slot + .slot {
        border-top: 1px solid var(--console-hairline);
      }
      .slot span {
        display: block;
        height: 12px;
        width: 40%;
        margin-top: 8px;
        border-radius: 4px;
        background: var(--console-hairline);
      }
      .slot span + span {
        width: 60%;
      }
      .note {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
      }
      .error {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        color: var(--sl-color-danger-600);
        margin-bottom: var(--sl-spacing-medium);
      }
      .back {
        display: inline-block;
        margin-top: var(--sl-spacing-medium);
      }
      a {
        color: var(--console-link-color);
      }
      @media (max-width: 599px) {
        header {
          flex-direction: column;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.abort = new AbortController();
    const cache = currentConsoleSession()?.cache;
    if (cache)
      this.cleanup.push(
        cache.onDispose(() => {
          this.abort.abort();
          this.scopeLost = true;
          this.plan = undefined;
        })
      );
    const changed = (): void => void this.read();
    window.addEventListener(PLAN_CHANGED_EVENT, changed);
    this.cleanup.push(() =>
      window.removeEventListener(PLAN_CHANGED_EVENT, changed)
    );
    void this.read();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.abort.abort();
    for (const release of this.cleanup.splice(0)) release();
  }

  protected firstUpdated(): void {
    // The plan has its own header rather than view-header, so it names the
    // tab itself; otherwise the tab keeps the marketing default.
    document.title = pageTitle('Rollout plan');
    const page = this.renderRoot.querySelector<HTMLElement>('.page');
    if (page) this.cleanup.push(enterConsolePage(page));
    this.renderRoot
      .querySelector<HTMLElement>('h1')
      ?.focus({ preventScroll: true });
  }

  private async read(): Promise<void> {
    const { hit, refresh } = readPlan(
      currentConsoleSession()?.cache,
      this.abort.signal
    );
    if (hit) {
      this.plan = hit;
      this.loading = false;
    }
    try {
      const plan = await refresh;
      if (this.abort.signal.aborted) return;
      this.plan = plan;
      this.failed = false;
    } catch {
      // Keep what was read before; only say the check failed.
      if (!this.abort.signal.aborted) this.failed = true;
    } finally {
      if (!this.abort.signal.aborted) this.loading = false;
    }
    await this.updateComplete;
    this.scrollToHash();
  }

  private scrollToHash(): void {
    const key = window.location.hash.slice(1);
    if (!key) return;
    const rows = this.renderRoot.querySelector('plan-rows');
    rows?.shadowRoot?.getElementById(key)?.scrollIntoView({ block: 'center' });
  }

  private continue(key?: string): void {
    const step = this.plan?.team?.steps.find((s) => s.key === key);
    if (!step) return;
    this.renderRoot
      .querySelector('plan-step-dialogs')
      ?.dispatchEvent(new CustomEvent('plan-controls', { detail: step }));
  }

  private renderPrimary(steps: PlanStep[]): unknown {
    if (!steps.length || steps.every((s) => s.facts.reason === 'no_access'))
      return nothing;
    const action = primaryAction(steps);
    return action.href
      ? html`<sl-button variant="primary" href=${action.href}
          >${action.label}</sl-button
        >`
      : html`<sl-button
          variant="primary"
          @click=${() => this.continue(action.key)}
          >${action.label}</sl-button
        >`;
  }

  private renderBody(): unknown {
    if (this.loading && !this.plan)
      return html`<div class="slots" aria-busy="true" aria-label="Loading plan">
        ${Array.from(
          { length: 6 },
          () => html`<div class="slot"><span></span><span></span></div>`
        )}
      </div>`;
    const team = this.plan?.team;
    if (!team) {
      if (this.failed) return nothing;
      if (this.plan?.personal || this.plan?.rails.length)
        return html`<div class="note">
          <a href="/console">Continue your plan on Home</a>
        </div>`;
      return html`<div class="note">
        Choose what the team needs first.
        <a href="/console/start">Open Start</a>
      </div>`;
    }
    if (!team.steps.length)
      return html`<div class="note">
        Only work assigned to you is visible here. Ask the plan owner for
        access.
      </div>`;
    return html`<plan-step-dialogs
      .steps=${team.steps}
      @plan-updated=${(e: CustomEvent<ConsolePlan>) => (this.plan = e.detail)}
    >
      <plan-rows
        .steps=${team.steps}
        .rails=${team.rails}
        ?editor=${this.plan?.can_edit ?? false}
      ></plan-rows>
    </plan-step-dialogs>`;
  }

  render() {
    if (this.scopeLost)
      return html`<p role="status">
        Your access changed. <a href="/console">Return to Home</a>
      </p>`;
    const team = this.plan?.team;
    return html`<div class="page">
      <header>
        <div>
          <h1 tabindex="-1">Rollout plan</h1>
          <div class="state" role="status">
            ${
              team && team.steps.length
                ? this.plan?.can_edit
                  ? planSummary(team)
                  : memberSummary(team)
                : nothing
            }
          </div>
        </div>
        ${this.renderPrimary(team?.steps ?? [])}
      </header>
      ${
        this.failed
          ? html`<div class="error" role="alert">
              Could not check the plan.
              <sl-button size="small" @click=${() => void this.read()}
                >Retry</sl-button
              >
            </div>`
          : nothing
      }
      ${this.renderBody()}
      <a class="back" href="/console">Back to Briefing</a>
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'rollout-plan': RolloutPlan;
  }
}
