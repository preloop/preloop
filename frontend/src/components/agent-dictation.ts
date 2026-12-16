/**
 * Dictate a request: speech becomes an editable draft, never a send.
 *
 * The first step explains that the browser may send audio to its own
 * provider, before the browser asks for the microphone. Recognition starts
 * only on Start dictation. Stop, Cancel, closing, leaving the window or a
 * change of account stop listening, and a late recognition callback after
 * that is ignored. Preloop receives only the reviewed words, marked as voice.
 */
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';

import { consolePanelMotion } from '../console-transition';

interface RecognitionResult {
  isFinal: boolean;
  0: { transcript: string };
}

export interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult:
    | ((event: {
        resultIndex: number;
        results: ArrayLike<RecognitionResult>;
      }) => void)
    | null;
  onerror: ((event: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

type Recognition = new () => SpeechRecognitionLike;

/** The browser's speech recognition, when it has one. */
export function speechRecognition(): Recognition | null {
  const scope = window as unknown as {
    SpeechRecognition?: Recognition;
    webkitSpeechRecognition?: Recognition;
  };
  return scope.SpeechRecognition ?? scope.webkitSpeechRecognition ?? null;
}

export type DictationStep = 'explain' | 'listening' | 'review' | 'unavailable';

export const UNAVAILABLE = 'Microphone unavailable. Type instead.';

@customElement('agent-dictation')
export class AgentDictation extends LitElement {
  /** Account and identity; a change stops listening and drops the words. */
  @property() scope = '';

  @state() step: DictationStep = 'explain';
  @state() transcript = '';
  @state() private interim = '';

  @query('dialog') private dialog?: HTMLDialogElement;

  private recognition: SpeechRecognitionLike | null = null;
  private generation = 0;
  private resolve: ((text: string | null) => void) | null = null;
  private readonly onBlur = (): void => this.stop();

  static styles = [
    consolePanelMotion,
    css`
      dialog {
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
    `,
  ];

  /** Whether this browser can recognize speech at all. */
  static get supported(): boolean {
    return speechRecognition() !== null;
  }

  /**
   * Show the dialog. Resolves with the reviewed words, or null when the
   * person cancels or types instead.
   */
  open(): Promise<string | null> {
    this.finish(null);
    this.step = AgentDictation.supported ? 'explain' : 'unavailable';
    this.transcript = this.interim = '';
    void this.updateComplete.then(() => this.dialog?.showModal());
    window.addEventListener('blur', this.onBlur);
    return new Promise((resolve) => (this.resolve = resolve));
  }

  updated(changed: Map<string, unknown>): void {
    if (changed.has('scope') && changed.get('scope') !== undefined)
      this.cancel();
  }

  disconnectedCallback(): void {
    this.cancel();
    super.disconnectedCallback();
  }

  private start(): void {
    const Recognition = speechRecognition();
    if (!Recognition) {
      this.step = 'unavailable';
      return;
    }
    const generation = ++this.generation;
    const recognition = new Recognition();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = navigator.language || 'en-US';
    recognition.onresult = (event) => {
      if (generation !== this.generation) return;
      let final = '';
      let interim = '';
      for (let i = 0; i < event.results.length; i++) {
        const result = event.results[i]!;
        const words = result[0]?.transcript?.trim() ?? '';
        if (!words) continue;
        if (result.isFinal) final = `${final} ${words}`.trim();
        else interim = `${interim} ${words}`.trim();
      }
      this.transcript = final;
      this.interim = interim;
    };
    recognition.onerror = (event) => {
      if (generation !== this.generation) return;
      // A refusal or failure never submits partial words.
      this.generation++;
      this.recognition = null;
      this.interim = '';
      this.step =
        event.error === 'not-allowed' ||
        event.error === 'service-not-allowed' ||
        event.error === 'audio-capture'
          ? 'unavailable'
          : this.transcript
            ? 'review'
            : 'unavailable';
    };
    recognition.onend = () => {
      if (generation !== this.generation) return;
      this.recognition = null;
      this.step = 'review';
    };
    this.recognition = recognition;
    this.step = 'listening';
    try {
      recognition.start();
    } catch {
      this.generation++;
      this.recognition = null;
      this.step = 'unavailable';
    }
  }

  /** Stop listening and put the words in the field for review. */
  stop(): void {
    if (!this.recognition) return;
    const recognition = this.recognition;
    this.generation++;
    this.recognition = null;
    try {
      recognition.stop();
    } catch {
      // Already stopped.
    }
    this.transcript = `${this.transcript} ${this.interim}`.trim();
    this.interim = '';
    this.step = 'review';
  }

  /** Discard everything and close; late callbacks are ignored. */
  cancel(): void {
    this.generation++;
    const recognition = this.recognition;
    this.recognition = null;
    try {
      recognition?.abort();
    } catch {
      // Already stopped.
    }
    this.finish(null);
  }

  private use(): void {
    const words = this.transcript.trim();
    this.finish(words || null);
  }

  private finish(text: string | null): void {
    window.removeEventListener('blur', this.onBlur);
    if (this.dialog?.open) this.dialog.close();
    const resolve = this.resolve;
    this.resolve = null;
    resolve?.(text);
  }

  private body(): unknown {
    switch (this.step) {
      case 'unavailable':
        return html`<p role="alert">${UNAVAILABLE}</p>
          <p class="meta">Your draft is unchanged.</p>`;
      case 'listening':
        return html`<p role="status" aria-live="polite">
            Listening. Press Stop when you are done.
          </p>
          <p class="meta" data-testid="dictation-live">
            ${`${this.transcript} ${this.interim}`.trim() || '…'}
          </p>`;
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
          <p class="meta">Nothing is sent until you press Send.</p>`;
      default:
        return html`<p><b>Before you speak</b></p>
          <p>Your browser may send audio to its provider for transcription.</p>
          <p class="meta">
            Review and edit the words here. Nothing goes to the Preloop agent
            until you press Send. Preloop stores no audio.
          </p>
          <sl-button size="small" @click=${() => this.cancel()}
            >Type instead</sl-button
          >`;
    }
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
      case 'listening':
        return html`<sl-button
          variant="primary"
          data-testid="dictation-stop"
          @click=${() => this.stop()}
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
        <h2 id="dictation-title">Dictate a request</h2>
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
