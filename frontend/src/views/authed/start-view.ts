import {
  currentUserProfile,
  getUserProfile,
  hasConsoleIdentity,
  onApiCachesInvalidated,
  type UserProfile,
} from '../../api';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  announcePlanChange,
  dismissStart,
  fetchOutcomes,
  mergeOutcomes,
  PREVIEW_GIVE_UP_MS,
  readPlanPreview,
  type ConsoleOutcomes,
  type ConsolePlan,
  type OutcomeChoice,
  type PlanPreview,
  type PlanStep,
} from '../../console-plan-api';
import {
  getConsolePreferences,
  isNewConsole,
  loadNavigation,
  preparedConsoleFrame,
} from '../../utils/console-preferences';
import '../../components/outcome-stop';
import { pageTitle } from '../../utils/page-title';
import { getConsoleReaderIdentity } from '../../utils/console-auth-identity';
import {
  readStatus,
  sameScope,
  type ConsoleReadCache,
} from '../../console-read-cache';
import {
  currentConsoleSession,
  hasCurrentConsoleLogin,
  matchesConsoleReader,
} from '../../console-session';
import { hasPermission } from '../../permissions';
import { acceptedReader, sameReader } from '../../utils/console-reader';
import { disclose } from '../../console-motion';
import { enterConsolePage } from '../../console-transition';
import { Router } from '../../router';
import { isSelfHosted } from '../../brand-config';
import type { AgentAccess } from '../../components/preloop-agent-panel';
import { recordRead } from './record-list';
import { agentSetupHelp } from '../../components/agent-setup-help';
import { agentDayNotice } from '../../components/agent-day';
import {
  askPreloopAgent,
  findWords,
  PENDING_ASK_MS,
  prepareAgent,
} from '../../components/agent-ask';
import { DOCS_SITE } from '../../console-docs-search';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import {
  OUTCOME_CARDS,
  STATE_LABEL,
  TEAM_STEPS,
} from '../../utils/plan-catalogue';

function modelGuidance(status?: string): string {
  switch (status) {
    case 'missing':
      return 'The agent needs a default language model.';
    case 'unpriced':
      return 'Check the default model’s price and token limits.';
    case 'ambiguous':
      return 'Multiple models are marked as default. Choose one default language model.';
    case 'incompatible':
      return 'The agent can’t use the current default. Check its credentials and gateway routing.';
    default:
      return 'The agent needs a usable default language model.';
  }
}

/** The six team steps in plan order, from the page's own words. */
const TEAM_ORDER = Object.keys(TEAM_STEPS);

/** Only a well-formed preview may paint state. */
export function validPreview(value: unknown): value is PlanPreview {
  const preview = value as PlanPreview | null;
  return (
    !!preview &&
    Array.isArray(preview.team?.steps) &&
    typeof preview.team?.progress?.total === 'number' &&
    Array.isArray(preview.rails)
  );
}

/** "N of M already in place" for a card that is not chosen, or nothing. */
export function inPlace(
  preview: PlanPreview | undefined,
  choice: OutcomeChoice
): string {
  const progress =
    choice === 'team'
      ? preview?.team.progress
      : preview?.rails.find((rail) => rail.outcome === choice)?.progress;
  if (!progress || progress.verified < 1) return '';
  return `${progress.verified} of ${progress.total} already in place`;
}

/**
 * Where Continue goes: the rollout plan when the server says there is one,
 * otherwise Home with the plan of the outcome chosen just now open.
 */
export function continueTarget(plan: boolean, chosen: OutcomeChoice[]): string {
  if (plan) return '/console/plan';
  const [first] = chosen;
  return first && first !== 'team' ? '/console?outcome=' + first : '/console';
}

function validPlan(plan: ConsoleOutcomes | null): plan is ConsoleOutcomes {
  return (
    !!plan &&
    typeof plan.can_edit === 'boolean' &&
    typeof plan.revision === 'string' &&
    !!plan.revision.trim() &&
    plan.revision.length <= 64 &&
    Array.isArray(plan.choices) &&
    plan.choices.every((row) =>
      OUTCOME_CARDS.some((card) => card.choice === row?.choice)
    )
  );
}

/**
 * What should Preloop do first? Five outcomes, each with what it needs and
 * what it does not. Selection is local until Continue; saving a choice
 * changes no access and writes no setup.
 */
@customElement('start-view')
export class StartView extends LitElement {
  @state() private selected = new Set<OutcomeChoice>();
  @state() private outcomes?: ConsoleOutcomes;
  @state() private ownerEmail = '';
  @state() private readError = false;
  @state() private saving = false;
  @state() private saveError = '';
  @state() private scopeLost = false;
  @state() private pending?: 'access' | 'choices';
  @state() private reloadStart?: () => void;
  @state() private preview?: PlanPreview;
  @state() private previewFailed = false;
  @state() private stopping?: OutcomeChoice;
  /** Words for the agent; they stay until the server has them. */
  @state() private words = '';
  @state() private asking = false;
  /** Why the agent takes no words today. */
  /** Why the agent takes no message today. Null until the server has said. */
  @state() private agentClosed: string | null = null;
  @state() private modelSetup?: {
    status?: string;
    accountOff?: boolean;
    ready?: boolean;
    message: string;
  };
  @state() private checkingModel = false;
  @state() private skippedModel = false;
  private checkingDay = false;
  private previewAbort?: AbortController;
  private abort = new AbortController();
  private unwatch?: () => void;
  private cleanup: (() => void)[] = [];

  static styles = [
    unsafeCSS(consoleStyles),
    reducedMotionStyles,
    css`
      :host {
        display: block;
      }
      .page {
        max-width: 960px;
        margin: 0 auto;
        padding: 0 0 var(--sl-spacing-3x-large);
      }
      header {
        display: flex;
        align-items: flex-start;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-large);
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
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .cards {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: var(--sl-spacing-medium);
      }
      .outcome {
        background: var(--console-surface);
        border: 1px solid transparent;
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
        box-sizing: border-box;
        min-width: 0;
      }
      .outcome:last-child {
        grid-column: 1 / -1;
      }
      .outcome:hover {
        background: var(--console-hover-tint);
      }
      .outcome.selected {
        border-color: var(--sl-color-primary-600);
      }
      .card {
        display: block;
        width: 100%;
        text-align: left;
        font: inherit;
        color: inherit;
        background: none;
        border: 0;
        padding: 0;
        cursor: pointer;
        box-sizing: border-box;
      }
      .steps {
        list-style: none;
        margin: var(--sl-spacing-medium) 0 0;
        padding: 0;
        font-size: var(--console-text-meta);
      }
      .steps li {
        display: grid;
        grid-template-columns: 3ch minmax(10ch, 1fr) minmax(0, 1.5fr) minmax(
            0,
            1.5fr
          );
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-small) 0;
        border-top: 1px solid var(--console-hairline);
        overflow-wrap: anywhere;
      }
      .steps .number,
      .steps .need,
      .steps .label {
        color: var(--console-meta-color);
      }
      .steps .title {
        font-weight: 600;
        font-size: var(--console-text-body);
      }
      .steps .label.done {
        color: var(--sl-color-success-600);
      }
      .steps .label.needs_you {
        color: var(--sl-color-warning-600);
      }
      .preview-error {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        align-items: center;
        margin-top: var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .links {
        display: flex;
        flex-wrap: wrap;
        gap: 0 var(--sl-spacing-large);
        margin-top: var(--sl-spacing-small);
        font-size: var(--console-text-meta);
      }
      .links a,
      .links button {
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        cursor: pointer;
        text-decoration: none;
      }
      .card:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      .card-title {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        font-weight: 600;
      }
      .card-title sl-icon {
        font-size: 16px;
      }
      .chip {
        margin-left: auto;
        font-size: var(--console-text-meta);
        font-weight: 400;
        color: var(--console-meta-color);
      }
      .line,
      .excludes {
        margin-top: 6px;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      .needs {
        margin-top: var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        overflow-wrap: anywhere;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        gap: 0 var(--sl-spacing-large);
        margin-top: var(--sl-spacing-large);
      }
      .look {
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        cursor: pointer;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .look {
          min-height: 44px;
        }
      }
      .joining {
        margin: var(--sl-spacing-medium) 0 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      .error {
        margin-top: var(--sl-spacing-medium);
        color: var(--sl-color-danger-600);
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
      }
      .reach {
        display: none;
      }
      .ask {
        margin-top: var(--sl-spacing-x-large);
        padding-top: var(--sl-spacing-large);
        border-top: 1px solid var(--console-hairline);
      }
      .ask.first {
        margin: 0 0 var(--sl-spacing-large);
        padding: var(--sl-spacing-large);
        border: 0;
        border-radius: var(--sl-border-radius-large);
        background: var(--console-surface);
      }
      .ask.first textarea {
        background: var(--console-page);
      }
      .ask h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      .ask p {
        margin: 4px 0 var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .model-actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-medium);
        margin-top: var(--sl-spacing-medium);
        font-size: var(--console-text-body);
      }
      .ask-row {
        display: flex;
        align-items: flex-end;
        gap: var(--sl-spacing-small);
      }
      .ask textarea {
        flex: 1;
        min-width: 0;
        box-sizing: border-box;
        min-height: 64px;
        resize: vertical;
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        padding: 8px 10px;
      }
      .ask textarea:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 1px;
      }
      .denied {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
      }
      a {
        color: var(--console-link-color);
      }
      @media (max-width: 1023px) {
        .cards {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
      }
      @media (max-width: 599px) {
        .cards {
          grid-template-columns: minmax(0, 1fr);
        }
        .steps li {
          grid-template-columns: 3ch minmax(0, 1fr);
          gap: 2px var(--sl-spacing-small);
        }
        .steps .need,
        .steps .state {
          grid-column: 2;
        }
        .links a,
        .links button {
          min-height: 44px;
          display: inline-flex;
          align-items: center;
        }
        header {
          flex-direction: column;
        }
        /* The cards are longer than a phone screen. Continue waits below them
           until a choice makes it useful, then stays in reach. */
        .beside {
          display: none;
        }
        .reach {
          display: block;
          margin-top: var(--sl-spacing-medium);
        }
        .reach.held {
          position: sticky;
          /* The page keeps this padding below: no card shows under the bar. */
          bottom: calc(-1 * var(--sl-spacing-medium));
          z-index: 1;
          padding: var(--sl-spacing-small) 0
            calc(var(--sl-spacing-small) + env(safe-area-inset-bottom));
          background: var(--console-page);
          border-top: 1px solid var(--console-hairline);
        }
        .below {
          width: 100%;
        }
        .ask-row {
          flex-direction: column;
          align-items: stretch;
        }
        .ask textarea {
          flex: none;
          /* A phone zooms the page into a smaller field. */
          font-size: 16px;
        }
        .ask sl-button {
          --sl-input-height-medium: 44px;
        }
        .card {
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.abort = new AbortController();
    const cache = currentConsoleSession()?.cache;
    if (cache) this.watch(cache);
    this.cleanup.push(
      onApiCachesInvalidated((reason) => {
        if (reason !== 'refresh' && this.scopeLost) {
          this.abort.abort();
          this.pending = undefined;
          this.reloadStart = undefined;
        }
      })
    );
    void this.read();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unwatch?.();
    this.abort.abort();
    this.previewAbort?.abort();
    this.clearPlan();
    for (const release of this.cleanup.splice(0)) release();
  }

  private clearPlan(): void {
    this.modelSetup = undefined;
    this.skippedModel = false;
    this.checkingModel = false;
    this.pending = undefined;
    this.ownerEmail = '';
    this.saveError = '';
    this.outcomes = undefined;
    this.reloadStart = undefined;
    this.selected = new Set();
    this.words = '';
    this.asking = false;
    this.saving = false;
    this.readError = false;
  }

  private watch(cache: ConsoleReadCache): void {
    const login = getConsoleReaderIdentity();
    const reader = acceptedReader(cache, login);
    const editor =
      reader && hasPermission(reader.permissions, 'manage_account');
    this.unwatch = cache.onDispose(() => {
      const check = cache.permissionCheck;
      const draft =
        check &&
        editor &&
        !this.saving &&
        this.outcomes?.can_edit &&
        validPlan(this.outcomes)
          ? [...this.selected].filter((choice) => !this.chosen(choice))
          : [];
      const { words } = this;
      this.abort.abort();
      this.clearPlan();
      this.scopeLost = true;
      if (!check) return;

      // Only a navigation revision can hand this mounted page a successor.
      this.pending = 'access';
      this.abort = new AbortController();
      const { signal } = this.abort;
      void check.then((next) => {
        if (signal.aborted) return;
        this.pending = undefined;
        if (!next || !acceptedReader(next, login)) return;
        // A different grant list may get a new plan, never the old picks.
        const { scope } = cache;
        if (!sameReader(cache, next)) return;
        if (sameScope(scope, next.scope)) this.words = words;
        this.watch(next);
        void this.reload(
          next,
          login,
          sameScope(scope, next.scope) ? draft : []
        );
      });
    });
  }

  private async reload(
    cache: ConsoleReadCache,
    login: string | null,
    draft: OutcomeChoice[] = []
  ): Promise<void> {
    const { signal } = this.abort;
    const reader = acceptedReader(cache, login);
    if (!reader || signal.aborted) return;
    this.reloadStart = undefined;
    this.pending = 'choices';
    let outcomes: ConsoleOutcomes | null = null;
    try {
      outcomes = await fetchOutcomes(signal);
    } catch (error) {
      if ([401, 403].includes(readStatus(error) ?? 0)) return;
    } finally {
      if (!signal.aborted) this.pending = undefined;
    }
    if (signal.aborted) return;
    const current = acceptedReader(cache, login);
    if (!current) return;
    if (
      current !== reader ||
      !validPlan(outcomes) ||
      (outcomes.can_edit &&
        !hasPermission(current.permissions, 'manage_account'))
    ) {
      const retry = (): void => {
        if (this.reloadStart === retry) void this.reload(cache, login);
      };
      this.reloadStart = retry;
      return;
    }
    this.outcomes = outcomes;
    void this.checkDefault();
    if (outcomes.can_edit) {
      this.selected = new Set(draft.filter((choice) => !this.chosen(choice)));
      if (outcomes.landing === 'start' && reader.is_account_owner)
        this.ownerEmail = reader.email;
    }
    this.scopeLost = false;
  }

  /** One request after first paint; the cards never wait for it. */
  private async loadPreview(): Promise<void> {
    // Only an editor sees state here, and the server refuses everyone else.
    if (!hasPermission(currentConsoleSession()?.permissions, 'manage_account'))
      return;
    this.previewAbort?.abort();
    const controller = new AbortController();
    this.previewAbort = controller;
    const page = this.abort.signal;
    page.addEventListener('abort', () => controller.abort(), { once: true });
    const timer = window.setTimeout(
      () => controller.abort(),
      PREVIEW_GIVE_UP_MS
    );
    this.previewFailed = false;
    try {
      const { hit, refresh } = readPlanPreview(
        currentConsoleSession()?.cache,
        controller.signal
      );
      if (validPreview(hit)) this.preview = hit;
      const preview = await Promise.race([
        refresh,
        new Promise<never>((_, reject) =>
          controller.signal.addEventListener(
            'abort',
            () => reject(new Error('gave up')),
            { once: true }
          )
        ),
      ]);
      if (page.aborted || this.previewAbort !== controller) return;
      if (!validPreview(preview)) throw new Error('Unexpected preview.');
      this.preview = preview;
    } catch (error) {
      if (page.aborted || this.previewAbort !== controller) return;
      // An editor without the read simply sees no state; never an error.
      if (readStatus(error) === 403) return;
      this.preview = undefined;
      this.previewFailed = true;
    } finally {
      window.clearTimeout(timer);
    }
  }

  protected firstUpdated(): void {
    void this.loadPreview();
    document.title = pageTitle('Start');
    const page = this.renderRoot.querySelector<HTMLElement>('.page');
    if (page) this.cleanup.push(enterConsolePage(page));
    this.renderRoot
      .querySelector<HTMLElement>('h1')
      ?.focus({ preventScroll: true });
  }

  private async read(): Promise<void> {
    this.readError = false;
    const { signal } = this.abort;
    this.ownerEmail = '';
    try {
      const outcomes = await fetchOutcomes(signal);
      if (signal.aborted) return;
      this.outcomes = outcomes;
      void this.checkDefault();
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
      if (!signal.aborted) this.readError = true;
    }
  }

  private chosen(choice: OutcomeChoice): boolean {
    return Boolean(this.outcomes?.choices.some((c) => c.choice === choice));
  }

  /** Detached controls must not act on a later plan. */
  private scoped(action: () => void): () => void {
    const { signal } = this.abort;
    return () => {
      if (!signal.aborted) action.call(this);
    };
  }

  private toggle(choice: OutcomeChoice): void {
    const next = new Set(this.selected);
    if (next.has(choice)) next.delete(choice);
    else next.add(choice);
    this.selected = next;
    this.saveError = '';
  }

  private async save(): Promise<void> {
    const { signal } = this.abort;
    if (!this.selected.size || this.saving) return;
    this.saving = true;
    this.saveError = '';
    const choices = OUTCOME_CARDS.map((c) => c.choice).filter((c) =>
      this.selected.has(c)
    );
    try {
      const saved = await mergeOutcomes(
        choices,
        this.outcomes?.revision,
        signal
      );
      if (signal.aborted) return;
      this.outcomes = saved;
      void loadNavigation().catch(() => undefined);
      announcePlanChange(currentConsoleSession()?.cache);
      Router.go(continueTarget(saved.plan, choices));
    } catch (error) {
      if (signal.aborted) return;
      this.saveError =
        (error as { status?: number }).status === 403
          ? 'Only an admin can change account setup.'
          : 'Could not save your choices.';
    } finally {
      if (!signal.aborted) this.saving = false;
    }
  }

  private async lookAround(): Promise<void> {
    const { signal } = this.abort;
    try {
      await dismissStart(signal);
    } catch {
      // Opening Home never depends on recording the dismissal.
    }
    if (!signal.aborted) Router.go('/console');
  }

  private searchHelp(): void {
    if (!findWords('')) window.open(DOCS_SITE, '_blank', 'noopener,noreferrer');
  }

  /** The server resolves account defaults and any usable system fallback. */
  private async checkDefault(): Promise<void> {
    const { signal } = this.abort;
    const session = currentConsoleSession();
    if (
      signal.aborted ||
      this.checkingModel ||
      !this.agentHere() ||
      !isSelfHosted() ||
      !this.outcomes?.can_edit
    )
      return;
    this.checkingModel = true;
    const current = (): boolean =>
      !signal.aborted &&
      this.agentHere() &&
      currentConsoleSession()?.cache === session?.cache;
    try {
      const access = await recordRead<
        AgentAccess & { model_status?: string; can_view?: boolean }
      >('/agent/eligibility', signal);
      if (!current()) return;
      // Account policy is checked before the model. A ready model still
      // requires a separate, reviewed opt-in on the Access tab.
      const accountOff =
        access.reason === 'account_off' &&
        access.enabled === false &&
        access.can_view === true;
      if (!access.can_manage || !access.can_choose_model) {
        this.modelSetup = undefined;
      } else if (
        access.available === false &&
        (accountOff || (access.enabled && access.reason === 'no_model'))
      ) {
        this.modelSetup = {
          accountOff,
          status: access.model_status,
          message: this.modelSetup
            ? access.model_status === 'ready'
              ? 'The model is ready. The agent is still off.'
              : 'Still no usable default. Review the settings in Models.'
            : '',
        };
      } else if (
        this.modelSetup &&
        access.available &&
        access.reason === 'available'
      ) {
        this.modelSetup = {
          ready: true,
          message: `${access.model || 'The default model'} is available. Send the test message in the agent panel to verify the connection. Usage charges may apply.`,
        };
      } else {
        this.modelSetup = undefined;
      }
    } catch {
      if (current() && this.modelSetup)
        this.modelSetup = {
          ...this.modelSetup,
          message: 'Could not check the default. Try again or continue below.',
        };
    } finally {
      if (!signal.aborted) this.checkingModel = false;
    }
  }

  private renderModelSetup(): unknown {
    const setup = this.modelSetup;
    if (!setup || !this.agentHere() || !this.outcomes?.can_edit) return nothing;
    const needsModel = !setup.ready && setup.status !== 'ready';
    const toggle = this.scoped(() => {
      if (setup.ready) {
        this.modelSetup = undefined;
        return;
      }
      this.skippedModel = !this.skippedModel;
    });
    if (this.skippedModel)
      return html`<div data-testid="model-setup">
        <sl-button size="small" variant="text" @click=${toggle}
          >Resume model setup</sl-button
        >
      </div>`;
    return html`<section class="ask first" data-testid="model-setup">
      <h2>
        ${setup.ready ? 'Test the Preloop agent' : 'Set up the Preloop agent (optional)'}
      </h2>
      ${
        !needsModel
          ? nothing
          : html`<p>
                ${modelGuidance(setup.status)} In Models,
                ${hasPermission(currentConsoleSession()?.permissions, 'create_ai_models') ? 'choose or add' : 'choose'}
                an account LLM with a provider key and gateway routing enabled.
                For a new default, choose <strong>Set default</strong>. Then
                return here.
              </p>
              <p>
                Flows that use the account default will also use this model.
                Start never shares your key with other accounts. Your provider
                may charge for tests and conversations.
              </p>`
      }
      ${
        setup.accountOff
          ? html`<p>
              The agent is off for this account. Once a model is ready, open
              <a
                href="/console/agents/preloop_agent?tab=access"
                target="_blank"
                rel="noopener"
                >Agent access</a
              >
              in a new tab to review permissions and costs and turn it on for
              eligible members. You can also leave it off and continue below.
            </p>`
          : nothing
      }
      <div role="status">${setup.message}</div>
      <div class="model-actions">
        ${
          setup.ready
            ? agentSetupHelp(
                'Reply with OK to confirm the connection. Do not use any tools.',
                'Test in agent'
              )
            : html`${needsModel ? html`<a href="/console/models" target="_blank" rel="noopener">Open Models in a new tab</a>` : nothing}
                <sl-button
                  size="small"
                  ?loading=${this.checkingModel}
                  @click=${this.scoped(this.checkDefault)}
                  >${setup.accountOff ? 'Check setup' : 'Check default'}</sl-button
                >`
        }
        <sl-button size="small" variant="text" @click=${toggle}
          >${setup.ready ? 'Done' : 'Skip for now'}</sl-button
        >
      </div>
    </section>`;
  }

  /** The panel is there, and this is still the session it was drawn for. */
  private agentHere(): boolean {
    const session = currentConsoleSession();
    return !!session?.enabled && !!session.agentOffered;
  }

  private async ask(trigger: HTMLElement): Promise<void> {
    // Enter can come before the server has said whether the day has room.
    if (this.agentClosed === null) await this.checkAgentDay();
    const text = this.words.trim();
    if (!text || this.asking || this.agentClosed || !this.agentHere()) return;
    const { signal } = this.abort;
    if (signal.aborted) return;
    const cache = currentConsoleSession()?.cache;
    let settled = false;
    const settle = (sent: boolean): void => {
      if (settled || signal.aborted) return;
      settled = true;
      this.asking = false;
      if (sent && this.words.trim() === text) this.words = '';
      if (!sent) void this.checkAgentDay();
    };
    this.asking = true;
    // A panel that never loads must not hold the words.
    window.setTimeout(() => settle(false), PENDING_ASK_MS);
    askPreloopAgent({
      text,
      fresh: true,
      send: true,
      trigger,
      current: () => currentConsoleSession()?.cache === cache,
      settled: settle,
    });
  }

  /** The box must not take words the agent would only refuse. */
  private async checkAgentDay(): Promise<void> {
    if (!this.agentHere()) return;
    const { signal } = this.abort;
    this.checkingDay = true;
    const notice = await agentDayNotice(signal);
    this.checkingDay = false;
    if (!signal.aborted) this.agentClosed = notice;
  }

  /** Nothing is left to choose, so the box is the way forward and goes first. */
  private get allChosen(): boolean {
    return OUTCOME_CARDS.every((card) => this.chosen(card.choice));
  }

  /** The person's own words, for a need that is not one of the cards. */
  private renderAsk(): unknown {
    if (!this.agentHere() || (this.modelSetup && !this.modelSetup.ready))
      return nothing;
    return html`<section
      class=${this.allChosen ? 'ask first' : 'ask'}
      data-testid="start-ask"
    >
      <h2 id="start-ask-title">
        ${this.allChosen ? 'What do you need next?' : 'Need something else?'}
      </h2>
      <p id="start-ask-line">
        Describe what you need in your own words. The Preloop agent answers in a
        panel on this page.
      </p>
      <div class="ask-row">
        <textarea
          aria-labelledby="start-ask-title"
          aria-describedby="start-ask-line"
          placeholder="What do you want Preloop to do?"
          .value=${this.words}
          @focus=${() => {
            if (!this.agentHere()) return;
            prepareAgent();
            void this.checkAgentDay();
          }}
          @input=${(event: Event) => {
            this.words = (event.target as HTMLTextAreaElement).value;
            if (this.words && this.agentHere()) prepareAgent();
            if (this.agentClosed === null && !this.checkingDay)
              void this.checkAgentDay();
          }}
          @keydown=${(event: KeyboardEvent) => {
            if (event.key !== 'Enter' || event.shiftKey || event.isComposing)
              return;
            event.preventDefault();
            void this.ask(event.currentTarget as HTMLElement);
          }}
        ></textarea>
        <sl-button
          variant="primary"
          ?disabled=${!this.words.trim() || this.agentClosed !== ''}
          ?loading=${this.asking}
          @click=${(event: Event) =>
            void this.ask(event.currentTarget as HTMLElement)}
          >Send</sl-button
        >
      </div>
      ${
        this.agentClosed
          ? html`<p role="status" data-testid="start-ask-closed">
              ${this.agentClosed}
            </p>`
          : nothing
      }
    </section>`;
  }

  private renderStepState(step: PlanStep | undefined): unknown {
    if (!step) return nothing;
    const need = TEAM_STEPS[step.key]?.need ?? '';
    const sentence =
      step.state === 'todo' && step.evidence.trim() === need.trim()
        ? ''
        : step.evidence;
    return html`<span class="label ${step.state}"
        >${STATE_LABEL[step.state]}</span
      >${sentence ? html` · ${sentence}` : nothing}`;
  }

  /** The six steps of the team card; state fills in with the preview. */
  private renderSteps(): unknown {
    const derived = new Map(
      (this.preview?.team.steps ?? []).map((step) => [step.key, step])
    );
    return html`<ol class="steps" aria-label="Rollout steps">
      ${TEAM_ORDER.map((key, index) => {
        const words = TEAM_STEPS[key];
        return html`<li data-step=${key}>
          <span class="number">${index + 1}</span>
          <span class="title">${words.title}</span>
          <span class="need">${words.need}</span>
          <span class="state">${this.renderStepState(derived.get(key))}</span>
        </li>`;
      })}
    </ol>`;
  }

  private renderLinks(choice: OutcomeChoice): unknown {
    const plan = this.outcomes?.plan;
    return html`<div class="links">
      ${
        plan
          ? html`<a href="/console/plan">Open plan</a>`
          : html`<a href=${'/console?outcome=' + choice}>Open on Home</a>`
      }
      <button
        type="button"
        class="stop"
        @click=${this.scoped(() => (this.stopping = choice))}
      >
        Stop tracking
      </button>
    </div>`;
  }

  /** Handed steps that leave an Inbox if stopping this ends the plan. */
  private handedLost(choice: OutcomeChoice): number {
    const left = (this.outcomes?.choices ?? [])
      .map((c) => c.choice)
      .filter((c) => c !== choice);
    if (left.includes('team') || left.length > 1) return 0;
    const plan = currentConsoleSession()?.cache.peek<ConsolePlan>({
      resource: 'console.plan',
    })?.value;
    return (plan?.team?.steps ?? []).filter(
      (s) =>
        s.assigned &&
        !s.assigned.to_you &&
        s.state !== 'done' &&
        s.state !== 'skipped'
    ).length;
  }

  private stopped(saved: ConsoleOutcomes): void {
    const choice = this.stopping;
    this.stopping = undefined;
    this.outcomes = saved;
    void loadNavigation().catch(() => undefined);
    announcePlanChange(currentConsoleSession()?.cache);
    void this.loadPreview();
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>(`button.card[data-choice="${choice}"]`)
        ?.focus()
    );
  }

  private closeStop(): void {
    const choice = this.stopping;
    this.stopping = undefined;
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>(`[data-outcome="${choice}"] .stop`)
        ?.focus()
    );
  }

  private renderCard(card: (typeof OUTCOME_CARDS)[number]): unknown {
    const pressed = this.selected.has(card.choice);
    const running = this.chosen(card.choice);
    const count = running ? '' : inPlace(this.preview, card.choice);
    return html`<div
      class=${pressed ? 'outcome selected' : 'outcome'}
      data-outcome=${card.choice}
    >
      <button
        class="card"
        type="button"
        aria-pressed=${pressed ? 'true' : 'false'}
        data-choice=${card.choice}
        @click=${this.scoped(() => this.toggle(card.choice))}
      >
        <div class="card-title">
          <sl-icon name=${card.icon} aria-hidden="true"></sl-icon>
          <span>${card.title}</span>
          ${
            running
              ? html`<span class="chip">Already chosen</span>`
              : count
                ? html`<span class="chip count">${count}</span>`
                : nothing
          }
        </div>
        <div class="line">${card.line}</div>
        <div class="needs">${card.needs}</div>
        <div class="excludes">${card.excludes}</div>
      </button>
      ${card.choice === 'team' ? disclose(pressed || running, () => this.renderSteps()) : nothing}
      ${running ? this.renderLinks(card.choice) : nothing}
    </div>`;
  }

  render() {
    if (this.pending)
      return html`<p class="meta" role="status">
        ${this.pending === 'access' ? 'Checking access…' : 'Loading choices…'}
      </p>`;
    if (this.reloadStart)
      return html`<div class="error" role="alert">
        Could not load your current choices.
        <sl-button size="small" @click=${this.reloadStart}
          >Reload Start</sl-button
        >
      </div>`;
    if (this.scopeLost)
      return html`<p role="status">
        Your access changed. <a href="/console">Return to Home</a>
      </p>`;
    const denied = this.outcomes && !this.outcomes.can_edit;
    const next = (place: string): unknown =>
      html`<sl-button
        class=${place}
        variant="primary"
        ?disabled=${!this.selected.size}
        ?loading=${this.saving}
        @click=${this.scoped(this.save)}
        >Continue</sl-button
      >`;
    return html`<div class="page">
      <header>
        <div>
          <h1 tabindex="-1">What should Preloop do first?</h1>
          <div class="state">Choose one or more. You can come back later.</div>
          ${
            this.outcomes?.landing === 'start' && !this.modelSetup
              ? agentSetupHelp(
                  'Help me get started with Preloop. Which setup steps should I take first?',
                  'Ask the Preloop agent for setup help'
                )
              : nothing
          }
        </div>
        ${denied ? nothing : next('beside')}
      </header>
      ${this.renderModelSetup()} ${this.allChosen ? this.renderAsk() : nothing}
      ${
        denied
          ? html`<div class="denied" role="status">
              Only an admin can change account setup.
              <a href="/console">Go to your Home</a>
            </div>`
          : html`<div class="cards" role="group" aria-label="Outcomes">
                ${OUTCOME_CARDS.map((card) => this.renderCard(card))}
              </div>
              <div class=${this.selected.size ? 'reach held' : 'reach'}>
                ${next('below')}
              </div>
              ${
                this.previewFailed
                  ? html`<div class="preview-error" role="status">
                      Could not check what is already set up.
                      <sl-button
                        size="small"
                        @click=${this.scoped(() => void this.loadPreview())}
                        >Retry</sl-button
                      >
                    </div>`
                  : nothing
              }
              ${
                this.saveError
                  ? html`<div class="error" role="alert">
                      ${this.saveError}
                      <sl-button size="small" @click=${this.scoped(this.save)}
                        >Retry</sl-button
                      >
                    </div>`
                  : nothing
              }
              ${
                this.readError
                  ? html`<div class="error" role="alert">
                      Could not load your earlier choices.
                      <sl-button size="small" @click=${this.scoped(this.read)}
                        >Retry</sl-button
                      >
                    </div>`
                  : nothing
              }
              <div class="actions">
                <button
                  class="look"
                  type="button"
                  @click=${this.scoped(this.lookAround)}
                >
                  Look around first
                </button>
                <button
                  class="look"
                  type="button"
                  data-testid="start-find-help"
                  @click=${this.scoped(this.searchHelp)}
                >
                  Search help
                </button>
              </div>
              ${
                this.ownerEmail &&
                this.outcomes?.landing === 'start' &&
                !this.outcomes.choices.length &&
                this.outcomes.can_edit
                  ? html`<p class="joining">
                      Joining an account that already exists? Its admin can
                      invite ${this.ownerEmail}.
                    </p>`
                  : nothing
              }
              <outcome-stop
                .choice=${this.stopping}
                .revision=${this.outcomes?.revision ?? ''}
                .account=${preparedConsoleFrame()?.accountName ?? ''}
                .handed=${this.stopping ? this.handedLost(this.stopping) : 0}
                ?open=${!!this.stopping}
                @outcome-stopped=${(e: CustomEvent<ConsoleOutcomes>) =>
                  this.stopped(e.detail)}
                @outcome-stop-close=${this.closeStop}
                @outcome-stop-stale=${this.scoped(() => void this.read())}
              ></outcome-stop>`
      }
      ${this.allChosen ? nothing : this.renderAsk()}
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'start-view': StartView;
  }
}
