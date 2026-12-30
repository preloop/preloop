import { pageFrameStyles } from '../../styles/page-frame';
import { HomeVisibility } from '../../controllers/home-visibility';
import { readPins, type PinnedView } from '../../console-pins';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  readOwnerSetup,
  type OwnerStep,
  forgetOwnerSetup,
  visitSetupModels,
} from '../../utils/first-owner-setup';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  getAccountDetails,
  getUserProfile,
  onApiCachesInvalidated,
} from '../../api';
import '../../components/briefing-sections';
import type { BriefingUpdate } from '../../components/briefing-sections';
import '../../components/fleet-map-launcher';
import type { InboxNeedsYou } from '../../components/inbox-needs-you';
import '../../components/inbox-needs-you';
import '../../components/outcome-rail';
import '../../components/pinned-views';
import { needsWork } from '../../components/plan-card';
import '../../components/plan-card';
import '../../components/plan-step-dialogs';
import '../../components/relative-time-label';
import '../../components/working-now';
import {
  fetchOutcomes,
  PLAN_CHANGED_EVENT,
  readPlan,
  type ConsoleOutcomes,
  type ConsolePlan,
  type Landing,
} from '../../console-plan-api';
import {
  BRIEFING_RANGES,
  storedRange,
  storeRange,
  normalizeRange,
  type BriefingRange,
} from '../../console-briefing-api';
import { keyed } from 'lit/directives/keyed.js';
import { rangeOption } from '../../utils/briefing-format';
import { trackBriefingReturn } from '../../utils/briefing-visit';
import { pageTitle } from '../../utils/page-title';
import {
  beginHomeInbox,
  INBOX_COUNT_EVENT,
  type InboxCountEvent,
} from '../../console-inbox-item';
import { focusFormTitle } from '../../services/console-form';
import type { ConsoleReadCache } from '../../console-read-cache';
import { currentConsoleSession } from '../../console-session';
import {
  enterConsolePage,
  focusConsoleHeading,
} from '../../console-transition';
import { Router, router, type RouterLocation } from '../../router';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import {
  getConsolePreferences,
  getNavigation,
  subscribeConsolePreferences,
} from '../../utils/console-preferences';
import { memberMayOpenActivity } from '../../utils/fleet-map-access';
import type { BriefingHeaderDetail } from './dashboard-control-plane-view';
import './member-home';

/**
 * The narrowest lower area that takes Pinned views beside the sections.
 * The six rows are one column; beside an 18rem pin column they keep at
 * least 52rem, the width at which a closed row still holds its headline,
 * trend and sentence on one line. At 1440 px with the sidebar open the pins
 * sit beside; at 1280 px they sit below as one disclosure row.
 */
export const PINS_BESIDE_MIN_WIDTH = 1136;
/** The longest a cold plan waits, inert, for the queue above to settle. */
export const PLAN_HOLD_MS = 2000;

/** Whether pins fit beside sections in a lower area this wide. */
export function pinsFitBeside(width: number): boolean {
  return width >= PINS_BESIDE_MIN_WIDTH;
}

/**
 * Whether an unqualified Home visit opens Map. Only a bare `/console`, only
 * when the person chose Map and the server still allows it (it masks the
 * choice until Map is eligible and while a source stays readable). A link
 * that names the Map tab always opens Map, with its filters.
 */
export function homeTabTarget(
  homeTab: 'briefing' | 'map' | null,
  location: Pick<Location, 'pathname' | 'search' | 'hash'>
): string | null {
  const params = new URLSearchParams(location.search);
  if (
    params.get('tab') === 'map' &&
    location.pathname.replace(/\/$/, '') === '/console'
  ) {
    params.delete('tab');
    const rest = params.toString();
    return '/console/map' + (rest ? '?' + rest : '') + location.hash;
  }
  return homeTab === 'map' &&
    location.pathname.replace(/\/$/, '') === '/console' &&
    !location.search &&
    !location.hash
    ? '/console/map'
    : null;
}

/** Only a bare Home visit may redirect to Start. */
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
 * Home has no primary action; Start something new is a quiet link in the
 * header for editors. Needs you and Your plan run the full width; Pinned
 * views appear only with pins, beside or below the sections.
 */
@customElement('briefing-view')
export class BriefingView extends LitElement {
  @state() private outcomes?: ConsoleOutcomes;
  @state() private plan?: ConsolePlan;
  @state() private planFailed = false;
  @state() private planLoading = true;
  @state() private account = '';
  @state() private activeOutcome = new URLSearchParams(location.search).get(
    'outcome'
  );
  private providerOffset = 0;
  private planRead = 0;
  @state() private header: BriefingHeaderDetail = {
    updatedAt: null,
    fleetMap: null,
  };
  @state() private pinned?: PinnedView;
  /** One range for every section, even with Usage closed. */
  @state() private range: BriefingRange = storedRange();
  @state() private briefing: BriefingUpdate = {
    asOf: null,
    settled: false,
    shown: 0,
  };
  /**
   * The legacy view that keeps Next steps, its dialogs and the Fleet map
   * facts waits until the sections have settled, so its reads never
   * delay Home's own content.
   */
  @state() private stepsReady = false;
  @state() private needsYouShown = true;
  @state() private deferredInbox = false;
  @state() private deferredLabel = '';
  /**
   * Whether Needs you above the plan has its first real geometry (rows, zero,
   * an error). Until then a plan that arrives first is held inert: the queue
   * still moves it, and a control must not move from under a pointer.
   */
  @state() private queueSettled = false;
  private holdTimer = 0;
  private stepsTimer = 0;
  @state() private hasSteps = false;
  @state() private connecting = false;
  @state() private ownerSetup: OwnerStep | null = null;
  private setup?: AbortController;
  @state() private scopeLost = false;
  /** The member's own map identity; read only once Home is personal. */
  @state() private memberIdentity: {
    userId: string;
    instanceAdmin: boolean;
  } | null = null;
  private memberIdentityRead = false;
  @state() private beside = false;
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
      .head-actions .start {
        display: inline-flex;
        align-items: center;
        color: inherit;
        background: var(--console-button-face);
        border: 1px solid var(--console-button-border);
        cursor: pointer;
        text-decoration: none;
      }
      select.range {
        /* As wide as the chosen period, not as "This month". */
        field-sizing: content;
      }
      .head-actions .start:hover,
      select.range:hover {
        border-color: var(--console-button-border-hover);
      }
      @media (max-width: 640px) {
        /* A hidden launcher takes no flex gap. An open map stays mounted. */
        .head fleet-map-launcher {
          display: contents;
        }
      }
      .state {
        display: flex;
        align-items: baseline;
        gap: var(--sl-spacing-small);
      }
      .state .summary {
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .show-inbox {
        position: relative;
        margin-inline-start: auto;
        white-space: nowrap;
        flex: none;
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        color: var(--console-link-color);
        cursor: pointer;
      }
      .show-inbox::after {
        content: '';
        position: absolute;
        inset: -4px 0 auto;
        height: 44px;
      }
      .stack {
        margin-top: var(--sl-spacing-large);
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }
      /* While even the count is unknown, show a single loading block.
         Only the lower placeholders wait for its size, never their data. */
      inbox-needs-you[data-estimating] ~ .plan-placeholder {
        display: none;
      }
      inbox-needs-you[data-estimating] ~ .lower {
        --briefing-placeholder-display: none;
      }
      /* Layout-neutral: the plan's parts stay items of the stack. */
      .plan-hold {
        display: contents;
      }
      /* Held only on a cold visit. Warm returns release within a frame, so
         the pending look waits a moment instead of flickering. */
      .plan-hold[inert] > * {
        animation: plan-pending 0s linear 150ms forwards;
      }
      @keyframes plan-pending {
        to {
          opacity: 0.55;
        }
      }
      .plan-placeholder {
        height: 44px;
        display: flex;
        align-items: center;
        padding-inline: var(--sl-spacing-large);
        border-radius: var(--sl-border-radius-large);
        background: var(--console-surface);
      }
      .plan-placeholder .slot {
        width: min(65%, 30rem);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .plan-placeholder {
          height: 88px;
        }
        .head {
          --home-control-height: 44px;
        }
        nav.tabs a,
        .empty a,
        .error button {
          box-sizing: border-box;
          display: inline-flex;
          align-items: center;
          min-width: 44px;
          min-height: 44px;
        }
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
      .error button {
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        cursor: pointer;
      }
      .unknown-outcome {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      .unknown-outcome a {
        color: var(--console-link-color);
      }
      dashboard-view {
        display: block;
      }
      dashboard-view:not([data-steps]),
      plan-step-dialogs {
        display: contents;
      }
      /* Needs you and Your plan run the full width above the sections.
         Elements with nothing to show are hidden, so they leave no gap. */
      .stack > [hidden] {
        display: none;
      }
      /* Pinned views exist only with pins. They sit beside the sections
         only when the sections keep their own full width; otherwise they
         are one disclosure row below them. */
      .lower {
        display: grid;
        gap: var(--sl-spacing-medium);
        grid-template-columns: minmax(0, 1fr);
        align-items: start;
      }
      .lower:not(
        :has(> briefing-sections:not([hidden]), > pinned-views:not([hidden]))
      ) {
        display: none;
      }
      .owner-setup {
        border-inline-start: 3px solid var(--console-link-color);
      }
      .owner-setup h2 {
        font-size: var(--sl-font-size-large);
        margin: 0 0 var(--sl-spacing-small);
      }
      .owner-setup .actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-medium);
      }
      .owner-setup,
      .empty {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
      }
      .stack:has(pinned-views:not([hidden])) > .empty {
        display: none;
      }
      .owner-setup p,
      .empty p {
        margin: 0 0 var(--sl-spacing-x-small);
      }
      .owner-setup a,
      .empty a {
        color: var(--console-link-color);
      }
      .lower.beside:has(> briefing-sections:not([hidden])):has(
          > pinned-views:not([hidden])
        ) {
        grid-template-columns: minmax(0, 1fr) 18rem;
      }
    `,
    pageFrameStyles,
  ];

  private homeVisibility = new HomeVisibility(this, () => this.startHome());

  protected shouldUpdate(): boolean {
    return !this.homeVisibility.waiting;
  }

  private startHome(): void {
    this.ownerSetup = null;
    this.abort = new AbortController();
    this.cleanup.push(
      onApiCachesInvalidated((reason) => {
        if (reason !== 'refresh') this.ownerSetup = null;
      })
    );
    const cache = currentConsoleSession()?.cache;
    if (cache)
      this.cleanup.push(
        cache.onDispose(() => {
          this.abort.abort();
          this.setup?.abort();
          this.connecting = false;
          this.scopeLost = true;
          this.memberIdentity = null;
          this.plan = undefined;
          this.outcomes = undefined;
          this.account = '';
        })
      );
    // A narrowed navigation mask removes the activity launcher at once.
    this.cleanup.push(subscribeConsolePreferences(() => this.requestUpdate()));
    const changed = (): void => void this.readPlan();
    window.addEventListener('focus', changed);
    this.cleanup.push(() => window.removeEventListener('focus', changed));
    window.addEventListener(PLAN_CHANGED_EVENT, changed);
    this.cleanup.push(() =>
      window.removeEventListener(PLAN_CHANGED_EVENT, changed)
    );
    // The first held call arrives while the person watches the plan. Without
    // this the last step said "Waiting" until the next visit.
    let waiting: number | undefined;
    const counted = (event: Event): void => {
      const { detail } = event as InboxCountEvent;
      const moved = waiting !== undefined && waiting !== detail;
      waiting = detail;
      if (
        moved &&
        this.plan?.rails.some((rail) =>
          rail.steps.some((s) => s.key === 'decision' && s.state !== 'done')
        )
      )
        void this.readPlan();
    };
    window.addEventListener(INBOX_COUNT_EVENT, counted);
    this.cleanup.push(() =>
      window.removeEventListener(INBOX_COUNT_EVENT, counted)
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
    document.title = pageTitle('Home');
    // Begin before account, plan and usage reads, while the strip is mounting.
    if (cache) beginHomeInbox(cache, this.abort.signal);
    const plan = cache?.peek<ConsolePlan>({ resource: 'console.plan' });
    if (plan) {
      this.plan = plan.value;
      this.planLoading = false;
    }
    queueMicrotask(() => {
      if (!this.isConnected || this.abort.signal.aborted) return;
      void this.readPlan();
      void this.readOutcomes();
    });
    // Next steps load after Home's own content, or after a slow section.
    this.stepsTimer = window.setTimeout(() => (this.stepsReady = true), 2500);
    // Bound the wait for every control below the queue, even on a hung read.
    this.holdTimer = window.setTimeout(this.releasePlan, PLAN_HOLD_MS);
    void this.readAccountName(cache);
  }

  /** Coming back to Home shows the last name at once. */
  private async readAccountName(cache?: ConsoleReadCache): Promise<void> {
    const load = async (): Promise<string> => {
      const details: { organization_name?: string | null } =
        await getAccountDetails();
      return details?.organization_name?.trim() ?? '';
    };
    const { signal } = this.abort;
    try {
      const read =
        cache && !cache.disposed
          ? cache.read({ resource: 'console.home.account' }, load, signal)
          : undefined;
      if (read?.hit) this.account = read.hit.value;
      const name = await (read?.refresh ?? load());
      if (name && this.isConnected && !signal.aborted) this.account = name;
    } catch {
      /* The sentence falls back to "Your account". */
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.clearTimeout(this.stepsTimer);
    window.clearTimeout(this.holdTimer);
    this.abort.abort();
    this.setup?.abort();
    for (const release of this.cleanup.splice(0)) release();
  }

  /** Query-only moves reuse this Home, including history traversal. */
  onAfterEnter(route: Pick<RouterLocation, 'searchParams'>): void {
    if (route.searchParams.size || location.hash) this.ownerSetup = null;
    // Only restore the exact selection the server still authorizes. Opening
    // a saved section is local to this visit, including the range override.
    const pin = route.searchParams.has('section')
      ? readPins().find(
          (p) =>
            p.descriptor.list === 'briefing' &&
            p.href === '/console?' + route.searchParams
        )
      : undefined;
    if (pin) this.range = normalizeRange(pin.descriptor.filters.options?.range);
    else if (this.pinned) this.range = storedRange();
    this.pinned = pin;
    this.activeOutcome = route.searchParams.get('outcome');
    if (route.searchParams.get('dialog') === 'connect') void this.openSetup();
    else {
      this.setup?.abort();
      this.connecting = false;
    }
  }

  /** Open the same personal setup from Home, Add or Find without loading Tools. */
  private async openSetup(): Promise<void> {
    const session = currentConsoleSession();
    if (!session?.enabled || this.scopeLost || this.connecting) return;
    this.setup?.abort();
    this.setup = new AbortController();
    const { signal } = this.setup;
    await import('./connect-agent');
    if (
      !this.isConnected ||
      signal.aborted ||
      session.cache.disposed ||
      !currentConsoleSession()?.enabled
    )
      return;
    this.connecting = true;
    await focusFormTitle(this, signal, 'connect-agent');
  }

  private async closeSetup(): Promise<void> {
    this.setup?.abort();
    this.connecting = false;
    const url = new URL(location.href);
    if (url.searchParams.get('dialog') === 'connect') {
      url.searchParams.delete('dialog');
      history.replaceState(history.state, '', url);
    }
    await this.updateComplete;
    if (!this.isConnected || this.scopeLost) return;
    const target =
      this.renderRoot.querySelector<HTMLElement>('[data-connect]') ??
      this.renderRoot
        .querySelector('member-home')
        ?.shadowRoot?.querySelector('outcome-rail')
        ?.shadowRoot?.querySelector<HTMLElement>(
          'a[href="/console?dialog=connect"]'
        );
    (target ?? this.renderRoot.querySelector('h1'))?.focus();
  }

  protected firstUpdated(): void {
    const page = this.renderRoot.querySelector<HTMLElement>('.page');
    if (page) this.cleanup.push(enterConsolePage(page));
    this.observeLower();
    const title = this.renderRoot.querySelector('h1');
    if (title) focusConsoleHeading(title);
    if (page) trackBriefingReturn(this, page, this.abort.signal);
  }

  /** Follow the actual width of the lower area, sidebar and all. */
  private observeLower(): void {
    const lower = this.renderRoot.querySelector<HTMLElement>('.lower');
    if (!lower) return;
    const measure = (): void => {
      const beside = pinsFitBeside(lower.clientWidth);
      if (beside !== this.beside) this.beside = beside;
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    // Measure after the frame, so moving the pins never re-enters the
    // observer within one layout.
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(measure);
    });
    this.cleanup.push(() => cancelAnimationFrame(frame));
    observer.observe(lower);
    this.cleanup.push(() => observer.disconnect());
  }

  private async readOutcomes(): Promise<void> {
    const { signal } = this.abort;
    try {
      const outcomes = await fetchOutcomes(signal);
      if (signal.aborted) return;
      this.outcomes = outcomes;
      if (mayRedirectToStart(outcomes.landing, window.location))
        return void Router.go('/console/start');
      if (
        outcomes.landing === 'briefing' &&
        outcomes.can_edit &&
        !outcomes.choices.length &&
        !outcomes.plan &&
        !location.search &&
        !location.hash
      ) {
        const step = await readOwnerSetup(signal);
        if (!signal.aborted && !location.search && !location.hash)
          this.ownerSetup = step;
      }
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

  /** Read the member's own identity once, for the map's saved positions. */
  private readMemberIdentity(): void {
    if (this.memberIdentityRead || !this.member || this.scopeLost) return;
    this.memberIdentityRead = true;
    const signal = this.abort.signal;
    getUserProfile()
      .then((user) => {
        if (signal.aborted || this.scopeLost || !user?.id) return;
        this.memberIdentity = {
          userId: String(user.id),
          instanceAdmin: user.is_superuser === true,
        };
      })
      // Without a profile there is no launcher: never infer access.
      .catch(() => undefined);
  }

  /** The member's launcher, rechecked against the live mask every render. */
  private memberFleetMap(): BriefingHeaderDetail['fleetMap'] {
    if (!this.member || this.scopeLost) return null;
    this.readMemberIdentity();
    const session = currentConsoleSession();
    if (
      !this.memberIdentity ||
      !session ||
      !memberMayOpenActivity(getNavigation(), session.permissions)
    )
      return null;
    return { timeRange: '', ...this.memberIdentity };
  }

  private get scope(): string {
    return currentConsoleSession()?.cache.scope.scope ?? '';
  }

  private renderOwnerSetup(): unknown {
    const models = this.ownerSetup === 'models';
    return html`<section
      class="owner-setup"
      aria-labelledby="setup-title"
      ?inert=${!this.queueSettled}
    >
      <h2 id="setup-title">Set up the Preloop agent</h2>
      ${
        models
          ? html`<p>
                In Models, add an LLM to this account’s gateway and set it as
                the default. Your provider may charge for usage.
              </p>
              <p>
                Then return here or open
                <a href="/console/agents/preloop_agent?tab=access"
                  >Agent settings</a
                >
                to enable the agent for this account.
              </p>`
          : html`<p>
              Your default model is ready. To opt in, enable the Preloop agent
              for this account in Agent settings.
            </p>`
      }
      <div class="actions">
        ${
          models
            ? html`<sl-button
                variant="primary"
                href="/console/models"
                @click=${visitSetupModels}
                >Open Models</sl-button
              >`
            : html`<sl-button
                variant="primary"
                href="/console/agents/preloop_agent?tab=access"
                >Open Agent settings</sl-button
              >`
        }
        <sl-button
          @click=${() => {
            forgetOwnerSetup();
            this.ownerSetup = null;
          }}
          >Skip for now</sl-button
        >
      </div>
    </section>`;
  }

  private renderPlan(): unknown {
    if (this.planFailed && !this.plan)
      return html`<div class="error" role="alert" ?inert=${!this.queueSettled}>
        Could not check your plan.
        <button @click=${() => void this.readPlan()}>Retry</button>
      </div>`;
    const plan = this.plan;
    if (!plan)
      return this.planLoading &&
        (!this.outcomes || this.outcomes.choices?.length || this.outcomes.plan)
        ? html`<div class="plan-placeholder" aria-hidden="true">
            <span class="slot"></span>
          </div>`
        : nothing;
    // Plan and sections render at their real sizes while their controls
    // wait for the queue above to stop moving.
    const held = !this.member && !this.queueSettled;
    return html`<div
      class="plan-hold"
      ?inert=${held}
      aria-busy=${held ? 'true' : nothing}
    >
      ${this.renderUnknownOutcome(plan)}${this.renderRails(plan)}
    </div>`;
  }

  /** An address naming no outcome of this plan says so instead of ignoring it. */
  private renderUnknownOutcome(plan: ConsolePlan): unknown {
    const asked = this.activeOutcome;
    if (
      !asked ||
      asked === 'team' ||
      plan.rails.some((r) => r.outcome === asked)
    )
      return nothing;
    const shown = asked.length > 40 ? `${asked.slice(0, 40)}…` : asked;
    return html`<p class="unknown-outcome" role="status">
      “${shown}” is not an outcome in your plan, so your whole plan is shown.
      ${plan.can_edit ? html`<a href="/console/start">Choose outcomes</a>` : nothing}
    </p>`;
  }

  private renderRails(plan: ConsolePlan): unknown {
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
    return html`${this.planFailed ? html`<div class="error" role="status">Could not refresh your plan. <button @click=${() => void this.readPlan()}>Retry</button></div>` : nothing}${plan.rails.map(
      (rail) =>
        html`<outcome-rail
          .rail=${rail}
          scope=${this.scope}
          ?resume=${rail.outcome === this.activeOutcome && rail.progress.verified < rail.progress.total}
          ?compact=${
            rail.progress.verified > 0 &&
            (this.needsYouShown ||
              !this.briefing.settled ||
              !!this.briefing.shown)
          }
        ></outcome-rail>`
    )}`;
  }

  /** A plan step sits above the sections (or may, while it is read). */
  private get planShown(): boolean {
    const plan = this.plan;
    if (!plan) return this.planLoading || this.planFailed;
    if (plan.kind === 'team') return !!plan.team;
    return plan.rails.length > 0;
  }

  /** Whether the plan's card has something to say; an idle one draws nothing. */
  private get planSpeaks(): boolean {
    const team = this.plan?.kind === 'team' ? this.plan.team : null;
    if (!team) return this.planShown;
    const { verified, skipped, total } = team.progress;
    return (!!total && verified + skipped >= total) || needsWork(team.steps);
  }

  private onBriefing = (event: CustomEvent<BriefingUpdate>): void => {
    this.briefing = event.detail;
    if (event.detail.settled && !this.stepsReady) {
      window.clearTimeout(this.stepsTimer);
      this.stepsReady = true;
    }
  };

  private get strip(): InboxNeedsYou | null {
    const home =
      this.renderRoot.querySelector('member-home')?.shadowRoot ??
      this.renderRoot;
    return home.querySelector<InboxNeedsYou>('inbox-needs-you');
  }

  /** Whether Needs you has anything; an empty Home needs all three empty. */
  private followNeedsYou = (event: Event): void => {
    const strip = event.composedPath()[0] as InboxNeedsYou;
    void strip.updateComplete.then(() => {
      if (!this.isConnected || strip !== this.strip) return;
      this.deferredInbox = strip.deferred;
      this.deferredLabel = strip.waitingLabel;
      this.needsYouShown = !strip.hidden;
      this.releasePlan();
    });
  };

  /** Settle the queue's space before enabling the plan and sections. */
  private releasePlan = (): void => {
    this.strip?.holdPlace();
    this.queueSettled = true;
    window.clearTimeout(this.holdTimer);
  };

  private changeRange(event: Event): void {
    const range = normalizeRange((event.target as HTMLSelectElement).value);
    this.range = range;
    storeRange(range);
  }

  /** The account and the time of the sections' last read, which ages. */
  private sentence(): unknown {
    const updated = this.briefing.asOf ?? null;
    return html`${this.account || 'Your account'}${
      updated
        ? html` · Updated
            <relative-time-label .timestamp=${updated}></relative-time-label>`
        : nothing
    }`;
  }

  render() {
    if (this.scopeLost)
      return html`<p role="status">
        Your access changed. <a href="/console">Return to Home</a>
      </p>`;
    const editor = this.outcomes?.can_edit ?? this.plan?.can_edit ?? false;
    const session = currentConsoleSession();
    const setupStep = this.plan?.personal?.steps.some(
      (step) => step.key === 'connect' && step.state === 'todo'
    );
    const mapTab = !!getNavigation()?.children.home?.includes('map');
    // With a Map tab, the work activity map opens from there. Without one,
    // members get their own scoped launcher, as on Classic's Overview.
    const fleetMap = mapTab
      ? null
      : this.member
        ? this.memberFleetMap()
        : this.header.fleetMap;
    const offer =
      this.ownerSetup &&
      !this.member &&
      this.plan?.kind === 'none' &&
      session?.enabled &&
      session.agentOffered;
    const empty =
      this.briefing.settled &&
      this.briefing.shown === 0 &&
      !this.needsYouShown &&
      !this.planLoading &&
      !this.planSpeaks &&
      !this.planFailed &&
      !this.hasSteps &&
      !this.member;
    return html`<div class="page">
      <div class="page-top">
        <header class="head page-head">
          <h1 tabindex="-1">Home</h1>
          <div class="head-actions page-actions">
            ${
              fleetMap
                ? html`<fleet-map-launcher
                    activity
                    time-range=${{ '24h': 'last-24h', '7d': 'last-7', '30d': 'last-30', '1y': 'last-365', today: 'today', 'this-month': 'this-month' }[this.range]}
                    user-id=${fleetMap.userId}
                    ?instance-admin=${fleetMap.instanceAdmin}
                  ></fleet-map-launcher>`
                : nothing
            }
            ${
              this.member && session?.enabled && !setupStep
                ? html`<button
                    class="start"
                    data-connect
                    @click=${this.openSetup}
                  >
                    Connect an agent
                  </button>`
                : nothing
            }
            ${
              editor && !this.member
                ? html`<a class="start" href="/console/start"
                    >Start something new</a
                  >`
                : nothing
            }
            <select
              class="range"
              aria-label="Range"
              .value=${this.range}
              @change=${this.changeRange}
            >
              ${BRIEFING_RANGES.map(
                (r) =>
                  html`<option value=${r} ?selected=${r === this.range}>
                    ${rangeOption(r)}
                  </option>`
              )}
            </select>
          </div>
          <div class="state page-state">
            <span class="summary" title=${this.account}
              >${this.sentence()}${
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
            </span>
            ${
              this.deferredInbox
                ? html`<button
                    type="button"
                    class="show-inbox"
                    @click=${() => this.strip?.reveal()}
                  >
                    ${this.deferredLabel}
                  </button>`
                : nothing
            }
          </div>
        </header>
        ${
          mapTab
            ? html`<nav class="tabs page-tabs" aria-label="Home">
                <a href="/console?tab=briefing" aria-current="page">Briefing</a>
                <a href="/console/map">Map</a>
              </nav>`
            : getNavigation()
              ? nothing
              : // Hold the line until the menu says whether Map is there.
                html`<div
                  class="page-tabs"
                  style="visibility: hidden"
                  aria-hidden="true"
                ></div>`
        }
      </div>
      <working-now></working-now>
      ${this.connecting && session?.enabled && !session.cache.disposed ? html`<connect-agent .session=${session} @setup-close=${this.closeSetup}></connect-agent>` : nothing}
      <div class="stack">
        ${
          this.member
            ? html`<member-home
                ?inert=${!this.queueSettled}
                @inbox-ready=${this.followNeedsYou}
                @inbox-sized=${this.releasePlan}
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
            : html`<inbox-needs-you
                  @inbox-ready=${this.followNeedsYou}
                  @inbox-sized=${this.releasePlan}
                ></inbox-needs-you
                >${this.renderPlan()}`
        }
        ${offer ? this.renderOwnerSetup() : nothing}
        ${
          !offer && empty
            ? html`<div class="empty" ?inert=${!this.queueSettled}>
                <p>
                  ${editor ? 'Start with an outcome to see work here.' : 'No activity to show yet.'}
                </p>
                ${
                  editor
                    ? html`<a href="/console/start">Choose one</a>`
                    : nothing
                }
              </div>`
            : nothing
        }
        <div
          class="lower ${this.beside ? 'beside' : ''}"
          ?inert=${!this.queueSettled}
        >
          ${keyed(
            this.pinned,
            html`<briefing-sections
              .pinned=${this.pinned?.descriptor}
              .range=${this.range}
              @briefing-updated=${this.onBriefing}
            ></briefing-sections>`
          )}
          <pinned-views ?beside=${this.beside}></pinned-views>
        </div>
        ${
          this.stepsReady &&
          !this.member &&
          !this.planLoading &&
          (this.outcomes || this.plan)
            ? keyed(
                this.planShown,
                html`<dashboard-view
                  ?inert=${!this.queueSettled}
                  ?data-steps=${this.hasSteps}
                  @briefing-steps=${(e: CustomEvent<boolean>) => (this.hasSteps = e.detail)}
                  briefing
                  steps-only
                  ?plan-shown=${this.planShown}
                  @briefing-header=${(
                    event: CustomEvent<BriefingHeaderDetail>
                  ) => (this.header = event.detail)}
                ></dashboard-view>`
              )
            : nothing
        }
      </div>
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'briefing-view': BriefingView;
  }
}
