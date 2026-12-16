import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { getAccountDetails } from '../../api';
import '../../components/inbox-needs-you';
import '../../components/outcome-rail';
import '../../components/pinned-views';
import '../../components/plan-card';
import '../../components/plan-step-dialogs';
import {
  fetchOutcomes,
  PLAN_CHANGED_EVENT,
  readPlan,
  type ConsoleOutcomes,
  type ConsolePlan,
  type Landing,
} from '../../console-plan-api';
import { currentConsoleSession } from '../../console-session';
import { enterConsolePage } from '../../console-transition';
import { Router, router, type RouterLocation } from '../../router';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import {
  getConsolePreferences,
  getNavigation,
} from '../../utils/console-preferences';
import './member-home';

/**
 * Whether a Home visit may be sent to Start. Only a bare `/console` with no
 * query or fragment: an explicit return link always wins.
 */
/**
 * Whether an unqualified Home visit opens Map. Only a bare `/console`, only
 * when the person chose Map and the server still allows it (it masks the
 * choice until Map is eligible and while a source stays readable).
 */
export function homeTabTarget(
  homeTab: 'briefing' | 'map' | null,
  location: Pick<Location, 'pathname' | 'search' | 'hash'>
): string | null {
  return homeTab === 'map' &&
    location.pathname.replace(/\/$/, '') === '/console' &&
    !location.search &&
    !location.hash
    ? '/console/map'
    : null;
}

export function mayRedirectToStart(
  landing: Landing,
  location: Pick<Location, 'pathname' | 'search' | 'hash'>
): boolean {
  return (
    landing === 'start' &&
    location.pathname.replace(/\/$/, '') === '/console' &&
    !location.search &&
    !location.hash
  );
}

/**
 * Home in the new frame. In order: Needs you, Your plan (a single rail, the
 * team plan card or the personal plan), then the operator sections.
 * Home has no primary action; Start something new sits below the sections
 * for editors.
 */
@customElement('briefing-view')
export class BriefingView extends LitElement {
  @state() private outcomes?: ConsoleOutcomes;
  @state() private plan?: ConsolePlan;
  @state() private planFailed = false;
  @state() private planLoading = true;
  @state() private account = '';
  @state() private updatedAt?: number;
  @state() private activeOutcome = new URLSearchParams(location.search).get(
    'outcome'
  );
  @state() private scopeLost = false;
  private providerOffset = 0;
  private planRead = 0;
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
      nav.tabs {
        display: flex;
        gap: var(--sl-spacing-large);
        margin: var(--sl-spacing-large) 0 var(--sl-spacing-medium);
        border-bottom: 1px solid var(--console-hairline);
      }
      nav.tabs a {
        padding: var(--sl-spacing-x-small) 0;
        color: var(--console-meta-color);
        text-decoration: none;
        border-bottom: 2px solid transparent;
        margin-bottom: -1px;
      }
      nav.tabs a[aria-current='page'] {
        color: var(--sl-color-neutral-1000);
        border-bottom-color: var(--sl-color-primary-600);
      }
      .stack {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }
      plan-step-dialogs {
        min-height: 4.75rem;
      }
      /* A plan is optional. Keep the read in the update line until we know
         whether there is a step to show above the operator sections. */
      .slot {
        display: inline-block;
        vertical-align: middle;
        inline-size: 12ch;
        block-size: 0.8em;
        background: var(--sl-color-neutral-100);
        border-radius: var(--sl-border-radius-medium);
      }
      .error {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      .error button,
      a.start {
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        cursor: pointer;
      }
      a.start {
        display: inline-block;
        margin-top: var(--sl-spacing-medium);
      }
      dashboard-view {
        display: block;
      }
      /* Pinned views sit beside the sections on wide and after them below. */
      .home {
        display: grid;
        gap: var(--sl-spacing-medium);
        grid-template-columns: minmax(0, 1fr);
      }
      @media (min-width: 1200px) {
        .home {
          grid-template-columns: minmax(0, 1fr) 18rem;
          align-items: start;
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
          this.outcomes = undefined;
          this.account = '';
        })
      );
    const changed = (): void => void this.readPlan();
    window.addEventListener('focus', changed);
    this.cleanup.push(() => window.removeEventListener('focus', changed));
    window.addEventListener(PLAN_CHANGED_EVENT, changed);
    this.cleanup.push(() =>
      window.removeEventListener(PLAN_CHANGED_EVENT, changed)
    );
    if (!customElements.get('dashboard-view'))
      void import('./dashboard-control-plane-view');
    const home = homeTabTarget(
      getConsolePreferences().home_tab,
      window.location
    );
    if (home) {
      // One history replacement: Back never returns to the bare Home.
      history.replaceState(history.state, '', home);
      void router.render(home, { history: 'replace' });
      return;
    }
    void this.readOutcomes();
    void this.readPlan();
    void getAccountDetails()
      .then((details: { organization_name?: string | null }) => {
        const name = details?.organization_name?.trim();
        if (name && this.isConnected && !this.abort.signal.aborted)
          this.account = name;
      })
      .catch(() => undefined);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.abort.abort();
    for (const release of this.cleanup.splice(0)) release();
  }

  /** Query-only moves reuse this Home, including history traversal. */
  onAfterEnter(route: Pick<RouterLocation, 'searchParams'>): void {
    this.activeOutcome = route.searchParams.get('outcome');
  }

  protected firstUpdated(): void {
    const page = this.renderRoot.querySelector<HTMLElement>('.page');
    if (page) this.cleanup.push(enterConsolePage(page));
    this.renderRoot
      .querySelector<HTMLElement>('h1')
      ?.focus({ preventScroll: true });
  }

  private async readOutcomes(): Promise<void> {
    try {
      const outcomes = await fetchOutcomes(this.abort.signal);
      if (this.abort.signal.aborted) return;
      this.outcomes = outcomes;
      if (mayRedirectToStart(outcomes.landing, window.location))
        Router.go('/console/start');
    } catch {
      // Without the read, Home stays Home: never infer a first run.
    }
  }

  private async readPlan(): Promise<void> {
    const epoch = ++this.planRead;
    const { hit, refresh } = readPlan(
      currentConsoleSession()?.cache,
      this.abort.signal,
      this.providerOffset
    );
    if (hit) {
      this.plan = hit;
      this.planLoading = false;
    }
    try {
      const plan = await refresh;
      if (this.abort.signal.aborted || this.planRead !== epoch) return;
      this.plan = plan;
      this.planFailed = false;
      this.updatedAt = Date.now();
    } catch {
      if (!this.abort.signal.aborted && epoch === this.planRead)
        this.planFailed = true;
    } finally {
      if (!this.abort.signal.aborted) this.planLoading = false;
    }
  }

  private get member(): boolean {
    return this.outcomes?.landing === 'member' || !!this.plan?.personal;
  }

  private get scope(): string {
    return currentConsoleSession()?.cache.scope.scope ?? '';
  }

  private renderPlan(): unknown {
    if (this.planFailed && !this.plan)
      return html`<div class="error" role="alert">
        Could not check your plan.
        <button @click=${() => void this.readPlan()}>Retry</button>
      </div>`;
    const plan = this.plan;
    if (!plan) return nothing;
    if (plan.kind === 'team' && plan.team) {
      const rail = plan.rails.find((r) => r.outcome === this.activeOutcome);
      if (rail)
        return html`<outcome-rail
            .rail=${rail}
            scope=${this.scope}
            resume
          ></outcome-rail>
          <a class="start" href="/console/plan">Back to rollout plan</a>`;
      return html`<plan-step-dialogs
        .steps=${plan.team.steps}
        @plan-updated=${(e: CustomEvent<ConsolePlan>) => (this.plan = e.detail)}
      >
        <plan-card
          .plan=${plan.team}
          ?editor=${plan.can_edit}
          scope=${this.scope}
        ></plan-card>
      </plan-step-dialogs>`;
    }
    return plan.rails.map(
      (rail) =>
        html`<outcome-rail .rail=${rail} scope=${this.scope}></outcome-rail>`
    );
  }

  private sentence(): string {
    const parts = [this.account || 'Your account'];
    if (this.updatedAt) parts.push('Updated just now');
    return parts.join(' · ');
  }

  render() {
    if (this.scopeLost)
      return html`<p role="status">
        Your access changed. <a href="/console">Return to Home</a>
      </p>`;
    const editor = this.outcomes?.can_edit ?? this.plan?.can_edit ?? false;
    return html`<div class="page">
      <h1 tabindex="-1">Home</h1>
      <div class="state">
        ${this.sentence()}${
          this.planLoading && !this.plan
            ? html` ·
                <span
                  class="slot"
                  role="status"
                  aria-busy="true"
                  aria-label="Checking your plan"
                ></span>`
            : nothing
        }
      </div>
      <nav class="tabs" aria-label="Home">
        <a href="/console" aria-current="page">Briefing</a>
        ${
          getNavigation()?.children.home?.includes('map')
            ? html`<a href="/console/map">Map</a>`
            : nothing
        }
      </nav>
      <div class="home">
        <div class="stack">
          ${
            this.member
              ? html`<member-home
                  .plan=${this.plan}
                  .activeOutcome=${this.activeOutcome}
                  scope=${this.scope}
                  ?loading=${this.planLoading}
                  ?failed=${this.planFailed}
                  @provider-page=${(event: CustomEvent<number>) => {
                    this.providerOffset = event.detail;
                    void this.readPlan();
                  }}
                ></member-home>`
              : html`<inbox-needs-you></inbox-needs-you>${this.renderPlan()}`
          }
          ${this.member || (!this.outcomes && !this.plan) ? nothing : html`<dashboard-view briefing></dashboard-view>`}
        </div>
        <pinned-views></pinned-views>
      </div>
      ${
        editor && !this.member
          ? html`<a class="start" href="/console/start">Start something new</a>`
          : nothing
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'briefing-view': BriefingView;
  }
}
