import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '../../components/outcome-stop';
import '../../components/plan-card';
import '../../components/plan-step-dialogs';
import {
  memberSummary,
  planSummary,
  requiredSteps,
} from '../../components/plan-card';
import {
  announcePlanChange,
  fetchOutcomes,
  PLAN_CHANGED_EVENT,
  readPlan,
  type ConsolePlan,
  type PlanStep,
} from '../../console-plan-api';
import { Router } from '../../router';
import {
  loadNavigation,
  preparedConsoleFrame,
} from '../../utils/console-preferences';
import { currentConsoleSession } from '../../console-session';
import { readStatus, type ConsoleReadCache } from '../../console-read-cache';
import { getConsoleReaderIdentity } from '../../utils/console-auth-identity';
import { acceptedReader, sameReader } from '../../utils/console-reader';
import { enterConsolePage } from '../../console-transition';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import { pageTitle } from '../../utils/page-title';
import { nextStep, stepAction } from '../../utils/plan-catalogue';

/** The page's single primary action, from the derived states only. */
export function primaryAction(
  all: PlanStep[],
  editor = true
): {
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
    label:
      !editor && waiting?.state === 'waiting' ? 'Continue' : 'View evidence',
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
  /** The selection revision, read when Stop tracking opens. */
  @state() private stopRevision = '';
  @state() private stopError = '';
  private abort = new AbortController();
  private cleanup: (() => void)[] = [];
  private unwatch?: () => void;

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
      .head-actions {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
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
    if (cache) this.watch(cache);
    const changed = (): void => void this.read();
    window.addEventListener(PLAN_CHANGED_EVENT, changed);
    this.cleanup.push(() =>
      window.removeEventListener(PLAN_CHANGED_EVENT, changed)
    );
    void this.read();
  }

  /**
   * Saving a choice changes the navigation revision, and the shell then
   * replaces the session under this page. That is not lost access: read the
   * plan again with the accepted session, and say so only when it is refused.
   */
  private watch(cache: ConsoleReadCache): void {
    const login = getConsoleReaderIdentity();
    this.unwatch = cache.onDispose(() => {
      const check = cache.permissionCheck;
      this.abort.abort();
      this.plan = undefined;
      this.stopRevision = this.stopError = '';
      this.failed = false;
      if (!check) {
        this.scopeLost = true;
        return;
      }
      this.loading = true;
      this.abort = new AbortController();
      const { signal } = this.abort;
      void check.then((next) => {
        if (signal.aborted) return;
        if (!next || !acceptedReader(next, login) || !sameReader(cache, next)) {
          this.scopeLost = true;
          return;
        }
        this.watch(next);
        void this.read();
      });
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unwatch?.();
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
    const { signal } = this.abort;
    const { hit, refresh } = readPlan(currentConsoleSession()?.cache, signal);
    if (hit) {
      this.plan = hit;
      this.loading = false;
    }
    try {
      const plan = await refresh;
      if (signal.aborted) return;
      this.plan = plan;
      this.failed = false;
    } catch (error) {
      if (signal.aborted) return;
      if ([401, 403].includes(readStatus(error) ?? 0)) {
        this.plan = undefined;
        this.scopeLost = true;
      } else {
        // Keep what was read before; only say the check failed.
        this.failed = true;
      }
    } finally {
      if (!signal.aborted) this.loading = false;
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

  private async openStop(): Promise<void> {
    this.stopError = '';
    try {
      const outcomes = await fetchOutcomes(this.abort.signal);
      if (this.abort.signal.aborted) return;
      this.stopRevision = outcomes.revision;
    } catch {
      if (!this.abort.signal.aborted)
        this.stopError = 'Could not check your choices. Try again.';
    }
  }

  /** Steps still with a colleague that stop showing once team is untracked. */
  private handedLost(): number {
    // The plan stays on Home while two or more other outcomes remain.
    const left = (this.plan?.outcomes ?? []).filter((c) => c !== 'team');
    if (left.length > 1) return 0;
    const team = this.plan?.team;
    return (team?.steps ?? []).filter(
      (s) =>
        s.assigned &&
        !s.assigned.to_you &&
        s.state !== 'done' &&
        s.state !== 'skipped'
    ).length;
  }

  private closeStop(): void {
    this.stopRevision = '';
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>('.more sl-icon-button')
        ?.focus()
    );
  }

  /** Editors only: Choose outcomes, and Stop tracking for the team choice. */
  private renderMore(): unknown {
    if (!this.plan?.can_edit) return nothing;
    const team = this.plan.outcomes.includes('team');
    return html`<sl-dropdown class="more" placement="bottom-end" hoist>
      <sl-icon-button
        slot="trigger"
        name="three-dots"
        label="More for the plan"
      ></sl-icon-button>
      <sl-menu
        @sl-select=${(event: CustomEvent<{ item: { value: string } }>) => {
          if (event.detail.item.value === 'start') Router.go('/console/start');
          else void this.openStop();
        }}
      >
        <sl-menu-item value="start">Choose outcomes</sl-menu-item>
        ${team ? html`<sl-menu-item value="stop">Stop tracking</sl-menu-item>` : nothing}
      </sl-menu>
    </sl-dropdown>`;
  }

  private renderPrimary(steps: PlanStep[]): unknown {
    if (!steps.length || steps.every((s) => s.facts.reason === 'no_access'))
      return nothing;
    const action = primaryAction(steps, this.plan?.can_edit);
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
                  ? planSummary(
                      team,
                      currentConsoleSession()?.cache.scope.person
                    )
                  : memberSummary(team)
                : nothing
            }
          </div>
        </div>
        <div class="head-actions">
          ${this.renderPrimary(team?.steps ?? [])} ${this.renderMore()}
        </div>
      </header>
      ${this.stopError ? html`<div class="error" role="alert">${this.stopError}</div>` : nothing}
      <outcome-stop
        choice="team"
        .revision=${this.stopRevision}
        .account=${preparedConsoleFrame()?.accountName ?? ''}
        .handed=${this.handedLost()}
        ?open=${!!this.stopRevision}
        @outcome-stopped=${() => {
          this.stopRevision = '';
          void loadNavigation().catch(() => undefined);
          announcePlanChange(currentConsoleSession()?.cache);
          void this.updateComplete.then(() =>
            this.renderRoot.querySelector<HTMLElement>('h1')?.focus()
          );
        }}
        @outcome-stop-close=${this.closeStop}
        @outcome-stop-stale=${() => void this.openStop()}
      ></outcome-stop>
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
