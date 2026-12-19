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
  type ConsoleOutcomes,
  type OutcomeChoice,
} from '../../console-plan-api';
import {
  getConsolePreferences,
  isNewConsole,
  loadNavigation,
} from '../../utils/console-preferences';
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
import { enterConsolePage } from '../../console-transition';
import { Router } from '../../router';
import { findWords } from '../../components/agent-ask';
import { DOCS_SITE } from '../../console-docs-search';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import { OUTCOME_CARDS } from '../../utils/plan-catalogue';

/** Where Continue goes: the team plan for the team card or several choices. */
export function continueTarget(choices: OutcomeChoice[]): string {
  return choices.length > 1 || choices.includes('team')
    ? '/console/plan'
    : '/console';
}

/** A completed check belongs only to the reader and cache the shell accepted. */
function startReader(
  cache: ConsoleReadCache,
  login: string | null
): UserProfile | null {
  const session = currentConsoleSession();
  const profile = currentUserProfile();
  const preferences = getConsolePreferences();
  return session?.enabled &&
    isNewConsole() &&
    session.cache === cache &&
    preferences.scope &&
    cache.scope.scope ===
      preferences.scope + (preferences.impersonating ? ':as' : '') &&
    login === getConsoleReaderIdentity() &&
    hasCurrentConsoleLogin() &&
    hasConsoleIdentity(profile) &&
    matchesConsoleReader(profile) &&
    session.permissions === profile.permissions
    ? profile
    : null;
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
      .card {
        display: block;
        width: 100%;
        text-align: left;
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid transparent;
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
        cursor: pointer;
        box-sizing: border-box;
      }
      .card:last-child {
        grid-column: 1 / -1;
      }
      .card:hover {
        background: var(--console-hover-tint);
      }
      .card[aria-pressed='true'] {
        border-color: var(--sl-color-primary-600);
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
      .error {
        margin-top: var(--sl-spacing-medium);
        color: var(--sl-color-danger-600);
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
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
        header {
          flex-direction: column;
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
    this.clearPlan();
    for (const release of this.cleanup.splice(0)) release();
  }

  private clearPlan(): void {
    this.pending = undefined;
    this.ownerEmail = '';
    this.saveError = '';
    this.outcomes = undefined;
    this.reloadStart = undefined;
    this.selected = new Set();
    this.saving = false;
    this.readError = false;
  }

  private watch(cache: ConsoleReadCache): void {
    const login = getConsoleReaderIdentity();
    const reader = startReader(cache, login);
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
        if (!next || !startReader(next, login)) return;
        // A different grant list may get a new plan, never the old picks.
        const { scope } = cache;
        if (
          !sameScope(scope, {
            ...next.scope,
            accessRevision: scope.accessRevision,
          })
        )
          return;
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
    const reader = startReader(cache, login);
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
    const current = startReader(cache, login);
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
    if (outcomes.can_edit) {
      this.selected = new Set(draft.filter((choice) => !this.chosen(choice)));
      if (outcomes.landing === 'start' && reader.is_account_owner)
        this.ownerEmail = reader.email;
    }
    this.scopeLost = false;
  }

  protected firstUpdated(): void {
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
      const all = saved.choices.map((c) => c.choice);
      Router.go(continueTarget(all));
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

  private renderCard(card: (typeof OUTCOME_CARDS)[number]): unknown {
    const pressed = this.selected.has(card.choice);
    const running = this.chosen(card.choice);
    return html`<button
      class="card"
      type="button"
      aria-pressed=${pressed ? 'true' : 'false'}
      data-choice=${card.choice}
      @click=${this.scoped(() => this.toggle(card.choice))}
    >
      <div class="card-title">
        <sl-icon name=${card.icon} aria-hidden="true"></sl-icon>
        <span>${card.title}</span>
        ${running ? html`<span class="chip">Already chosen</span>` : nothing}
      </div>
      <div class="line">${card.line}</div>
      <div class="needs">${card.needs}</div>
      <div class="excludes">${card.excludes}</div>
    </button>`;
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
    return html`<div class="page">
      <header>
        <div>
          <h1 tabindex="-1">What should Preloop do first?</h1>
          <div class="state">Choose one or more. You can come back later.</div>
        </div>
        ${
          denied
            ? nothing
            : html`<sl-button
                variant="primary"
                ?disabled=${!this.selected.size}
                ?loading=${this.saving}
                @click=${this.scoped(this.save)}
                >Continue</sl-button
              >`
        }
      </header>
      ${
        this.ownerEmail &&
        this.outcomes?.landing === 'start' &&
        this.outcomes.can_edit
          ? html`<p style="overflow-wrap:anywhere">
              Waiting for an invitation? Ask your admin to invite
              <strong>${this.ownerEmail}</strong>
            </p>`
          : nothing
      }
      ${
        denied
          ? html`<div class="denied" role="status">
              Only an admin can change account setup.
              <a href="/console">Go to your Home</a>
            </div>`
          : html`<div class="cards" role="group" aria-label="Outcomes">
                ${OUTCOME_CARDS.map((card) => this.renderCard(card))}
              </div>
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
              </div>`
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'start-view': StartView;
  }
}
