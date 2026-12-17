import { getUserProfile } from '../../api';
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
import { loadNavigation } from '../../utils/console-preferences';
import { pageTitle } from '../../utils/page-title';
import { currentConsoleSession } from '../../console-session';
import { enterConsolePage } from '../../console-transition';
import { Router } from '../../router';
import { findWords } from '../../components/agent-ask';
import { AgentDictation } from '../../components/agent-dictation';
import { DOCS_SITE } from '../../console-docs-search';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import {
  matchOutcomes,
  OUTCOME_CARDS,
  outcomeTitle,
} from '../../utils/plan-catalogue';
import {
  FAILURE_COPY,
  joinDraft,
  serverTranscriptionAllowed,
  SpeechCapture,
  speechRecognition,
  startupMessage,
  watchPageLeave,
  type CaptureSnapshot,
} from '../../utils/speech-capture';

/** Where Continue goes: the team plan for the team card or several choices. */
export function continueTarget(choices: OutcomeChoice[]): string {
  return choices.length > 1 || choices.includes('team')
    ? '/console/plan'
    : '/console';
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
  @state() private words = '';
  @state() private listening = false;
  @state() private voice: CaptureSnapshot | null = null;
  /** Dictation ended because the person left the page; shown on return. */
  @state() private leftDuringVoice = false;
  /** The typed words when dictation started; speech is added after them. */
  private draftBeforeVoice = '';
  private readonly capture = new SpeechCapture({
    onChange: (snapshot) => this.onVoice(snapshot),
  });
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
      .look {
        display: inline-block;
        margin-top: var(--sl-spacing-large);
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        cursor: pointer;
      }
      label {
        display: block;
        margin-top: var(--sl-spacing-large);
        font-weight: 600;
      }
      .say {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        margin-top: var(--sl-spacing-x-small);
      }
      .say input {
        flex: 1;
        min-width: 0;
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: 6px 10px;
        min-height: 34px;
        box-sizing: border-box;
      }
      .mic {
        background: none;
        border: 0;
        color: inherit;
        cursor: pointer;
        padding: 6px;
        font-size: 16px;
      }
      .mic[aria-pressed='true'] {
        color: var(--sl-color-primary-600);
      }
      .voice {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      }
      .voice .look {
        margin: 0;
      }
      .voice [role='alert'] {
        flex-basis: 100%;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .dictation {
          /* Leave room for the retry row without scrolling on expiry. */
          scroll-margin-block-end: var(--sl-spacing-x-large);
        }
        .mic,
        .voice .look {
          min-width: 44px;
          min-height: 44px;
        }
      }
      .hint {
        margin-top: 6px;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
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
        .card,
        .say input,
        .look {
          min-height: 44px;
        }
        .mic {
          min-width: 44px;
          min-height: 44px;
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
          this.ownerEmail = '';
          this.stopListening();
          this.words = '';
          this.outcomes = undefined;
          this.selected = new Set();
        })
      );
    // Hidden tab or page: end dictation, keep the words heard, no restart.
    this.cleanup.push(
      watchPageLeave(() => {
        if (this.listening && this.capture.interrupt())
          this.leftDuringVoice = true;
      })
    );
    void this.read();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.abort.abort();
    this.stopListening();
    for (const release of this.cleanup.splice(0)) release();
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
      if (!outcomes.can_edit) this.stopListening();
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

  private toggle(choice: OutcomeChoice): void {
    const next = new Set(this.selected);
    if (next.has(choice)) next.delete(choice);
    else next.add(choice);
    this.selected = next;
    this.saveError = '';
  }

  private async save(): Promise<void> {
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
        this.abort.signal
      );
      if (this.abort.signal.aborted) return;
      this.outcomes = saved;
      void loadNavigation().catch(() => undefined);
      announcePlanChange(currentConsoleSession()?.cache);
      const all = saved.choices.map((c) => c.choice);
      Router.go(continueTarget(all));
    } catch (error) {
      if (this.abort.signal.aborted) return;
      this.saveError =
        (error as { status?: number }).status === 403
          ? 'Only an admin can change account setup.'
          : 'Could not save your choices.';
    } finally {
      this.saving = false;
    }
  }

  private async lookAround(): Promise<void> {
    try {
      await dismissStart(this.abort.signal);
    } catch {
      // Opening Home never depends on recording the dismissal.
    }
    if (!this.abort.signal.aborted) Router.go('/console');
  }

  private onWords(value: string): void {
    if (this.voice?.phase === 'starting') this.stopListening();
    this.words = value;
  }

  private applyMatches(): void {
    const matches = matchOutcomes(this.words);
    if (!matches.length) return;
    this.selected = new Set([...this.selected, ...matches]);
  }

  /** Abort dictation: late words are ignored, the typed words stay. */
  private stopListening(): void {
    this.renderRoot.querySelector('agent-dictation')?.cancel();
    this.capture.abort();
    if (this.listening) this.words = this.draftBeforeVoice;
    this.draftBeforeVoice = '';
    this.listening = false;
    this.voice = null;
  }

  private onVoice(snapshot: CaptureSnapshot): void {
    this.voice = snapshot;
    this.listening =
      snapshot.phase === 'starting' ||
      snapshot.phase === 'listening' ||
      snapshot.phase === 'stopping';
    const spoken =
      snapshot.phase === 'failed'
        ? ''
        : joinDraft(snapshot.final, snapshot.interim);
    this.words = spoken
      ? joinDraft(this.draftBeforeVoice, spoken)
      : this.draftBeforeVoice;
  }

  private listen(): void {
    if (this.listening) {
      // Stop drains: the last final words still land in the field.
      this.capture.stop();
      return;
    }
    if (
      this.abort.signal.aborted ||
      !window.confirm(
        'Allow dictation? Your browser may send audio to its speech service. Review the transcript before continuing.'
      )
    )
      return;
    this.startCapture();
  }

  private startCapture(): void {
    if (this.abort.signal.aborted || this.listening || this.scopeLost) return;
    this.draftBeforeVoice = this.words;
    this.leftDuringVoice = false;
    this.capture.start();
    // Reveal the field and its feedback together on the initiating tap.
    // The shell's scrollport already excludes the tabs and safe area.
    void this.updateComplete.then(() => {
      if (!this.isConnected || !this.voice) return;
      this.renderRoot.querySelector('.dictation')?.scrollIntoView({
        block: 'nearest',
        behavior: 'instant',
      });
    });
  }

  private get offerRecording(): boolean {
    return Boolean(
      this.outcomes?.can_edit &&
      currentConsoleSession()?.enabled &&
      !this.listening &&
      this.voice?.failure !== 'denied' &&
      (!speechRecognition() || this.voice?.phase === 'failed') &&
      serverTranscriptionAllowed() &&
      AgentDictation.canRecord
    );
  }

  private async recordOutcome(): Promise<void> {
    if (!this.offerRecording || this.abort.signal.aborted) return;
    const dialog = this.renderRoot.querySelector('agent-dictation');
    const words = await dialog?.open('outcome');
    if (
      !words ||
      !dialog?.isConnected ||
      !this.offerRecording ||
      this.abort.signal.aborted
    )
      return;
    this.words = joinDraft(this.words, words);
    this.voice = null;
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLInputElement>('#say')?.focus();
  }

  private renderVoice(): unknown {
    const voice = this.voice;
    if (!voice || voice.phase === 'failed') {
      const offer = this.offerRecording;
      if (!voice && !offer) return nothing;
      const copy = voice?.failure ? FAILURE_COPY[voice.failure] : null;
      return html`<div class="hint voice" data-testid="say-voice">
        ${copy ? html`<span role="alert">${copy.message}</span>` : nothing}
        ${
          copy?.retry && speechRecognition()
            ? html`<button
                class="look"
                type="button"
                data-testid="say-retry"
                @click=${() => {
                  this.startCapture();
                  this.renderRoot
                    .querySelector<HTMLButtonElement>('.mic')
                    ?.focus({ preventScroll: true });
                }}
              >
                Try again
              </button>`
            : nothing
        }
        ${
          offer
            ? html`<button
                  type="button"
                  class="look"
                  data-testid="say-server"
                  aria-haspopup="dialog"
                  @click=${this.recordOutcome}
                >
                  Record for Preloop to transcribe
                </button>
                <agent-dictation
                  .serverTranscription=${offer}
                ></agent-dictation>`
            : nothing
        }
      </div>`;
    }
    if (voice.phase === 'idle')
      return this.leftDuringVoice
        ? html`<div
            class="hint voice"
            role="status"
            aria-live="polite"
            data-testid="say-voice"
          >
            Dictation stopped when you left the page before any words were
            heard. Press the microphone to dictate again.
          </div>`
        : nothing;
    const line =
      voice.phase === 'starting'
        ? startupMessage(voice.permission)
        : voice.phase === 'listening'
          ? 'Listening. Speak, then press the microphone again to stop.'
          : voice.phase === 'stopping'
            ? 'Finishing the last words…'
            : this.leftDuringVoice
              ? 'Dictation stopped when you left the page. Review the words, or press the microphone to dictate again.'
              : 'Review the words, edit them if needed, then select an outcome.';
    return html`<div
      class="hint voice"
      role="status"
      aria-live="polite"
      data-testid="say-voice"
    >
      ${line}
    </div>`;
  }

  /**
   * The same Find as everywhere else: local docs matches and, when the
   * Preloop agent is available, Ask with these words as a new draft.
   */
  private searchHelp = (): void => {
    if (!findWords(this.words.trim()))
      window.open(DOCS_SITE, '_blank', 'noopener,noreferrer');
  };

  private renderCard(card: (typeof OUTCOME_CARDS)[number]): unknown {
    const pressed = this.selected.has(card.choice);
    const running = this.chosen(card.choice);
    return html`<button
      class="card"
      type="button"
      aria-pressed=${pressed ? 'true' : 'false'}
      data-choice=${card.choice}
      @click=${() => this.toggle(card.choice)}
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

  private renderSay(): unknown {
    const matches = matchOutcomes(this.words);
    const canSpeak = Boolean(speechRecognition());
    const live = this.voice?.phase === 'listening';
    let hint: unknown =
      'Your browser matches words to the five outcomes without a model.';
    if (this.words.trim() && !matches.length)
      hint = 'No matching outcome. Choose a card.';
    else if (matches.length)
      hint = html`Matches ${matches.map(outcomeTitle).join(', ')}.
        <button class="look" style="margin:0" @click=${this.applyMatches}>
          Select ${matches.length === 1 ? 'it' : 'them'}
        </button>
        then Continue.`;
    return html`<label for="say">Or say what you want</label>
      <div class="say">
        <input
          id="say"
          type="text"
          maxlength="500"
          placeholder="Hold refunds over £100"
          .value=${this.words}
          ?readonly=${this.listening && this.voice?.phase !== 'starting'}
          @input=${(e: Event) =>
            this.onWords((e.target as HTMLInputElement).value)}
          @keydown=${(e: KeyboardEvent) => {
            if (e.key === 'Enter') this.applyMatches();
          }}
        />
        ${
          canSpeak
            ? html`<button
                class="mic"
                type="button"
                aria-label=${this.listening ? 'Stop dictation' : 'Dictate'}
                aria-pressed=${live ? 'true' : 'false'}
                @click=${this.listen}
              >
                <sl-icon
                  name=${this.voice?.phase === 'starting' ? 'stop-fill' : 'mic'}
                  aria-hidden="true"
                ></sl-icon>
              </button>`
            : nothing
        }
      </div>
      ${this.renderVoice()}
      <div class="hint" role="status">${hint}</div>
      <div class="hint">
        Not sure how?
        <button
          class="look"
          style="margin:0"
          type="button"
          data-testid="start-find-help"
          @click=${this.searchHelp}
        >
          ${this.words.trim() ? 'Search help or ask about this' : 'Search help or ask'}
        </button>
      </div>`;
  }

  render() {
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
                @click=${this.save}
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
                      <sl-button size="small" @click=${this.save}
                        >Retry</sl-button
                      >
                    </div>`
                  : nothing
              }
              ${
                this.readError
                  ? html`<div class="error" role="alert">
                      Could not load your earlier choices.
                      <sl-button size="small" @click=${this.read}
                        >Retry</sl-button
                      >
                    </div>`
                  : nothing
              }
              <button class="look" type="button" @click=${this.lookAround}>
                Look around first
              </button>
              <div class="dictation">${this.renderSay()}</div>`
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'start-view': StartView;
  }
}
