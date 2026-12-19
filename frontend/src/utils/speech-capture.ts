/**
 * Speech to editable text, shared by every place the console takes dictation.
 *
 * `SpeechCapture` shows listening only when the browser signals recognition.
 * A grant without recognition times out, while a prompt can wait. Stop keeps
 * the last final words. An empty result or failure gives the person a way to
 * recover. Cancelled captures ignore any late callbacks.
 *
 * `AudioRecording` is the opt-in server path: it records only after the
 * person chose it, releases the microphone on stop or cancel, and hands back
 * the audio for an explicit upload. It never uploads by itself.
 *
 * `watchPageLeave` reports the person leaving (tab hidden, page hidden or
 * frozen, including a page kept in the back-forward cache) so every surface
 * ends capture the same way, and never restarts it by itself on return.
 */
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';

interface RecognitionAlternative {
  transcript: string;
}

export interface RecognitionResult {
  isFinal: boolean;
  0: RecognitionAlternative;
}

export interface RecognitionResultEvent {
  resultIndex: number;
  results: ArrayLike<RecognitionResult>;
}

export interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: RecognitionResultEvent) => void) | null;
  onerror: ((event: { error?: string }) => void) | null;
  onend: (() => void) | null;
  onstart?: (() => void) | null;
  onaudiostart?: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

export type RecognitionConstructor = new () => SpeechRecognitionLike;

/** The browser's speech recognition, when it has one. */
export function speechRecognition(): RecognitionConstructor | null {
  const scope = window as unknown as {
    SpeechRecognition?: RecognitionConstructor;
    webkitSpeechRecognition?: RecognitionConstructor;
  };
  return scope.SpeechRecognition ?? scope.webkitSpeechRecognition ?? null;
}

/** Why a capture ended without usable words. */
export type SpeechFailure =
  | 'denied'
  | 'disabled'
  | 'device'
  | 'network'
  | 'language'
  | 'startup'
  | 'no-speech'
  | 'unsupported'
  | 'failed';

export type CapturePhase =
  'idle' | 'starting' | 'listening' | 'stopping' | 'done' | 'failed';

export interface CaptureSnapshot {
  phase: CapturePhase;
  /** Observed while starting. A grant alone never means we are listening. */
  permission: PermissionState | null;
  /** Final words of this capture, without the earlier draft. */
  final: string;
  /** Words the browser may still revise. */
  interim: string;
  failure: SpeechFailure | null;
}

/** What to tell the person for each failure, and whether retrying can help. */
export const FAILURE_COPY: Record<
  SpeechFailure,
  { message: string; retry: boolean }
> = {
  denied: {
    message:
      'Microphone access is blocked. Allow it for this site in the browser settings, then try again, or type instead.',
    retry: true,
  },
  disabled: {
    message: 'Speech recognition is turned off in this browser. Type instead.',
    retry: false,
  },
  device: {
    message:
      'No microphone is available. Connect one and try again, or type instead.',
    retry: true,
  },
  network: {
    message:
      "The browser's speech service could not be reached. Check the connection and try again, or type instead.",
    retry: true,
  },
  language: {
    message: 'Speech recognition does not support your browser language.',
    retry: false,
  },
  startup: {
    message: 'Dictation didn’t start. Try again or type instead.',
    retry: true,
  },
  'no-speech': {
    message: 'No speech was heard. Try again, or type instead.',
    retry: true,
  },
  unsupported: {
    message: 'This browser cannot turn speech into text. Type instead.',
    retry: false,
  },
  failed: {
    message: 'Dictation stopped unexpectedly. Try again, or type instead.',
    retry: true,
  },
};

/** Some browsers cannot report microphone access, even after a grant. */
export function startupMessage(permission: PermissionState | null): string {
  if (permission === 'granted')
    return 'Microphone allowed. Waiting for dictation to start…';
  return 'Waiting for dictation. Allow the microphone if asked. Press Stop to retry, or type instead.';
}

/**
 * Observe access without asking for it. Some browsers miss the change
 * event when the prompt closes. Focus is a reason to check again only.
 */
function watchMicrophone(
  onState: (state: PermissionState) => void,
  onTimeout: () => void
): () => void {
  let status: PermissionStatus | undefined;
  let state: PermissionState | undefined;
  let deadline: number | undefined;
  let recheck: number | undefined;
  let closed = false;
  let requested = 0;
  let applied = 0;

  const read = (): void => {
    if (closed || !status || state === status.state) return;
    state = status.state;
    window.clearTimeout(deadline);
    if (state === 'granted') {
      deadline = window.setTimeout(() => {
        if (closed) return;
        // A permission reset can also lose its change event.
        if (status?.state === 'granted') onTimeout();
        else read();
      }, 8000);
    }
    onState(state);
  };
  const changed = (): void => {
    // A live change supersedes any earlier query still in flight.
    applied = requested;
    read();
  };
  const query = async (): Promise<void> => {
    const id = ++requested;
    let next: PermissionStatus;
    try {
      next = await navigator.permissions.query({
        name: 'microphone' as PermissionName,
      });
    } catch {
      // Unsupported or unavailable. Leave Stop available for manual recovery.
      return;
    }
    if (closed || id <= applied || !next) return;
    applied = id;
    if (status !== next) {
      status?.removeEventListener?.('change', changed);
      status = next;
      status.addEventListener?.('change', changed);
    }
    read();
  };
  const focus = (): void => {
    read();
    if (closed) return;
    void query();
    // Focus can precede the browser publishing its new permission state.
    window.clearTimeout(recheck);
    recheck = window.setTimeout(() => {
      if (closed) return;
      read();
      if (state === 'prompt') void query();
    }, 500);
  };
  window.addEventListener('focus', focus);
  void query();
  return () => {
    closed = true;
    window.clearTimeout(deadline);
    window.clearTimeout(recheck);
    window.removeEventListener('focus', focus);
    status?.removeEventListener?.('change', changed);
  };
}

const ERROR_FAILURE: Record<string, SpeechFailure> = {
  'not-allowed': 'denied',
  'service-not-allowed': 'disabled',
  'audio-capture': 'device',
  network: 'network',
  'language-not-supported': 'language',
  'no-speech': 'no-speech',
};

/** Join an existing draft and new words with one space. */
export function joinDraft(draft: string, words: string): string {
  const before = draft.trimEnd();
  const after = words.trim();
  if (!before) return after;
  if (!after) return before;
  return `${before} ${after}`;
}

export interface SpeechCaptureOptions {
  onChange: (snapshot: CaptureSnapshot) => void;
  lang?: string;
  continuous?: boolean;
  /** How long Stop waits for the last results before keeping what it has. */
  drainMs?: number;
  Recognition?: RecognitionConstructor | null;
  /** The classic Talk composer keeps its existing permission flow. */
  monitorStartup?: boolean;
  /** Adjust the recognizer before it starts (for example on-device only). */
  configure?: (recognition: SpeechRecognitionLike) => void;
}

/** One dictation: start, listen, then stop (drain) or abort (discard). */
export class SpeechCapture {
  phase: CapturePhase = 'idle';
  failure: SpeechFailure | null = null;
  private finals: string[] = [];
  private interim = '';
  private recognition: SpeechRecognitionLike | null = null;
  private generation = 0;
  private timer: number | null = null;
  private permission: PermissionState | null = null;
  private unwatch?: () => void;

  constructor(private readonly options: SpeechCaptureOptions) {}

  /** Final words of this capture. */
  get final(): string {
    return this.finals.filter(Boolean).join(' ').trim();
  }

  /** Everything heard so far, final first. */
  get text(): string {
    return joinDraft(this.final, this.interim);
  }

  snapshot(): CaptureSnapshot {
    return {
      phase: this.phase,
      permission: this.permission,
      final: this.final,
      interim: this.interim,
      failure: this.failure,
    };
  }

  /** Begin a capture. Returns false when it could not start. */
  start(): boolean {
    this.abort();
    const Recognition =
      this.options.Recognition === undefined
        ? speechRecognition()
        : this.options.Recognition;
    this.finals = [];
    this.interim = '';
    this.failure = null;
    if (!Recognition) return this.fail('unsupported');
    if (typeof navigator !== 'undefined' && navigator.onLine === false)
      return this.fail('network');
    let recognition: SpeechRecognitionLike;
    try {
      recognition = new Recognition();
    } catch {
      return this.fail('unsupported');
    }
    this.recognition = recognition;
    try {
      recognition.continuous = this.options.continuous ?? true;
      recognition.interimResults = true;
      recognition.lang =
        this.options.lang ||
        (typeof navigator !== 'undefined' && navigator.language) ||
        'en-US';
      this.options.configure?.(recognition);
      this.bind(recognition);
    } catch (error) {
      return this.fail(mediaFailure(error));
    }
    this.phase = 'starting';
    this.emit();
    if (this.recognition !== recognition) return false;
    try {
      recognition.start();
    } catch (error) {
      return this.fail(mediaFailure(error));
    }
    // Keep start() on the user gesture, even if the permission query hangs.
    if (
      this.options.monitorStartup !== false &&
      this.recognition === recognition &&
      this.phase === 'starting'
    ) {
      this.unwatch = watchMicrophone(
        (state) => {
          if (state === 'denied') {
            this.fail('denied');
            return;
          }
          this.permission = state;
          this.emit();
        },
        () => this.fail('startup')
      );
    }
    return true;
  }

  private endStartup(): void {
    this.unwatch?.();
    this.unwatch = undefined;
    this.permission = null;
  }

  private bind(recognition: SpeechRecognitionLike): void {
    const generation = this.generation;
    const live = (): boolean => generation === this.generation;
    const heard = (): void => {
      if (!live()) return;
      if (this.phase === 'starting') {
        this.endStartup();
        this.phase = 'listening';
      }
      if (this.phase === 'listening') {
        // Time only empty listening, never the permission prompt, words in
        // progress or the final-result drain. Empty events don't restart it.
        if (this.text) this.clearTimer();
        else if (this.timer === null)
          this.timer = window.setTimeout(() => {
            if (live() && this.phase === 'listening' && !this.text) this.stop();
          }, 20_000);
      }
      this.emit();
    };
    recognition.onstart = recognition.onaudiostart = () => {
      if (this.phase === 'starting') heard();
    };
    recognition.onresult = (event) => {
      if (!live()) return;
      this.collect(event);
      heard();
    };
    recognition.onerror = (event) => {
      if (!live()) return;
      const code = event?.error ?? '';
      const failure = ERROR_FAILURE[code] ?? 'failed';
      // Words already heard survive a late hiccup; a refusal never does.
      if (
        this.text &&
        (failure === 'no-speech' ||
          failure === 'network' ||
          failure === 'failed')
      ) {
        this.settle();
        return;
      }
      this.fail(failure);
    };
    recognition.onend = () => {
      if (!live()) return;
      this.settle();
    };
  }

  /**
   * Stop listening but keep collecting the final words the browser still
   * delivers, until it ends or the drain time runs out.
   */
  stop(): void {
    if (!this.recognition) return;
    if (this.phase === 'stopping') return;
    // Before listening starts there is nothing to drain. Cancel permission
    // immediately so a late grant cannot start a new capture during Stop.
    if (this.phase === 'starting') {
      this.fail(
        this.options.monitorStartup === false ? 'no-speech' : 'startup'
      );
      return;
    }
    const generation = this.generation;
    this.clearTimer();
    this.phase = 'stopping';
    this.emit();
    try {
      this.recognition.stop();
    } catch {
      // Already stopped; settle below.
    }
    if (generation !== this.generation) return;
    this.timer = window.setTimeout(() => {
      if (generation === this.generation && this.phase === 'stopping')
        this.settle();
    }, this.options.drainMs ?? 1500);
  }

  /**
   * The person left the page: end at once, keep the words already heard
   * (as a finished capture) and ignore anything the browser sends later.
   * Returns whether a capture was running.
   */
  interrupt(): boolean {
    if (
      this.phase !== 'starting' &&
      this.phase !== 'listening' &&
      this.phase !== 'stopping'
    )
      return false;
    const words = this.text;
    this.abort();
    if (words) {
      this.finals = [words];
      this.phase = 'done';
    }
    this.emit();
    return true;
  }

  /** Discard this capture; late callbacks are ignored. */
  abort(): void {
    this.release();
    if (this.phase !== 'idle') {
      this.phase = 'idle';
      this.finals = [];
      this.interim = '';
    }
  }

  private collect(event: RecognitionResultEvent): void {
    let interim = '';
    const start = Math.max(0, event.resultIndex ?? 0);
    for (let i = start; i < event.results.length; i++) {
      const result = event.results[i];
      const words = result?.[0]?.transcript?.trim() ?? '';
      if (result?.isFinal) {
        // Keyed by index: a result delivered twice is stored once.
        this.finals[i] = words;
      } else if (words) interim = joinDraft(interim, words);
    }
    this.dedupeCumulative();
    this.interim = interim;
  }

  /**
   * Some mobile browsers repeat every earlier final at the start of the next
   * one. Keep only the longest form so the draft never doubles.
   */
  private dedupeCumulative(): void {
    const kept = this.finals.map((words) => words ?? '');
    for (let i = 1; i < kept.length; i++) {
      for (let j = 0; j < i; j++) {
        if (kept[j] && kept[i].startsWith(kept[j]) && kept[i] !== kept[j])
          kept[j] = '';
      }
    }
    this.finals = kept;
  }

  /** End with the words heard; interim words become final. */
  private settle(): void {
    const words = this.text;
    if (!words) {
      this.fail(this.phase === 'starting' ? 'failed' : 'no-speech');
      return;
    }
    this.release();
    this.finals = [words];
    this.interim = '';
    this.phase = 'done';
    this.emit();
  }

  private clearTimer(): void {
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
  }

  private release(): void {
    // Invalidate queued callbacks before abort can deliver its own events.
    this.generation++;
    this.endStartup();
    this.clearTimer();
    const recognition = this.recognition;
    this.recognition = null;
    if (!recognition) return;
    try {
      recognition.onresult = recognition.onerror = recognition.onend = null;
      recognition.onstart = recognition.onaudiostart = null;
    } catch {
      // Read-only recognizer. Queued callbacks still check the generation.
    }
    try {
      recognition.abort();
    } catch {
      // Already stopped.
    }
  }

  private fail(failure: SpeechFailure): false {
    this.release();
    this.finals = [];
    this.interim = '';
    this.failure = failure;
    this.phase = 'failed';
    this.emit();
    return false;
  }

  private emit(): void {
    this.options.onChange(this.snapshot());
  }
}

const RECORDING_TYPES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/ogg;codecs=opus',
  'audio/ogg',
  'audio/mp4',
  'audio/wav',
  'audio/flac',
  'audio/mpeg',
];

/** Older recorders pick their own type. Null means no supported format. */
function recordingType(): string | null {
  if (!MediaRecorder.isTypeSupported) return '';
  return (
    RECORDING_TYPES.find((type) => MediaRecorder.isTypeSupported(type)) ?? null
  );
}

/** Match the upload name to the actual container, including codec parameters. */
export function recordingFilename(audio: Blob, stem: string): string {
  const type = audio.type.split(';')[0].trim();
  const extension = type === 'audio/mpeg' ? 'mp3' : type.split('/')[1];
  return `${stem}.${extension || 'bin'}`;
}

/** Whether this browser can record audio for the opt-in server path. */
export function audioRecordingAvailable(): boolean {
  return (
    typeof navigator !== 'undefined' &&
    Boolean(navigator.mediaDevices?.getUserMedia) &&
    typeof MediaRecorder !== 'undefined' &&
    recordingType() !== null
  );
}

/** Map a getUserMedia rejection to a failure the person can act on. */
export function mediaFailure(error: unknown): SpeechFailure {
  const name = (error as { name?: string } | null)?.name ?? '';
  if (name === 'NotAllowedError' || name === 'SecurityError') return 'denied';
  if (
    name === 'NotFoundError' ||
    name === 'NotReadableError' ||
    name === 'OverconstrainedError'
  )
    return 'device';
  return 'failed';
}

/**
 * A recording the person chose to send for server transcription. Holds the
 * microphone only between start and stop or cancel, and never uploads.
 */
export class AudioRecording {
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private chunks: Blob[] = [];
  private generation = 0;
  private finished: ((audio: Blob | null) => void) | null = null;
  private stopTimer: number | null = null;
  /** Set when the microphone was lost while recording. */
  onDeviceLost: (() => void) | null = null;

  get active(): boolean {
    return this.recorder !== null;
  }

  async start(): Promise<void> {
    this.cancel();
    const mimeType = recordingType();
    if (mimeType === null)
      throw new DOMException(
        'No supported recording format',
        'NotSupportedError'
      );
    const generation = ++this.generation;
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    if (generation !== this.generation) {
      for (const track of stream.getTracks()) track.stop();
      throw new DOMException('Cancelled', 'AbortError');
    }
    this.stream = stream;
    this.chunks = [];
    for (const track of stream.getTracks())
      track.addEventListener('ended', () => {
        if (generation === this.generation) this.onDeviceLost?.();
      });
    try {
      const recorder = new MediaRecorder(
        stream,
        mimeType ? { mimeType } : undefined
      );
      recorder.ondataavailable = (event: BlobEvent) => {
        if (generation === this.generation && event.data.size > 0)
          this.chunks.push(event.data);
      };
      recorder.onstop = () => {
        if (generation !== this.generation) return;
        if (!this.finished) {
          this.cancel();
          this.onDeviceLost?.();
          return;
        }
        const audio = this.chunks.length
          ? new Blob(this.chunks, {
              type: this.chunks[0]?.type || recorder.mimeType || mimeType,
            })
          : null;
        this.finish(audio);
      };
      // A recorder that fails mid-recording keeps nothing and says so once.
      recorder.onerror = () => {
        if (generation !== this.generation) return;
        this.cancel();
        this.onDeviceLost?.();
      };
      this.recorder = recorder;
      recorder.start();
    } catch (error) {
      // Setup failed: release the microphone now, not at a later cancel.
      if (generation === this.generation) this.cancel();
      throw error;
    }
  }

  /** Stop and hand back the audio (null when nothing was recorded). */
  stop(): Promise<Blob | null> {
    const recorder = this.recorder;
    if (!recorder || this.finished) return Promise.resolve(null);
    return new Promise((resolve) => {
      this.finished = resolve;
      // Some recorders neither finish nor report an error. Never upload
      // partial data or leave the review step waiting for a lost event.
      this.stopTimer = window.setTimeout(() => this.finish(null), 5000);
      try {
        recorder.stop();
      } catch {
        this.finish(null);
      }
    });
  }

  /** Drop the recording and release the microphone. Nothing is kept. */
  cancel(): void {
    const recorder = this.recorder;
    this.finish(null);
    if (recorder && recorder.state !== 'inactive') {
      try {
        recorder.stop();
      } catch {
        // Already stopped.
      }
    }
  }

  private finish(audio: Blob | null): void {
    this.generation++;
    if (this.stopTimer !== null) window.clearTimeout(this.stopTimer);
    this.stopTimer = null;
    this.recorder = null;
    this.chunks = [];
    const done = this.finished;
    this.finished = null;
    for (const track of this.stream?.getTracks() ?? []) track.stop();
    this.stream = null;
    done?.(audio);
  }
}

/**
 * Whether the person may use the opt-in server path. The transcription
 * endpoint requires `view_ai_models`; offering the path without it would
 * only end in a refusal after recording. Before identity resolves, no.
 */
export function serverTranscriptionAllowed(): boolean {
  const session = currentConsoleSession();
  return (
    session !== null && hasPermission(session.permissions, 'view_ai_models')
  );
}

/**
 * What to tell the person when the account's speech model could not
 * transcribe a recording. Each message says what to do next; nothing is
 * retried or sent again by itself.
 */
export function serverFailureMessage(error: unknown): string {
  const status = (error as { status?: number } | null)?.status;
  if (status === 404)
    return 'This account has no speech model to transcribe with. An admin can add one in Models. Type instead for now.';
  if (status === 403)
    return "You do not have access to this account's speech model. Type instead.";
  if (status === 413)
    return 'The recording is too long to transcribe. Record a shorter one, or type instead.';
  if (status === 400)
    return 'The speech model could not read the recording. Try again, or type instead.';
  return "This account's speech model did not answer. Try again, or type instead.";
}

/** Why capture ended because the person left. */
export type LeaveReason = 'hidden' | 'pagehide';

/**
 * Call `onLeave` when the tab is hidden or the page is hidden or frozen
 * (navigating away, closing, or entering the back-forward cache). A window
 * blur alone is not leaving: browser permission prompts blur the window.
 * Returns the release.
 */
export function watchPageLeave(
  onLeave: (reason: LeaveReason) => void
): () => void {
  const hidden = (): void => {
    if (document.visibilityState === 'hidden') onLeave('hidden');
  };
  const pagehide = (): void => onLeave('pagehide');
  document.addEventListener('visibilitychange', hidden);
  window.addEventListener('pagehide', pagehide);
  document.addEventListener('freeze', pagehide);
  return () => {
    document.removeEventListener('visibilitychange', hidden);
    window.removeEventListener('pagehide', pagehide);
    document.removeEventListener('freeze', pagehide);
  };
}

let browserSpeechAccepted = false;

/**
 * The person read how browser transcription works and chose it, once per
 * page load. Until then a surface explains it before any capture starts.
 */
export const browserSpeechConsent = {
  get given(): boolean {
    return browserSpeechAccepted;
  },
  give(): void {
    browserSpeechAccepted = true;
  },
  /** Tests only: forget the choice. */
  reset(): void {
    browserSpeechAccepted = false;
  },
};
