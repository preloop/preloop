import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession, setConsoleSession } from '../console-session';
import { AgentDictation } from './agent-dictation';
import './agent-dictation';
import {
  FakeMediaRecorder,
  FakeRecognition,
  installFakeRecognition,
  installFakeRecorder,
  removeRecognition,
} from '../utils/test-speech';

const q = <T extends Element = HTMLElement>(el: AgentDictation, s: string) =>
  el.shadowRoot!.querySelector<T>(s);
const click = (el: AgentDictation, id: string): void =>
  q(el, `[data-testid="${id}"]`)!.click();
const text = (el: AgentDictation): string =>
  el.shadowRoot!.textContent!.replace(/\s+/g, ' ');

async function opened(
  serverTranscription = false
): Promise<[AgentDictation, Promise<string | null>]> {
  const el = await fixture<AgentDictation>(
    html`<agent-dictation
      scope="a"
      .serverTranscription=${serverTranscription}
    ></agent-dictation>`
  );
  const result = el.open();
  await el.updateComplete;
  return [el, result];
}

describe('agent-dictation', () => {
  let restore: () => void;
  beforeEach(() => (restore = installFakeRecognition()));
  afterEach(() => restore());

  it('a permission prompt that blurs the window does not end listening', async () => {
    const [el, result] = await opened();
    click(el, 'dictation-start');
    await el.updateComplete;
    expect(text(el)).to.contain('Allow the microphone');
    // The browser's permission bubble takes focus away from the page.
    window.dispatchEvent(new Event('blur'));
    const r = FakeRecognition.last!;
    expect(r.stopped + r.aborted).to.equal(0);
    r.allow();
    await el.updateComplete;
    expect(text(el)).to.contain('Listening');
    r.say('hold refunds', false);
    await el.updateComplete;
    expect(q(el, '[data-testid="dictation-live"]')!.textContent).to.contain(
      'hold refunds'
    );
    r.say('hold refunds over 100');
    click(el, 'dictation-stop');
    r.end();
    await el.updateComplete;
    expect(
      q<HTMLTextAreaElement>(el, '[data-testid="dictation-transcript"]')!.value
    ).to.equal('hold refunds over 100');
    click(el, 'dictation-use');
    expect(await result).to.equal('hold refunds over 100');
  });

  it('Stop waits for the final words before review', async () => {
    const [el, result] = await opened();
    click(el, 'dictation-start');
    const r = FakeRecognition.last!;
    r.allow();
    r.say('pause the', false);
    await el.updateComplete;
    click(el, 'dictation-stop');
    await el.updateComplete;
    expect(text(el)).to.contain('Finishing');
    r.say('pause the review');
    r.end();
    await el.updateComplete;
    click(el, 'dictation-use');
    expect(await result).to.equal('pause the review');
  });

  it('keeps focus on a replacement action and respects focus moved to Close', async () => {
    const [el] = await opened();
    const start = q(el, '[data-testid="dictation-start"]')!;
    start.focus();
    start.click();
    await el.updateComplete;
    await Promise.resolve();
    expect(el.shadowRoot!.activeElement?.getAttribute('data-testid')).to.equal(
      'dictation-stop'
    );
    const close = q(el, '[aria-label="Close"]')!;
    close.focus();
    FakeRecognition.last!.fail('aborted');
    await el.updateComplete;
    await Promise.resolve();
    expect(el.shadowRoot!.activeElement).to.equal(close);
    el.cancel();
  });

  for (const reason of ['Stop', 'aborted', 'stall']) {
    it(`offers retry and typing for an empty ${reason} without end`, async () => {
      const [el, result] = await opened();
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      try {
        click(el, 'dictation-start');
        const r = FakeRecognition.last!;
        r.allow();
        await el.updateComplete;
        if (reason === 'Stop') click(el, 'dictation-stop');
        if (reason === 'aborted') r.fail('aborted');
        clock.tick(reason === 'stall' ? 25_000 : 2050);
        await el.updateComplete;
        expect(q(el, '[role="alert"]')).to.exist;
        expect(q(el, '[data-testid="dictation-retry"]')).to.exist;
        expect(q(el, 'textarea')).to.be.null;
        click(el, 'dictation-type');
        expect(await result).to.be.null;
      } finally {
        clock.restore();
      }
    });
  }

  for (const leave of ['pagehide', 'hidden', 'freeze']) {
    it(`drops a late browser grant and words after ${leave} during permission`, async () => {
      const [el] = await opened();
      click(el, 'dictation-start');
      const r = FakeRecognition.last!;
      const hidden = sinon.stub(document, 'visibilityState').value('hidden');
      try {
        if (leave === 'pagehide') window.dispatchEvent(new Event('pagehide'));
        else
          document.dispatchEvent(
            new Event(leave === 'hidden' ? 'visibilitychange' : 'freeze')
          );
      } finally {
        hidden.restore();
      }
      r.allow();
      r.say('late words');
      r.end();
      window.dispatchEvent(
        new PageTransitionEvent('pageshow', { persisted: true })
      );
      await el.updateComplete;
      expect(el.transcript).to.equal('');
      expect(r.aborted).to.equal(1);
      expect(FakeRecognition.instances).to.have.length(1);
      expect(text(el)).to.contain('stopped when you left');
      expect(q(el, '[data-testid="dictation-start"]')).to.exist;
      el.cancel();
    });
  }

  it('no speech says so and Try again starts a fresh capture', async () => {
    const [el, result] = await opened();
    click(el, 'dictation-start');
    FakeRecognition.last!.allow();
    FakeRecognition.last!.fail('no-speech');
    FakeRecognition.last!.end();
    await el.updateComplete;
    expect(text(el)).to.contain('No speech was heard');
    click(el, 'dictation-retry');
    expect(FakeRecognition.instances).to.have.length(2);
    FakeRecognition.last!.allow();
    FakeRecognition.last!.say('second try');
    FakeRecognition.last!.end();
    await el.updateComplete;
    click(el, 'dictation-use');
    expect(await result).to.equal('second try');
  });

  it('a blocked microphone explains how to allow it and keeps typing', async () => {
    const [el, result] = await opened();
    click(el, 'dictation-start');
    FakeRecognition.last!.say('partial', false);
    FakeRecognition.last!.fail('not-allowed');
    await el.updateComplete;
    expect(text(el)).to.contain('Microphone access is blocked');
    expect(q(el, '[data-testid="dictation-retry"]')).to.exist;
    click(el, 'dictation-type');
    expect(await result).to.equal(null);
  });

  it('a lost device and an offline service each say what to do', async () => {
    const [el] = await opened();
    click(el, 'dictation-start');
    FakeRecognition.last!.allow();
    FakeRecognition.last!.fail('audio-capture');
    await el.updateComplete;
    expect(text(el)).to.contain('No microphone is available');
    click(el, 'dictation-retry');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    expect(text(el)).to.contain('speech service could not be reached');
    el.cancel();
  });

  it('turned-off recognition offers no retry', async () => {
    const [el] = await opened();
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('service-not-allowed');
    await el.updateComplete;
    expect(text(el)).to.contain('turned off');
    expect(q(el, '[data-testid="dictation-retry"]')).to.equal(null);
    el.cancel();
  });

  it('leaving the page keeps the words heard so far for review', async () => {
    const [el] = await opened();
    click(el, 'dictation-start');
    const r = FakeRecognition.last!;
    r.allow();
    r.say('kept');
    const hidden = sinon.stub(document, 'visibilityState').value('hidden');
    try {
      document.dispatchEvent(new Event('visibilitychange'));
    } finally {
      hidden.restore();
    }
    r.say('after leaving');
    r.end();
    await el.updateComplete;
    expect(
      q<HTMLTextAreaElement>(el, '[data-testid="dictation-transcript"]')!.value
    ).to.equal('kept');
    el.cancel();
  });

  it('explains browser transcription without promising where audio stays', async () => {
    const [el] = await opened();
    expect(text(el)).to.contain('Your browser turns your speech into text');
    expect(text(el)).not.to.match(/stores no audio|keeps no audio|on-device/i);
    el.cancel();
  });

  it('late callbacks after a change of account are ignored', async () => {
    const [el, result] = await opened();
    click(el, 'dictation-start');
    const r = FakeRecognition.last!;
    el.scope = 'b';
    await el.updateComplete;
    expect(await result).to.equal(null);
    expect(r.aborted).to.equal(1);
    r.say('late words');
    expect(el.transcript).to.equal('');
  });

  it('never offers the server without the host allowing it', async () => {
    const [el] = await opened(false);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    expect(q(el, '[data-testid="dictation-server"]')).to.equal(null);
    el.cancel();
  });
});

describe('agent-dictation server transcription', () => {
  let restoreRecognition: () => void;
  let recorder: ReturnType<typeof installFakeRecorder>;
  let fetches: Request[];
  let fetchStub: sinon.SinonStub;
  let reply: () => Promise<Response>;
  beforeEach(() => {
    setConsoleSession({
      enabled: true,
      permissions: ['view_ai_models'],
      cache: new ConsoleReadCache({
        scope: 'own',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    localStorage.setItem('accessToken', 'test-only');
    restoreRecognition = installFakeRecognition();
    recorder = installFakeRecorder();
    fetches = [];
    reply = async () =>
      new Response(JSON.stringify({ text: 'from the server' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        fetches.push(new Request(String(input), init));
        return reply();
      });
  });
  afterEach(() => {
    setConsoleSession(null);
    fetchStub.restore();
    localStorage.removeItem('accessToken');
    recorder.restore();
    restoreRecognition();
  });

  it('keeps a prompt open on focus and never offers recording on denial', async () => {
    const [el, result] = await opened(true);
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    try {
      click(el, 'dictation-start');
      await el.updateComplete;
      window.dispatchEvent(new Event('focus'));
      clock.tick(60_000);
      expect(text(el)).to.contain('Waiting for dictation');
      expect(q(el, '[data-testid="dictation-stop"]')).to.exist;
      FakeRecognition.permission.change('denied');
      await el.updateComplete;
      expect(text(el)).to.contain('Microphone access is blocked');
      expect(q(el, '[data-testid="dictation-server"]')).to.be.null;
      click(el, 'dictation-type');
      expect(await result).to.be.null;
      expect(recorder.requests()).to.equal(0);
    } finally {
      clock.restore();
    }
  });

  it('recovers a granted but silent start without recording or empty review', async () => {
    const [el, result] = await opened(true);
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    try {
      click(el, 'dictation-start');
      await el.updateComplete;
      FakeRecognition.permission.change('granted');
      window.dispatchEvent(new Event('focus'));
      await el.updateComplete;
      const waiting = text(el);
      clock.tick(22_300);
      await el.updateComplete;
      expect(text(el)).to.contain('Dictation didn’t start');
      expect(waiting).to.contain('Microphone allowed');
      expect(waiting).not.to.contain('Listening');
      expect(q(el, 'textarea')).to.be.null;
      expect(q(el, '[data-testid="dictation-server"]')).to.exist;
      expect(recorder.requests()).to.equal(0);
      expect(fetches).to.be.empty;
      click(el, 'dictation-retry');
      FakeRecognition.last!.say('retry');
      FakeRecognition.last!.end();
      await el.updateComplete;
      click(el, 'dictation-use');
      expect(await result).to.equal('retry');
    } finally {
      clock.restore();
    }
  });

  it('checks access again after Stop before uploading the recording', async () => {
    const [el] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    click(el, 'dictation-record');
    await waitUntil(() => q(el, '[data-testid="dictation-record-stop"]'));
    click(el, 'dictation-record-stop');
    setConsoleSession({ ...currentConsoleSession()!, permissions: [] });
    await el.updateComplete;
    expect(recorder.tracks[0].stops).to.equal(1);
    expect(fetches.length).to.equal(0);
    expect(q<HTMLDialogElement>(el, 'dialog')!.open).to.be.false;
  });

  it('is offered after a browser failure, explained, and sends only on Stop', async () => {
    const [el, result] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    expect(recorder.requests()).to.equal(0);
    click(el, 'dictation-server');
    await el.updateComplete;
    expect(text(el)).to.contain("account's speech model");
    expect(recorder.requests()).to.equal(0);
    click(el, 'dictation-record');
    await waitUntil(() => q(el, '[data-testid="dictation-record-stop"]'));
    expect(text(el)).to.contain('Recording');
    expect(fetches).to.have.length(0);
    click(el, 'dictation-record-stop');
    await waitUntil(() => q(el, '[data-testid="dictation-transcript"]'));
    expect(fetches).to.have.length(1);
    expect(fetches[0]!.url).to.contain('/audio/transcriptions');
    const form = await fetches[0].formData();
    expect((form.get('audio') as File).name).to.equal('dictation.webm');
    expect(recorder.tracks[0]!.stopped).to.be.true;
    click(el, 'dictation-use');
    expect(await result).to.equal('from the server');
  });

  it('uses the recorded MP4 filename, requires consent once, and ignores a repeated Stop', async () => {
    FakeMediaRecorder.supported = ['audio/mp4'];
    const [el] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    const record = q(el, '[data-testid="dictation-record"]')!;
    record.click();
    record.click();
    await waitUntil(() => q(el, '[data-testid="dictation-record-stop"]'));
    const stop = q(el, '[data-testid="dictation-record-stop"]')!;
    stop.click();
    stop.click();
    await waitUntil(() => fetches.length > 0);
    expect(recorder.requests()).to.equal(1);
    expect(fetches).to.have.length(1);
    const audio = (await fetches[0].formData()).get('audio') as File;
    expect(audio.name).to.equal('dictation.mp4');
    expect(audio.type).to.equal('audio/mp4');
    el.cancel();
  });

  it('is offered when the browser has no recognition at all', async () => {
    restoreRecognition();
    restoreRecognition = removeRecognition();
    const [el] = await opened(true);
    expect(text(el)).to.contain('cannot turn speech into text');
    expect(q(el, '[data-testid="dictation-server"]')).to.exist;
    el.cancel();
  });

  it('the record offer says where audio goes without promising retention', async () => {
    const [el] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    expect(text(el)).to.contain("account's speech model");
    expect(text(el)).to.contain(
      'nothing reaches the agent until you press Send'
    );
    expect(text(el)).not.to.match(/keeps no audio|nothing was kept/i);
    el.cancel();
  });

  it('Cancel while recording releases the microphone and sends nothing', async () => {
    const [el, result] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    click(el, 'dictation-record');
    await waitUntil(() => q(el, '[data-testid="dictation-record-stop"]'));
    el.remove();
    expect(await result).to.equal(null);
    expect(recorder.tracks[0]!.stopped).to.be.true;
    expect(fetches).to.have.length(0);
  });

  it('explains a throwing recorder Stop, drops late chunks and permits retry', async () => {
    const [el] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    click(el, 'dictation-record');
    await waitUntil(() => q(el, '[data-testid="dictation-record-stop"]'));
    const r = FakeMediaRecorder.last!;
    r.stop = () => {
      throw new DOMException('synthetic', 'InvalidStateError');
    };
    click(el, 'dictation-record-stop');
    await waitUntil(() => q(el, '[data-testid="dictation-record"]'));
    r.ondataavailable?.({ data: new Blob(['late']) });
    r.onstop?.(new Event('stop'));
    expect(text(el)).to.include('Try again');
    expect(recorder.tracks[0].stops).to.equal(1);
    expect(fetches).to.have.length(0);
    el.cancel();
  });

  it('a server failure explains it and keeps typing available', async () => {
    reply = async () =>
      new Response(JSON.stringify({ detail: 'No speech model' }), {
        status: 404,
        headers: { 'Content-Type': 'application/json' },
      });
    const [el, result] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    click(el, 'dictation-record');
    await waitUntil(() => q(el, '[data-testid="dictation-record-stop"]'));
    click(el, 'dictation-record-stop');
    await waitUntil(() => text(el).includes('no speech model'));
    expect(text(el)).to.contain('Models');
    expect(fetches).to.have.length(1);
    // The recording reached the speech model, so no retention promise.
    expect(text(el)).not.to.match(/nothing was kept|keeps no audio/i);
    click(el, 'dictation-type');
    expect(await result).to.equal(null);
  });

  it('a grant that arrives after leaving opens no recording', async () => {
    let grant: (stream: unknown) => void = () => {};
    const track = {
      stopped: false,
      stop() {
        this.stopped = true;
      },
      addEventListener() {},
    };
    (
      navigator.mediaDevices as unknown as Record<string, unknown>
    ).getUserMedia = () => new Promise((resolve) => (grant = resolve));
    const [el] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    click(el, 'dictation-record');
    window.dispatchEvent(new Event('pagehide'));
    grant({ getTracks: () => [track] });
    await new Promise((r) => setTimeout(r, 10));
    await el.updateComplete;
    expect(track.stopped).to.be.true;
    expect(q(el, '[data-testid="dictation-record-stop"]')).to.be.null;
    expect(fetches).to.have.length(0);
    el.cancel();
  });

  it('leaving while a Stopped recording transcribes keeps its answer', async () => {
    let answer!: (r: Response) => void;
    reply = () => new Promise((resolve) => (answer = resolve));
    const [el] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    click(el, 'dictation-record');
    await waitUntil(() => q(el, '[data-testid="dictation-record-stop"]'));
    click(el, 'dictation-record-stop');
    await waitUntil(() => fetches.length === 1);
    window.dispatchEvent(new Event('pagehide'));
    await el.updateComplete;
    // The person sent it with Stop: never claim nothing was sent.
    expect(text(el)).not.to.contain('Nothing was sent');
    answer(
      new Response(JSON.stringify({ text: 'kept words' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    await waitUntil(() => q(el, '[data-testid="dictation-transcript"]'));
    expect(fetches).to.have.length(1);
    el.cancel();
  });

  it('a late server answer after Cancel is ignored', async () => {
    let answer!: (r: Response) => void;
    reply = () => new Promise((resolve) => (answer = resolve));
    const [el, result] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    click(el, 'dictation-record');
    await waitUntil(() => q(el, '[data-testid="dictation-record-stop"]'));
    click(el, 'dictation-record-stop');
    await waitUntil(() => fetches.length === 1);
    await el.updateComplete;
    expect(text(el)).to.contain('Transcribing');
    el.cancel();
    expect(await result).to.equal(null);
    answer(
      new Response(JSON.stringify({ text: 'late' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    await new Promise((r) => setTimeout(r, 10));
    expect(el.transcript).to.equal('');
  });

  it('a denied recording permission explains how to allow it', async () => {
    recorder.restore();
    recorder = installFakeRecorder('NotAllowedError');
    const [el] = await opened(true);
    click(el, 'dictation-start');
    FakeRecognition.last!.fail('network');
    await el.updateComplete;
    click(el, 'dictation-server');
    await el.updateComplete;
    click(el, 'dictation-record');
    await waitUntil(() => text(el).includes('Microphone access is blocked'));
    expect(fetches).to.have.length(0);
    el.cancel();
  });
});
