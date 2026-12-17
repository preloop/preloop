/**
 * Synthetic speech recognition for tests. Nothing here touches a microphone
 * or a speech service: every event is fired by the test.
 */
import type {
  RecognitionResultEvent,
  SpeechRecognitionLike,
} from './speech-capture';

/** Permission and recognition can change independently. */
export class FakeMicrophonePermission
  extends EventTarget
  implements PermissionStatus
{
  readonly name = 'microphone' as PermissionName;
  onchange = null;
  state: PermissionState = 'prompt';

  change(state: PermissionState): void {
    this.state = state;
    this.dispatchEvent(new Event('change'));
  }
}

export class FakeRecognition implements SpeechRecognitionLike {
  static permission = new FakeMicrophonePermission();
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
  const permissions = Object.getOwnPropertyDescriptor(navigator, 'permissions');
  const permission = new FakeMicrophonePermission();
  FakeRecognition.permission = permission;
  Object.defineProperty(navigator, 'permissions', {
    configurable: true,
    value: { query: async () => permission },
  });
  FakeRecognition.instances = [];
  Object.defineProperty(window, 'SpeechRecognition', {
    configurable: true,
    writable: true,
    value: FakeRecognition,
  });
  return () => {
    if (permissions)
      Object.defineProperty(navigator, 'permissions', permissions);
    else Reflect.deleteProperty(navigator, 'permissions');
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
  stops = 0;
  stop(): void {
    this.stopped = true;
    this.stops++;
  }
}

export class FakeMediaRecorder {
  static last: FakeMediaRecorder | undefined;
  static supported = ['audio/webm'];
  static isTypeSupported(type: string): boolean {
    return this.supported.includes(type);
  }
  readonly mimeType: string;
  /** Synthetic setup faults, reset by installFakeRecorder. */
  static failConstruct = false;
  static failStart = false;
  starts = 0;
  state: 'inactive' | 'recording' = 'inactive';
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  constructor(
    readonly stream: unknown,
    options?: MediaRecorderOptions
  ) {
    this.mimeType = options?.mimeType ?? FakeMediaRecorder.supported[0];
    if (FakeMediaRecorder.failConstruct)
      throw new DOMException('synthetic', 'NotSupportedError');
    FakeMediaRecorder.last = this;
  }
  start(): void {
    this.starts++;
    if (FakeMediaRecorder.failStart)
      throw new DOMException('synthetic', 'InvalidStateError');
    this.state = 'recording';
  }
  /** A late or failing event from the recorder, as a browser may fire. */
  fail(): void {
    this.state = 'inactive';
    this.onerror?.(new Event('error'));
  }
  stop(): void {
    if (this.state === 'inactive') return;
    this.state = 'inactive';
    this.ondataavailable?.({
      data: new Blob(['synthetic'], { type: this.mimeType }),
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
  FakeMediaRecorder.failConstruct = false;
  FakeMediaRecorder.failStart = false;
  FakeMediaRecorder.last = undefined;
  FakeMediaRecorder.supported = ['audio/webm'];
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
      FakeMediaRecorder.failConstruct = false;
      FakeMediaRecorder.failStart = false;
      if (media) Object.defineProperty(navigator, 'mediaDevices', media);
      else Reflect.deleteProperty(navigator, 'mediaDevices');
      if (recorder) Object.defineProperty(window, 'MediaRecorder', recorder);
      else Reflect.deleteProperty(window, 'MediaRecorder');
    },
  };
}
