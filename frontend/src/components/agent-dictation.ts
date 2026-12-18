/**
 * Dictate a request: speech becomes an editable draft, never a send.
 *
 * The first step explains that the browser may send audio to its own
 * provider, before the browser asks for the microphone. Recognition starts
 * only on Start dictation; waiting for the permission is shown as such and
 * becomes Listening when audio starts. Stop keeps the last final words.
 * Every failure says what to do: try again, type, or (when the host allows
 * it) record once for the account's own speech model, which happens only
 * after the person chose it and pressed Stop. Cancel, closing, leaving or a
 * change of account aborts, releases the microphone and ignores late
 * results. Only the reviewed words reach the calling field.
 */
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';

import { transcribeAudio } from '../api';
import { currentConsoleSession } from '../console-session';
import { consolePanelMotion } from '../console-transition';
import {
  AudioRecording,
  FAILURE_COPY,
  SpeechCapture,
  audioRecordingAvailable,
  mediaFailure,
  recordingFilename,
  serverFailureMessage,
  serverTranscriptionAllowed,
  speechRecognition,
  startupMessage,
  watchPageLeave,
  type CaptureSnapshot,
  type SpeechFailure,
} from '../utils/speech-capture';

export { speechRecognition } from '../utils/speech-capture';
export type { SpeechRecognitionLike } from '../utils/speech-capture';

export type DictationStep =
  | 'explain'
  | 'starting'
  | 'listening'
  | 'stopping'
  | 'review'
  | 'failed'
  | 'server-explain'
  | 'record-starting'
  | 'recording'
  | 'record-stopping'
  | 'transcribing'
  | 'unavailable';

export const UNAVAILABLE = 'Microphone unavailable. Type instead.';

@customElement('agent-dictation')
export class AgentDictation extends LitElement {
  /** Account and identity; a change stops listening and drops the words. */
  @property() scope = '';
  /**
   * The host allows the opt-in server path: the person may record once for
   * the account's speech model after the browser path fails or is missing.
   */
  @property({ type: Boolean }) serverTranscription = false;

  @state() step: DictationStep = 'explain';
  @state() transcript = '';
  @state() private interim = '';
  @state() private permission: PermissionState | null = null;
  @state() private failure: SpeechFailure | null = null;
  @state() private serverError = '';
  @state() private seconds = 0;

  @query('dialog') private dialog?: HTMLDialogElement;

  private readonly capture = new SpeechCapture({
    onChange: (snapshot) => this.onCapture(snapshot),
  });
  private readonly recording = new AudioRecording();
  private generation = 0;
  private outcome = false;
  private interrupted = false;
  private releaseLeave?: () => void;
  private releaseScope?: () => void;
  private clock: number | null = null;
  private resolve: ((text: string | null) => void) | null = null;

  static styles = [
    consolePanelMotion,
    css`
      dialog {
        box-sizing: border-box;
        width: min(440px, 100vw);
        max-width: 100vw;
        padding: 0;
        border: 1px solid var(--console-hairline);
        border-radius: var(--console-card-radius);
        background: var(--console-surface-raised);
        color: inherit;
        font-size: var(--console-text-body);
        box-shadow: var(--console-raised-shadow);
      }
      dialog[open] {
        display: flex;
        flex-direction: column;
      }
      @media (max-width: 767px) {
        dialog {
          inset: 0 0 0 auto;
          height: 100dvh;
          max-height: 100dvh;
          margin: 0;
          border-radius: 0;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base) {
          align-items: center;
          min-width: 44px;
          min-height: 44px;
        }
      }
      header,
      footer {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 12px 16px;
      }
      header {
        justify-content: space-between;
        border-bottom: 1px solid var(--console-hairline);
      }
      header h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
      }
      footer {
        justify-content: flex-end;
        padding-bottom: max(12px, env(safe-area-inset-bottom, 0px));
        border-top: 1px solid var(--console-hairline);
      }
      .body {
        flex: 1;
        overflow-y: auto;
        padding: 16px;
        min-height: 160px;
      }
      p {
        margin: 0 0 8px;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      textarea {
        box-sizing: border-box;
        width: 100%;
        min-height: 120px;
        font: inherit;
        color: inherit;
        background: var(--console-page);
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        padding: 8px;
      }
      .row {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        margin-top: 8px;
      }
      .live {
        min-height: 3em;
        margin: 8px 0 0;
        overflow-wrap: anywhere;
      }
      .interim {
        color: var(--console-meta-color);
      }
      .dot {
        display: inline-block;
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: var(--sl-color-danger-600);
        vertical-align: middle;
      }
    `,
  ];

  /** Whether this browser can recognize speech at all. */
  static get supported(): boolean {
    return speechRecognition() !== null;
  }

  /** Whether the server path could record here. */
  static get canRecord(): boolean {
    return audioRecordingAvailable();
  }

  private get serverOffered(): boolean {
    return (
      this.serverTranscription &&
      serverTranscriptionAllowed() &&
      audioRecordingAvailable()
    );
  }

  /**
   * Show the dialog. Resolves with the reviewed words, or null when the
   * person cancels or types instead.
   */
  open(mode: 'request' | 'outcome' = 'request'): Promise<string | null> {
    this.finish(null);
    this.reset();
    this.outcome = mode === 'outcome';
    if (this.outcome) {
      // Start already tried browser dictation or has no recognizer.
      if (!this.serverOffered) return Promise.resolve(null);
      this.step = 'server-explain';
    } else if (!AgentDictation.supported) {
      this.failure = 'unsupported';
      this.step = 'failed';
    } else this.step = 'explain';
    void this.updateComplete.then(() => {
      if (this.resolve && this.isConnected && !this.dialog?.open)
        this.dialog?.showModal();
    });
    this.releaseLeave = watchPageLeave(() => this.leave());
    this.releaseScope = currentConsoleSession()?.cache.onDispose(() =>
      this.cancel()
    );
    return new Promise((resolve) => (this.resolve = resolve));
  }

  updated(changed: Map<string, unknown>): void {
    if (
      (changed.has('scope') && changed.get('scope') !== undefined) ||
      (changed.get('serverTranscription') === true && !this.serverTranscription)
    ) {
      this.cancel();
      return;
    }
    // Keep keyboard focus in the dialog when a step replaces its button.
    // Leave Close, Cancel and any other surviving focus alone.
    if (changed.has('step') && this.dialog?.open)
      void this.updateComplete.then(() => {
        if (!this.dialog?.open || this.shadowRoot?.activeElement) return;
        const next =
          this.dialog.querySelector<HTMLElement>(
            'textarea, footer sl-button[variant="primary"]:not([disabled])'
          ) ??
          this.dialog.querySelector<HTMLElement>(
            '[data-testid="dictation-type"]'
          );
        next?.focus();
      });
  }

  disconnectedCallback(): void {
    this.cancel();
    super.disconnectedCallback();
  }

  private reset(): void {
    this.generation++;
    this.capture.abort();
    this.recording.cancel();
    this.stopClock();
    this.interrupted = false;
    this.transcript = this.interim = this.serverError = '';
    this.failure = null;
  }

  private onCapture(snapshot: CaptureSnapshot): void {
    this.permission = snapshot.permission;
    this.interim = snapshot.interim;
    switch (snapshot.phase) {
      case 'starting':
      case 'listening':
      case 'stopping':
        this.transcript = snapshot.final;
        this.step = snapshot.phase;
        break;
      case 'done':
        this.transcript = snapshot.final;
        this.step = 'review';
        break;
      case 'failed':
        this.transcript = '';
        this.failure = snapshot.failure;
        this.step = 'failed';
        break;
      default:
        break;
    }
  }

  private start(): void {
    this.interrupted = false;
    this.failure = null;
    this.capture.start();
  }

  /** Stop listening; the last final words still arrive, then review. */
  stop(): void {
    this.capture.stop();
  }

  /**
   * The page was hidden or left: keep what was heard, drop a recording or a
   * pending microphone request. A recording the person already sent with
   * Stop keeps transcribing; its words wait for review.
   */
  private leave(): void {
    // Unlike Stop, leaving revokes the attempt immediately, even while
    // permission or the final recognition results are pending.
    if (this.capture.interrupt() && this.step !== 'review') {
      this.interrupted = true;
      this.step = 'explain';
    }
    if (
      this.step === 'recording' ||
      this.step === 'record-starting' ||
      this.step === 'record-stopping'
    ) {
      this.generation++;
      this.recording.cancel();
      this.stopClock();
      this.serverError =
        'Recording stopped when you left the page. Nothing was sent.';
      this.step = 'server-explain';
    }
  }

  /** Discard everything and close; late callbacks are ignored. */
  cancel(): void {
    this.reset();
    this.finish(null);
  }

  private async record(): Promise<void> {
    if (this.step !== 'server-explain' || !this.resolve) return;
    if (!this.serverOffered) return this.cancel();
    const generation = ++this.generation;
    this.serverError = '';
    this.step = 'record-starting';
    this.recording.onDeviceLost = () => {
      if (generation !== this.generation) return;
      this.generation++;
      this.recording.cancel();
      this.stopClock();
      this.serverError = `${FAILURE_COPY.device.message} Nothing was sent.`;
      this.step = 'server-explain';
    };
    try {
      await this.recording.start();
    } catch (error) {
      if (generation !== this.generation) return;
      this.step = 'server-explain';
      this.serverError = FAILURE_COPY[mediaFailure(error)].message;
      return;
    }
    if (generation !== this.generation) return;
    this.step = 'recording';
    this.seconds = 0;
    this.clock = window.setInterval(() => this.seconds++, 1000);
  }

  private async stopRecording(): Promise<void> {
    if (this.step !== 'recording') return;
    const generation = this.generation;
    this.stopClock();
    this.step = 'record-stopping';
    const audio = await this.recording.stop();
    if (generation !== this.generation) return;
    if (!this.serverOffered) return this.cancel();
    if (!audio) {
      this.serverError = 'Nothing was recorded. Try again, or type instead.';
      this.step = 'server-explain';
      return;
    }
    this.step = 'transcribing';
    try {
      const { text } = await transcribeAudio(audio, {
        filename: recordingFilename(audio, 'dictation'),
      });
      if (generation !== this.generation) return;
      const words = (text ?? '').trim();
      if (!words) {
        this.serverError = 'No speech was heard in the recording.';
        this.step = 'server-explain';
        return;
      }
      this.transcript = words;
      this.step = 'review';
    } catch (error) {
      if (generation !== this.generation) return;
      this.serverError = serverFailureMessage(error);
      this.step = 'server-explain';
    }
  }

  private stopClock(): void {
    if (this.clock !== null) window.clearInterval(this.clock);
    this.clock = null;
  }

  private use(): void {
    const words = this.transcript.trim();
    this.finish(words || null);
  }

  private finish(text: string | null): void {
    this.releaseLeave?.();
    this.releaseScope?.();
    this.releaseLeave = this.releaseScope = undefined;
    if (this.dialog?.open) this.dialog.close();
    const resolve = this.resolve;
    this.resolve = null;
    resolve?.(text);
  }

  private typeInstead(): unknown {
    return html`<sl-button
      size="small"
      data-testid="dictation-type"
      @click=${() => this.cancel()}
      >Type instead</sl-button
    >`;
  }

  private body(): unknown {
    const live = `${this.transcript} ${this.interim}`.trim();
    switch (this.step) {
      case 'failed': {
        const copy = FAILURE_COPY[this.failure ?? 'failed'];
        return html`<p role="alert">${copy.message}</p>
          <p class="meta">Your draft is unchanged.</p>
          ${
            this.serverOffered && this.failure !== 'denied'
              ? html`<p class="meta">
                  If this account has a speech model, you can record once for
                  transcription.
                </p>`
              : nothing
          }
          <div class="row">
            ${
              this.serverOffered && this.failure !== 'denied'
                ? html`<sl-button
                    size="small"
                    data-testid="dictation-server"
                    @click=${() => {
                      this.serverError = '';
                      this.step = 'server-explain';
                    }}
                    >Record for Preloop to transcribe</sl-button
                  >`
                : nothing
            }
            ${this.typeInstead()}
          </div>`;
      }
      case 'starting':
        return html`<p role="status" aria-live="polite">
            ${startupMessage(this.permission)}
          </p>
          ${this.typeInstead()}`;
      case 'listening':
        return html`<p role="status" aria-live="polite">
            <span class="dot" aria-hidden="true"></span> Listening. Speak, then
            press Stop when you are done.
          </p>
          <p class="live" data-testid="dictation-live" aria-live="polite">
            ${this.transcript}${
              this.interim
                ? html` <span class="interim">${this.interim}</span>`
                : nothing
            }${live ? nothing : '…'}
          </p>`;
      case 'stopping':
        return html`<p role="status" aria-live="polite">
            Finishing the last words…
          </p>
          <p class="live" data-testid="dictation-live">${live || '…'}</p>`;
      case 'review':
        return html`<label
            >Review and edit your words
            <textarea
              data-testid="dictation-transcript"
              .value=${this.transcript}
              @input=${(e: Event) =>
                (this.transcript = (e.target as HTMLTextAreaElement).value)}
            ></textarea>
          </label>
          <p class="meta">
            ${
              this.outcome
                ? 'Use these words to add them to your draft. Review it in chat before sending.'
                : 'Nothing reaches the agent until you press Send.'
            }
          </p>`;
      case 'server-explain':
        return html`<p><b>Record for Preloop to transcribe</b></p>
          <p>
            Record in this browser. When you choose Stop and transcribe, Preloop
            receives the recording once and uses the account's speech model if
            available. Its provider processes the audio.
          </p>
          <p class="meta">
            Transcription may incur charges.
            ${
              this.outcome
                ? 'Review the words before adding them to your draft.'
                : 'You can edit the words here and nothing reaches the agent until you press Send.'
            }
          </p>
          ${
            this.serverError
              ? html`<p role="alert">${this.serverError}</p>`
              : nothing
          }
          ${this.typeInstead()}`;
      case 'record-starting':
        return html`<p role="status">
          Allow the microphone when the browser asks. Recording starts after
          that.
        </p>`;
      case 'record-stopping':
        return html`<p role="status">Finishing the recording…</p>`;
      case 'recording':
        return html`<p role="status" aria-live="polite">
            <span class="dot" aria-hidden="true"></span> Recording
            ${this.clockLabel()}. Press Stop when you are done.
          </p>
          <p class="meta">Nothing is sent until you press Stop.</p>`;
      case 'transcribing':
        return html`<p role="status" aria-live="polite">
          Transcribing the recording…
        </p>`;
      default:
        return html`${this.interrupted ? html`<p role="status">Dictation stopped when you left the page.</p>` : nothing}
          <p><b>Before you speak</b></p>
          <p>
            Your browser turns your speech into text. Depending on the browser,
            it may send the audio to its own speech service to do that.
          </p>
          <p class="meta">
            Review and edit the words here. Nothing goes to the Preloop agent
            until you press Send.
          </p>
          ${this.typeInstead()}`;
    }
  }

  private clockLabel(): string {
    const m = Math.floor(this.seconds / 60);
    const s = String(this.seconds % 60).padStart(2, '0');
    return `${m}:${s}`;
  }

  private primary(): unknown {
    switch (this.step) {
      case 'explain':
        return html`<sl-button
          variant="primary"
          data-testid="dictation-start"
          @click=${() => this.start()}
          >Start dictation</sl-button
        >`;
      case 'failed':
        return FAILURE_COPY[this.failure ?? 'failed'].retry &&
          AgentDictation.supported
          ? html`<sl-button
              variant="primary"
              data-testid="dictation-retry"
              @click=${() => this.start()}
              >Try again</sl-button
            >`
          : nothing;
      case 'starting':
      case 'listening':
        return html`<sl-button
          variant="primary"
          data-testid="dictation-stop"
          @click=${() => this.stop()}
          >Stop</sl-button
        >`;
      case 'stopping':
        return html`<sl-button variant="primary" disabled loading
          >Stop</sl-button
        >`;
      case 'review':
        return html`<sl-button
          variant="primary"
          data-testid="dictation-use"
          ?disabled=${!this.transcript.trim()}
          @click=${() => this.use()}
          >Use these words</sl-button
        >`;
      case 'server-explain':
        return html`<sl-button
          variant="primary"
          data-testid="dictation-record"
          @click=${() => void this.record()}
          >Start recording</sl-button
        >`;
      case 'recording':
        return html`<sl-button
          variant="primary"
          data-testid="dictation-record-stop"
          @click=${() => void this.stopRecording()}
          >Stop and transcribe</sl-button
        >`;
      case 'transcribing':
        return html`<sl-button variant="primary" disabled loading
          >Transcribing</sl-button
        >`;
      default:
        return nothing;
    }
  }

  render() {
    return html`<dialog
      data-console-panel
      aria-labelledby="dictation-title"
      @cancel=${(e: Event) => {
        e.preventDefault();
        this.cancel();
      }}
    >
      <header>
        <h2 id="dictation-title">
          ${this.outcome ? 'Dictate a question' : 'Dictate a request'}
        </h2>
        <sl-button size="small" aria-label="Close" @click=${() => this.cancel()}
          >×</sl-button
        >
      </header>
      <div class="body">${this.body()}</div>
      <footer>
        <sl-button @click=${() => this.cancel()}>Cancel</sl-button>
        ${this.primary()}
      </footer>
    </dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-dictation': AgentDictation;
  }
}
