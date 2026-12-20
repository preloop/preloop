/**
 * The keyboard half of the talk window: one input bar that turns typing (or
 * dictation) into an audited Agent Control turn for a runtime session.
 *
 * The plumbing moved here from `agent-talk-composer`'s dialog when the founder
 * retired that dialog in favour of the talk window (wave 5). The semantics are
 * unchanged and deliberate:
 *
 * - **Takeover is implicit, release is explicit.** A session driven by a local
 *   TUI ignores injected turns, so Send takes the session over first when the
 *   control mode is `local`, then sends the command. Nothing releases the
 *   session automatically: an operator who typed one instruction usually means
 *   to type a second one, and handing the session back under them would drop
 *   the next message. Release is a button, next to Interrupt.
 * - **The turn is a user turn**, not a system prompt: the server records it as
 *   an operator message on the session and the runtime injects it into the
 *   agent's normal conversation.
 * - **A follow-up is always a prompt** (docs/remote-control-api.md §2). It
 *   goes to `/control/prompts`, which starts it now or queues it until the
 *   running turn ends or the agent reconnects. It is never turned into a
 *   note. The composer shows the queue, with cancel, and why an offline
 *   agent is offline.
 * - **Stop is always there** while a session is open; it is enabled while a
 *   turn runs and the agent can be interrupted.
 */
import { LitElement, css, html, nothing } from 'lit';
import type { PropertyValues } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';

import {
  cancelAgentControlQueued,
  ControlRequestError,
  getControlReceipt,
  getAgentControlQueue,
  getRuntimeSessionControl,
  getAgentControlCommandStatus,
  getTalkStartOptions,
  sendAgentControlCommand,
  sendAgentControlPrompt,
  sendAgentControlRelease,
  sendAgentControlSetting,
  sendAgentControlTakeover,
  sendAgentControlVoiceTranscript,
  transcribeAudio,
  uploadAgentControlAttachment,
} from '../api';
import {
  AudioRecording,
  FAILURE_COPY,
  joinDraft,
  SpeechCapture,
  audioRecordingAvailable,
  browserSpeechConsent,
  recordingFilename,
  serverFailureMessage,
  serverTranscriptionAllowed,
  watchPageLeave,
  mediaFailure,
  speechRecognition,
  startupMessage,
  type CaptureSnapshot,
} from '../utils/speech-capture';
import type {
  AgentControlAttachment,
  QueuedPrompt,
  RuntimeSessionControl,
  TalkStartOptions,
} from '../api';
import type { AgentControlReceipt, ManagedAgentSummary } from '../types';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';

import {
  getAgentControlInstallHint,
  getAgentControlSessionMode,
  getAgentControlState,
  noteReadPointLabel,
} from '../utils/agent-control';
import {
  attachmentAccept,
  attachmentRejection,
  controlOptions,
  offlineReasonText,
  queuedLabel,
} from '../utils/talk-control';
import type { PendingTalkMessage } from './session-chat-view';
import { newRequestId } from '../utils/talk-control';
import './talk-command-menu';
import './talk-start-picker';
import { TALK_COMMANDS, matchCommands } from './talk-command-menu';
import type { TalkCommand, TalkCommandName } from './talk-command-menu';

interface LiveAttempt {
  agentId: string;
  sessionId: string;
  requestId: string;
  consentId: string;
  claimId?: string;
  claimCommand?: string;
  takeover?: string;
  commandId?: string;
  text: string;
  attachments: AgentControlAttachment[];
  voice?: Record<string, unknown>;
  state:
    AgentControlReceipt['state'] | 'unknown' | 'retry' | 'claiming' | 'sending';
}

/** Emitted whenever the pending list changes, so the thread can render it. */
export const TALK_PENDING_CHANGED_EVENT = 'talk-pending-changed';

/** Emitted after a turn is accepted by the server, so the page can reload. */
export const TALK_MESSAGE_SENT_EVENT = 'talk-message-sent';

/** Asked by the ended-session guard: open this live session instead. */
export const TALK_SWITCH_SESSION_EVENT = 'talk-switch-session';

/** Asked by the ended-session guard: start a new session instead. */
export const TALK_NEW_SESSION_EVENT = 'talk-new-session';

/** Asked by `/resume`: open the session picker. */
export const TALK_OPEN_PICKER_EVENT = 'talk-open-session-picker';

/** How many prompts Up can recall per session. */
export const TALK_HISTORY_LIMIT = 50;

const HISTORY_KEY_PREFIX = 'preloop-talk-history:';

/** The prompts typed into one session, oldest first (tab-scoped storage). */
function readHistory(sessionKey: string): string[] {
  try {
    const raw = window.sessionStorage.getItem(HISTORY_KEY_PREFIX + sessionKey);
    const parsed = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(parsed)
      ? parsed.filter((item): item is string => typeof item === 'string')
      : [];
  } catch {
    return [];
  }
}

function writeHistory(sessionKey: string, items: string[]): void {
  try {
    window.sessionStorage.setItem(
      HISTORY_KEY_PREFIX + sessionKey,
      JSON.stringify(items.slice(-TALK_HISTORY_LIMIT))
    );
  } catch {
    /* Storage full or blocked: history is a convenience. */
  }
}

/** How long a note may wait on an idle session before the bubble says so. */
export const NOTE_STALE_AFTER_MS = 10 * 60 * 1000;

/** Where an operator can go when the open session has ended. */
export interface TalkSessionAlternative {
  id: string;
  subject: string;
}

@customElement('talk-composer')
export class TalkComposer extends LitElement {
  @property({ attribute: false }) workingDirectory = '';
  @property({ attribute: false }) suggestedDirectory = '';
  @state() private startOptions: TalkStartOptions | null = null;
  private commandTimers = new Map<string, number>();
  private directoryLoadId = 0;

  private async loadDirectories(): Promise<void> {
    const agentId = this.agent?.id;
    if (!agentId) return;
    const loadId = ++this.directoryLoadId;
    try {
      const options = await getTalkStartOptions(agentId);
      if (this.agent?.id !== agentId || loadId !== this.directoryLoadId) return;
      this.controlError = null;
      this.startOptions = options;
      if (!this.workingDirectory && options.capabilities.start_directory)
        this.workingDirectory =
          this.suggestedDirectory ||
          options.recent_directories[0] ||
          options.default_directory ||
          '';
    } catch (error) {
      if (this.agent?.id !== agentId || loadId !== this.directoryLoadId) return;
      this.startOptions = null;
      this.controlError =
        error instanceof Error ? error.message : 'Could not load start options';
    }
  }

  private followCommand(
    pendingId: string,
    commandId: string,
    failures = 0
  ): void {
    const agentId = this.agent?.id;
    if (!agentId) return;
    const previous = this.commandTimers.get(commandId);
    if (previous !== undefined) window.clearTimeout(previous);
    this.commandTimers.set(
      commandId,
      window.setTimeout(async () => {
        this.commandTimers.delete(commandId);
        if (!this.isConnected || this.agent?.id !== agentId) return;
        try {
          const status = await getAgentControlCommandStatus(agentId, commandId);
          const pending = this.pending.find((item) => item.id === pendingId);
          if (!pending) return;
          if (status.prompt_delivery) {
            this.setPending(
              this.pending.map((item) =>
                item.id === pendingId
                  ? {
                      ...item,
                      deliveryMessage:
                        status.prompt_delivery === 'queued' && !status.terminal
                          ? 'Queued, runs when this step finishes'
                          : 'Sent',
                    }
                  : item
              )
            );
          }
          if (status.runtime_session_id && !pending.targetSessionId) {
            this.setPending(
              this.pending.map((item) =>
                item.id === pendingId
                  ? { ...item, targetSessionId: status.runtime_session_id }
                  : item
              )
            );
            this.dispatchEvent(
              new CustomEvent(TALK_MESSAGE_SENT_EVENT, {
                detail: {
                  response: {
                    command_id: commandId,
                    target_session_id: status.runtime_session_id,
                  },
                  pendingId,
                },
                bubbles: true,
                composed: true,
              })
            );
          }
          // A finished new-session command that never bound a session would
          // otherwise leave the composer stuck in "Starting".
          const unbound =
            pending.startNewSession &&
            !pending.targetSessionId &&
            !status.runtime_session_id;
          if (
            unbound &&
            pending.legacyStart &&
            status.terminal &&
            status.delivery_state === 'finished'
          ) {
            this.statusMessage =
              'Prompt completed. Select the session with /resume to continue.';
            this.setPending(
              this.pending.map((item) =>
                item.id === pendingId
                  ? {
                      ...item,
                      state: 'sent',
                      legacyStart: 'completed',
                      deliveryMessage: 'Prompt completed',
                    }
                  : item
              )
            );
            return;
          }
          if (
            status.terminal &&
            (status.delivery_state !== 'finished' || unbound)
          ) {
            this.controlError =
              status.last_error ||
              (unbound
                ? 'The session finished without reporting its id'
                : `Command ${status.delivery_state}`);
            this.setPending(
              this.pending.map((item) =>
                item.id === pendingId
                  ? {
                      ...item,
                      state: 'failed',
                      error:
                        status.delivery_state === 'finished'
                          ? status.last_error ||
                            'The session finished without reporting its id'
                          : status.last_error ||
                            `Command ${status.delivery_state}`,
                    }
                  : item
              )
            );
          }
          if (!status.terminal) this.followCommand(pendingId, commandId);
        } catch {
          if (failures < 4)
            this.followCommand(pendingId, commandId, failures + 1);
          else
            this.setPending(
              this.pending.map((item) =>
                item.id === pendingId
                  ? {
                      ...item,
                      state: 'failed',
                      error:
                        'Could not confirm delivery. Check the session before retrying.',
                    }
                  : item
              )
            );
        }
      }, 2000)
    );
  }

  /** Hosted conversations share the composer without Agent Control takeover. */
  @property({ attribute: false }) sendMessage:
    ((text: string, source?: 'typed' | 'voice') => Promise<void>) | null = null;
  /**
   * A hosted conversation's own dictation: explains who may process audio,
   * then resolves with reviewed words (or null). The words land in the field
   * and are sent as voice only when the person presses Send.
   */
  @property({ attribute: false }) dictate:
    (() => Promise<string | null>) | null = null;
  @property({ type: Boolean }) transportDisabled = false;
  @property({ type: String }) transportNotice = '';
  /**
   * Placeholder for a hosted conversation, written by the host per state.
   * With `sendMessage` set the Agent Control hint never applies: there is no
   * enrolled agent behind it, which is how "Unknown" used to reach the copy.
   */
  @property({ type: String }) transportPlaceholder = '';
  /** Who a hosted conversation talks to, for the input's label. */
  @property({ type: String }) transportLabel = '';

  @property({ attribute: false })
  agent: ManagedAgentSummary | null = null;

  /** The session this composer talks to; null starts a new one. */
  @property({ type: String })
  sessionId: string | null = null;

  @property({ type: String }) sessionSubject = '';

  @property({ type: String })
  sourceContext = 'talk-window';

  /** The open session has ended: sending is blocked until the operator picks. */
  @property({ type: Boolean })
  sessionEnded = false;

  /** The live session offered when the open one has ended, if any. */
  @property({ attribute: false })
  liveAlternative: TalkSessionAlternative | null = null;

  /** The open session is idle (no live turn), so a note waits for a prompt. */
  @property({ type: Boolean })
  sessionIdle = false;

  /** A turn is running in the open session: Stop is enabled. */
  @property({ type: Boolean })
  turnRunning = false;

  /**
   * Docked under a session case's transcript. The case header owns Stop and
   * Release, so the composer drops them from its control row and reports
   * each acknowledged claim, send and release as `talk-control-changed`.
   */
  @property({ type: Boolean, reflect: true })
  docked = false;

  /** Keep control and draft state mounted without sizing a hidden input. */
  @property({ attribute: false }) dockHidden = false;

  @property({ type: Boolean }) herdr = false;
  @property({ attribute: false }) sessionMode: string | null = null;
  @property({ type: Number }) queuedCount = 0;

  private get liveEnabled(): boolean {
    return (
      this.liveAllowed() &&
      !this.sessionLoadFailed &&
      !!this.sessionControl &&
      this.sessionControl.runtime_session_id === this.sessionId &&
      (!this.sessionControl.managed_agent_id ||
        this.sessionControl.managed_agent_id === this.agent?.id) &&
      (this.herdr
        ? this.sessionControl.herdr === true
        : getAgentControlState(this.agent).enabled)
    );
  }

  /** Prompts waiting for the running turn or for the agent to reconnect. */
  @state()
  private queue: QueuedPrompt[] = [];

  /** Files uploaded for the next prompt. */
  @state()
  private attachments: AgentControlAttachment[] = [];

  @state()
  private uploading = false;

  /** Object URLs of picked images, by attachment id, for the chip thumbnail. */
  private previews = new Map<string, string>();

  /** The model and mode last chosen in this window (the plugin confirms). */
  @state()
  private chosenModel = '';

  @state()
  private chosenMode = '';

  /** The open session failed to load: show no control buttons at all. */
  @property({ type: Boolean })
  sessionLoadFailed = false;

  /** The server's per-session answer: turn or note, and why. */
  @state()
  private sessionControl: RuntimeSessionControl | null = null;

  /** Reading the session's control mode failed. */
  @state()
  private sessionControlFailed = false;

  /** The server answered without a mode (an older backend): agent-level mode. */
  @state()
  private sessionControlLegacy = false;

  @state()
  private endedGuardVisible = false;

  @state()
  private message = '';

  @state()
  private sending = false;

  @state()
  private listening = false;

  @state()
  private recordingFallback = false;

  /** The person is being offered the opt-in server transcription. */
  @state()
  private voiceOffer = false;

  /** How browser transcription works, shown before the first capture. */
  @state()
  private voiceConsent = false;

  /**
   * Why dictation or recording stopped. Shown above the field, before any
   * offer it explains, so the two stay together on a phone.
   */
  @state()
  private voiceError: string | null = null;

  /** Waiting for the microphone permission of a chosen recording. */
  private recordingStarting = false;
  private releaseLeave: (() => void) | null = null;
  private releaseScope: (() => void) | null = null;

  @state()
  private transcribing = false;

  @state()
  private statusMessage: string | null = null;

  @state()
  private controlError: string | null = null;

  @state()
  private pending: PendingTalkMessage[] = [];

  @state()
  private commandCopied = false;

  /** Highlighted row of the `/` menu. */
  @state()
  private menuIndex = 0;

  /** Esc closed the `/` menu for the text as it is now. */
  @state()
  private menuDismissed = false;

  /** Position in this session's history while Up/Down recall; null = live. */
  private historyCursor: number | null = null;

  @query('input[type=file]')
  private fileInput?: HTMLInputElement;

  @query('sl-textarea')
  private textarea!: HTMLElement & { focus: () => void };

  private lastInputMode: 'text' | 'voice_transcript' = 'text';
  private recognitionStartedAt: number | null = null;
  /** The draft when dictation started; spoken words are added after it. */
  private voiceBase = '';
  private voiceGeneration = 0;
  private readonly startupRecovery = currentConsoleSession()?.enabled === true;
  private readonly capture = new SpeechCapture({
    monitorStartup: this.startupRecovery,
    onChange: (snapshot) => this.onVoice(snapshot),
    // Agent sessions keep speech on the device unless the person chooses
    // the server path below.
    configure: (recognition) => {
      const local = recognition as { processLocally?: boolean };
      local.processLocally = true;
      if (local.processLocally !== true)
        throw new Error('On-device recognition unavailable');
    },
  });
  private readonly recording = new AudioRecording();
  private copyResetTimer: number | null = null;
  private controlGeneration = 0;
  private controlRefreshTimer: number | null = null;
  private staleTimer: number | null = null;

  static styles = css`
    :host {
      display: block;
      border-top: 1px solid var(--console-hairline, var(--sl-color-neutral-200));
      background: var(--console-surface, var(--sl-color-neutral-0));
      /* The composer is the last thing above the home indicator on a phone. */
      padding: var(--sl-spacing-small) var(--sl-spacing-medium)
        calc(var(--sl-spacing-small) + env(safe-area-inset-bottom, 0px));
    }

    .control-row,
    .delivery-target {
      align-items: center;
      display: flex;
      flex-wrap: wrap;
      gap: var(--sl-spacing-x-small);
      margin-bottom: var(--sl-spacing-x-small);
    }

    .delivery-target {
      align-items: flex-start;
      flex-direction: column;
      overflow-wrap: anywhere;
    }

    .delivery-target span:last-child {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
      font-size: var(--console-text-meta, 13px);
    }

    .mode {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
      font-size: var(--console-text-meta, 13px);
    }

    .voice-offer {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      margin-bottom: 8px;
      font-size: var(--console-text-meta, 12px);
      color: var(--console-meta-color, inherit);
    }
    @media (max-width: 767px), (pointer: coarse) {
      .voice-offer sl-button::part(base),
      .mic::part(base) {
        align-items: center;
        min-width: 44px;
        min-height: 44px;
      }
    }
    .input-row {
      align-items: flex-end;
      display: flex;
      gap: var(--sl-spacing-x-small);
    }

    .input-row sl-textarea {
      flex: 1;
      min-width: 0;
    }

    sl-textarea::part(form-control) {
      margin: 0;
    }

    /*
     * The label says the same thing as the placeholder, and in a 520px window
     * that duplicate line eats a whole row of the thread. Keep the label in the
     * accessibility tree (Shoelace wires the label to the textarea) and take it
     * out of the picture.
     */
    sl-textarea::part(form-control-label) {
      clip: rect(0 0 0 0);
      clip-path: inset(50%);
      height: 1px;
      overflow: hidden;
      position: absolute;
      white-space: nowrap;
      width: 1px;
    }

    sl-textarea::part(textarea) {
      height: var(--composer-input-height, auto);
      max-height: 30vh;
      overflow-y: auto;
    }

    .helptext,
    .hint {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
      font-size: var(--console-text-meta, 13px);
      margin-top: var(--sl-spacing-2x-small);
    }

    .install-command {
      align-items: center;
      background: var(--console-page, var(--sl-color-neutral-50));
      border-radius: var(--sl-border-radius-medium);
      display: flex;
      font-family: var(--sl-font-mono);
      font-size: 12px;
      gap: var(--sl-spacing-x-small);
      margin-top: var(--sl-spacing-2x-small);
      overflow-x: auto;
      padding: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
    }

    .install-command code {
      white-space: nowrap;
    }

    a {
      color: var(--console-link-color, var(--sl-color-primary-600));
    }

    .directory-field {
      display: flex;
      gap: var(--sl-spacing-small);
      align-items: center;
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
    .directory-field input {
      min-width: 0;
      flex: 1;
      color: var(--sl-input-color);
      background: var(--sl-input-background-color);
      border: 1px solid var(--sl-input-border-color);
      border-radius: var(--sl-border-radius-small);
      padding: var(--sl-spacing-x-small);
    }

    .ended-guard {
      align-items: center;
      color: var(--console-meta-color, var(--sl-color-neutral-600));
      display: flex;
      flex-wrap: wrap;
      font-size: var(--console-text-meta, 13px);
      gap: var(--sl-spacing-x-small);
      margin-top: var(--sl-spacing-2x-small);
    }

    .control-row {
      align-items: center;
      display: flex;
      flex-wrap: wrap;
      gap: var(--sl-spacing-x-small);
      margin-bottom: var(--sl-spacing-x-small);
    }

    .control-row .mode {
      flex: 1;
      min-width: 8rem;
    }

    .control-row sl-select {
      width: 10rem;
    }

    .queue,
    .attachments {
      display: flex;
      flex-direction: column;
      gap: var(--sl-spacing-2x-small);
      margin-bottom: var(--sl-spacing-x-small);
      font-size: var(--console-text-meta, 13px);
    }

    .queue-item,
    .attachment {
      align-items: center;
      background: var(--console-page, var(--sl-color-neutral-50));
      border-radius: var(--sl-border-radius-medium);
      display: flex;
      gap: var(--sl-spacing-x-small);
      padding: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
    }

    .queue-item span,
    .attachment-thumb {
      max-width: 64px;
      max-height: 64px;
      border-radius: var(--sl-border-radius-small);
      object-fit: cover;
    }
    .attachment span {
      flex: 1;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .queue-badge {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
      flex: none !important;
    }

    input[type='file'] {
      display: none;
    }

    :host([docked]) {
      border-top: 0;
      padding: 0 0 env(safe-area-inset-bottom, 0px);
    }
    :host([docked]) .queue {
      max-height: 20vh;
      overflow-y: auto;
    }
    :host([docked]) .queue-item span {
      max-width: none;
      min-width: 0;
      white-space: nowrap;
      text-overflow: ellipsis;
      overflow: hidden;
    }
    :host([docked]) .queue-item span:not(.queue-badge) {
      flex: 1;
    }
    :host([docked]) sl-textarea::part(textarea) {
      min-height: var(--sl-input-height-medium);
      font-size: var(--sl-font-size-small);
    }
    /* Reflow the draft during layout. Keep two rows outside the dock. */
    @supports (field-sizing: content) {
      :host(:not([docked])) sl-textarea::part(textarea) {
        min-height: calc(2lh + 1em);
      }
      sl-textarea::part(textarea) {
        field-sizing: content;
        height: auto !important;
      }
      sl-textarea::part(textarea-adjuster) {
        display: none;
      }
    }
    .receipt {
      display: flex;
      align-items: center;
      justify-content: flex-start;
      gap: var(--sl-spacing-small);
      font-size: var(--console-text-meta, 13px);
      margin-block: var(--sl-spacing-x-small);
      color: var(--sl-color-neutral-800);
    }
    @media (max-width: 767px), (pointer: coarse) {
      :host([docked]) sl-textarea::part(textarea) {
        min-height: 44px;
      }
      :host([docked]) sl-button::part(base),
      :host([docked]) sl-icon-button::part(base) {
        min-height: 44px;
        min-width: 44px;
        align-items: center;
        justify-content: center;
      }
    }
    .control-row:empty {
      display: none;
    }
    .error {
      color: var(--sl-color-danger-700);
      font-size: var(--console-text-meta, 13px);
      margin-top: var(--sl-spacing-2x-small);
    }
  `;

  private readonly nativeSizing = CSS.supports('field-sizing: content');

  // On older browsers, defer measurement to the next frame. Changing the
  // observed height in the resize callback can trigger a resize loop.
  private sizeObserver?: ResizeObserver;
  private sizedWidth = -1;
  private sizeFrame: number | null = null;

  private scheduleTextareaSize(): void {
    if (this.dockHidden || this.sizeFrame !== null) return;
    this.sizeFrame = requestAnimationFrame(() => {
      this.sizeFrame = null;
      const host = this.textarea;
      const input = host?.shadowRoot?.querySelector('textarea');
      if (this.dockHidden || !host || !input) return;
      // Shoelace clears the inline height inside its own observer, so the
      // inline value is only used to measure; the size lives on the host.
      host.style.removeProperty('--composer-input-height');
      input.style.height = 'auto';
      const height = input.scrollHeight;
      input.style.height = '';
      host.style.setProperty('--composer-input-height', `${height}px`);
    });
  }

  private observeTextareaWidth(): void {
    const host = this.textarea;
    if (!host || this.sizeObserver) return;
    this.sizeObserver = new ResizeObserver((entries) => {
      const width = entries[entries.length - 1]?.contentRect.width ?? 0;
      if (width === this.sizedWidth) return;
      this.sizedWidth = width;
      this.scheduleTextareaSize();
    });
    this.sizeObserver.observe(host);
  }

  connectedCallback(): void {
    super.connectedCallback();
    // A blur is not leaving (permission prompts blur the window); a hidden
    // tab or page is. Capture ends then and never restarts by itself.
    this.releaseLeave = watchPageLeave(() => this.leaveVoice());
    // Another account, person or access revision: words meant for the old
    // scope go, the typed draft stays.
    this.releaseScope =
      this.liveScope?.onDispose(() => this.resetVoiceScope()) ?? null;
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.releaseLeave?.();
    this.releaseLeave = null;
    this.releaseScope?.();
    this.releaseScope = null;
    this.sizeObserver?.disconnect();
    this.sizeObserver = undefined;
    this.sizedWidth = -1;
    if (this.sizeFrame !== null) cancelAnimationFrame(this.sizeFrame);
    this.sizeFrame = null;
    if (this.docked) this.clearLive();
    this.cancelVoice();
    for (const timer of this.commandTimers.values()) window.clearTimeout(timer);
    this.commandTimers.clear();
    if (this.copyResetTimer !== null) window.clearTimeout(this.copyResetTimer);
    if (this.controlRefreshTimer !== null)
      window.clearTimeout(this.controlRefreshTimer);
    if (this.staleTimer !== null) window.clearInterval(this.staleTimer);
    this.dropPreviews();
  }

  /** Revoke chip thumbnails, all of them or the one of `attachmentId`. */
  private dropPreviews(attachmentId?: string): void {
    for (const [id, url] of this.previews) {
      if (attachmentId !== undefined && id !== attachmentId) continue;
      URL.revokeObjectURL(url);
      this.previews.delete(id);
    }
  }

  /** Ask the server how a line typed on this session is delivered. */
  private async loadSessionControl(): Promise<void> {
    const sessionId = this.sessionId;
    const generation = ++this.controlGeneration;
    if (!sessionId) {
      this.sessionControl = null;
      this.sessionControlFailed = false;
      return;
    }
    try {
      const control = await getRuntimeSessionControl(sessionId);
      if (generation !== this.controlGeneration) return;
      const known = control?.mode === 'command' || control?.mode === 'note';
      this.sessionControl = known ? control : null;
      this.sessionControlLegacy = !known;
      this.sessionControlFailed = this.docked && !known;
    } catch (error) {
      if (generation !== this.controlGeneration) return;
      if (this.docked && this.denied(error)) return this.denyLive();
      this.sessionControl = null;
      this.sessionControlFailed = true;
    }
  }

  /**
   * A realtime message for the open session (runtime_sessions or
   * agent_control topic). A note delivery marks its bubble read; anything
   * else may have changed the routing, so the control mode is read again.
   */
  public handleRealtime(message: {
    type?: string;
    event_type?: string;
    payload?: Record<string, unknown>;
  }): void {
    const payload = message?.payload ?? {};
    const metadata = (payload.metadata ?? {}) as Record<string, unknown>;
    if (
      metadata.kind === 'operator_note' &&
      typeof metadata.note_id === 'string'
    ) {
      this.markNoteRead(
        metadata.note_id,
        typeof metadata.hook_event === 'string' ? metadata.hook_event : null,
        typeof metadata.delivered_at === 'string'
          ? metadata.delivered_at
          : typeof payload.last_activity_at === 'string'
            ? payload.last_activity_at
            : new Date().toISOString()
      );
      return;
    }
    if (!this.sessionId) return;
    if (this.controlRefreshTimer !== null)
      window.clearTimeout(this.controlRefreshTimer);
    this.controlRefreshTimer = window.setTimeout(() => {
      this.controlRefreshTimer = null;
      void this.loadSessionControl();
    }, 500);
  }

  private markNoteRead(
    noteId: string,
    hookEvent: string | null,
    readAt: string
  ): void {
    if (!this.pending.some((item) => item.noteId === noteId)) return;
    this.setPending(
      this.pending.map((item) =>
        item.noteId === noteId
          ? {
              ...item,
              state: 'read',
              stale: false,
              readPoint: noteReadPointLabel(hookEvent),
              readAt,
            }
          : item
      )
    );
  }

  /** Flag notes that have waited too long on an idle session. */
  private checkStaleNotes(): void {
    const now = Date.now();
    let changed = false;
    const next = this.pending.map((item) => {
      const stale =
        item.state === 'waiting' &&
        this.sessionIdle &&
        now - new Date(item.at).getTime() >= NOTE_STALE_AFTER_MS;
      if (Boolean(item.stale) === stale) return item;
      changed = true;
      return { ...item, stale };
    });
    if (changed) this.setPending(next);
    const waiting = this.pending.some((item) => item.state === 'waiting');
    if (!waiting && this.staleTimer !== null) {
      window.clearInterval(this.staleTimer);
      this.staleTimer = null;
    }
  }

  private watchStaleNotes(): void {
    if (this.staleTimer !== null) return;
    this.staleTimer = window.setInterval(() => this.checkStaleNotes(), 30_000);
  }

  /** The window opens with the cursor already in the box. */
  public focusInput(): void {
    const focus = () => this.textarea?.focus();
    window.setTimeout(focus, 0);
    window.setTimeout(focus, 120);
  }

  /** Re-read the queued prompts of the open session. */
  public async refreshQueue(): Promise<void> {
    const agentId = this.agent?.id;
    if (!agentId || this.sendMessage) {
      this.queue = [];
      return;
    }
    const sessionId = this.sessionId;
    const items = await getAgentControlQueue(
      agentId,
      sessionId,
      this.docked
    ).catch((error: unknown) => {
      if (
        this.docked &&
        this.agent?.id === agentId &&
        this.sessionId === sessionId &&
        this.denied(error)
      )
        this.denyLive();
      return null;
    });
    if (!items) return;
    if (this.agent?.id !== agentId || this.sessionId !== sessionId) return;
    if (this.docked && !this.liveAllowed()) return this.denyLive();
    this.queue = items;
  }

  /**
   * Cancel a queued prompt. Hosts call this for the bubbling
   * `talk-cancel-queued` event (`detail.commandId`) that a queued chat
   * bubble emits, so the bubble and the queue strip cancel the same way.
   */
  public async cancelQueuedPrompt(commandId: string): Promise<void> {
    await this.cancelQueued(commandId);
    await this.refreshQueue();
  }

  private async cancelQueued(commandId: string): Promise<void> {
    if (!this.agent) return;
    this.controlError = null;
    try {
      if (this.docked && !this.liveAllowed()) return this.denyLive();
      await cancelAgentControlQueued(this.agent.id, commandId, this.docked);
      if (this.attempt?.commandId === commandId)
        this.attempt = { ...this.attempt, state: 'cancelled' };
      this.queue = this.queue.filter((item) => item.command_id !== commandId);
      this.setPending(
        this.pending.filter((item) => item.commandId !== commandId)
      );
    } catch (error) {
      if (
        this.docked &&
        error instanceof ControlRequestError &&
        [401, 403].includes(error.status)
      )
        return this.denyLive();
      this.controlError = this.docked
        ? 'Cancellation is unconfirmed. Check the queue.'
        : error instanceof Error
          ? error.message
          : 'Could not cancel';
    }
  }

  private async applySetting(
    type: 'set_model' | 'set_mode',
    value: string
  ): Promise<void> {
    if (!this.agent || !value) return;
    this.controlError = null;
    if (type === 'set_model') this.chosenModel = value;
    else this.chosenMode = value;
    try {
      await sendAgentControlSetting(this.agent.id, {
        type,
        runtime_session_id: this.sessionId,
        ...(type === 'set_model' ? { model: value } : { mode: value }),
      });
      this.statusMessage =
        type === 'set_model'
          ? 'Model applies from the next turn.'
          : 'Mode applies from the next turn.';
    } catch (error) {
      this.controlError =
        error instanceof Error ? error.message : `Could not apply ${type}`;
    }
  }

  private async attachFiles(files: FileList | null): Promise<void> {
    if (!files?.length || !this.agent) return;
    const accept = attachmentAccept(this.agent);
    this.controlError = null;
    this.uploading = true;
    try {
      for (const file of Array.from(files)) {
        const rejected = attachmentRejection(
          file,
          accept,
          this.attachments.length
        );
        if (rejected) {
          this.controlError = rejected;
          continue;
        }
        const uploaded = await uploadAgentControlAttachment(
          this.agent.id,
          file
        );
        if (file.type.startsWith('image/'))
          this.previews.set(uploaded.attachment_id, URL.createObjectURL(file));
        this.attachments = [...this.attachments, uploaded];
      }
    } catch (error) {
      this.controlError =
        error instanceof Error ? error.message : 'Upload failed';
    } finally {
      this.uploading = false;
      if (this.fileInput) this.fileInput.value = '';
    }
  }

  /** Every pending turn, across sessions. */
  public get pendingMessages(): PendingTalkMessage[] {
    return this.pending;
  }

  /** The pending turns that belong to the session on screen. */
  private get visiblePending(): PendingTalkMessage[] {
    const current = this.sessionId ?? null;
    return this.pending.filter(
      (item) => (item.targetSessionId ?? null) === current
    );
  }

  private setPending(next: PendingTalkMessage[]): void {
    this.pending = next;
    this.emitPending();
  }

  private emitPending(): void {
    this.dispatchEvent(
      new CustomEvent(TALK_PENDING_CHANGED_EVENT, {
        detail: { pending: this.visiblePending },
        bubbles: true,
        composed: true,
      })
    );
  }

  willUpdate(changed: PropertyValues<this>): void {
    // Another session or agent: words and audio meant for the old one go.
    if (
      (changed.has('sessionId') && changed.get('sessionId') !== undefined) ||
      (changed.has('agent') &&
        changed.get('agent') !== undefined &&
        changed.get('agent')?.id !== this.agent?.id)
    ) {
      this.resetVoiceScope();
    }
    if (
      this.docked &&
      ((changed.has('sessionId') && changed.get('sessionId')) ||
        (changed.has('agent') &&
          changed.get('agent') &&
          changed.get('agent')?.id !== this.agent?.id))
    ) {
      this.clearLive();
    }
    if (changed.has('agent') && changed.get('agent')?.id !== this.agent?.id) {
      this.startOptions = null;
      this.directoryLoadId++;
      if (changed.get('agent')) this.workingDirectory = '';
    }
    if (
      changed.has('sessionId') ||
      (changed.has('sessionEnded') && !this.sessionEnded)
    ) {
      this.endedGuardVisible = false;
    }
    if (changed.has('sessionId')) {
      if (this.sessionId) this.clearCompletedLegacyStart();
      // Up recalls this session's prompts only, from the newest again.
      this.historyCursor = null;
      // A new session has no answer yet: show no control buttons until the
      // server says how it is routed.
      this.sessionControl = null;
      this.sessionControlFailed = false;
      this.sessionControlLegacy = false;
    }
  }

  updated(changed: PropertyValues<this>): void {
    if (!this.nativeSizing && !this.dockHidden) {
      this.observeTextareaWidth();
      if (
        (changed as Map<PropertyKey, unknown>).has('message') ||
        changed.has('docked') ||
        changed.has('dockHidden')
      )
        this.scheduleTextareaSize();
    }
    if (
      (changed.has('agent') || changed.has('sessionId')) &&
      this.startsNewSession &&
      ['claude_code', 'codex'].includes(this.agent?.agent_kind ?? '')
    )
      void this.loadDirectories();
    if (changed.has('sessionIdle')) this.checkStaleNotes();
    if (
      changed.has('agent') ||
      changed.has('sessionId') ||
      changed.has('turnRunning') ||
      changed.has('queuedCount')
    ) {
      if (changed.has('agent') && changed.get('agent')?.id !== this.agent?.id) {
        this.chosenModel = '';
        this.chosenMode = '';
      }
      // A queue exists only behind a running turn or an offline agent;
      // otherwise the queued reply or a prompt_queued event refreshes it.
      if (
        this.sessionId &&
        (this.turnRunning ||
          this.agent?.control_online === false ||
          (this.docked && this.queuedCount > 0))
      )
        void this.refreshQueue();
      else if (!this.turnRunning) this.queue = [];
    }
    if (!changed.has('sessionId')) {
      if (
        this.docked &&
        (changed.has('herdr') ||
          (changed.has('agent') && changed.get('agent')?.id !== this.agent?.id))
      )
        void this.loadSessionControl();
      return;
    }
    void this.loadSessionControl();
    // Re-emit for the new session: its pending turns, never the old one's.
    if (changed.get('sessionId') !== undefined) this.emitPending();
  }

  private get localSpeechRecognitionAvailable(): boolean {
    const Recognition = speechRecognition();
    // WebIDL attributes live on the prototype; checking there avoids
    // building a recognizer on every render.
    return Boolean(
      Recognition?.prototype && 'processLocally' in Recognition.prototype
    );
  }

  /**
   * The opt-in server path: this browser can record and the person holds the
   * permission the transcription endpoint checks.
   */
  private get serverPathAvailable(): boolean {
    return (
      this.agent?.supports_voice !== false &&
      !this.sendMessage &&
      !this.herdr &&
      this.liveScope === currentConsoleSession()?.cache &&
      serverTranscriptionAllowed() &&
      audioRecordingAvailable()
    );
  }

  private get voiceActive(): boolean {
    return (
      this.listening ||
      this.recordingFallback ||
      this.recordingStarting ||
      this.transcribing
    );
  }

  /** Mic button: stop whatever is running, or start browser dictation. */
  private toggleVoice(): void {
    if (this.transcribing) return;
    if (this.recordingStarting) this.cancelRecording();
    else if (this.listening) this.capture.stop();
    else if (this.recordingFallback) void this.stopFallbackRecording();
    else this.startListening();
  }

  private startListening(): void {
    this.cancelVoice();
    this.controlError = null;
    this.voiceError = null;
    this.statusMessage = null;
    if (!this.localSpeechRecognitionAvailable) {
      // Never record without a choice: explain the server path first.
      this.offerServer(
        'On-device dictation is unavailable. You can type instead.'
      );
      return;
    }
    if (!browserSpeechConsent.given) {
      this.voiceConsent = true;
      return;
    }
    this.voiceBase = this.message;
    this.capture.start();
  }

  /** The person read how browser transcription works and chose it. */
  private acceptBrowserSpeech(): void {
    browserSpeechConsent.give();
    this.voiceConsent = false;
    this.startListening();
    this.renderRoot.querySelector<HTMLElement>('.mic')?.focus();
  }

  /**
   * The person left the page: keep the words heard, drop a recording or a
   * pending microphone request, send nothing and start nothing on return.
   * A transcription already requested by Stop is left to finish.
   */
  private leaveVoice(): void {
    if (this.listening) {
      this.capture.interrupt();
      this.statusMessage = null;
      this.voiceError =
        'Dictation stopped when you left the page. Review the words, or press the microphone to dictate again.';
      return;
    }
    if (this.recordingFallback || this.recordingStarting) {
      this.cancelVoice();
      this.setMessage(this.voiceBase);
      this.statusMessage = null;
      this.voiceError =
        'Recording stopped when you left the page. Nothing was sent.';
    }
  }

  private onVoice(snapshot: CaptureSnapshot): void {
    const active =
      snapshot.phase === 'starting' ||
      snapshot.phase === 'listening' ||
      snapshot.phase === 'stopping';
    this.listening = active;
    if (snapshot.phase === 'idle') return;
    if (active && !this.recognitionStartedAt)
      this.recognitionStartedAt = Date.now();
    if (snapshot.phase === 'failed') {
      this.setMessage(this.voiceBase);
      this.recognitionStartedAt = null;
      const copy = FAILURE_COPY[snapshot.failure ?? 'failed'];
      if (snapshot.failure !== 'denied') this.offerServer(copy.message);
      else {
        this.statusMessage = null;
        this.voiceError = copy.message;
      }
      return;
    }
    const spoken = joinDraft(snapshot.final, snapshot.interim);
    if (spoken) {
      this.setMessage(joinDraft(this.voiceBase, spoken));
      this.lastInputMode = 'voice_transcript';
    }
    this.statusMessage =
      snapshot.phase === 'starting'
        ? this.startupRecovery
          ? startupMessage(snapshot.permission)
          : 'Allow the microphone when the browser asks. Listening starts after that.'
        : snapshot.phase === 'listening'
          ? 'Listening. Press the microphone again to stop.'
          : snapshot.phase === 'stopping'
            ? 'Finishing the last words…'
            : spoken
              ? 'Voice captured. Review or send it.'
              : null;
  }

  /** Show why speech failed and, where possible, the opt-in server path. */
  private offerServer(reason: string): void {
    this.statusMessage = null;
    this.voiceError = reason;
    this.voiceOffer = this.serverPathAvailable;
  }

  /** Abort speech and any recording; late results and audio are dropped. */
  private cancelVoice(): void {
    this.voiceGeneration++;
    this.capture.abort();
    this.recording.cancel();
    this.listening = false;
    this.recordingFallback = false;
    this.recordingStarting = false;
    this.transcribing = false;
    this.voiceOffer = false;
    this.voiceConsent = false;
  }

  private resetVoiceScope(): void {
    if (this.voiceActive) {
      this.setMessage(this.voiceBase);
      this.statusMessage = null;
    }
    this.cancelVoice();
    this.voiceError = null;
  }

  private cancelRecording(): void {
    this.cancelVoice();
    this.statusMessage = 'Recording cancelled. Nothing was sent.';
    this.textarea?.focus();
  }

  private async startFallbackRecording(): Promise<void> {
    if (!this.voiceOffer || !this.serverPathAvailable || !this.isConnected)
      return;
    this.cancelVoice();
    const generation = this.voiceGeneration;
    this.controlError = null;
    this.voiceError = null;
    this.voiceBase = this.message;
    this.recording.onDeviceLost = () => {
      if (generation !== this.voiceGeneration) return;
      this.cancelVoice();
      this.voiceError = `${FAILURE_COPY.device.message} Nothing was sent.`;
      this.statusMessage = null;
    };
    this.recordingStarting = true;
    this.renderRoot.querySelector<HTMLElement>('.mic')?.focus();
    this.statusMessage =
      'Allow the microphone when the browser asks. Recording starts after that.';
    try {
      await this.recording.start();
    } catch (error) {
      if (generation !== this.voiceGeneration) return;
      this.recordingStarting = false;
      this.statusMessage = null;
      this.voiceError = FAILURE_COPY[mediaFailure(error)].message;
      return;
    }
    if (generation !== this.voiceGeneration) return;
    this.recordingStarting = false;
    this.recordingFallback = true;
    this.recognitionStartedAt = Date.now();
    this.statusMessage =
      'Recording. Press the microphone to stop and send it for transcription.';
  }

  /** Stop the chosen recording and send it once for transcription. */
  private async stopFallbackRecording(): Promise<void> {
    const generation = this.voiceGeneration;
    // Keep the recording cancellable on leave or scope loss until the
    // recorder actually delivers its last chunk.
    this.transcribing = true;
    this.statusMessage = 'Finishing the recording…';
    const audio = await this.recording.stop();
    if (generation !== this.voiceGeneration) return;
    this.recordingFallback = false;
    if (!this.serverPathAvailable) return this.cancelRecording();
    if (!audio) {
      this.transcribing = false;
      this.voiceError = 'Nothing was recorded. Try again, or type.';
      this.statusMessage = null;
      return;
    }
    this.statusMessage = 'Transcribing the recording…';
    try {
      const response = await transcribeAudio(audio, {
        filename: recordingFilename(audio, 'agent-talk'),
      });
      if (generation !== this.voiceGeneration) return;
      const words = (response.text ?? '').trim();
      if (!words) {
        this.voiceError = 'No speech was heard in the recording.';
        this.statusMessage = null;
        return;
      }
      this.setMessage(joinDraft(this.voiceBase, words));
      this.lastInputMode = 'voice_transcript';
      this.statusMessage = 'Voice captured. Review or send it.';
    } catch (error) {
      if (generation !== this.voiceGeneration) return;
      this.voiceError = serverFailureMessage(error);
      this.statusMessage = null;
    } finally {
      if (generation === this.voiceGeneration) this.transcribing = false;
    }
  }

  /**
   * Everything about dictation that needs a decision sits above the field,
   * in reading order: why it stopped, then what the person may do instead.
   */
  private renderVoiceOffer(canRetry: boolean): unknown {
    if (this.recordingFallback && !this.transcribing)
      return html`<div class="voice-offer">
        <sl-button
          size="small"
          data-testid="composer-voice-cancel"
          @click=${this.cancelRecording}
          >Cancel recording</sl-button
        >
      </div>`;
    if (this.voiceConsent)
      return html`<div class="voice-offer" data-testid="composer-voice-consent">
        <span
          >Your browser turns your speech into text. Talk requires on-device
          recognition. The words appear here to edit, and nothing reaches the
          agent until you press Send.</span
        >
        <sl-button
          size="small"
          variant="primary"
          data-testid="composer-voice-browser"
          @click=${() => this.acceptBrowserSpeech()}
          >Start dictation</sl-button
        >
        <sl-button
          size="small"
          data-testid="composer-voice-type"
          @click=${() => this.dismissVoice()}
          >Type instead</sl-button
        >
      </div>`;
    if (!this.voiceError && !this.voiceOffer) return nothing;
    return html`<div class="voice-offer" data-testid="composer-voice-offer">
      ${
        this.voiceError
          ? html`<span
              class="error"
              role="alert"
              data-testid="composer-voice-reason"
              >${this.voiceError}</span
            >`
          : nothing
      }
      ${
        canRetry &&
        this.capture.phase === 'failed' &&
        this.capture.failure === 'startup'
          ? html`<sl-button
              size="small"
              data-testid="composer-voice-retry"
              @click=${() => {
                this.startListening();
                this.renderRoot
                  .querySelector<HTMLElement>('.mic')
                  ?.focus({ preventScroll: true });
              }}
              >Try again</sl-button
            >`
          : nothing
      }
      ${
        this.voiceOffer && this.serverPathAvailable
          ? html`<span
                >Stop and transcribe sends one recording to Preloop. The
                provider processes the audio if this account has a speech model.
                Charges may apply. Review the words before sending.</span
              >
              <sl-button
                size="small"
                data-testid="composer-voice-server"
                @click=${() => void this.startFallbackRecording()}
                >Record for Preloop to transcribe</sl-button
              >
              <sl-button
                size="small"
                data-testid="composer-voice-type"
                @click=${() => this.dismissVoice()}
                >Type instead</sl-button
              >`
          : nothing
      }
    </div>`;
  }

  /** Close the dictation notice and return to the typed draft. */
  private dismissVoice(): void {
    this.voiceConsent = false;
    this.voiceOffer = false;
    this.voiceError = null;
    void this.updateComplete.then(() => this.textarea?.focus());
  }

  private get controlMode(): 'local' | 'remote' | 'queued' | 'offline' {
    if (
      this.docked &&
      (this.sessionMode === 'local' ||
        this.sessionMode === 'remote' ||
        this.sessionMode === 'queued')
    )
      return this.sessionMode;
    return getAgentControlSessionMode(this.agent);
  }

  /**
   * Whether Interrupt, Release and "You have this session" may show: only
   * when the server says this session takes commands. Before that answer
   * arrives, and when it failed, the window shows no control buttons.
   */
  private get sessionDrivable(): boolean {
    if (!this.sessionId || this.sessionControlLegacy) return true;
    return this.sessionControl?.mode === 'command';
  }

  /** The server has answered how this session is routed (or none is open). */
  private get routingKnown(): boolean {
    return (
      !this.sessionId ||
      this.sessionControlLegacy ||
      this.sessionControl !== null
    );
  }

  private get startsNewSession(): boolean {
    return !this.sessionId && this.agent?.supports_new_session !== false;
  }

  private async takeOverSession(
    targetSessionId: string | null,
    startNewSession: boolean
  ): Promise<void> {
    if (!this.agent) return;
    await sendAgentControlTakeover(this.agent.id, {
      target_session_id: targetSessionId,
      start_new_session: startNewSession,
    });
  }

  private controlChanged(kind: 'claim' | 'send' | 'release'): void {
    this.dispatchEvent(
      new CustomEvent('talk-control-changed', {
        detail: { kind, sessionId: this.sessionId },
        bubbles: true,
        composed: true,
      })
    );
  }

  public forgetClaim(): void {
    this.liveClaim = undefined;
    this.releaseId = undefined;
    this.releaseCommand = undefined;
    if (this.attempt?.takeover && this.attempt.state === 'retry')
      this.restoreDraft(this.attempt);
  }

  /** Hand the session back. True only once the server acknowledged it. */
  public async release(): Promise<boolean> {
    if (!this.agent) return false;
    this.controlError = null;
    try {
      if (this.docked && this.sessionId) {
        if (!this.liveAllowed() || this.sending) return false;
        const id = this.releaseId ?? newRequestId();
        const target = this.sessionId;
        const agent = this.agent.id;
        let receipt;
        if (!this.releaseId) {
          this.releaseId = id;
          const response = await sendAgentControlRelease(agent, {
            target_session_id: target,
            client_request_id: id,
          });
          if (this.releaseId !== id || !this.liveAllowed()) return false;
          this.releaseCommand = response.command_id;
          receipt = response.receipt;
        }
        if (!this.liveAllowed() || this.releaseId !== id) return false;
        for (const delay of [0, 120, 300]) {
          if (receipt && receipt.state !== 'pending') break;
          if (delay)
            await new Promise((resolve) => window.setTimeout(resolve, delay));
          if (!this.liveAllowed() || this.releaseId !== id) return false;
          receipt = await getControlReceipt(agent, target, id);
          if (receipt === null) break;
        }
        if (!this.liveAllowed() || this.releaseId !== id) return false;
        if (
          receipt?.state !== 'confirmed' ||
          !receipt.command_id ||
          (this.releaseCommand && receipt.command_id !== this.releaseCommand) ||
          receipt.action !== 'release' ||
          receipt.target_session_id !== target
        ) {
          if (
            (receipt === null && !this.releaseCommand) ||
            (receipt &&
              ['failed', 'expired', 'cancelled'].includes(receipt.state))
          )
            this.releaseId = undefined;
          this.controlError = 'Release is unconfirmed. Check again.';
          return false;
        }
        this.forgetClaim();
      } else
        await sendAgentControlRelease(this.agent.id, {
          target_session_id: this.sessionId,
        });
      this.statusMessage = 'Released. The local session can resume.';
      this.controlChanged('release');
      return true;
    } catch (error) {
      if (this.docked && this.denied(error)) this.denyLive();
      this.controlError = this.docked
        ? 'Release is unconfirmed. Check again.'
        : error instanceof Error
          ? error.message
          : 'Release failed';
      return false;
    }
  }

  /** Interrupt the current turn without releasing control. */
  public async interrupt(): Promise<boolean> {
    if (!this.agent) return false;
    this.controlError = null;
    try {
      await sendAgentControlCommand(this.agent.id, {
        message: 'interrupt',
        interrupt: true,
        target_session_id: this.sessionId,
        start_new_session: false,
        metadata: {
          source: 'preloop_console',
          requested_from: this.sourceContext,
        },
      });
      this.statusMessage = 'Interrupt sent.';
      return true;
    } catch (error) {
      this.controlError =
        error instanceof Error ? error.message : 'Interrupt failed';
      return false;
    }
  }

  /** The last control error, for a host that shows it beside its button. */
  public get lastControlError(): string | null {
    return this.controlError;
  }

  private async releaseSession(): Promise<void> {
    await this.release();
  }

  private async interruptSession(): Promise<void> {
    await this.interrupt();
  }

  /** The control row shows (and Interrupt/Release may appear in it). */
  private get controlRowVisible(): boolean {
    return (
      getAgentControlState(this.agent).enabled &&
      !this.sessionLoadFailed &&
      !(this.sessionId && this.sessionControlFailed)
    );
  }

  /** Interrupt is offered: the runtime supports it and Preloop drives this session. */
  private get canInterrupt(): boolean {
    return (
      this.controlRowVisible &&
      this.sessionDrivable &&
      Boolean(this.agent?.supports_interrupt) &&
      this.controlMode === 'remote'
    );
  }

  private get canRelease(): boolean {
    return (
      this.controlRowVisible &&
      this.sessionDrivable &&
      this.controlMode === 'remote' &&
      Boolean(this.agent?.control_capabilities?.includes('release'))
    );
  }

  /** Commands this window can run right now. */
  private get availableCommands(): TalkCommand[] {
    return TALK_COMMANDS.filter((command) => {
      if (command.name === 'interrupt') return this.canInterrupt;
      if (command.name === 'release') return !this.docked && this.canRelease;
      if (command.name === 'new')
        return this.agent?.supports_new_session !== false;
      return true;
    });
  }

  /** The `/` menu rows for the text in the box, empty when it is closed. */
  private get menuCommands(): TalkCommand[] {
    if (this.menuDismissed || !getAgentControlState(this.agent).enabled)
      return [];
    return matchCommands(this.message, this.availableCommands);
  }

  /** The words of the line above the input, also what `/status` says. */
  private get modeLine(): string {
    if (this.startsNewSession) return 'New session';
    if (this.controlMode === 'offline') return this.offlineLine;
    if (this.turnRunning)
      return 'Agent is working. A message is queued as the next prompt.';
    if (this.sessionId && !this.sessionDrivable)
      return 'Your message is queued as the next prompt for this session.';
    if (this.docked && this.agent?.control_online === false)
      return 'Offline. Your message will send when this agent reconnects.';
    if (this.docked && this.controlMode === 'remote')
      return 'Ready for a follow-up.';
    if (this.controlMode === 'remote') return 'You have this session';
    if (this.controlMode === 'local')
      return 'Local session. Sending takes it over.';
    if (this.controlMode === 'queued')
      return 'Queued. The agent picks this up when it connects.';
    return this.offlineLine;
  }

  /**
   * What the delivery line under "To:" says. With Agent Control on, a line
   * is always a prompt: the server's note-mode wording ("a line is a note")
   * is only shown when sending is actually unavailable.
   */
  private get deliveryTargetLine(): string {
    const control = this.sessionControl;
    if (!control) return 'Checking delivery details';
    const preview = control.delivery_preview?.description || control.reason;
    if (control.delivery_preview?.state === 'unavailable')
      return preview || 'Sending is unavailable';
    const enabled = getAgentControlState(this.agent).enabled;
    // The mode line owns the offline state; this line does not repeat it.
    if (enabled && this.controlMode === 'offline') return 'Sent as a prompt';
    if (preview && !(enabled && /\bnote\b/i.test(preview))) return preview;
    if (!enabled) return preview || 'Checking delivery details';
    return this.turnRunning
      ? 'Sent as the next prompt when this turn ends'
      : 'Sent as a prompt';
  }

  /**
   * The one offline state: what happens to a message typed now. An agent
   * that cannot queue (plugin missing, agent inactive) gets the reason and
   * what to do instead of a promise to deliver on reconnect.
   */
  private get offlineLine(): string {
    const code = this.agent?.control_offline_reason;
    if (code === 'not_installed' || code === 'agent_inactive') {
      const action =
        code === 'agent_inactive'
          ? 'Reactivate the agent to send messages.'
          : 'Install the plugin to send messages.';
      return `Offline. ${offlineReasonText(code)} ${action}`;
    }
    const name = this.agent?.display_name || 'the agent';
    return `Offline. Your message is sent when ${name} reconnects.`;
  }

  private remember(sessionId: string, text: string): void {
    const history = readHistory(sessionId);
    if (history[history.length - 1] !== text)
      writeHistory(sessionId, [...history, text]);
  }

  private async hostedDictation(): Promise<void> {
    const generation = this.voiceGeneration;
    const words = await this.dictate?.();
    if (!words || generation !== this.voiceGeneration || !this.isConnected)
      return;
    const draft = this.message.trim();
    this.setMessage(draft ? `${draft} ${words}` : words);
    this.lastInputMode = 'voice_transcript';
  }

  private setMessage(text: string): void {
    // Sending and history recall can replace a draft without an input event.
    // A pending grant must not bring that draft back.
    if (
      this.startupRecovery &&
      this.capture.phase === 'starting' &&
      text !== this.message
    ) {
      this.cancelVoice();
      this.statusMessage = null;
    }
    this.message = text;
    this.menuIndex = 0;
    this.menuDismissed = false;
  }

  private runCommand(name: TalkCommandName): void {
    this.setMessage('');
    this.historyCursor = null;
    this.controlError = null;
    if (name === 'new') {
      this.dispatchEvent(
        new CustomEvent(TALK_NEW_SESSION_EVENT, {
          bubbles: true,
          composed: true,
        })
      );
      this.statusMessage = 'New session. Your next message starts it.';
    } else if (name === 'resume') {
      // The picker takes focus, so Esc there closes it and never reaches
      // the composer's Esc-to-interrupt.
      this.dispatchEvent(
        new CustomEvent(TALK_OPEN_PICKER_EVENT, {
          bubbles: true,
          composed: true,
        })
      );
      return;
    } else if (name === 'interrupt') {
      void this.interruptSession();
    } else if (name === 'release') {
      void this.releaseSession();
    } else if (name === 'status') {
      this.statusMessage = this.modeLine;
    }
    this.focusInput();
  }

  /** Up: the previous prompt typed into this session, never another's. */
  private recallHistory(direction: -1 | 1): boolean {
    // A window starting a new session has no history of its own yet.
    if (!this.sessionId) return false;
    const history = this.docked
      ? this.liveHistory
      : readHistory(this.sessionId);
    if (!history.length) return false;
    if (this.historyCursor === null) {
      // Only an empty box recalls, so Up still moves the caret in a draft.
      if (direction === 1 || this.message.trim()) return false;
      this.historyCursor = history.length - 1;
    } else {
      const next = this.historyCursor + direction;
      if (next >= history.length) {
        this.historyCursor = null;
        this.setMessage('');
        return true;
      }
      this.historyCursor = Math.max(0, next);
    }
    this.setMessage(history[this.historyCursor]);
    return true;
  }

  private handleKeydown(event: KeyboardEvent): void {
    if (event.isComposing) return;
    if (this.sendMessage) {
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        void this.send();
      }
      return;
    }
    const menu = this.menuCommands;
    if (menu.length) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        const step = event.key === 'ArrowDown' ? 1 : -1;
        this.menuIndex = (this.menuIndex + step + menu.length) % menu.length;
        return;
      }
      if (event.key === 'Tab') {
        event.preventDefault();
        this.setMessage(
          `/${menu[Math.min(this.menuIndex, menu.length - 1)].name}`
        );
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        this.menuDismissed = true;
        return;
      }
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        this.runCommand(menu[Math.min(this.menuIndex, menu.length - 1)].name);
        return;
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      const typed = this.message.trim().toLowerCase();
      const known = TALK_COMMANDS.find((c) => `/${c.name}` === typed);
      if (known && !this.availableCommands.includes(known)) {
        // A real command this session cannot run is not a message.
        event.preventDefault();
        this.statusMessage = `/${known.name} is not available for this session.`;
        return;
      }
    }
    if (event.key === 'Escape') {
      // Esc interrupts, as in Claude Code, only where Preloop can.
      if (!this.canInterrupt) return;
      event.preventDefault();
      void this.interruptSession();
      return;
    }
    if (
      (event.key === 'ArrowUp' || event.key === 'ArrowDown') &&
      !event.shiftKey &&
      !event.altKey &&
      !event.metaKey &&
      !event.ctrlKey
    ) {
      if (this.recallHistory(event.key === 'ArrowUp' ? -1 : 1))
        event.preventDefault();
      return;
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      void this.send();
    }
  }

  /** Retry a failed turn, keeping its place in the thread. */
  public async retry(id: string): Promise<void> {
    const found = this.pending.find((item) => item.id === id);
    if (!found || found.state !== 'failed') return;
    // Route by what the server says now, not by the shape the turn had when
    // it failed: the session's mode may have been learned since.
    // A retried line is a prompt even if it once went as a note.
    const message: PendingTalkMessage = { ...found, noteId: undefined };
    this.setPending(
      this.pending.map((item) =>
        item.id === id ? { ...item, state: 'sending', error: undefined } : item
      )
    );
    // The turn goes where it was typed, not wherever the window is now.
    await this.deliver(
      {
        ...message,
        targetSessionId: message.targetSessionId ?? null,
        startNewSession: Boolean(message.startNewSession),
      },
      message.attachmentIds ?? []
    );
  }

  /** An explicit new target releases a completed start that could not bind. */
  public clearCompletedLegacyStart(): void {
    if (this.pending.some((item) => item.legacyStart === 'completed')) {
      this.statusMessage = null;
      this.setPending(
        this.pending.filter((item) => item.legacyStart !== 'completed')
      );
    }
  }

  private get startingSession(): boolean {
    return (
      this.startsNewSession &&
      this.pending.some(
        (item) =>
          item.startNewSession &&
          !item.targetSessionId &&
          (item.state === 'sending' || item.state === 'sent')
      )
    );
  }

  /** Keep drafts and request ids local to the person and the mounted target. */
  private readonly liveScope = currentConsoleSession()?.cache;
  private liveHistory: string[] = [];
  private liveTimer?: number;
  private liveClaim?: string;
  private releaseId?: string;
  private releaseCommand?: string;
  @state() private attempt: LiveAttempt | null = null;
  @state() private checking = false;

  private clearLive(): void {
    window.clearTimeout(this.liveTimer);
    this.attempt = null;
    this.liveHistory = [];
    this.liveClaim = undefined;
    this.releaseId = this.releaseCommand = undefined;
    this.controlGeneration++;
    this.sending = false;
    this.checking = false;
    this.message = '';
    this.queue = [];
    this.attachments = [];
    this.dropPreviews();
    this.statusMessage = this.controlError = null;
  }

  private liveAllowed(): boolean {
    const session = currentConsoleSession();
    return (
      this.isConnected &&
      !this.sessionEnded &&
      session?.cache === this.liveScope &&
      hasPermission(session?.permissions, 'control_managed_agent')
    );
  }

  private current(attempt: LiveAttempt): boolean {
    return (
      this.attempt === attempt &&
      this.liveAllowed() &&
      this.agent?.id === attempt.agentId &&
      this.sessionId === attempt.sessionId
    );
  }

  private get blocked(): boolean {
    return (
      !!this.attempt &&
      ['sending', 'unknown', 'retry', 'claiming'].includes(this.attempt.state)
    );
  }

  private beginLive(text: string): void {
    if (
      !this.agent ||
      !this.sessionId ||
      this.sending ||
      this.blocked ||
      this.checking
    )
      return;
    if (!this.liveAllowed()) return this.denyLive();
    const voice = this.lastInputMode === 'voice_transcript';
    const claim =
      this.controlMode === 'local' &&
      !this.liveClaim &&
      !this.herdr &&
      !this.sessionControl?.herdr &&
      this.agent.control_online !== false &&
      this.sessionControl?.mode === 'command';
    const attempt: LiveAttempt = {
      agentId: this.agent.id,
      sessionId: this.sessionId,
      requestId: newRequestId(),
      consentId: newRequestId(),
      claimId: claim ? newRequestId() : undefined,
      takeover: this.liveClaim,
      text,
      attachments: [...this.attachments],
      voice: voice
        ? {
            locale: navigator.language || 'en-US',
            transcript_source: 'browser_speech_recognition',
            duration_ms: this.recognitionStartedAt
              ? Date.now() - this.recognitionStartedAt
              : undefined,
          }
        : undefined,
      state: 'sending',
    };
    this.attempt = attempt;
    this.setMessage('');
    this.lastInputMode = 'text';
    this.historyCursor = null;
    this.attachments = [];
    this.dropPreviews();
    this.recognitionStartedAt = null;
    void this.submitLive(attempt);
  }

  private denied(error: unknown): boolean {
    return (
      error instanceof ControlRequestError &&
      [401, 403, 404].includes(error.status)
    );
  }

  /** Edit only after a definitive refusal or an explicit absence of a command. */
  private restoreDraft(attempt: LiveAttempt): void {
    if (!this.current(attempt)) return;
    if (this.message || this.attachments.length) {
      this.attempt = { ...attempt, state: 'retry' };
      return;
    }
    this.attempt = null;
    this.setMessage(attempt.text);
    this.attachments = attempt.attachments;
    this.lastInputMode = attempt.voice ? 'voice_transcript' : 'text';
    this.focusInput();
  }

  private denyLive(): void {
    this.clearLive();
    this.sessionLoadFailed = true;
    this.dispatchEvent(new CustomEvent('talk-access-lost'));
  }

  private onLiveError(error: unknown, attempt: LiveAttempt): void {
    if (!this.current(attempt)) return;
    if (this.denied(error)) return this.denyLive();
    if (
      this.sending &&
      !attempt.commandId &&
      error instanceof ControlRequestError &&
      ([400, 422].includes(error.status) ||
        [
          'control_changed',
          'control_unsupported',
          'session_unavailable',
          'control_conflict',
        ].includes(error.code ?? ''))
    ) {
      if (error.code === 'control_changed') this.forgetClaim();
      this.restoreDraft(attempt);
      this.controlError =
        error.code === 'control_conflict'
          ? 'Another person has control. Your message was not sent.'
          : 'Message not sent. Check the session and your draft.';
      return;
    }
    // A timeout, broken response or admission in progress proves nothing.
    // Only an explicit check may enable another attempt.
    this.attempt = { ...attempt, state: 'unknown' };
    this.controlError = null;
  }

  private async submitLive(attempt: LiveAttempt): Promise<void> {
    if (this.sending || this.checking || !this.current(attempt)) return;
    if (attempt.takeover && attempt.takeover !== this.liveClaim)
      return this.restoreDraft(attempt);
    this.sending = true;
    this.controlError = this.statusMessage = null;
    const { agentId, sessionId, requestId } = attempt;
    try {
      if (attempt.claimId) {
        const claim = await sendAgentControlTakeover(agentId, {
          target_session_id: sessionId,
          client_request_id: attempt.claimId,
        });
        if (!this.current(attempt)) return;
        if (!claim.command_id) throw new Error('Missing takeover id');
        attempt.claimCommand = claim.command_id;
        let receipt = claim.receipt;
        // Allow a short time for an accepted takeover to be acknowledged.
        // On any lost response, further checks require an explicit send.
        for (const delay of [0, 120, 300]) {
          if (receipt && receipt.state !== 'pending') break;
          if (delay)
            await new Promise((resolve) => window.setTimeout(resolve, delay));
          if (!this.current(attempt)) return;
          receipt = await getControlReceipt(
            agentId,
            sessionId,
            attempt.claimId
          );
          if (!this.current(attempt)) return;
          if (receipt === null) break;
        }
        if (
          !receipt ||
          receipt.action !== 'request_takeover' ||
          receipt.target_session_id !== sessionId ||
          receipt.command_id !== attempt.claimCommand ||
          receipt.state !== 'confirmed'
        ) {
          this.attempt = { ...attempt, state: 'claiming' };
          return;
        }
        this.liveClaim = attempt.takeover = receipt.command_id;
        attempt.claimId = undefined;
        this.controlChanged('claim');
      }
      if (!this.current(attempt)) return;
      attempt.claimCommand = undefined;
      const common = {
        client_request_id: requestId,
        consent_request_id: attempt.consentId,
        target_session_id: sessionId,
        takeover_command_id: attempt.takeover,
        attachment_ids: attempt.attachments.map((item) => item.attachment_id),
        metadata: { source: 'preloop_console', requested_from: 'session-case' },
      };
      const response = attempt.voice
        ? await sendAgentControlVoiceTranscript(agentId, {
            ...common,
            transcript: attempt.text,
            voice: attempt.voice,
          })
        : await sendAgentControlPrompt(agentId, {
            ...common,
            message: attempt.text,
          });
      if (!this.current(attempt)) return;
      if (
        !response.receipt ||
        response.receipt.command_id !== response.command_id
      ) {
        // Even a partial response can establish that a command exists.
        if (response.command_id) attempt.commandId = response.command_id;
        throw new Error('Missing receipt');
      }
      this.acceptLive(attempt, response.receipt);
    } catch (error) {
      this.onLiveError(error, attempt);
    } finally {
      if (!this.attempt || this.attempt.requestId === requestId)
        this.sending = false;
    }
  }

  private acceptLive(attempt: LiveAttempt, receipt: AgentControlReceipt): void {
    if (
      receipt.target_session_id !== attempt.sessionId ||
      !receipt.command_id ||
      receipt.action !==
        (attempt.claimId ? 'request_takeover' : 'send_message') ||
      (attempt.claimId &&
        attempt.claimCommand &&
        receipt.command_id !== attempt.claimCommand) ||
      (attempt.commandId && receipt.command_id !== attempt.commandId)
    )
      throw new Error('Unmatched receipt');
    if (attempt.claimId) {
      if (receipt.state === 'confirmed') {
        this.liveClaim = attempt.takeover = receipt.command_id;
        attempt.claimId = undefined;
        this.controlChanged('claim');
        this.attempt = {
          ...attempt,
          state: 'retry',
          claimCommand: receipt.command_id,
        };
      } else if (['failed', 'cancelled', 'expired'].includes(receipt.state)) {
        this.attempt = {
          ...attempt,
          state: 'retry',
          claimId: newRequestId(),
          claimCommand: undefined,
        };
      } else this.attempt = { ...attempt, state: 'claiming' };
      return;
    }
    const state = receipt.state;
    if (
      ![
        'pending',
        'queued',
        'confirmed',
        'failed',
        'cancelled',
        'expired',
        'uncertain',
      ].includes(state)
    )
      throw new Error('Unrecognized receipt');
    const next: LiveAttempt = {
      ...attempt,
      state,
      commandId: receipt.command_id,
    };
    this.attempt = next;
    if (state === 'cancelled') this.controlError = null;
    if (!attempt.commandId) {
      if (state !== 'uncertain')
        this.liveHistory = [...this.liveHistory, attempt.text].slice(
          -TALK_HISTORY_LIMIT
        );
      this.controlChanged('send');
    }
    if (state === 'queued' || attempt.state === 'queued')
      void this.refreshQueue();
    if (state === 'pending' || state === 'queued') {
      this.liveTimer = window.setTimeout(() => {
        if (this.current(next) && !document.hidden) void this.checkDelivery();
      }, 2000);
    }
  }

  /** Reconnect and Check delivery are reads only, even when no record exists. */
  public async checkDelivery(): Promise<void> {
    const attempt = this.attempt;
    if (
      !attempt ||
      this.checking ||
      this.sending ||
      !['pending', 'unknown', 'claiming', 'queued', 'uncertain'].includes(
        attempt.state
      )
    )
      return;
    if (!this.current(attempt)) return this.denyLive();
    this.checking = true;
    try {
      const receipt = await getControlReceipt(
        attempt.agentId,
        attempt.sessionId,
        attempt.claimId ?? attempt.requestId
      );
      if (!this.current(attempt)) return;
      if (receipt !== null) this.acceptLive(attempt, receipt);
      else if (attempt.commandId)
        this.attempt = { ...attempt, state: 'uncertain' };
      else if (attempt.claimId && attempt.claimCommand)
        this.attempt = { ...attempt, state: 'claiming' };
      else this.attempt = { ...attempt, state: 'retry' };
    } catch (error) {
      this.onLiveError(error, attempt);
    } finally {
      if (!this.attempt || this.attempt.requestId === attempt.requestId)
        this.checking = false;
    }
  }

  private renderReceipt() {
    const attempt = this.attempt;
    if (!attempt) return nothing;
    const retry = attempt.state === 'retry';
    const check = ['unknown', 'claiming', 'uncertain', 'pending'].includes(
      attempt.state
    );
    const label: Record<LiveAttempt['state'], string> = {
      sending: attempt.claimId ? 'Requesting control…' : 'Sending…',
      claiming: 'Control is unconfirmed. Your message has not been sent.',
      pending: 'Waiting for delivery confirmation.',
      queued:
        this.agent?.control_online === false
          ? 'Queued until the agent reconnects.'
          : 'Queued for delivery.',
      confirmed: 'Delivery confirmed.',
      failed: 'The command failed. Check the session before sending again.',
      cancelled: 'Queued message cancelled.',
      expired: 'The command expired.',
      unknown: attempt.claimId
        ? 'Control is unconfirmed. Your message has not been sent.'
        : 'Delivery is unconfirmed. Check before retrying.',
      uncertain:
        'Delivery is uncertain. Check the session before sending again.',
      retry: attempt.claimId
        ? 'Control was not confirmed. Your message is still here.'
        : attempt.takeover && attempt.claimCommand && !attempt.commandId
          ? 'You have control. Your message is ready to send.'
          : 'No send receipt found. You can retry this message.',
    };
    return html`<div class="receipt" data-testid="live-receipt" role="status">
      <span>${label[attempt.state]}</span>
      ${
        check || retry
          ? html`<sl-button
              size="small"
              ?loading=${this.checking || this.sending}
              @click=${() => (retry ? this.submitLive(attempt) : this.checkDelivery())}
            >
              ${retry ? 'Retry' : attempt.claimId ? 'Check control' : 'Check delivery'}
            </sl-button>`
          : nothing
      }
      ${
        retry && !this.message && !this.attachments.length
          ? html`<sl-button
              size="small"
              data-testid="edit-unsent"
              ?disabled=${this.sending}
              @click=${() => this.restoreDraft(attempt)}
              >Edit</sl-button
            >`
          : nothing
      }
    </div>`;
  }

  private async send(): Promise<void> {
    const text = this.message.trim();
    if (this.sendMessage) {
      if (!text || this.transportDisabled || this.sending) return;
      this.sending = true;
      this.controlError = null;
      this.requestUpdate();
      try {
        await this.sendMessage(
          text,
          this.lastInputMode === 'voice_transcript' ? 'voice' : 'typed'
        );
        this.setMessage('');
        this.lastInputMode = 'text';
      } catch (error) {
        this.controlError =
          error instanceof Error
            ? error.message
            : 'Your message was not sent. Try again.';
      } finally {
        this.sending = false;
        this.requestUpdate();
      }
      return;
    }
    if (!text || !this.agent || this.startingSession) return;
    if (
      this.docked
        ? !this.liveEnabled
        : !getAgentControlState(this.agent).enabled
    )
      return;
    if (
      this.sessionControl?.delivery_preview?.state === 'unavailable' ||
      this.sessionControl?.reason_code === 'sidecar_update_required'
    ) {
      this.controlError =
        this.sessionControl.delivery_preview?.description ||
        this.sessionControl.reason;
      return;
    }
    if (
      this.startsNewSession &&
      ['claude_code', 'codex'].includes(this.agent.agent_kind ?? '')
    ) {
      const targetAgentId = this.agent.id;
      if (!this.startOptions) await this.loadDirectories();
      if (this.agent?.id !== targetAgentId) return;
      if (!this.startOptions) {
        this.controlError = 'Could not load start options. Try sending again.';
        return;
      }
    }

    // A turn typed into an ended session would go nowhere the operator can
    // see. Keep the text and ask where it should go instead.
    if (
      this.sessionId &&
      this.sessionEnded &&
      !['claude_code', 'codex'].includes(this.agent?.agent_kind ?? '')
    ) {
      this.endedGuardVisible = true;
      return;
    }

    if (this.docked && this.sessionId) return this.beginLive(text);
    const id = `pending-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const inputMode = this.lastInputMode;
    const targetSessionId = this.sessionId ?? null;
    // The target is fixed here, at Enter. Anything that moves the window
    // after this point (a control read, a takeover round trip, a session
    // switch) must not move the turn with it.
    const pending: PendingTalkMessage = {
      id,
      // Bound with the target before any await: a retry reuses it, so the
      // server answers with the first receipt instead of a second prompt.
      requestId: newRequestId(),
      text,
      at: new Date().toISOString(),
      state: 'sending',
      inputMode,
      targetSessionId,
      startNewSession: this.startsNewSession,
      legacyStart:
        this.startsNewSession &&
        !!this.startOptions &&
        !this.startOptions.capabilities.command_session
          ? 'pending'
          : undefined,
    };
    // The turn shows in the thread before the server has seen it: a chat that
    // swallows what you typed until a round trip finishes reads as broken.
    // Clearing the box now also means a second Enter cannot resend it.
    const attachmentIds = this.attachments.map((item) => item.attachment_id);
    if (attachmentIds.length) pending.attachmentIds = attachmentIds;
    this.setPending([...this.pending, pending]);
    this.setMessage('');
    this.historyCursor = null;
    // A first prompt has no session yet; it is recorded once the server
    // names the session it created (deliver), never under a shared key.
    if (targetSessionId) this.remember(targetSessionId, text);
    this.lastInputMode = 'text';
    // The turn owns its files from here: Retry resends them, and they are
    // never left in the composer to ride along with a later line.
    this.attachments = [];
    this.dropPreviews();
    await this.deliver(pending, pending.attachmentIds ?? []);
  }

  private async deliver(
    turn: PendingTalkMessage,
    attachmentIds: string[] = []
  ): Promise<boolean> {
    if (!this.agent) return false;
    const { id, text } = turn;
    const inputMode = turn.inputMode ?? 'text';
    const targetSessionId = turn.targetSessionId ?? null;
    const startNewSession = Boolean(turn.startNewSession);
    this.sending = true;
    this.controlError = null;
    const metadata = {
      source: 'preloop_console',
      requested_from: this.sourceContext,
    };
    try {
      // A session still driven by its local TUI ignores injected turns, so
      // claim it first. Already-remote sessions skip the extra round trip.
      if (this.controlMode === 'local' && !startNewSession) {
        await this.takeOverSession(targetSessionId, startNewSession);
        // Claimed even if the prompt below fails: Release must stay visible.
        this.controlChanged('claim');
      }
      const response =
        inputMode === 'voice_transcript'
          ? await sendAgentControlVoiceTranscript(this.agent.id, {
              transcript: text,
              client_request_id: turn.requestId,
              attachment_ids: attachmentIds,
              working_directory: this.workingDirectory || undefined,
              target_session_id: targetSessionId,
              start_new_session: startNewSession,
              metadata: {
                ...metadata,
                input_method: 'browser_speech_recognition',
              },
              voice: {
                locale: navigator.language || 'en-US',
                duration_ms: this.recognitionStartedAt
                  ? Date.now() - this.recognitionStartedAt
                  : undefined,
                transcript_source: 'browser_speech_recognition',
              },
            })
          : !startNewSession
            ? await sendAgentControlPrompt(this.agent.id, {
                message: text,
                working_directory: this.workingDirectory || undefined,
                target_session_id: targetSessionId,
                session_mode: targetSessionId ? 'existing' : 'current',
                start_new_session: false,
                metadata,
                ...(turn.requestId
                  ? { client_request_id: turn.requestId }
                  : {}),
                ...(attachmentIds.length
                  ? { attachment_ids: attachmentIds }
                  : {}),
              })
            : await sendAgentControlCommand(this.agent.id, {
                message: text,
                working_directory: this.workingDirectory || undefined,
                target_session_id: targetSessionId,
                session_mode: targetSessionId
                  ? 'existing'
                  : startNewSession
                    ? 'new'
                    : 'current',
                start_new_session: startNewSession,
                metadata,
                ...(turn.requestId
                  ? { client_request_id: turn.requestId }
                  : {}),
                ...(attachmentIds.length
                  ? { attachment_ids: attachmentIds }
                  : {}),
              });
      const queued = response.delivery === 'queued';
      const offline =
        typeof response.control_offline_reason === 'string' &&
        Boolean(response.control_offline_reason);
      this.statusMessage =
        startNewSession && !response.target_session_id
          ? 'Starting session…'
          : queued
            ? queuedLabel(response.queue_position, offline)
            : response.status === 'queued' || response.published
              ? 'Queued for delivery'
              : 'Delivered';
      if (queued) void this.refreshQueue();
      this.recognitionStartedAt = null;
      const commandId =
        typeof response.command_id === 'string'
          ? response.command_id
          : undefined;
      // A turn that started a new session belongs to the session the server
      // created for it, so the bubble follows the page there.
      // The server names the created session in `target_session_id`;
      // `runtime_session_id` is the agent's existing binding.
      const createdSessionId =
        startNewSession && typeof response.target_session_id === 'string'
          ? response.target_session_id
          : null;
      if (createdSessionId) this.remember(createdSessionId, text);
      this.setPending(
        this.pending.map((item) =>
          item.id === id
            ? {
                ...item,
                state: 'sent',
                deliveryMessage: startNewSession
                  ? undefined
                  : queued
                    ? queuedLabel(response.queue_position, offline)
                    : 'Sent',
                noteId: undefined,
                commandId,
                ...(createdSessionId
                  ? { targetSessionId: createdSessionId }
                  : {}),
              }
            : item
        )
      );
      if (commandId) this.followCommand(id, commandId);
      this.controlChanged('send');
      this.dispatchEvent(
        new CustomEvent(TALK_MESSAGE_SENT_EVENT, {
          detail: { response, pendingId: id },
          bubbles: true,
          composed: true,
        })
      );
      return true;
    } catch (error) {
      this.setPending(
        this.pending.map((item) =>
          item.id === id
            ? {
                ...item,
                state: 'failed',
                error:
                  error instanceof Error ? error.message : 'Failed to send',
              }
            : item
        )
      );
      this.statusMessage = null;
      // A refused prompt stays a failed prompt with Retry; it never turns
      // into a note.
      return false;
    } finally {
      this.sending = false;
    }
  }

  /**
   * Drop sent turns whose echo the thread now renders itself.
   *
   * A sent turn is matched by its command id against the ids the page found
   * in the reloaded timeline. One that has not been echoed yet stays on
   * screen: dropping it on every reload made a queued turn vanish until the
   * agent picked it up. A turn the server returned no id for cannot be
   * matched and is dropped on reload, as before.
   */
  public clearSentPending(echoedCommandIds: ReadonlySet<string>): void {
    const keep = this.pending.filter((item) => {
      // A note the timeline now shows (with its own "Read at" label) is
      // dropped, so it never renders twice. An unread note stays.
      if (item.noteId) return !echoedCommandIds.has(item.noteId);
      return (
        item.state !== 'sent' ||
        (item.commandId !== undefined && !echoedCommandIds.has(item.commandId))
      );
    });
    if (keep.length === this.pending.length) return;
    this.setPending(keep);
  }

  private renderEndedGuard() {
    if (!this.endedGuardVisible || !this.sessionEnded) return nothing;
    const alternative = this.liveAlternative;
    return html`
      <div class="ended-guard" role="alert" data-testid="ended-session-guard">
        <span>This session has ended. Your message was not sent.</span>
        ${
          alternative
            ? html`<sl-button
                size="small"
                data-testid="ended-switch"
                @click=${() =>
                  this.dispatchEvent(
                    new CustomEvent(TALK_SWITCH_SESSION_EVENT, {
                      detail: { sessionId: alternative.id },
                      bubbles: true,
                      composed: true,
                    })
                  )}
              >
                Switch to ${alternative.subject}
              </sl-button>`
            : nothing
        }
        ${
          this.agent?.supports_new_session !== false
            ? html`<sl-button
                size="small"
                data-testid="ended-new"
                @click=${() =>
                  this.dispatchEvent(
                    new CustomEvent(TALK_NEW_SESSION_EVENT, {
                      bubbles: true,
                      composed: true,
                    })
                  )}
              >
                Start new session
              </sl-button>`
            : nothing
        }
      </div>
    `;
  }

  private copyInstallCommand(command: string): void {
    void navigator.clipboard?.writeText(command);
    this.commandCopied = true;
    if (this.copyResetTimer !== null) window.clearTimeout(this.copyResetTimer);
    this.copyResetTimer = window.setTimeout(() => {
      this.commandCopied = false;
      this.copyResetTimer = null;
    }, 2000);
  }

  private renderDisabledHelp() {
    const hint = getAgentControlInstallHint(this.agent);
    return html`
      <div class="helptext" data-testid="composer-help">${hint.helptext}</div>
      ${
        hint.command
          ? html`
              <div class="install-command">
                <code>${hint.command}</code>
                <sl-icon-button
                  name=${this.commandCopied ? 'check2' : 'clipboard'}
                  label="Copy install command"
                  @click=${() => this.copyInstallCommand(hint.command!)}
                ></sl-icon-button>
              </div>
            `
          : nothing
      }
      <div class="helptext">
        <a href=${hint.docsUrl} target="_blank" rel="noopener noreferrer">
          Agent Control docs
        </a>
      </div>
    `;
  }

  /** Mode line, model and mode pickers, Stop (always shown) and Release. */
  private renderControlRow() {
    const models = controlOptions(this.agent, 'model');
    const modes = controlOptions(this.agent, 'mode');
    const hasSession = Boolean(this.sessionId);
    // Stop stays on screen; it is enabled only while a turn runs.
    const stopEnabled = this.turnRunning && this.canInterrupt;
    return html`<div class="control-row">
      ${this.docked && (this.attempt || (!this.turnRunning && this.agent?.control_online && this.sessionDrivable)) ? nothing : html`<span class="mode" data-testid="composer-mode">${this.modeLine}</span>`}
      ${
        models.length
          ? html`<sl-select
              size="small"
              hoist
              data-testid="composer-model"
              placeholder="Model"
              aria-label="Model"
              .value=${this.chosenModel}
              @sl-change=${(event: Event) =>
                void this.applySetting(
                  'set_model',
                  String((event.target as HTMLSelectElement).value)
                )}
            >
              ${models.map(
                (option) =>
                  html`<sl-option value=${option.id}
                    >${option.label}</sl-option
                  >`
              )}
            </sl-select>`
          : nothing
      }
      ${
        modes.length
          ? html`<sl-select
              size="small"
              hoist
              data-testid="composer-mode-picker"
              placeholder="Mode"
              aria-label="Mode"
              .value=${this.chosenMode}
              @sl-change=${(event: Event) =>
                void this.applySetting(
                  'set_mode',
                  String((event.target as HTMLSelectElement).value)
                )}
            >
              ${modes.map(
                (option) =>
                  html`<sl-option value=${option.id}
                    >${option.label}</sl-option
                  >`
              )}
            </sl-select>`
          : nothing
      }
      ${
        !this.docked && (hasSession || !this.startsNewSession)
          ? html`<sl-button
              size="small"
              variant=${stopEnabled ? 'danger' : 'default'}
              data-testid="composer-stop"
              ?disabled=${!stopEnabled}
              @click=${() => void this.interruptSession()}
            >
              <sl-icon slot="prefix" name="stop-fill"></sl-icon>
              Stop
            </sl-button>`
          : nothing
      }
      ${
        this.canRelease && !this.docked
          ? html`<sl-button
              size="small"
              @click=${() => void this.releaseSession()}
            >
              Release
            </sl-button>`
          : nothing
      }
    </div>`;
  }

  private renderQueue() {
    if (!this.queue.length) return nothing;
    const offline = this.agent?.control_online === false;
    return html`<div
      class="queue"
      role="status"
      aria-label="Queued prompts"
      data-testid="composer-queue"
    >
      ${this.queue.map(
        (item) =>
          html`<div class="queue-item" data-testid="queued-prompt">
            <span class="queue-badge"
              >${this.docked ? 'Queued #' + item.position : queuedLabel(item.position, offline)}</span
            >
            <span>${item.text}</span>
            <sl-icon-button
              name="x-lg"
              label="Cancel queued prompt"
              data-testid="queued-cancel"
              @click=${() => void this.cancelQueued(item.command_id)}
            ></sl-icon-button>
          </div>`
      )}
    </div>`;
  }

  private renderAttachments() {
    if (!this.attachments.length) return nothing;
    return html`<div class="attachments" data-testid="composer-attachments">
      ${this.attachments.map(
        (item) =>
          html`<div class="attachment">
            ${
              this.previews.has(item.attachment_id)
                ? html`<img
                    class="attachment-thumb"
                    data-testid="attachment-thumb"
                    src=${this.previews.get(item.attachment_id)!}
                    alt=${item.filename}
                  />`
                : html`<sl-icon
                    name=${item.content_type.startsWith('image/') ? 'image' : 'file-earmark'}
                  ></sl-icon>`
            }
            <span>${item.filename}</span>
            <sl-icon-button
              name="x-lg"
              label=${`Remove ${item.filename}`}
              @click=${() => {
                this.attachments = this.attachments.filter(
                  (other) => other.attachment_id !== item.attachment_id
                );
                this.dropPreviews(item.attachment_id);
              }}
            ></sl-icon-button>
          </div>`
      )}
    </div>`;
  }

  render() {
    const state = getAgentControlState(this.agent);
    const hint = getAgentControlInstallHint(this.agent);
    const enabled = this.sendMessage
      ? !this.transportDisabled
      : this.docked
        ? this.liveEnabled
        : state.enabled;
    const microphoneAvailable =
      !this.sendMessage &&
      !this.herdr &&
      this.agent?.supports_voice !== false &&
      (this.localSpeechRecognitionAvailable || this.serverPathAvailable);
    const live = this.startupRecovery
      ? this.capture.phase === 'listening' || this.recordingFallback
      : this.voiceActive;
    const micLabel = this.recordingStarting
      ? 'Cancel recording'
      : this.recordingFallback
        ? 'Stop and transcribe'
        : this.voiceActive
          ? 'Stop dictation'
          : 'Dictate';

    const showControlRow = !this.sendMessage && this.controlRowVisible;
    const menu = this.sendMessage ? [] : this.menuCommands;
    const accept =
      this.sendMessage || this.herdr ? '' : attachmentAccept(this.agent);
    return html`
      ${
        !this.sendMessage &&
        (!this.docked || (this.sessionId && this.sessionDrivable))
          ? html`<div
              class="delivery-target"
              data-testid="talk-delivery-target"
              role="status"
            >
              <span
                >${this.sessionId ? `To: ${this.sessionSubject || this.sessionId.slice(0, 8)}` : 'New session'}</span
              >
              <span
                >${
                  this.sessionId
                    ? this.deliveryTargetLine
                    : this.startsNewSession
                      ? 'Next message starts a new session'
                      : 'Starting a session is unavailable'
                }</span
              >
            </div>`
          : nothing
      }
      ${
        !this.sendMessage && this.startsNewSession
          ? html`
              <talk-start-picker
                .options=${this.startOptions}
                .directory=${this.workingDirectory}
                .runtime=${this.agent?.agent_kind ?? ''}
                @focusin=${() => {
                  if (!this.startOptions) void this.loadDirectories();
                }}
                @directory-selected=${(event: CustomEvent<string>) => {
                  this.workingDirectory = event.detail;
                }}
              ></talk-start-picker>
            `
          : nothing
      }
      ${showControlRow && this.routingKnown ? this.renderControlRow() : nothing}
      ${showControlRow || this.docked ? this.renderQueue() : nothing}
      ${this.docked ? this.renderReceipt() : nothing}
      ${this.renderAttachments()}
      ${
        menu.length
          ? html`<talk-command-menu
              .commands=${menu}
              .activeIndex=${Math.min(this.menuIndex, menu.length - 1)}
              @talk-command-pick=${(
                event: CustomEvent<{ name: TalkCommandName }>
              ) => {
                event.stopPropagation();
                this.runCommand(event.detail.name);
              }}
            ></talk-command-menu>`
          : nothing
      }
      ${this.renderVoiceOffer(enabled && microphoneAvailable)}
      <div class="input-row">
        <sl-textarea
          data-testid="composer-input"
          resize=${this.dockHidden || !this.nativeSizing ? 'none' : 'auto'}
          rows=${(this.docked && !this.dockHidden) || !this.nativeSizing ? 1 : 2}
          label=${`Message ${this.transportLabel || this.agent?.display_name || 'agent'}`}
          placeholder=${
            this.sendMessage && this.transportPlaceholder
              ? this.transportPlaceholder
              : enabled
                ? `Message ${this.transportLabel || this.agent?.display_name || 'this agent'}`
                : this.sendMessage
                  ? 'Sending is not available right now'
                  : hint.placeholder
          }
          .value=${this.message}
          ?disabled=${!enabled}
          @sl-input=${(event: Event) => {
            if (this.listening) {
              // A manual edit takes precedence over any pending recognition.
              this.cancelVoice();
              this.statusMessage = 'Dictation stopped while you edited.';
            }
            this.setMessage((event.target as HTMLTextAreaElement).value);
            if (this.voiceActive) this.voiceBase = this.message;
            this.historyCursor = null;
            // A reviewed, edited transcript of a hosted conversation is
            // still dictated; clearing the field starts a typed draft.
            if (!this.sendMessage || !this.message) this.lastInputMode = 'text';
          }}
          @keydown=${(event: KeyboardEvent) => this.handleKeydown(event)}
        ></sl-textarea>
        ${
          enabled && microphoneAvailable
            ? html`
                <sl-tooltip
                  content=${micLabel}
                  ?disabled=${this.startupRecovery && (this.voiceConsent || !!this.voiceError)}
                >
                  <sl-button
                    size="medium"
                    circle
                    class="mic"
                    data-testid="composer-mic"
                    aria-label=${micLabel}
                    aria-pressed=${live ? 'true' : 'false'}
                    ?disabled=${this.transcribing}
                    variant=${live ? 'danger' : 'default'}
                    @click=${() => this.toggleVoice()}
                  >
                    <sl-icon
                      name=${live ? 'mic-mute' : this.voiceActive ? 'stop-fill' : 'mic'}
                    ></sl-icon>
                  </sl-button>
                </sl-tooltip>
              `
            : nothing
        }
        ${
          enabled && this.sendMessage && this.dictate
            ? html`<sl-button
                size="medium"
                circle
                aria-label="Dictate a request"
                data-testid="composer-dictate"
                @click=${() => void this.hostedDictation()}
              >
                <sl-icon name="mic"></sl-icon>
              </sl-button>`
            : nothing
        }
        ${
          enabled && accept
            ? html`
                <input
                  type="file"
                  multiple
                  aria-label="Attach files"
                  accept=${accept}
                  data-testid="composer-file-input"
                  @change=${(event: Event) =>
                    void this.attachFiles(
                      (event.target as HTMLInputElement).files
                    )}
                />
                <sl-tooltip content="Attach files">
                  <sl-button
                    size="medium"
                    circle
                    data-testid="composer-attach"
                    ?loading=${this.uploading}
                    @click=${() => this.fileInput?.click()}
                  >
                    <sl-icon name="paperclip" label="Attach files"></sl-icon>
                  </sl-button>
                </sl-tooltip>
              `
            : nothing
        }
        <sl-button
          variant="primary"
          data-testid="composer-send"
          ?loading=${this.sending}
          ?disabled=${!enabled || this.blocked || this.checking || this.startingSession || !this.message.trim()}
          @click=${() => void this.send()}
        >
          Send
        </sl-button>
      </div>

      ${
        enabled
          ? html`<div
              class="hint"
              ?hidden=${this.docked && !!this.attempt && !this.statusMessage}
            >
              ${
                this.docked
                  ? this.attempt
                    ? nothing
                    : 'Enter sends. Shift+Enter adds a line.'
                  : html`Enter sends. Shift+Enter adds a new line. / for
                    commands.${this.canInterrupt ? ' Esc interrupts.' : nothing}`
              }${
                this.statusMessage
                  ? html`${this.docked && this.attempt ? '' : ' · '}<span
                        role=${this.startupRecovery && this.listening ? 'status' : nothing}
                        >${this.statusMessage}</span
                      >`
                  : nothing
              }
            </div>`
          : this.sendMessage
            ? this.transportNotice
              ? html`<div class="helptext">${this.transportNotice}</div>`
              : nothing
            : this.docked
              ? html`<div class="helptext" role="status">
                  ${this.sessionControlFailed ? 'Could not check delivery.' : this.sessionControl ? 'The control channel could not be verified. Reconnect the agent and retry.' : 'Checking delivery…'}${this.sessionControlFailed ? html`<sl-button size="small" @click=${() => this.loadSessionControl()}>Retry</sl-button>` : nothing}
                </div>`
              : this.renderDisabledHelp()
      }
      ${this.renderEndedGuard()}
      ${
        this.controlError
          ? html`<div class="error" role="alert">${this.controlError}</div>`
          : nothing
      }
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'talk-composer': TalkComposer;
  }
}
