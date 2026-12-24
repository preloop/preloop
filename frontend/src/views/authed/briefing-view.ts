import { HomeVisibility } from '../../controllers/home-visibility';
import { readPins, type PinnedView } from '../../console-pins';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { getAccountDetails, getUserProfile } from '../../api';
import '../../components/briefing-sections';
import type { BriefingUpdate } from '../../components/briefing-sections';
import '../../components/fleet-map-launcher';
import type { InboxNeedsYou } from '../../components/inbox-needs-you';
import '../../components/inbox-needs-you';
import '../../components/outcome-rail';
import '../../components/pinned-views';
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
  type ConsoleNavigation,
} from '../../utils/console-preferences';
import type { BriefingHeaderDetail } from './dashboard-control-plane-view';
import './member-home';

/**
 * Each fleet source the work activity map draws, as the navigation entry
 * and child the server grants for it and the permission it needs.
 */
const ACTIVITY_SOURCES: readonly [string, string, string][] = [
  ['agents', 'agents', 'view_agents'],
  ['models', 'models', 'view_ai_models'],
  ['flows', 'flows', 'view_flows'],
  ['people', 'members', 'view_users'],
  ['devices', 'devices', 'view_device_fleet'],
];

/**
 * Whether a member's Home may offer the work activity map, as Classic's
 * Overview does for anyone allowed one of its sources. Both the live
 * navigation mask and the session's permissions must allow a source; a
 * missing mask never counts as access. The server still scopes every row.
 */
export function memberMayOpenActivity(
  navigation: ConsoleNavigation | null,
  permissions: readonly string[] | null | undefined
): boolean {
  if (!navigation) return false;
  const children = navigation.children as Record<string, string[] | undefined>;
  return ACTIVITY_SOURCES.some(
    ([entry, child, permission]) =>
      !!children[entry]?.includes(child) &&
      (!Array.isArray(permissions) || permissions.includes(permission))
  );
}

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
  @state() private ownerEmail = '';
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
      .head {
        --home-control-height: 2rem;
      }
      .head,
      .head-actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: flex-end;
        gap: var(--sl-spacing-x-small);
        min-width: 0;
      }
      /* The controls fill the row after the title, flush right. A link or
         the map launcher that arrives late then takes space this block
         already has, so the range and the block itself never move. */
      .head-actions {
        flex: 1 1 0;
      }
      .head-actions .start,
      select.range {
        display: inline-flex;
        align-items: center;
        box-sizing: border-box;
        min-height: var(--home-control-height);
        padding: 0 var(--sl-spacing-small);
        font: inherit;
        font-size: var(--console-text-body);
        font-family: var(--sl-input-font-family);
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-700);
        background: var(--console-button-face);
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-input-border-radius-small);
        cursor: pointer;
      }
      .head-actions .start {
        line-height: calc(
          var(--home-control-height) - 2 * var(--sl-input-border-width)
        );
      }
      select.range {
        /* As wide as the chosen period, not as "This month". */
        field-sizing: content;
        padding-inline: var(--sl-spacing-x-small);
      }
      .head-actions .start:hover,
      select.range:hover {
        color: var(--sl-color-primary-700);
        background: var(--console-button-face-hover);
        border-color: var(--console-button-border-hover);
        text-decoration: none;
      }
      @media (max-width: 640px) {
        /* A hidden launcher takes no flex gap. An open map stays mounted. */
        .head fleet-map-launcher {
          display: contents;
        }
      }
      h1 {
        margin: 0;
        margin-inline-end: auto;
        font-size: var(--console-text-h1);
        font-weight: 600;
      }
      .state {
        margin-top: 4px;
        min-height: 1.3em;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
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
      .empty {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
      }
      .stack:has(pinned-views:not([hidden])) > .empty {
        display: none;
      }
      .empty p {
        margin: 0 0 var(--sl-spacing-x-small);
      }
      .empty a {
        color: var(--console-link-color);
      }
      .lower.beside:has(> briefing-sections:not([hidden])):has(
          > pinned-views:not([hidden])
        ) {
        grid-template-columns: minmax(0, 1fr) 18rem;
      }
    `,
  ];

  private homeVisibility = new HomeVisibility(this, () => this.startHome());

  protected shouldUpdate(): boolean {
    return !this.homeVisibility.waiting;
  }

  private startHome(): void {
    this.abort = new AbortController();
    const cache = currentConsoleSession()?.cache;
    if (cache)
      this.cleanup.push(
        cache.onDispose(() => {
          this.abort.abort();
          this.setup?.abort();
          this.connecting = false;
          this.scopeLost = true;
          this.ownerEmail = '';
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
    // Let the strip connect first so its queue reads start with the
    // sections. Paint a scoped saved plan during the first render.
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
    this.ownerEmail = '';
    try {
      const outcomes = await fetchOutcomes(signal);
      if (signal.aborted) return;
      this.outcomes = outcomes;
      if (mayRedirectToStart(outcomes.landing, window.location))
        return void Router.go('/console/start');
      if (outcomes.landing === 'start' && outcomes.can_edit) {
        const profile = await getUserProfile().catch(() => null);
        if (
          !signal.aborted &&
          this.outcomes === outcomes &&
          profile?.is_account_owner
        )
          this.ownerEmail = profile.email;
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
    // The overlay still owns work activity and usage alongside the Map tab.
    // Members get their own scoped launcher, as on Classic's Overview.
    const fleetMap = this.member ? this.memberFleetMap() : this.header.fleetMap;
    const empty =
      this.briefing.settled &&
      this.briefing.shown === 0 &&
      !this.needsYouShown &&
      !this.planLoading &&
      !this.planShown &&
      !this.planFailed &&
      !this.hasSteps &&
      !this.member;
    return html`<div class="page">
      <div class="head">
        <h1 tabindex="-1">Home</h1>
        <div class="head-actions">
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
      </div>
      <div class="state">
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
      <working-now></working-now>
      ${
        mapTab
          ? html`<nav class="tabs" aria-label="Home">
              <a href="/console?tab=briefing" aria-current="page">Briefing</a>
              <a href="/console/map">Map</a>
            </nav>`
          : nothing
      }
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
        ${
          empty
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
        ${
          !this.member &&
          !this.outcomes?.choices.length &&
          this.ownerEmail &&
          this.outcomes?.landing === 'start' &&
          this.outcomes.can_edit
            ? html`<p style="overflow-wrap:anywhere">
                Waiting for an invitation? Ask your admin to invite
                <strong>${this.ownerEmail}</strong>
              </p>`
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
