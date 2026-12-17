import { expect } from '@open-wc/testing';
import {
  AudioRecording,
  joinDraft,
  mediaFailure,
  SpeechCapture,
  serverFailureMessage,
  serverTranscriptionAllowed,
  watchPageLeave,
  type CaptureSnapshot,
} from './speech-capture';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import {
  FakeMediaRecorder,
  FakeRecognition,
  installFakeRecognition,
  installFakeRecorder,
} from './test-speech';

describe('SpeechCapture', () => {
  let restore: () => void;
  let seen: CaptureSnapshot[];
  const capture = (drainMs = 20): SpeechCapture =>
    new SpeechCapture({
      onChange: (s) => seen.push(s),
      lang: 'el-GR',
      drainMs,
    });
  beforeEach(() => {
    restore = installFakeRecognition();
    seen = [];
  });
  afterEach(() => restore());

  it('waits for the permission, then listens only once audio starts', () => {
    const c = capture();
    expect(c.start()).to.be.true;
    expect(c.phase).to.equal('starting');
    expect(FakeRecognition.last!.lang).to.equal('el-GR');
    expect(FakeRecognition.last!.interimResults).to.be.true;
    FakeRecognition.last!.allow();
    expect(c.phase).to.equal('listening');
  });

  it('shows interim words and replaces them with the final ones', () => {
    const c = capture();
    c.start();
    const r = FakeRecognition.last!;
    r.allow();
    r.say('hold ref', false);
    expect(seen.at(-1)!.interim).to.equal('hold ref');
    r.say('hold refunds', true);
    r.say('over a hundred', false);
    expect(c.text).to.equal('hold refunds over a hundred');
  });

  it('Stop drains final words that arrive after it', async () => {
    const c = capture(500);
    c.start();
    const r = FakeRecognition.last!;
    r.allow();
    r.say('pause the', false);
    c.stop();
    expect(c.phase).to.equal('stopping');
    r.say('pause the review', true);
    r.end();
    expect(c.phase).to.equal('done');
    expect(c.final).to.equal('pause the review');
  });

  it('Stop keeps interim words when the browser never ends', async () => {
    const c = capture(10);
    c.start();
    FakeRecognition.last!.allow();
    FakeRecognition.last!.say('half said', false);
    c.stop();
    await new Promise((r) => setTimeout(r, 30));
    expect(c.phase).to.equal('done');
    expect(c.final).to.equal('half said');
  });

  it('never doubles a repeated or cumulative final', () => {
    const c = capture();
    c.start();
    const r = FakeRecognition.last!;
    r.onresult!({
      resultIndex: 0,
      results: [{ isFinal: true, 0: { transcript: 'open' } }],
    });
    r.onresult!({
      resultIndex: 0,
      results: [{ isFinal: true, 0: { transcript: 'open' } }],
    });
    r.onresult!({
      resultIndex: 1,
      results: [
        { isFinal: true, 0: { transcript: 'open' } },
        { isFinal: true, 0: { transcript: 'open the plan' } },
      ],
    });
    expect(c.final).to.equal('open the plan');
  });

  it('an end without words is reported as no speech, never silent', () => {
    const c = capture();
    c.start();
    FakeRecognition.last!.allow();
    FakeRecognition.last!.end();
    expect(c.phase).to.equal('failed');
    expect(c.failure).to.equal('no-speech');
  });

  for (const [error, failure] of [
    ['not-allowed', 'denied'],
    ['service-not-allowed', 'disabled'],
    ['audio-capture', 'device'],
    ['network', 'network'],
    ['language-not-supported', 'language'],
    ['no-speech', 'no-speech'],
    ['bad-grammar', 'failed'],
  ] as const) {
    it(`maps ${error} to ${failure}`, () => {
      const c = capture();
      c.start();
      FakeRecognition.last!.fail(error);
      FakeRecognition.last!.end();
      expect(c.failure).to.equal(failure);
      expect(c.final).to.equal('');
    });
  }

  it('a refusal drops partial words; a late network drop keeps them', () => {
    const c = capture();
    c.start();
    FakeRecognition.last!.say('partial', false);
    FakeRecognition.last!.fail('not-allowed');
    expect(c.text).to.equal('');
    c.start();
    FakeRecognition.last!.say('kept words', true);
    FakeRecognition.last!.fail('network');
    expect(c.phase).to.equal('done');
    expect(c.final).to.equal('kept words');
  });

  it('offline starts nothing and says why', () => {
    Object.defineProperty(navigator, 'onLine', {
      configurable: true,
      get: () => false,
    });
    try {
      const c = capture();
      expect(c.start()).to.be.false;
      expect(c.failure).to.equal('network');
      expect(FakeRecognition.instances).to.have.length(0);
    } finally {
      Reflect.deleteProperty(navigator, 'onLine');
    }
  });

  it('without recognition it reports unsupported', () => {
    const c = new SpeechCapture({ onChange: () => {}, Recognition: null });
    expect(c.start()).to.be.false;
    expect(c.failure).to.equal('unsupported');
  });

  it('abort ignores every late callback', () => {
    const c = capture();
    c.start();
    const r = FakeRecognition.last!;
    c.abort();
    expect(r.aborted).to.equal(1);
    const count = seen.length;
    r.say('late');
    expect(c.text).to.equal('');
    expect(seen.length).to.equal(count);
  });

  it('a retry starts a fresh capture and ignores the old one', () => {
    const c = capture();
    c.start();
    const first = FakeRecognition.last!;
    first.fail('no-speech');
    c.start();
    first.onresult?.({
      resultIndex: 0,
      results: [{ isFinal: true, 0: { transcript: 'stale' } }],
    });
    FakeRecognition.last!.say('fresh');
    expect(c.final).to.equal('fresh');
  });

  it('joins drafts with one space', () => {
    expect(joinDraft('typed ', ' spoken')).to.equal('typed spoken');
    expect(joinDraft('', 'spoken')).to.equal('spoken');
    expect(joinDraft('typed', '')).to.equal('typed');
  });
});

describe('AudioRecording', () => {
  it('releases the microphone on cancel and hands back no audio', async () => {
    const fake = installFakeRecorder();
    try {
      const rec = new AudioRecording();
      await rec.start();
      expect(rec.active).to.be.true;
      rec.cancel();
      expect(rec.active).to.be.false;
      expect(await rec.stop()).to.equal(null);
      expect(fake.tracks[0]!.stopped).to.be.true;
    } finally {
      fake.restore();
    }
  });

  it('stop returns the audio and releases the microphone', async () => {
    const fake = installFakeRecorder();
    try {
      const rec = new AudioRecording();
      await rec.start();
      const audio = await rec.stop();
      expect(audio?.size).to.be.greaterThan(0);
      expect(fake.tracks[0]!.stopped).to.be.true;
      expect(rec.active).to.be.false;
    } finally {
      fake.restore();
    }
  });

  it('a lost device is reported', async () => {
    const fake = installFakeRecorder();
    try {
      const rec = new AudioRecording();
      let lost = false;
      rec.onDeviceLost = () => (lost = true);
      await rec.start();
      fake.tracks[0]!.dispatchEvent(new Event('ended'));
      expect(lost).to.be.true;
      rec.cancel();
    } finally {
      fake.restore();
    }
  });

  for (const fault of ['failConstruct', 'failStart'] as const) {
    it(`a recorder that throws in setup (${fault}) releases the microphone once`, async () => {
      const fake = installFakeRecorder();
      try {
        const rec = new AudioRecording();
        let lost = 0;
        rec.onDeviceLost = () => lost++;
        FakeMediaRecorder[fault] = true;
        let error: unknown = null;
        await rec.start().catch((e: unknown) => (error = e));
        expect(error).to.be.instanceOf(DOMException);
        expect(mediaFailure(error)).to.equal('failed');
        expect(rec.active).to.be.false;
        expect(fake.tracks).to.have.length(1);
        expect(fake.tracks[0]!.stops).to.equal(1);
        expect(await rec.stop()).to.equal(null);
        rec.cancel();
        expect(fake.tracks[0]!.stops).to.equal(1);
        // A late event from the failed attempt does nothing.
        fake.tracks[0]!.dispatchEvent(new Event('ended'));
        expect(lost).to.equal(0);
        expect(fake.requests()).to.equal(1);
      } finally {
        fake.restore();
      }
    });
  }

  it('retry after a setup failure works and ignores the old attempt', async () => {
    const fake = installFakeRecorder();
    try {
      const rec = new AudioRecording();
      let lost = 0;
      rec.onDeviceLost = () => lost++;
      FakeMediaRecorder.failStart = true;
      await rec.start().catch(() => undefined);
      const old = FakeMediaRecorder.last!;
      FakeMediaRecorder.failStart = false;
      await rec.start();
      expect(rec.active).to.be.true;
      expect(fake.requests()).to.equal(2);
      old.ondataavailable?.({ data: new Blob(['late']) });
      old.onstop?.(new Event('stop'));
      old.onerror?.(new Event('error'));
      fake.tracks[0]!.dispatchEvent(new Event('ended'));
      expect(lost).to.equal(0);
      expect(rec.active).to.be.true;
      expect(fake.tracks[1]!.stops).to.equal(0);
      const audio = await rec.stop();
      expect(await audio!.text()).to.equal('synthetic');
      expect(fake.tracks[0]!.stops).to.equal(1);
      expect(fake.tracks[1]!.stops).to.equal(1);
    } finally {
      fake.restore();
    }
  });

  it('a recorder error while recording releases once and reports, nothing kept', async () => {
    const fake = installFakeRecorder();
    try {
      const rec = new AudioRecording();
      let lost = 0;
      rec.onDeviceLost = () => lost++;
      await rec.start();
      const recorder = FakeMediaRecorder.last!;
      recorder.ondataavailable?.({ data: new Blob(['partial']) });
      recorder.fail();
      expect(await rec.stop()).to.equal(null);
      expect(lost).to.equal(1);
      expect(rec.active).to.be.false;
      expect(fake.tracks[0]!.stops).to.equal(1);
      recorder.fail();
      recorder.onstop?.(new Event('stop'));
      expect(lost).to.equal(1);
      expect(fake.tracks[0]!.stops).to.equal(1);
      expect(recorder.starts).to.equal(1);
      expect(fake.requests()).to.equal(1);
    } finally {
      fake.restore();
    }
  });

  it('a cancelled permission request releases its late stream once', async () => {
    const fake = installFakeRecorder();
    try {
      const rec = new AudioRecording();
      const starting = rec.start();
      rec.cancel();
      let error: unknown = null;
      await starting.catch((e: unknown) => (error = e));
      expect((error as DOMException).name).to.equal('AbortError');
      expect(fake.tracks[0]!.stops).to.equal(1);
      expect(rec.active).to.be.false;
      expect(FakeMediaRecorder.last).to.equal(undefined);
    } finally {
      fake.restore();
    }
  });

  it('a denied permission request opens nothing', async () => {
    const fake = installFakeRecorder('NotAllowedError');
    try {
      const rec = new AudioRecording();
      let error: unknown = null;
      await rec.start().catch((e: unknown) => (error = e));
      expect(mediaFailure(error)).to.equal('denied');
      expect(fake.tracks).to.have.length(0);
      expect(rec.active).to.be.false;
      expect(FakeMediaRecorder.last).to.equal(undefined);
    } finally {
      fake.restore();
    }
  });

  it('maps permission and device errors', () => {
    expect(mediaFailure(new DOMException('x', 'NotAllowedError'))).to.equal(
      'denied'
    );
    expect(mediaFailure(new DOMException('x', 'NotFoundError'))).to.equal(
      'device'
    );
    expect(mediaFailure(new Error('x'))).to.equal('failed');
  });
});

describe('leaving and server access', () => {
  let restore: () => void;
  beforeEach(() => (restore = installFakeRecognition()));
  afterEach(() => {
    restore();
    setConsoleSession(null);
  });

  it('interrupt keeps the words heard and ignores later ones', () => {
    const seen: CaptureSnapshot[] = [];
    const capture = new SpeechCapture({ onChange: (s) => seen.push(s) });
    capture.start();
    const r = FakeRecognition.last!;
    r.allow();
    r.say('heard so', false);
    expect(capture.interrupt()).to.be.true;
    expect(r.aborted).to.equal(1);
    expect(seen.at(-1)).to.include({ phase: 'done', final: 'heard so' });
    r.say('late');
    r.end();
    expect(seen.at(-1)!.final).to.equal('heard so');
    expect(capture.interrupt()).to.be.false;
  });

  it('interrupt while waiting for permission ends idle; a late grant is ignored', () => {
    const seen: CaptureSnapshot[] = [];
    const capture = new SpeechCapture({ onChange: (s) => seen.push(s) });
    capture.start();
    const r = FakeRecognition.last!;
    capture.interrupt();
    r.allow();
    r.say('after');
    expect(seen.at(-1)).to.include({ phase: 'idle', final: '' });
    expect(FakeRecognition.instances).to.have.length(1);
  });

  it('a hidden tab and pagehide are leaving; a blur is not', () => {
    const reasons: string[] = [];
    const release = watchPageLeave((reason) => reasons.push(reason));
    window.dispatchEvent(new Event('blur'));
    document.dispatchEvent(new Event('visibilitychange'));
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'hidden',
    });
    document.dispatchEvent(new Event('visibilitychange'));
    Reflect.deleteProperty(document, 'visibilityState');
    window.dispatchEvent(new Event('pagehide'));
    release();
    window.dispatchEvent(new Event('pagehide'));
    expect(reasons).to.deep.equal(['hidden', 'pagehide']);
  });

  it('the server path needs the endpoint permission and a resolved identity', () => {
    expect(serverTranscriptionAllowed()).to.be.false;
    const cache = (): ConsoleReadCache =>
      new ConsoleReadCache({
        account: 'acct-1',
        scope: 'own',
        person: 'p',
        effectivePerson: 'p',
        accessRevision: '1',
      } as ConstructorParameters<typeof ConsoleReadCache>[0]);
    setConsoleSession({
      enabled: true,
      permissions: ['view_agents'],
      cache: cache(),
    });
    expect(serverTranscriptionAllowed()).to.be.false;
    setConsoleSession({
      enabled: true,
      permissions: ['view_ai_models'],
      cache: cache(),
    });
    expect(serverTranscriptionAllowed()).to.be.true;
    // Access control off (self-hosted without roles): allowed.
    setConsoleSession({ enabled: false, permissions: null, cache: cache() });
    expect(serverTranscriptionAllowed()).to.be.true;
  });

  it('server failures say what to do', () => {
    const failure = (status?: number) =>
      serverFailureMessage(Object.assign(new Error('x'), { status }));
    expect(failure(404)).to.contain('no speech model');
    expect(failure(403)).to.contain('do not have access');
    expect(failure(413)).to.contain('too long');
    expect(failure(502)).to.contain('did not answer');
    expect(failure()).to.contain('Try again');
  });
});
