import { PREPARE_EVENT, takePendingAsk } from '../../components/agent-ask';
import {
  aTimeout,
  expect,
  fixture,
  html,
  nextFrame,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import { setViewport } from '@web/test-runner-commands';
import {
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { setConsoleReader, setConsoleSession } from '../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { ConsoleReadCache } from '../../console-read-cache';
import { Router } from '../../router';
import { OUTCOME_CARDS } from '../../utils/plan-catalogue';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { continueTarget, type StartView } from './start-view';
import './start-view';
import {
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
  let eligibility: () => Response;
  let preview: () => Promise<Response> | Response;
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
    eligibility = () => json({});
    preview = () => json({});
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
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      sent.push({ method, path: url.pathname, body });
      if (url.pathname.endsWith('/agent/eligibility')) return eligibility();
      if (url.pathname.endsWith('/console/outcomes/dismiss'))
        return json(outcomes({ welcome_dismissed: true, landing: 'briefing' }));
      if (url.pathname.endsWith('/console/outcomes'))
        return method === 'PUT' ? save(body) : json(read);
      if (url.pathname.endsWith('/console/plan/preview')) return preview();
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
          root(view)
            .querySelector('.joining')
            ?.textContent!.includes('owner@example.com')
        );
      else expect(root(view).querySelector('.joining')).to.equal(null);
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
    save = (body) => {
      const choices = body.choices.map((choice) => ({
        choice,
        chosen_at: '2026-12-16T00:00:00Z',
        chosen_by_you: true,
      }));
      return json(outcomes({ choices, landing: 'briefing', plan: true }));
    };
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

  it('opens the rollout plan only when the server says there is one', () => {
    expect(continueTarget(false, ['govern'])).to.equal(
      '/console?outcome=govern'
    );
    expect(continueTarget(true, ['team'])).to.equal('/console/plan');
    // A one-person account with two outcomes keeps them on Home.
    expect(continueTarget(false, ['review', 'automate'])).to.equal(
      '/console?outcome=review'
    );
  });

  it('keeps Continue in reach on a phone once something is chosen', async () => {
    await setViewport({ width: 390, height: 844 });
    const view = await mount();
    const [beside, below] = ['.beside', '.below'].map((name) =>
      root(view).querySelector<HTMLElement>(name)!
    );
    expect(getComputedStyle(beside).display).to.equal('none');
    // Nothing is chosen, so nothing lies over the cards.
    const last = cards(view)[4].getBoundingClientRect().bottom;
    expect(below.getBoundingClientRect().top).to.be.at.least(last);
    expect(getComputedStyle(below.parentElement!).position).to.equal('static');
    // The shell scrolls the page in an area with this padding below.
    view.parentElement!.style.cssText =
      'position: fixed; inset: 0; overflow: auto; padding-bottom: 16px';
    cards(view)[0].click();
    await view.updateComplete;
    expect(below.getBoundingClientRect().bottom).to.be.at.most(innerHeight);
    below.click();
    await waitUntil(() => go.called);
    await setViewport({ width: 1280, height: 800 });
  });

  it('drops the invitation line once something was chosen', async () => {
    read = outcomes({
      landing: 'start',
      choices: [
        {
          choice: 'approve',
          chosen_at: '2026-12-01T00:00:00Z',
          chosen_by_you: true,
        },
      ],
    });
    fetchStub
      .withArgs(sinon.match(/auth\/users\/me$/))
      .resolves(json({ is_account_owner: true, email: 'owner@example.com' }));
    const view = await mount();
    await waitUntil(() => root(view).textContent!.includes('Already chosen'));
    await aTimeout(50);
    expect(root(view).querySelector('.joining')).to.equal(null);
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

  const newSession = (): ConsoleReadCache => {
    const cache = new ConsoleReadCache({
      scope: 'one',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      permissions: ['view_ai_models'],
      cache,
    });
    return cache;
  };

  describe('self-hosted agent model setup', () => {
    let access: Record<string, unknown>;
    let brand: unknown;
    const setup = (view: StartView) =>
      root(view).querySelector<HTMLElement>('[data-testid=model-setup]');
    const click = async (view: StartView, label: string): Promise<void> => {
      const button = [
        ...setup(view)!.querySelectorAll<HTMLElement>('sl-button'),
      ].find((el) => el.textContent?.trim() === label);
      expect(button, label).to.exist;
      button!.click();
      await view.updateComplete;
    };

    beforeEach(() => {
      brand = Reflect.get(window, 'BRAND_CONFIG');
      Reflect.set(window, 'BRAND_CONFIG', { edition: 'selfhosted' });
      access = {
        enabled: true,
        available: false,
        reason: 'no_model',
        can_manage: true,
        can_choose_model: true,
        model_status: 'missing',
      };
      eligibility = () => json(access);
      setConsoleSession({
        enabled: true,
        agentOffered: true,
        cache: newSession(),
        permissions: ['manage_account', 'view_ai_models', 'edit_ai_models'],
      });
    });

    afterEach(() => {
      Reflect.set(window, 'BRAND_CONFIG', brand);
      takePendingAsk('');
      setConsoleSession(null);
    });

    it('keeps choices through skip, resume and an explicit gateway test draft', async () => {
      const view = await mount();
      await waitUntil(() => !!setup(view));
      expect(setup(view)!.querySelector('a')!.getAttribute('href')).to.equal(
        '/console/models'
      );
      expect(setup(view)!.textContent).to.contain('provider');
      expect(root(view).querySelector('textarea')).to.equal(null);
      cards(view)[0].click();
      await click(view, 'Skip for now');
      expect(continueButton(view)!.disabled).to.be.false;
      await click(view, 'Resume model setup');
      access = {
        ...access,
        available: true,
        reason: 'available',
        model_source: 'own',
        model: 'Example LLM',
      };
      await click(view, 'Check default');
      await waitUntil(
        () => !!setup(view)?.textContent?.includes('Example LLM')
      );
      await click(view, 'Test in agent');
      const draft = takePendingAsk('account');
      expect(draft?.text).to.contain('Reply');
      expect(draft?.send).not.to.be.true;
      await click(view, 'Done');
      expect(setup(view)).to.equal(null);
      expect(root(view).querySelector('textarea')).to.exist;
      expect(sent.every((c) => c.method === 'GET')).to.be.true;
      expect(cards(view)[0].getAttribute('aria-pressed')).to.equal('true');
    });

    it('keeps setup available after a failed check and drops it on permission loss', async () => {
      const view = await mount();
      await waitUntil(() => !!setup(view));
      eligibility = () => json({}, 503);
      await click(view, 'Check default');
      await waitUntil(() => !!setup(view)?.textContent?.includes('Try again'));
      eligibility = () => json({ ...access, can_manage: false });
      await click(view, 'Check default');
      await waitUntil(() => !setup(view));
      expect(cards(view)).to.have.length(5);
    });

    for (const [status, guidance] of Object.entries({
      unpriced: 'price and token limits',
      ambiguous: 'Choose one default',
    })) {
      it(
        'explains a default marked ' + status + ' even after retry',
        async () => {
          access.model_status = status;
          const view = await mount();
          await waitUntil(() => !!setup(view));
          expect(setup(view)!.textContent).to.contain(guidance);
          await click(view, 'Check default');
          await waitUntil(() => !!setup(view)?.textContent?.includes('Still'));
          expect(setup(view)!.textContent).to.contain(guidance);
          expect(setup(view)!.textContent).not.to.contain('credentials');
        }
      );
    }

    it('separates model setup, account opt-in and testing without enabling anything', async () => {
      Object.assign(access, {
        enabled: false,
        reason: 'account_off',
        can_view: true,
      });
      const view = await mount();
      await waitUntil(() => !!setup(view));
      const link = (href: string) =>
        setup(view)?.querySelector(`a[href="${href}"]`);
      const settings = '/console/agents/preloop_agent?tab=access';
      expect(link('/console/models')).to.exist;
      expect(link(settings)).to.exist;
      expect(setup(view)!.textContent).to.contain('off for this account');
      await click(view, 'Skip for now');
      expect(cards(view)).to.have.length(5);
      await click(view, 'Resume model setup');
      Object.assign(access, {
        model_status: 'ready',
        model_source: 'built_in',
        model: 'System LLM',
      });
      await click(view, 'Check setup');
      await waitUntil(() => !link('/console/models'));
      expect(link(settings)).to.exist;
      expect(setup(view)!.textContent).not.to.contain('Test in agent');
      Object.assign(access, {
        enabled: true,
        available: true,
        reason: 'available',
      });
      await click(view, 'Check setup');
      await waitUntil(
        () => !!setup(view)?.textContent?.includes('Test in agent')
      );
      expect(link(settings)).not.to.exist;
      expect(sent.every((c) => c.method === 'GET')).to.be.true;
    });

    it('explains an invalid default and lets the owner proceed manually', async () => {
      access.model_status = 'incompatible';
      const view = await mount();
      await waitUntil(() => !!setup(view));
      expect(setup(view)!.textContent).to.contain('credentials');
      await click(view, 'Check default');
      await waitUntil(() => !!setup(view)?.textContent?.includes('Still'));
      await click(view, 'Skip for now');
      cards(view)[1].click();
      await view.updateComplete;
      continueButton(view)!.click();
      await waitUntil(() => go.called);
      expect(
        sent.filter((c) => c.method !== 'GET').map((c) => c.path)
      ).to.deep.equal(['/api/v1/console/outcomes']);
    });

    for (const [label, change] of Object.entries({
      member: { can_manage: false },
      'no model edit permission': { can_choose_model: false },
      disabled: { enabled: false, reason: 'instance_off' },
      'account off without agent access': {
        enabled: false,
        reason: 'account_off',
        can_view: false,
      },
      'system fallback': {
        available: true,
        reason: 'available',
        model_source: 'built_in',
      },
      'own default': {
        available: true,
        reason: 'available',
        model_source: 'own',
      },
    })) {
      it('leaves Start alone for ' + label, async () => {
        Object.assign(access, change);
        const view = await mount();
        await waitUntil(() =>
          sent.some((c) => c.path.endsWith('/agent/eligibility'))
        );
        await nextFrame();
        expect(setup(view)).to.equal(null);
      });
    }

    it('does not probe Cloud or an instance without the agent', async () => {
      Reflect.set(window, 'BRAND_CONFIG', { edition: 'saas' });
      expect(setup(await mount())).to.equal(null);
      Reflect.set(window, 'BRAND_CONFIG', { edition: 'selfhosted' });
      newSession();
      expect(setup(await mount())).to.equal(null);
      expect(sent.some((c) => c.path.endsWith('/agent/eligibility'))).to.be
        .false;
    });
  });

  it('offers setup help as an editable draft only while starting', async () => {
    const cache = newSession();
    setConsoleSession({
      enabled: true,
      agentOffered: true,
      cache,
      permissions: ['view_ai_models'],
    });
    try {
      const view = await mount();
      const selector = '[data-testid=agent-setup-help]';
      root(view).querySelector<HTMLElement>(selector)!.click();
      const ask = takePendingAsk('account');
      expect(ask?.text).to.contain('get started');
      expect(ask?.fresh).to.be.true;
      expect(sent.some((c) => c.method === 'POST')).to.be.false;
      Reflect.set(view, 'outcomes', outcomes({ landing: 'briefing' }));
      await view.updateComplete;
      expect(root(view).querySelector(selector)).to.equal(null);
    } finally {
      setConsoleSession(null);
    }
  });

  describe('the box for the person’s own words', () => {
    const offer = (agentOffered = true, enabled = true): void =>
      setConsoleSession({
        enabled,
        agentOffered,
        cache: newSession(),
        permissions: ['view_ai_models'],
      });
    const section = (view: StartView) =>
      root(view).querySelector<HTMLElement>('[data-testid=start-ask]');
    const field = (view: StartView) =>
      section(view)!.querySelector<HTMLTextAreaElement>('textarea')!;
    const send = (view: StartView) =>
      section(view)!.querySelector<HTMLElement & { disabled: boolean }>(
        'sl-button'
      )!;
    const type = async (view: StartView, text: string): Promise<void> => {
      field(view).value = text;
      field(view).dispatchEvent(new Event('input'));
      // Send waits for the server to say whether the day has room.
      await waitUntil(() => Reflect.get(view, 'agentClosed') !== null);
      await view.updateComplete;
    };
    const press = (view: StartView, init: KeyboardEventInit): boolean =>
      field(view).dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Enter',
          cancelable: true,
          ...init,
        })
      );

    afterEach(() => {
      takePendingAsk('');
      setConsoleSession(null);
    });

    it('ends the page, after the cards, for an admin and a member', async () => {
      offer();
      for (const can_edit of [true, false]) {
        read = outcomes({ can_edit });
        const view = await mount();
        expect(root(view).querySelector('.page')!.lastElementChild).to.equal(
          section(view)
        );
        expect(section(view)!.textContent).to.contain('in your own words');
        expect(send(view).disabled).to.be.true;
      }
    });

    it('comes first when every outcome is already chosen', async () => {
      offer();
      read = outcomes({
        choices: OUTCOME_CARDS.map(({ choice }) => ({
          choice,
          chosen_at: '2026-12-16T00:00:00Z',
          chosen_by_you: true,
        })),
      });
      const view = await mount();
      expect(continueButton(view)!.disabled).to.be.true;
      const box = section(view)!;
      expect(box.previousElementSibling!.localName).to.equal('header');
      expect(box.getBoundingClientRect().bottom).to.be.below(
        root(view).querySelector('.cards')!.getBoundingClientRect().top
      );
      expect(box.textContent).to.contain('What do you need next?');
      expect(root(view).querySelectorAll('.ask')).to.have.length(1);
    });

    it('is absent when the agent is not offered or in Classic', async () => {
      for (const [offered, enabled] of [
        [false, true],
        [true, false],
      ]) {
        offer(offered, enabled);
        expect(section(await mount())).to.equal(null);
      }
    });

    it('sends the words as a new conversation and clears once accepted', async () => {
      offer();
      const view = await mount();
      await type(view, '  Stop my agents from deleting data  ');
      send(view).click();
      send(view).click();
      const ask = takePendingAsk('')!;
      expect(ask).to.include({
        text: 'Stop my agents from deleting data',
        fresh: true,
        send: true,
      });
      expect(takePendingAsk('')).to.equal(null);
      expect(ask.current!()).to.be.true;
      expect(field(view).value).to.contain('Stop my agents');
      ask.settled!(true);
      await view.updateComplete;
      expect(field(view).value).to.equal('');
    });

    it('takes no words once the day’s amount is used up', async () => {
      offer();
      const view = await mount();
      fetchStub.callsFake(async () =>
        json({
          available: false,
          reason: 'daily_cap',
          limit_cause: 'spent',
          model_source: 'built_in',
          can_choose_model: true,
          remaining_usd: '0',
        })
      );
      field(view).dispatchEvent(new Event('focus'));
      await waitUntil(
        () => section(view)!.querySelector('[data-testid=start-ask-closed]'),
        'the reason is shown'
      );
      expect(section(view)!.textContent).to.contain('is used up');
      await type(view, 'Review our code');
      expect(send(view).disabled).to.be.true;
      press(view, {});
      expect(takePendingAsk('')).to.equal(null);
      expect(field(view).value).to.equal('Review our code');
    });

    it('keeps Send off until the day is known to have room', async () => {
      offer();
      const view = await mount();
      let answer: (response: Response) => void = () => {};
      fetchStub.callsFake(() => new Promise((resolve) => (answer = resolve)));
      field(view).value = 'Review our code';
      field(view).dispatchEvent(new Event('input'));
      await view.updateComplete;
      expect(send(view).disabled).to.be.true;
      // Enter waits with it, and the words are not sent twice.
      press(view, {});
      expect(takePendingAsk('')).to.equal(null);
      await waitUntil(() => fetchStub.called);
      await aTimeout(0);
      answer(json({ available: true, reason: 'available' }));
      await waitUntil(() => !send(view).disabled, 'Send is on');
      const ask = takePendingAsk('');
      expect(ask?.text).to.equal('Review our code');
      ask!.settled!(true);
    });

    it('keeps the words when the agent could not take them', async () => {
      offer();
      const view = await mount();
      await type(view, 'Review our code');
      send(view).click();
      takePendingAsk('')!.settled!(false);
      await view.updateComplete;
      expect(field(view).value).to.equal('Review our code');
      send(view).click();
      const again = takePendingAsk('')!;
      expect(again.text).to.equal('Review our code');
      newSession();
      expect(again.current!()).to.be.false;
    });

    it('sends on Enter, not on Shift+Enter or while composing', async () => {
      offer();
      const view = await mount();
      await type(view, 'Set a limit');
      press(view, { shiftKey: true });
      press(view, { isComposing: true });
      expect(takePendingAsk('')).to.equal(null);
      expect(press(view, {})).to.be.false;
      expect(takePendingAsk('')!.text).to.equal('Set a limit');
    });

    it('sends nothing for blank words', async () => {
      offer();
      const view = await mount();
      await type(view, '   ');
      press(view, {});
      expect(takePendingAsk('')).to.equal(null);
    });

    it('says the person is about to write once the field has focus', async () => {
      offer();
      const view = await mount();
      const heard = sinon.spy();
      window.addEventListener(PREPARE_EVENT, heard);
      try {
        expect(heard.called).to.be.false;
        field(view).focus();
        expect(heard.calledOnce).to.be.true;
      } finally {
        window.removeEventListener(PREPARE_EVENT, heard);
      }
    });

    it('fits a phone with a full-width field and a large Send', async () => {
      await setViewport({ width: 390, height: 844 });
      try {
        offer();
        const view = await mount();
        await type(view, 'Anything');
        const box = section(view)!.getBoundingClientRect();
        expect(field(view).getBoundingClientRect().width).to.equal(box.width);
        expect(send(view).getBoundingClientRect().height).to.be.at.least(44);
        expect(getComputedStyle(field(view)).fontSize).to.equal('16px');
        expect(document.documentElement.scrollWidth).to.be.at.most(390);
      } finally {
        await setViewport({ width: 1280, height: 900 });
      }
    });
  });

  for (const recognition of [true, false]) {
    it(`offers no dictation with browser recognition ${recognition ? 'present' : 'absent'} and recording available`, async () => {
      const cache = newSession();
      const restore = recognition
        ? installFakeRecognition()
        : removeRecognition();
      const recorder = installFakeRecorder();
      try {
        const view = await mount();
        expect(
          root(view).querySelector(
            '.mic, agent-dictation, [data-testid="say-server"], [aria-label="Dictate"], sl-icon[name="mic"]'
          )
        ).to.be.null;
        expect(FakeRecognition.instances).to.be.empty;
        expect(recorder.requests()).to.equal(0);
        expect(sent.some((row) => row.method !== 'GET')).to.be.false;
      } finally {
        recorder.restore();
        restore();
        cache.dispose();
        setConsoleSession(null);
      }
    });
  }

  it('asks for no preview when the person cannot edit the setup', async () => {
    newSession();
    try {
      await mount();
      await new Promise((resolve) => setTimeout(resolve, 30));
      expect(
        (window.fetch as sinon.SinonStub)
          .getCalls()
          .some((call) => String(call.args[0]).includes('/plan/preview'))
      ).to.equal(false);
    } finally {
      setConsoleSession(null);
    }
  });

  it('drops pending choices on scope loss without saving', async () => {
    const cache = newSession();
    try {
      const view = await mount();
      cards(view)[0].click();
      await view.updateComplete;
      expect(continueButton(view)!.disabled).to.be.false;
      cache.dispose();
      await view.updateComplete;
      expect(root(view).textContent).to.contain('Your access changed.');
      expect(cards(view)).to.be.empty;
      expect(continueButton(view)).to.be.null;
      expect(root(view).querySelector('.mic')).to.equal(null);
      expect(sent.some((row) => row.method !== 'GET')).to.be.false;
    } finally {
      setConsoleSession(null);
    }
  });

  describe('permission revision', () => {
    let cache: ConsoleReadCache;
    let view: StartView;
    const saved = (choice: string) => ({
      choice,
      chosen_at: '2026-01-01T00:00:00Z',
      chosen_by_you: true,
    });

    async function accept(
      account = 'account',
      permissions = ['manage_account']
    ): Promise<ConsoleReadCache> {
      fetchStub.withArgs(sinon.match(/auth\/users\/me$/)).resolves(
        json({
          id: 'member',
          person_id: 'reader',
          account_id: account,
          permissions,
        })
      );
      const profile = await getUserProfile();
      setConsoleReader(profile);
      cache = new ConsoleReadCache({
        account,
        person: 'reader',
        effectivePerson: 'member',
        scope: 'test',
        accessRevision: permissions.join(','),
      });
      setConsoleSession({
        enabled: true,
        permissions: profile.permissions ?? null,
        cache,
      });
      return cache;
    }

    function withdraw(): (next?: ConsoleReadCache) => void {
      let finish!: (next?: ConsoleReadCache) => void;
      cache.permissionCheck = new Promise((resolve) => (finish = resolve));
      setConsoleSession(null);
      invalidateUserProfileCache();
      return finish;
    }

    beforeEach(async () => {
      setNewConsoleForTest(true);
      await accept();
      read = outcomes({ landing: 'briefing', choices: [saved('review')] });
      view = await mount();
      cards(view)[0].click();
    });

    afterEach(() => {
      setConsoleSession(null);
      setConsoleReader(null);
      resetConsolePreferencesForTest();
      expect(go.called).to.be.false;
      expect(sent.every((row) => row.method === 'GET')).to.be.true;
    });

    async function holdPlan(): Promise<(response: Response) => void> {
      const finish = withdraw();
      await view.updateComplete;
      expect(cards(view)).to.be.empty;
      let release!: (response: Response) => void;
      fetchStub
        .withArgs(sinon.match(/console\/outcomes$/))
        .callsFake(
          () => new Promise<Response>((resolve) => (release = resolve))
        );
      await accept();
      expect(release).to.be.undefined;
      finish(cache);
      await waitUntil(() => !!release);
      expect(continueButton(view)).to.be.null;
      return release;
    }

    it('shows only a status until the permission check settles', async () => {
      const finish = withdraw();
      await view.updateComplete;
      expect(root(view).textContent?.trim()).to.equal('Checking access…');
      expect(root(view).querySelector('a, button, sl-button, strong')).to.be
        .null;
      finish();
      await waitUntil(() => root(view).querySelector('a[href="/console"]'));
      expect(root(view).textContent).to.contain('Your access changed.');
    });

    it('shows only a loading status until the fresh plan is refused', async () => {
      const release = await holdPlan();
      expect(
        root(view).querySelector('[role="status"]')?.textContent?.trim()
      ).to.equal('Loading choices…');
      expect(root(view).querySelector('a, button, sl-button, strong')).to.be
        .null;
      release(json({}, 403));
      await waitUntil(() => root(view).querySelector('a[href="/console"]'));
      expect(root(view).textContent).to.contain('Your access changed.');
      expect(cards(view)).to.be.empty;
    });

    it('waits for the accepted reader and fresh choices, keeping only unsaved picks', async () => {
      const oldCard = cards(view)[0];
      cards(view)[2].click();
      const release = await holdPlan();
      expect(root(view).textContent?.trim()).to.equal('Loading choices…');
      release(
        json(
          outcomes({
            revision: 'b'.repeat(64),
            landing: 'briefing',
            choices: [saved('review'), saved('govern')],
          })
        )
      );
      await waitUntil(() => cards(view).length === 5);
      oldCard.click();
      await view.updateComplete;
      expect(
        cards(view)
          .filter((c) => c.ariaPressed === 'true')
          .map((c) => c.dataset.choice)
      ).to.deep.equal(['approve']);
      expect(root(view).querySelectorAll('.chip')).to.have.length(2);
      expect(continueButton(view)!.disabled).to.be.false;
      cache.dispose();
      await view.updateComplete;
      expect(cards(view)).to.be.empty;
    });

    for (const change of ['cache', 'login']) {
      it(`ignores a delayed plan after the replacement ${change} changes`, async () => {
        const release = await holdPlan();
        if (change === 'cache') setConsoleSession(null);
        else localStorage.setItem('accessToken', 'other-test-only');
        release(json(outcomes()));
        await nextFrame();
        expect(cards(view)).to.be.empty;
        expect(continueButton(view)).to.be.null;
        expect(root(view).textContent).to.contain('Your access changed.');
      });
    }

    it('starts fresh when the same reader has different grants', async () => {
      const finish = withdraw();
      finish(await accept('account', ['manage_account', 'view_flows']));
      await waitUntil(() => cards(view).length === 5);
      expect(continueButton(view)!.disabled).to.be.true;
      expect(root(view).querySelector('.chip')).to.exist;
    });

    it('shows the member restriction when plan editing is withdrawn', async () => {
      const finish = withdraw();
      read = outcomes({ can_edit: false, landing: 'member' });
      finish(await accept());
      await waitUntil(() => root(view).querySelector('.denied'));
      expect(cards(view)).to.be.empty;
      expect(continueButton(view)).to.be.null;
    });

    for (const failure of ['unavailable', 'incomplete']) {
      it(`offers a clean reload when the fresh plan is ${failure}`, async () => {
        const finish = withdraw();
        const plans = fetchStub
          .withArgs(sinon.match(/console\/outcomes$/))
          .resolves(
            failure === 'unavailable'
              ? json({}, 500)
              : json(outcomes({ choices: null }))
          );
        finish(await accept());
        await waitUntil(() => root(view).textContent!.includes('Reload Start'));
        expect(cards(view)).to.be.empty;
        plans.resolves(json(read));
        root(view).querySelector<HTMLElement>('sl-button')!.click();
        await waitUntil(() => cards(view).length === 5);
        expect(continueButton(view)!.disabled).to.be.true;
        expect(root(view).querySelector('.chip')).to.exist;
      });
    }

    for (const change of [
      'login',
      'account',
      'denial',
      'supersession',
      'invalidation',
    ]) {
      it(`rejects a stale handoff after ${change}`, async () => {
        const finish = withdraw();
        if (change === 'login' || change === 'account') setConsoleReader(null);
        if (change === 'login')
          localStorage.setItem('accessToken', 'other-test-only');
        const next = await accept(change === 'account' ? 'other' : 'account');
        if (change === 'supersession') await accept();
        if (change === 'invalidation') invalidateApiCaches();
        const before = fetchStub.callCount;
        finish(change === 'denial' ? undefined : next);
        await nextFrame();
        expect(fetchStub.callCount).to.equal(before);
        expect(cards(view)).to.be.empty;
        expect(root(view).textContent).to.contain('Your access changed.');
      });
    }
  });

  it('titles the tab Start and keeps both secondary actions usable at 390', async () => {
    await setViewport({ width: 390, height: 844 });
    try {
      const view = await mount();
      expect(document.title.startsWith('Start')).to.be.true;
      const actions = root(view).querySelectorAll('button.look');
      expect(actions).to.have.length(2);
      for (const action of actions) {
        const { width, height } = action.getBoundingClientRect();
        expect(height).to.be.at.least(44);
        expect(width).to.be.at.least(44);
      }
      expect(view.scrollWidth).to.be.at.most(view.clientWidth);
    } finally {
      await setViewport({ width: 1280, height: 800 });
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

  it('offers only deliberate card selection, with no text or Enter shortcut', async () => {
    const view = await mount();
    expect(
      root(view).querySelector(
        'input, textarea, sl-input, sl-textarea, [contenteditable], [role="textbox"]'
      )
    ).to.be.null;
    expect(root(view).textContent).not.to.match(
      /say what you want|matches words|matching outcome|search help or ask|dictate|transcribe/i
    );
    expect(root(view).textContent).not.to.contain('Add a model');
    root(view)
      .querySelector('h1')!
      .dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Enter',
          bubbles: true,
          composed: true,
        })
      );
    await view.updateComplete;
    expect(
      cards(view).every((card) => card.getAttribute('aria-pressed') === 'false')
    ).to.be.true;
    expect(continueButton(view)!.disabled).to.be.true;
    expect(sent.filter((r) => r.method !== 'GET')).to.have.length(0);
    // Reads only: the choices, the profile and the read-only preview.
    expect(
      sent.filter((r) => r.path.startsWith('/api/')).map((r) => r.path)
    ).to.have.members([
      '/api/v1/console/outcomes',
      '/api/v1/auth/users/me',
      '/api/v1/console/plan/preview',
    ]);
  });

  it('keeps the five manual choices in catalogue order', () => {
    expect(OUTCOME_CARDS.map((card) => card.choice)).to.deep.equal([
      'approve',
      'review',
      'govern',
      'automate',
      'team',
    ]);
  });

  it('adds only the selected card and follows the merged saved plan', async () => {
    const earlier = {
      choice: 'review',
      chosen_at: '2026-12-01T00:00:00Z',
      chosen_by_you: true,
    };
    read = outcomes({ landing: 'briefing', choices: [earlier] });
    save = () =>
      json(
        outcomes({
          landing: 'briefing',
          choices: [earlier, { ...earlier, choice: 'approve' }],
          plan: true,
        })
      );
    const view = await mount();
    expect(continueButton(view)!.disabled).to.be.true;
    cards(view)[0].click();
    await view.updateComplete;
    expect(sent.some((row) => row.method !== 'GET')).to.be.false;
    continueButton(view)!.click();
    await waitUntil(() => go.called);
    expect(sent.find((r) => r.method === 'PUT')!.body).to.deep.equal({
      choices: ['approve'],
      revision: read.revision,
    });
    expect(go.firstCall.args[0]).to.equal('/console/plan');
  });

  it('opens an empty Find for help without changing the selection or saving', async () => {
    const view = await mount();
    cards(view)[1].click();
    await view.updateComplete;
    const before = sent.length;
    const queries: string[] = [];
    const find = (e: Event) => {
      queries.push((e as CustomEvent<{ query: string }>).detail.query);
      e.preventDefault();
    };
    const open = sinon.stub(window, 'open').returns(null);
    const button = root(view).querySelector<HTMLButtonElement>(
      '[data-testid="start-find-help"]'
    )!;
    expect(button.textContent!.trim()).to.equal('Search help');
    window.addEventListener('preloop-find', find);
    try {
      button.click();
    } finally {
      window.removeEventListener('preloop-find', find);
    }
    expect(queries).to.deep.equal(['']);
    expect(open.called).to.be.false;
    expect(cards(view)[1].getAttribute('aria-pressed')).to.equal('true');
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

  describe('the rollout steps', () => {
    const KEYS = ['team', 'agents', 'review', 'presets', 'controls', 'reports'];
    const derived = (
      states: Record<string, [string, string]> = {}
    ): Record<string, unknown> => ({
      team: {
        steps: KEYS.map((key, index) => ({
          key,
          number: index + 1,
          state: states[key]?.[0] ?? 'todo',
          evidence: states[key]?.[1] ?? 'Not yet.',
          href: null,
          facts: {},
        })),
        progress: {
          verified: Object.values(states).filter(([s]) => s === 'done').length,
          skipped: 0,
          total: 6,
        },
      },
      rails: [
        { outcome: 'approve', progress: { verified: 2, skipped: 0, total: 4 } },
        { outcome: 'review', progress: { verified: 0, skipped: 0, total: 3 } },
        { outcome: 'govern', progress: { verified: 1, skipped: 0, total: 3 } },
        {
          outcome: 'automate',
          progress: { verified: 0, skipped: 0, total: 3 },
        },
      ],
    });
    const lines = (view: StartView) => [
      ...root(view).querySelectorAll<HTMLElement>('.steps li'),
    ];

    /** Open the steps: they belong to a team card that is picked. */
    const pick = async (view: StartView): Promise<void> => {
      cards(view)[4].click();
      await view.updateComplete;
    };

    it('shows the steps only while the team card is picked', async () => {
      preview = () => json(derived({ team: ['done', '2 members.'] }));
      const view = await mount();
      await waitUntil(() => root(view).querySelector('.chip.count'));
      expect(root(view).querySelector('.steps')).to.be.null;
      await pick(view);
      expect(lines(view)).to.have.length(6);
      await pick(view);
      expect(root(view).querySelector('.steps')).to.be.null;
    });

    it('lists six numbered steps with title and need before any request returns', async () => {
      preview = () => new Promise<Response>(() => {});
      const view = await mount();
      await pick(view);
      const items = lines(view);
      expect(
        items.map((li) => li.querySelector('.number')!.textContent)
      ).to.deep.equal(['1', '2', '3', '4', '5', '6']);
      expect(items[0].querySelector('.title')!.textContent).to.equal(
        'Bring the team'
      );
      expect(items[5].querySelector('.need')!.textContent).to.equal(
        'Cost per pull request and the weekly delivery report.'
      );
      expect(items.every((li) => !li.querySelector('.label'))).to.be.true;
      expect(root(view).textContent).not.to.contain('Could not check');
    });

    it('fills in each state word and sentence from the preview', async () => {
      preview = () =>
        json(
          derived({
            team: ['done', '6 members. Single sign-on is on.'],
            controls: ['waiting', '2 of 3 in place.'],
            reports: ['todo', 'Not scheduled.'],
          })
        );
      const view = await mount();
      await pick(view);
      await waitUntil(() => root(view).querySelector('.steps .label'));
      const text = lines(view).map((li) =>
        li.querySelector('.state')!.textContent!.replace(/\s+/g, ' ').trim()
      );
      expect(text[0]).to.equal('Done · 6 members. Single sign-on is on.');
      expect(text[4]).to.equal('Waiting · 2 of 3 in place.');
      expect(text[5]).to.equal('To do · Not scheduled.');
    });

    it('counts what is already in place on cards that are not chosen', async () => {
      read = outcomes({
        choices: [
          {
            choice: 'review',
            chosen_at: '2026-12-16T00:00:00Z',
            chosen_by_you: true,
          },
        ],
        landing: 'briefing',
      });
      preview = () => json(derived({ team: ['done', '2 members.'] }));
      const view = await mount();
      await waitUntil(() => root(view).querySelector('.chip.count'));
      const chip = (choice: string) =>
        root(view)
          .querySelector(`[data-outcome="${choice}"] .chip`)
          ?.textContent?.trim();
      expect(chip('approve')).to.equal('2 of 4 already in place');
      expect(chip('govern')).to.equal('1 of 3 already in place');
      expect(chip('automate')).to.equal(undefined);
      expect(chip('team')).to.equal('1 of 6 already in place');
      expect(chip('review')).to.equal('Already chosen');
      const links = root(view).querySelector('[data-outcome="review"] .links')!;
      expect(links.querySelector('a')!.textContent).to.equal('Open on Home');
      expect(links.querySelector('a')!.getAttribute('href')).to.equal(
        '/console?outcome=review'
      );
      // No link sits inside the toggle button.
      expect(root(view).querySelector('button.card a, button.card button')).to
        .be.null;
    });

    it('links a chosen card to the six-step plan when there is one', async () => {
      read = outcomes({
        choices: [
          {
            choice: 'team',
            chosen_at: '2026-12-16T00:00:00Z',
            chosen_by_you: true,
          },
        ],
        landing: 'briefing',
        plan: true,
      });
      const view = await mount();
      const link = root(view).querySelector('[data-outcome="team"] .links a')!;
      expect(link.textContent).to.equal('Open plan');
      expect(link.getAttribute('href')).to.equal('/console/plan');
    });

    describe('Stop tracking', () => {
      let remove: () => Response;
      const chosen = () =>
        outcomes({
          choices: [
            {
              choice: 'team',
              chosen_at: '2026-12-16T00:00:00Z',
              chosen_by_you: true,
            },
          ],
          landing: 'briefing',
          plan: true,
          revision: 'rev-1',
        });
      const dialog = (view: StartView) =>
        root(view).querySelector('outcome-stop')!.shadowRoot!;
      const open = async (): Promise<StartView> => {
        read = chosen();
        const view = await mount();
        root(view)
          .querySelector<HTMLElement>('[data-outcome="team"] .links .stop')!
          .click();
        await waitUntil(() => dialog(view).querySelector('sl-dialog[open]'));
        return view;
      };

      beforeEach(() => {
        remove = () => json(outcomes({ landing: 'briefing' }));
        fetchStub.callsFake(async (input, init) => {
          const url = new URL(String(input), location.origin);
          const method = init?.method ?? 'GET';
          sent.push({ method, path: url.pathname + url.search });
          if (method === 'DELETE') return remove();
          if (url.pathname.endsWith('/console/outcomes')) return json(read);
          if (url.pathname.endsWith('/console/plan/preview')) return preview();
          return json({});
        });
      });

      it('says what stays and removes only that choice at the read revision', async () => {
        const view = await open();
        const text = dialog(view).textContent!.replace(/\s+/g, ' ');
        expect(text).to.contain('Nothing you set up changes.');
        expect(text).to.contain('You can choose it again on this page.');
        read = outcomes({ landing: 'briefing' });
        dialog(view)
          .querySelector<HTMLElement>('sl-button[variant="danger"]')!
          .click();
        await waitUntil(() => sent.some((r) => r.method === 'DELETE'));
        expect(sent.find((r) => r.method === 'DELETE')!.path).to.match(
          /\/console\/outcomes\/team\?revision=rev-1$/
        );
        await waitUntil(
          () =>
            root(view)
              .querySelector('[data-outcome="team"] .chip')
              ?.textContent?.trim() !== 'Already chosen'
        );
      });

      it('says the plan changed when the revision is stale', async () => {
        remove = () => json({ detail: 'x' }, 409);
        const view = await open();
        dialog(view)
          .querySelector<HTMLElement>('sl-button[variant="danger"]')!
          .click();
        await waitUntil(() => dialog(view).querySelector('[role="alert"]'));
        expect(
          dialog(view).querySelector('[role="alert"]')!.textContent
        ).to.equal('Your plan changed. Review it again.');
      });
    });

    it('says the check failed, retries, and still lets Continue save', async () => {
      preview = () => json({ detail: 'x' }, 500);
      const view = await mount();
      await waitUntil(() => root(view).querySelector('.preview-error'));
      expect(
        root(view).querySelector('.preview-error')!.textContent
      ).to.contain('Could not check what is already set up.');
      await pick(view);
      expect(root(view).querySelector('.steps .label')).to.be.null;
      preview = () => json(derived({ team: ['done', '2 members.'] }));
      root(view)
        .querySelector<HTMLElement>('.preview-error sl-button')!
        .click();
      await waitUntil(() => root(view).querySelector('.steps .label'));
      expect(root(view).querySelector('.preview-error')).to.be.null;
      continueButton(view)!.click();
      await waitUntil(() => sent.some((r) => r.method === 'PUT'));
    });

    it('gives the preview up after five seconds', async () => {
      const timers = sinon.spy(window, 'setTimeout');
      preview = () => new Promise<Response>(() => {});
      const view = await mount();
      const giveUp = timers.getCalls().find((call) => call.args[1] === 5000);
      expect(giveUp, 'a 5 s give-up timer').to.exist;
      (giveUp!.args[0] as () => void)();
      await waitUntil(() => root(view).querySelector('.preview-error'));
      expect(root(view).querySelector('.steps .label')).to.be.null;
      expect(continueButton(view)).to.exist;
    });

    it('stacks each line at 390 px without sideways scroll', async () => {
      await setViewport({ width: 390, height: 844 });
      try {
        preview = () => json(derived({ team: ['done', '2 members.'] }));
        const view = await mount();
        await pick(view);
        await waitUntil(() => root(view).querySelector('.steps .label'));
        const li = lines(view)[0];
        const [number, title, need, state] = [...li.children] as HTMLElement[];
        const top = (el: HTMLElement) => el.getBoundingClientRect().top;
        expect(Math.abs(top(number) - top(title))).to.be.below(4);
        expect(top(need)).to.be.above(top(title));
        expect(top(state)).to.be.above(top(need));
        const page = root(view).querySelector<HTMLElement>('.page')!;
        expect(page.scrollWidth).to.be.at.most(page.clientWidth + 1);
      } finally {
        await setViewport({ width: 1280, height: 800 });
      }
    });
  });
});
