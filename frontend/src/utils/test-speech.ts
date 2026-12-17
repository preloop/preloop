/**
 * Synthetic speech recognition for tests. Nothing here touches a microphone
 * or a speech service: every event is fired by the test.
 */
import type {
  RecognitionResultEvent,
  SpeechRecognitionLike,
} from './speech-capture';

export class FakeRecognition implements SpeechRecognitionLike {
  static instances: FakeRecognition[] = [];
  static get last(): FakeRecognition | undefined {
    return FakeRecognition.instances[FakeRecognition.instances.length - 1];
  }
  continuous = false;
  interimResults = false;
  lang = '';
  onresult: ((event: RecognitionResultEvent) => void) | null = null;
  onerror: ((event: { error?: string }) => void) | null = null;
  onend: (() => void) | null = null;
  onstart: (() => void) | null = null;
  onaudiostart: (() => void) | null = null;
  started = 0;
  stopped = 0;
  aborted = 0;
  /** End right away on stop(), as a browser does with nothing pending. */
  endOnStop = false;
  private results: { isFinal: boolean; 0: { transcript: string } }[] = [];

  constructor() {
    FakeRecognition.instances.push(this);
  }
  start(): void {
    this.started++;
  }
  stop(): void {
    this.stopped++;
    if (this.endOnStop) this.onend?.();
  }
  abort(): void {
    this.aborted++;
  }
  /** The person allowed the microphone and audio began. */
  allow(): void {
    this.onstart?.();
    this.onaudiostart?.();
  }
  /** Revise the last result while interim, or add a new one. */
  say(words: string, isFinal = true): void {
    const last = this.results[this.results.length - 1];
    const index =
      last && !last.isFinal ? this.results.length - 1 : this.results.length;
    this.results[index] = { isFinal, 0: { transcript: words } };
    this.onresult?.({ resultIndex: index, results: [...this.results] });
  }
  fail(error: string): void {
    this.onerror?.({ error });
  }
  end(): void {
    this.onend?.();
  }
}

/** Install the fake as window.SpeechRecognition; returns the restore. */
export function installFakeRecognition(): () => void {
  const scope = window as unknown as Record<string, unknown>;
  const saved = [
    Object.getOwnPropertyDescriptor(window, 'SpeechRecognition'),
    Object.getOwnPropertyDescriptor(window, 'webkitSpeechRecognition'),
  ] as const;
  FakeRecognition.instances = [];
  Object.defineProperty(window, 'SpeechRecognition', {
    configurable: true,
    writable: true,
    value: FakeRecognition,
  });
  return () => {
    for (const [name, old] of [
      ['SpeechRecognition', saved[0]],
      ['webkitSpeechRecognition', saved[1]],
    ] as const) {
      if (old) Object.defineProperty(window, name, old);
      else Reflect.deleteProperty(scope, name);
    }
  };
}

/** Remove speech recognition entirely; returns the restore. */
export function removeRecognition(): () => void {
  const restore = installFakeRecognition();
  Reflect.deleteProperty(window, 'SpeechRecognition');
  Reflect.deleteProperty(window, 'webkitSpeechRecognition');
  return restore;
}

/** An inert track and stream: no audio device is opened. */
export class FakeTrack extends EventTarget {
  stopped = false;
  stop(): void {
    this.stopped = true;
  }
}

export class FakeMediaRecorder {
  static last: FakeMediaRecorder | undefined;
  state: 'inactive' | 'recording' = 'inactive';
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: ((event: Event) => void) | null = null;
  constructor(readonly stream: unknown) {
    FakeMediaRecorder.last = this;
  }
  start(): void {
    this.state = 'recording';
  }
  stop(): void {
    if (this.state === 'inactive') return;
    this.state = 'inactive';
    this.ondataavailable?.({
      data: new Blob(['synthetic'], { type: 'audio/webm' }),
    });
    this.onstop?.(new Event('stop'));
  }
}

/**
 * Install an inert getUserMedia and MediaRecorder. `deny` makes the
 * permission request reject. Returns the tracks handed out and a restore.
 */
export function installFakeRecorder(deny?: string): {
  tracks: FakeTrack[];
  requests: () => number;
  restore: () => void;
} {
  const tracks: FakeTrack[] = [];
  let requests = 0;
  const media = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices');
  const recorder = Object.getOwnPropertyDescriptor(window, 'MediaRecorder');
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      getUserMedia: async () => {
        requests++;
        if (deny) throw new DOMException('synthetic', deny);
        const track = new FakeTrack();
        tracks.push(track);
        return { getTracks: () => [track] };
      },
    },
  });
  Object.defineProperty(window, 'MediaRecorder', {
    configurable: true,
    writable: true,
    value: FakeMediaRecorder,
  });
  return {
    tracks,
    requests: () => requests,
    restore: () => {
      if (media) Object.defineProperty(navigator, 'mediaDevices', media);
      else Reflect.deleteProperty(navigator, 'mediaDevices');
      if (recorder) Object.defineProperty(window, 'MediaRecorder', recorder);
      else Reflect.deleteProperty(window, 'MediaRecorder');
    },
  };
}
