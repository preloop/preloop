import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setViewport } from '@web/test-runner-commands';
import { invalidateApiCaches } from '../../api';
import { setConsoleSession } from '../../console-session';
import { ConsoleReadCache } from '../../console-read-cache';
import { Router } from '../../router';
import { matchOutcomes, OUTCOME_CARDS } from '../../utils/plan-catalogue';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { continueTarget, type StartView } from './start-view';
import './start-view';
import {
  FakeMediaRecorder,
  FakeRecognition,
  installFakeRecognition,
  installFakeRecorder,
  removeRecognition,
} from '../../utils/test-speech';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const outcomes = (extra: Record<string, unknown> = {}) => ({
  revision: 'r'.repeat(64),
  choices: [],
  can_edit: true,
  landing: 'start',
  welcome_dismissed: false,
  legacy_intent: null,
  plan: false,
  ...extra,
});

describe('Start: What should Preloop do first?', () => {
  let fetchStub: sinon.SinonStub;
  let go: sinon.SinonStub;
  let read: Record<string, unknown>;
  let save: (body: { choices: string[] }) => Response;
  const sent: { method: string; path: string; body?: unknown }[] = [];

  const mount = async (): Promise<StartView> => {
    const view = await fixture<StartView>(html`<start-view></start-view>`);
    await waitUntil(() => Boolean(Reflect.get(view, 'outcomes')));
    await view.updateComplete;
    return view;
  };
  const root = (view: StartView) => view.shadowRoot!;
  const cards = (view: StartView) => [
    ...root(view).querySelectorAll<HTMLButtonElement>('button.card'),
  ];
  const continueButton = (view: StartView) =>
    root(view).querySelector<HTMLElement & { disabled: boolean }>(
      'header sl-button[variant="primary"]'
    );

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    sent.length = 0;
    read = outcomes();
    save = (body) =>
      json(
        outcomes({
          choices: body.choices.map((choice) => ({
            choice,
            chosen_at: '2026-12-16T00:00:00Z',
            chosen_by_you: true,
          })),
          landing: 'briefing',
        })
      );
    go = sinon.stub(Router, 'go');
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const method = init?.method ?? 'GET';
      const body =
        init?.body instanceof FormData
          ? init.body
          : init?.body
            ? JSON.parse(String(init.body))
            : undefined;
      sent.push({ method, path: url.pathname, body });
      if (url.pathname.endsWith('/audio/transcriptions'))
        return json({ text: 'review pull requests' });
      if (url.pathname.endsWith('/console/outcomes/dismiss'))
        return json(outcomes({ welcome_dismissed: true, landing: 'briefing' }));
      if (url.pathname.endsWith('/console/outcomes'))
        return method === 'PUT' ? save(body) : json(read);
      return json({});
    });
  });

  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('names the browser tab after the page, not the marketing default', async () => {
    document.title = 'Marketing default';
    await mount();
    expect(document.title).to.match(/^Start( · .+)?$/);
  });

  it('shows exactly the five cards with their needs and exclusions', async () => {
    const view = await mount();
    const shown = cards(view).map((card) => ({
      title: card.querySelector('.card-title span')!.textContent!.trim(),
      needs: card.querySelector('.needs')!.textContent!.trim(),
      excludes: card.querySelector('.excludes')!.textContent!.trim(),
    }));
    expect(shown).to.deep.equal([
      {
        title: 'Approve risky tool calls',
        needs: 'Needs a server, a rule, a connection.',
        excludes: 'No CLI, no model setup.',
      },
      {
        title: 'Review every pull request',
        needs: 'Needs a repository, a reviewer model.',
        excludes: 'No agent install.',
      },
      {
        title: 'See and govern the agents we already run',
        needs: 'Needs the CLI on each machine, or a Claude organization.',
        excludes: 'No replacement agent or model setup.',
      },
      {
        title: 'Automate work with flows',
        needs: 'Needs a trigger, an agent, a place to run.',
        excludes: 'Trackers and chat as flows ask for them.',
      },
      {
        title: 'Roll out to a team',
        needs: 'Needs invites or single sign-on, and a role for each person.',
        excludes: 'Connect trackers and chat only when needed.',
      },
    ]);
    expect(cards(view)[2].querySelector('.line')!.textContent).to.equal(
      'Decide which skills, plugins, servers and hooks may load.'
    );
    expect(root(view).querySelector('.state')!.textContent!.trim()).to.equal(
      'Choose one or more. You can come back later.'
    );
  });

  for (const [owner, landing] of [
    [true, 'start'],
    [false, 'start'],
    [true, 'briefing'],
  ] as const) {
    it(`limits the first-run invitation hint to the owner (${owner}, ${landing})`, async () => {
      read = outcomes({ landing });
      fetchStub
        .withArgs(sinon.match(/auth\/users\/me$/))
        .resolves(
          json({ is_account_owner: owner, email: 'owner@example.com' })
        );
      const view = await mount();
      if (owner && landing === 'start')
        await waitUntil(() =>
          root(view).textContent!.includes('owner@example.com')
        );
      else
        expect(root(view).textContent).not.to.include(
          'Waiting for an invitation'
        );
    });
  }

  it('keeps Continue disabled until a choice and toggles several', async () => {
    const view = await mount();
    expect(continueButton(view)!.disabled).to.be.true;
    cards(view)[0].click();
    cards(view)[1].click();
    await view.updateComplete;
    expect(cards(view)[0].getAttribute('aria-pressed')).to.equal('true');
    expect(continueButton(view)!.disabled).to.be.false;
    cards(view)[0].click();
    await view.updateComplete;
    expect(cards(view)[0].getAttribute('aria-pressed')).to.equal('false');
    expect(sent.filter((r) => r.method !== 'GET')).to.have.length(0);
  });

  it('saves a multi-selection and opens the rollout plan', async () => {
    const view = await mount();
    cards(view)[1].click();
    cards(view)[0].click();
    await view.updateComplete;
    continueButton(view)!.click();
    await waitUntil(() => go.called);
    const put = sent.find((r) => r.method === 'PUT')!;
    expect(put.body).to.deep.include({ choices: ['approve', 'review'] });
    expect(go.firstCall.args[0]).to.equal('/console/plan');
  });

  it('opens Home for a single rail and the plan for the team card alone', () => {
    expect(continueTarget(['govern'])).to.equal('/console');
    expect(continueTarget(['team'])).to.equal('/console/plan');
    expect(continueTarget(['review', 'automate'])).to.equal('/console/plan');
  });

  it('keeps the selection and offers Retry when saving fails', async () => {
    save = () => json({ detail: 'down' }, 500);
    const view = await mount();
    cards(view)[2].click();
    await view.updateComplete;
    continueButton(view)!.click();
    await waitUntil(() => root(view).querySelector('.error'));
    expect(root(view).querySelector('.error')!.textContent).to.contain(
      'Could not save your choices.'
    );
    expect(cards(view)[2].getAttribute('aria-pressed')).to.equal('true');
    expect(go.called).to.be.false;
  });

  it('requires consent before dictation and discards the transcript on scope loss', async () => {
    const cache = new ConsoleReadCache({
      scope: 'one',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    const restore = installFakeRecognition();
    try {
      const consent = sinon.stub(window, 'confirm').returns(false);
      const view = await mount();
      const mic = root(view).querySelector<HTMLButtonElement>('.mic')!;
      mic.click();
      expect(FakeRecognition.instances).to.be.empty;
      consent.returns(true);
      mic.click();
      expect(FakeRecognition.last!.started).to.equal(1);
      cache.dispose();
      await view.updateComplete;
      expect(FakeRecognition.last!.aborted).to.equal(1);
      expect(root(view).querySelector('.mic')).to.equal(null);
      expect(sent.some((row) => row.method !== 'GET')).to.be.false;
    } finally {
      restore();
      setConsoleSession(null);
    }
  });

  it('titles the tab Start and keeps Dictate a 44 px target at 390', async () => {
    const old = Object.getOwnPropertyDescriptor(window, 'SpeechRecognition');
    Object.defineProperty(window, 'SpeechRecognition', {
      configurable: true,
      value: class {},
    });
    const frame = document.createElement('iframe');
    try {
      const view = await mount();
      expect(document.title.startsWith('Start')).to.be.true;
      // Read the narrow rule from the stylesheet the view adopts.
      const rules = [...view.shadowRoot!.adoptedStyleSheets]
        .flatMap((sheet) => [...sheet.cssRules])
        .filter((rule): rule is CSSMediaRule => rule instanceof CSSMediaRule)
        .filter((rule) => rule.conditionText.includes('599px'))
        .flatMap((rule) => [...rule.cssRules] as CSSStyleRule[]);
      const mic = rules.find((rule) => rule.selectorText === '.mic')!;
      expect(mic.style.minHeight).to.equal('44px');
      expect(mic.style.minWidth).to.equal('44px');
    } finally {
      frame.remove();
      if (old) Object.defineProperty(window, 'SpeechRecognition', old);
      else Reflect.deleteProperty(window, 'SpeechRecognition');
    }
  });

  it('marks outcomes already chosen', async () => {
    read = outcomes({
      choices: [
        {
          choice: 'review',
          chosen_at: '2026-12-01T00:00:00Z',
          chosen_by_you: false,
        },
      ],
      landing: 'briefing',
    });
    const view = await mount();
    await waitUntil(() => root(view).querySelector('.chip'));
    expect(cards(view)[1].querySelector('.chip')!.textContent).to.equal(
      'Already chosen'
    );
  });

  it('tells a member only an admin can change account setup', async () => {
    read = outcomes({ can_edit: false, landing: 'member' });
    const view = await mount();
    await waitUntil(() => root(view).querySelector('.denied'));
    expect(root(view).querySelector('.denied')!.textContent).to.contain(
      'Only an admin can change account setup.'
    );
    expect(continueButton(view)).to.equal(null);
    expect(cards(view)).to.have.length(0);
  });

  it('records Look around first and opens Home', async () => {
    const view = await mount();
    root(view).querySelector<HTMLButtonElement>('button.look')!.click();
    await waitUntil(() => go.called);
    expect(sent.some((r) => r.path.endsWith('/outcomes/dismiss'))).to.be.true;
    expect(go.firstCall.args[0]).to.equal('/console');
  });

  it('matches plain words locally, without a model or a request', async () => {
    const view = await mount();
    const input = root(view).querySelector<HTMLInputElement>('#say')!;
    input.value = 'Hold refunds over £100';
    input.dispatchEvent(new Event('input'));
    await view.updateComplete;
    expect(root(view).querySelector('.hint')!.textContent).to.contain(
      'Approve risky tool calls'
    );
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
    await view.updateComplete;
    expect(cards(view)[0].getAttribute('aria-pressed')).to.equal('true');
    input.value = 'bake a cake';
    input.dispatchEvent(new Event('input'));
    await view.updateComplete;
    expect(root(view).querySelector('.hint')!.textContent).to.contain(
      'No matching outcome. Choose a card.'
    );
    expect(root(view).textContent).not.to.contain('Add a model');
    expect(sent.filter((r) => r.method !== 'GET')).to.have.length(0);
  });

  it('maps phrases to every outcome', () => {
    expect(matchOutcomes('review our pull requests')).to.deep.equal(['review']);
    expect(matchOutcomes('which skills and plugins load')).to.deep.equal([
      'govern',
    ]);
    expect(matchOutcomes('triage CI failures')).to.deep.equal(['automate']);
    expect(matchOutcomes('invite the team')).to.deep.equal(['team']);
    expect(matchOutcomes('')).to.deep.equal([]);
    expect(OUTCOME_CARDS.map((card) => card.choice)).to.deep.equal([
      'approve',
      'review',
      'govern',
      'automate',
      'team',
    ]);
  });
  describe('dictation', () => {
    let restore: () => void;
    let recorder: ReturnType<typeof installFakeRecorder>;
    beforeEach(() => {
      restore = installFakeRecognition();
      recorder = installFakeRecorder();
      sinon.stub(window, 'confirm').returns(true);
    });
    afterEach(() => {
      recorder.restore();
      restore();
      setConsoleSession(null);
    });
    const input = (view: StartView) =>
      root(view).querySelector<HTMLInputElement>('#say')!;
    const mic = (view: StartView) =>
      root(view).querySelector<HTMLButtonElement>('.mic')!;
    const status = (view: StartView) =>
      root(view).querySelector('[data-testid="say-voice"]')?.textContent ?? '';
    const type = (view: StartView, draft: string): void => {
      input(view).value = draft;
      input(view).dispatchEvent(new Event('input'));
    };
    const signIn = (
      permissions = ['view_ai_models'],
      enabled = true
    ): ConsoleReadCache => {
      const cache = new ConsoleReadCache({
        scope: 'own',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      });
      setConsoleSession({ enabled, permissions, cache });
      return cache;
    };
    const offer = (view: StartView) =>
      root(view).querySelector<HTMLButtonElement>('[data-testid="say-server"]');
    const writes = () => sent.filter((row) => row.method !== 'GET');

    it('lets typing cancel a pending start when access cannot be queried', async () => {
      Object.defineProperty(navigator, 'permissions', { value: undefined });
      const view = await mount();
      type(view, 'typed');
      mic(view).click();
      await view.updateComplete;
      expect(status(view)).to.contain('Waiting for dictation');
      expect(status(view)).to.contain('Press Stop to retry');
      expect(mic(view).getAttribute('aria-pressed')).to.equal('false');
      expect(input(view).readOnly).to.be.false;
      type(view, 'edited');
      const r = FakeRecognition.last!;
      expect(r.aborted).to.equal(1);
      r.allow();
      r.say('late');
      await view.updateComplete;
      expect(input(view).value).to.equal('edited');
      expect(recorder.requests()).to.equal(0);
    });

    it('keeps waiting and retry above phone tabs without scrolling on expiry', async () => {
      signIn();
      await setViewport({ width: 390, height: 844 });
      try {
        FakeRecognition.permission.state = 'granted';
        const view = await mount();
        // Reserve the header, bottom bar and a 34px safe area.
        view.style.cssText =
          'position:fixed;inset:54px 0 95px;overflow:auto;padding:16px';
        const bottom = view.getBoundingClientRect().bottom;
        const button = mic(view);
        view.scrollTop = button.getBoundingClientRect().bottom - bottom + 18;
        button.focus({ preventScroll: true });
        const clock = sinon.useFakeTimers({
          toFake: ['setTimeout', 'clearTimeout'],
        });
        button.click();
        await view.updateComplete;
        await view.updateComplete;
        const offset = view.scrollTop;
        const feedback = () =>
          root(view).querySelector('.voice')!.getBoundingClientRect();
        expect(feedback().bottom).to.be.at.most(bottom);
        clock.tick(22_300);
        clock.restore();
        await view.updateComplete;
        expect(offer(view)).to.exist;
        expect(view.scrollTop).to.equal(offset);
        expect(root(view).activeElement).to.equal(button);
        expect(feedback().bottom).to.be.at.most(bottom);
        view.scrollTop = view.scrollHeight;
        expect(feedback().bottom).to.be.at.most(bottom);
        expect(feedback().top).to.be.at.least(view.getBoundingClientRect().top);
      } finally {
        await setViewport({ width: 1280, height: 800 });
      }
    });

    it('recovers after a grant without recognition and keeps the draft', async () => {
      signIn();
      const view = await mount();
      type(view, 'typed  ');
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      mic(view).click();
      await view.updateComplete;
      FakeRecognition.permission.change('granted');
      window.dispatchEvent(new Event('focus'));
      await view.updateComplete;
      const waiting = status(view);
      clock.tick(22_300);
      clock.restore();
      await view.updateComplete;
      expect(status(view)).to.contain('Dictation didn’t start');
      expect(waiting).to.contain('Microphone allowed');
      expect(waiting).not.to.contain('Listening');
      expect(input(view).readOnly).to.be.false;
      expect(input(view).value).to.equal('typed  ');
      expect(offer(view)).to.exist;
      expect(recorder.requests()).to.equal(0);
      expect(writes()).to.be.empty;
    });

    for (const reason of ['Stop', 'aborted', 'stall']) {
      it(`recovers from an empty ${reason}, ignores late words and retries with the edited draft`, async () => {
        signIn();
        const view = await mount();
        type(view, 'typed');
        expect(offer(view)).to.be.null;
        const clock = sinon.useFakeTimers({
          toFake: ['setTimeout', 'clearTimeout'],
        });
        mic(view).click();
        const r = FakeRecognition.last!;
        r.allow();
        if (reason === 'Stop') mic(view).click();
        if (reason === 'aborted') r.fail('aborted');
        clock.tick(reason === 'stall' ? 25_000 : 2050);
        clock.restore();
        await view.updateComplete;
        expect(status(view)).to.contain('Try again');
        expect(input(view).readOnly).to.be.false;
        expect(offer(view)).to.exist;
        type(view, 'edited');
        r.say('stale');
        const retry = root(view).querySelector<HTMLButtonElement>(
          '[data-testid="say-retry"]'
        )!;
        retry.focus();
        retry.click();
        await view.updateComplete;
        expect(root(view).activeElement).to.equal(mic(view));
        expect(input(view).value).to.equal('edited');
        FakeRecognition.last!.say('and spoken');
        FakeRecognition.last!.end();
        await view.updateComplete;
        expect(input(view).value).to.equal('edited and spoken');
        expect(offer(view)).to.be.null;
        expect(recorder.requests()).to.equal(0);
        expect(writes()).to.be.empty;
      });
    }

    it('never restores an earlier draft after edits and a retry', async () => {
      const view = await mount();
      type(view, 'first');
      mic(view).click();
      FakeRecognition.last!.fail('network');
      await view.updateComplete;
      type(view, 'edited  ');
      await view.updateComplete;
      root(view)
        .querySelector<HTMLButtonElement>('[data-testid="say-retry"]')!
        .click();
      FakeRecognition.last!.fail('network');
      await view.updateComplete;
      expect(input(view).value).to.equal('edited  ');
      expect(writes()).to.be.empty;
    });

    for (const [label, enabled, permissions, error] of [
      ['old frame', false, ['view_ai_models'], 'network'],
      ['no access', true, ['view_agents'], 'network'],
      ['refusal', true, ['view_ai_models'], 'not-allowed'],
    ] as const) {
      it(`does not offer server recovery for ${label}`, async () => {
        signIn([...permissions], enabled);
        const view = await mount();
        mic(view).click();
        FakeRecognition.last!.fail(error);
        await view.updateComplete;
        expect(offer(view)).to.be.null;
        expect(recorder.requests()).to.equal(0);
        expect(writes()).to.be.empty;
      });
    }

    it('uses the guarded dialog without recognition and adds only reviewed words on explicit use', async () => {
      signIn();
      restore();
      restore = removeRecognition();
      FakeMediaRecorder.supported = ['audio/mp4'];
      const view = await mount();
      type(view, 'Please');
      await view.updateComplete;
      expect(mic(view)).to.be.null;
      offer(view)!.click();
      const dialog = root(view).querySelector('agent-dictation')!;
      const button = (id: string) =>
        dialog.shadowRoot!.querySelector<HTMLElement>(
          `[data-testid="dictation-${id}"]`
        );
      await waitUntil(() => button('record'));
      expect(dialog.shadowRoot!.textContent).not.to.contain('press Send');
      expect(recorder.requests()).to.equal(0);
      button('record')!.click();
      await waitUntil(() => button('record-stop'));
      expect(writes()).to.be.empty;
      button('record-stop')!.click();
      await waitUntil(() => button('transcript'));
      expect(writes()).to.have.length(1);
      expect(writes()[0].path).to.match(/\/audio\/transcriptions$/);
      const file = (writes()[0].body as FormData).get('audio') as File;
      expect(file.name).to.equal('dictation.mp4');
      expect(recorder.tracks[0].stops).to.equal(1);
      expect(input(view).value).to.equal('Please');
      const words = button('transcript') as HTMLTextAreaElement;
      words.value = 'review our pull requests';
      words.dispatchEvent(new Event('input'));
      button('use')!.click();
      await waitUntil(
        () => input(view).value === 'Please review our pull requests'
      );
      expect(root(view).activeElement).to.equal(input(view));
      expect(continueButton(view)!.disabled).to.be.true;
      expect(writes()).to.have.length(1);
      expect(go.called).to.be.false;
    });

    it('cancels a chosen recording on scope loss without uploading', async () => {
      const cache = signIn();
      const view = await mount();
      mic(view).click();
      FakeRecognition.last!.fail('network');
      await view.updateComplete;
      offer(view)!.click();
      const dialog = root(view).querySelector('agent-dictation')!;
      await dialog.updateComplete;
      dialog
        .shadowRoot!.querySelector<HTMLElement>(
          '[data-testid="dictation-record"]'
        )!
        .click();
      await waitUntil(() => recorder.requests() === 1);
      cache.dispose();
      await view.updateComplete;
      expect(recorder.tracks[0].stops).to.equal(1);
      expect(offer(view)).to.be.null;
      expect(writes()).to.be.empty;
    });

    it('keeps the typed words and adds what was said, once', async () => {
      const view = await mount();
      input(view).value = 'Review pull requests';
      input(view).dispatchEvent(new Event('input'));
      mic(view).click();
      await view.updateComplete;
      expect(status(view)).to.contain('Allow the microphone');
      const r = FakeRecognition.last!;
      r.allow();
      await view.updateComplete;
      expect(status(view)).to.contain('Listening');
      r.say('and hold', false);
      await view.updateComplete;
      expect(input(view).value).to.equal('Review pull requests and hold');
      r.say('and hold refunds');
      r.end();
      await view.updateComplete;
      expect(input(view).value).to.equal(
        'Review pull requests and hold refunds'
      );
      expect(status(view)).to.contain('Review the words');
      expect(sent.some((row) => row.method !== 'GET')).to.be.false;
    });

    it('Stop keeps the final words that arrive after it', async () => {
      const view = await mount();
      mic(view).click();
      const r = FakeRecognition.last!;
      r.allow();
      r.say('team', false);
      await view.updateComplete;
      mic(view).click();
      expect(r.stopped).to.equal(1);
      r.say('team rollout');
      r.end();
      await view.updateComplete;
      expect(input(view).value).to.equal('team rollout');
    });

    it('a silent end says so and Try again listens again', async () => {
      const view = await mount();
      input(view).value = 'typed';
      input(view).dispatchEvent(new Event('input'));
      mic(view).click();
      FakeRecognition.last!.allow();
      FakeRecognition.last!.end();
      await view.updateComplete;
      expect(status(view)).to.contain('No speech was heard');
      expect(input(view).value).to.equal('typed');
      root(view)
        .querySelector<HTMLButtonElement>('[data-testid="say-retry"]')!
        .click();
      expect(FakeRecognition.instances).to.have.length(2);
    });

    it('a blocked microphone explains it and restores the typed words', async () => {
      const view = await mount();
      input(view).value = 'typed';
      input(view).dispatchEvent(new Event('input'));
      mic(view).click();
      FakeRecognition.last!.say('partial', false);
      FakeRecognition.last!.fail('not-allowed');
      await view.updateComplete;
      expect(status(view)).to.contain('Microphone access is blocked');
      expect(input(view).value).to.equal('typed');
      expect(root(view).activeElement).to.not.equal(input(view));
    });

    it('leaving the page aborts and ignores late words', async () => {
      const view = await mount();
      mic(view).click();
      const r = FakeRecognition.last!;
      view.remove();
      expect(r.aborted).to.equal(1);
      r.say('late');
      expect(input(view).value).to.equal('');
    });

    const hideTab = (state: 'hidden' | 'visible'): void => {
      Object.defineProperty(document, 'visibilityState', {
        configurable: true,
        get: () => state,
      });
      document.dispatchEvent(new Event('visibilitychange'));
    };
    afterEach(() => {
      Reflect.deleteProperty(document, 'visibilityState');
    });

    it('a permission prompt that blurs the window keeps listening', async () => {
      const view = await mount();
      mic(view).click();
      const r = FakeRecognition.last!;
      window.dispatchEvent(new Event('blur'));
      r.allow();
      r.say('hold refunds');
      await view.updateComplete;
      expect(r.aborted).to.equal(0);
      expect(input(view).value).to.equal('hold refunds');
    });

    it('hiding the tab ends listening, keeps the words and never restarts', async () => {
      const view = await mount();
      input(view).value = 'typed';
      input(view).dispatchEvent(new Event('input'));
      mic(view).click();
      const r = FakeRecognition.last!;
      r.allow();
      r.say('and heard', false);
      hideTab('hidden');
      await view.updateComplete;
      expect(r.aborted).to.equal(1);
      expect(input(view).value).to.equal('typed and heard');
      expect(input(view).readOnly).to.be.false;
      r.say('late words');
      hideTab('visible');
      await view.updateComplete;
      expect(input(view).value).to.equal('typed and heard');
      expect(FakeRecognition.instances).to.have.length(1);
      expect(status(view)).to.contain('stopped when you left');
      expect(mic(view).getAttribute('aria-pressed')).to.equal('false');
    });

    it('pagehide while waiting for permission aborts; a late grant is ignored', async () => {
      const view = await mount();
      input(view).value = 'typed';
      input(view).dispatchEvent(new Event('input'));
      mic(view).click();
      const r = FakeRecognition.last!;
      window.dispatchEvent(new Event('pagehide'));
      await view.updateComplete;
      expect(r.aborted).to.equal(1);
      r.allow();
      r.say('after the grant');
      // Back from the back-forward cache: nothing starts by itself.
      window.dispatchEvent(
        new PageTransitionEvent('pageshow', { persisted: true })
      );
      await view.updateComplete;
      expect(input(view).value).to.equal('typed');
      expect(FakeRecognition.instances).to.have.length(1);
      expect(sent.some((row) => row.method !== 'GET')).to.be.false;
    });
  });

  it('hands the words to Find for docs and Ask, and saves nothing', async () => {
    const view = await mount();
    const before = sent.length;
    const say = root(view).querySelector<HTMLInputElement>('#say')!;
    say.value = 'How do I setup code review?';
    say.dispatchEvent(new Event('input'));
    await view.updateComplete;
    let asked = '';
    const find = (e: Event) => {
      asked = (e as CustomEvent<{ query: string }>).detail.query;
      e.preventDefault();
    };
    window.addEventListener('preloop-find', find);
    const button = root(view).querySelector<HTMLButtonElement>(
      '[data-testid="start-find-help"]'
    )!;
    expect(button.textContent).to.contain('Search help or ask about this');
    button.click();
    window.removeEventListener('preloop-find', find);
    expect(asked).to.equal('How do I setup code review?');
    expect(sent.length).to.equal(before);
  });

  it('opens the docs when no Find is mounted', async () => {
    const view = await mount();
    const open = sinon.stub(window, 'open').returns(null);
    root(view)
      .querySelector<HTMLButtonElement>('[data-testid="start-find-help"]')!
      .click();
    open.restore();
    expect(open.calledOnceWith('https://docs.preloop.ai/')).to.equal(true);
  });
});
