import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { loadDocsIndex } from '../console-docs-search';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { LOCATION_CHANGED } from '../router';
import { ONBOARDING_UNAVAILABLE, takePendingAsk } from './agent-ask';
import { FIND_DEBOUNCE_MS } from './console-launchers';
import { SET_ASIDE_LIMIT } from './preloop-agent-panel';

const question = 'How do I setup code review?';
const outside = 'Coordinate lunar planting rotations';
const grants = [
  'view_runtime_sessions',
  'view_ai_models',
  'execute_flows',
  'view_flows',
];
const admission = {
  available: true,
  reason: 'available',
  enabled: true,
  can_models: true,
  can_sessions: true,
  hosted: true,
  model_source: 'built_in',
  model_status: 'ready',
  model: 'Built-in',
  flow_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
  model_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
  onboarding_revision: 'a'.repeat(64),
  daily_usd: 4,
  remaining_usd: 3,
};

describe('Setup help in Find', () => {
  let find: HTMLElementTagNameMap['console-find-dialog'];
  let panel: HTMLElementTagNameMap['preloop-agent-panel'];
  let access: Record<string, unknown>;
  let read: () => Promise<Response>;
  let requests: string[];
  let refuseTurn: sinon.SinonStub | undefined;
  let search: sinon.SinonStub;
  let sessionSearch: sinon.SinonStub;
  let permissions: string[];
  let cache: ConsoleReadCache;
  const get = (selector: string) =>
    find.shadowRoot!.querySelector<HTMLElement>(selector);
  const setup = () => get('[data-testid=find-ask]');
  const regular = () => get('[data-testid=find-regular-chat]');
  const input = () => get('input.words') as HTMLInputElement;
  const type = async (value: string) => {
    input().value = value;
    input().dispatchEvent(new Event('input'));
    await find.updateComplete;
  };
  const key = async (key: string) => {
    input().dispatchEvent(
      new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
    );
    await find.updateComplete;
  };
  const open = async (text = question) => {
    await find.open();
    await type(text);
    await waitUntil(() => !!setup(), 'setup choice');
  };

  beforeEach(async () => {
    await loadDocsIndex();
    localStorage.setItem('accessToken', 'test-only');
    permissions = [...grants];
    cache = new ConsoleReadCache({
      scope: 'own',
      account: 'a',
      person: 'p',
      effectivePerson: 'p',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      permissions,
      cache,
      onboardingScope: () => 'verified',
    });
    access = { ...admission };
    requests = [];
    refuseTurn = undefined;
    read = async () => Response.json(access);
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      const path = String(url);
      if (path.endsWith('.svg')) return new Response('');
      if (
        refuseTurn &&
        init?.method === 'POST' &&
        path === `/api/v1/flows/${admission.flow_id}/conversations`
      )
        return refuseTurn(JSON.parse(String(init.body)));
      requests.push((init?.method ?? 'GET') + ' ' + path);
      if (path.endsWith('/auth/users/me'))
        return Response.json({ id: 'p', account_id: 'a', permissions });
      if (path.endsWith('/agent/eligibility')) return read();
      if (path.endsWith('/features'))
        return Response.json({ features: { hosted_models: true } });
      if (path.endsWith('/account/hosted-models'))
        return Response.json({
          models: [{ id: admission.model_id, available: true }],
          allowance: { coverage: 'known', remaining_usd: 2, held_usd: 0 },
        });
      return Response.json({}, { status: 403 });
    });
    search = sinon.stub().resolves([]);
    sessionSearch = sinon.stub().resolves([]);
    panel = await fixture(
      html`<preloop-agent-panel
        scope="verified"
        account="a"
      ></preloop-agent-panel>`
    );
    find = await fixture(
      html`<console-find-dialog
        ask
        scope="verified"
        account="a"
        .search=${search}
        .sessionSearch=${sessionSearch}
        .agentPanel=${() => panel}
      ></console-find-dialog>`
    );
  });

  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.clear();
    invalidateApiCaches();
    expect(takePendingAsk('verified')).to.equal(null);
    expect(
      requests.every((r) =>
        /^GET \/api\/v1\/(auth\/users\/me|agent\/eligibility|account\/hosted-models|features)$/.test(
          r
        )
      )
    ).to.be.true;
  });

  it('checks a newly resolved scope without carrying earlier words into it', async () => {
    find.scope = '';
    await find.updateComplete;
    await find.open();
    await type(outside);
    expect(requests).to.be.empty;
    find.scope = 'verified';
    await find.updateComplete;
    expect(input().value).to.equal('');
    await type(question);
    await waitUntil(() => !!setup());
    expect(get('[aria-selected=true]')!.textContent).to.contain(
      'Pull request review'
    );
    expect(search.called).to.be.false;
  });

  it('keeps questions local, selects docs first and opens the exact reviewed built-in draft by keyboard', async () => {
    await open();
    await new Promise((resolve) => setTimeout(resolve, FIND_DEBOUNCE_MS + 50));
    expect(search.called || sessionSearch.called).to.be.false;
    expect(get('[aria-selected=true]')!.textContent).to.contain(
      'Pull request review'
    );
    await key('ArrowUp');
    expect(input().getAttribute('aria-activedescendant')).to.equal(setup()!.id);
    expect(get('footer .primary')!.textContent!.trim()).to.equal('Ask');
    await key('Enter');
    await waitUntil(() => !!panel.shadowRoot!.querySelector('textarea'));
    expect(panel.draft).to.equal(question);
    expect(panel.source).to.equal('typed');
    expect(panel.conversationId).to.equal('');
    expect(Reflect.get(panel, 'onboarding')).to.deep.equal({
      revision: admission.onboarding_revision,
      modelId: admission.model_id,
      flowId: admission.flow_id,
    });
    expect(panel.shadowRoot!.textContent).to.include('$3.00 left today');
    expect(panel.shadowRoot!.textContent).to.include('account allowance');
    panel
      .shadowRoot!.querySelector('textarea')!
      .dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
    expect(panel.sending).to.be.false;
    expect(find.isOpen).to.be.false;
  });

  it('requires an explicit choice without a match and ignores composition and repeats', async () => {
    await open(outside);
    expect(get('[data-kind=doc]')).to.equal(null);
    expect(get('[aria-selected=true]')).to.equal(null);
    await key('Enter');
    expect(panel.open).to.be.false;
    await key('ArrowDown');
    expect(get('[aria-selected=true]')).to.equal(setup());
    for (const extra of [{ isComposing: true }, { repeat: true }])
      input().dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', ...extra })
      );
    expect(panel.open).to.be.false;
    get('footer .primary')!.click();
    await waitUntil(() => !!panel.access);
    expect(panel.draft).to.equal(outside);
    expect(panel.source).to.equal('typed');
    expect(
      JSON.stringify([localStorage, sessionStorage, location.href])
    ).not.to.contain(outside);
  });

  it('keeps the typed binding and only the edited words at the refused transport boundary', async () => {
    refuseTurn = sinon
      .stub()
      .callsFake(() => Response.json({}, { status: 422 }));
    await open();
    setup()!.click();
    await waitUntil(() => !!panel.shadowRoot!.querySelector('textarea'));
    const composer = panel.shadowRoot!.querySelector('textarea')!;
    composer.value = outside;
    composer.dispatchEvent(new Event('input'));
    expect(refuseTurn.called).to.be.false;
    await panel.send();
    expect(refuseTurn.calledOnce).to.be.true;
    const body = refuseTurn.firstCall.args[0];
    expect(body.request_id).to.be.a('string').and.not.empty;
    expect(body).to.deep.equal({
      origin: 'console',
      message: outside,
      request_id: body.request_id,
      input_source: 'onboarding_typed',
      onboarding_revision: admission.onboarding_revision,
    });
    expect(panel.draft).to.equal(outside);
    await waitUntil(() => !!panel.access);
    access.model_source = 'own';
    await panel.send();
    expect(refuseTurn.calledOnce).to.be.true;
    expect(panel.draft).to.equal(outside);
  });

  it('keeps the query and clears the selection on an access check error', async () => {
    await open();
    read = async () => Response.json({}, { status: 403 });
    setup()!.click();
    await waitUntil(() => !setup());
    expect(input().value).to.equal(question);
    expect(get('[aria-selected=true]')).to.be.null;
    expect(panel.open).to.be.false;
  });

  it('never promotes an ordinary choice or relabels a selected Ask after an off and on cycle', async () => {
    await open();
    await key('ArrowUp');
    find.ask = false;
    await find.updateComplete;
    expect(setup()).to.be.null;
    expect(regular()).to.be.null;
    await key('Enter');
    expect(input().value).to.equal(question);
    find.ask = true;
    await waitUntil(() => !!setup());
    await key('Enter');
    expect(input().value).to.equal(question);
    expect(panel.open).to.be.false;
  });

  it('opens the first local doc on Enter and looks up objects only by choice', async () => {
    const docs = sinon.stub(window, 'open').returns(null);
    await open();
    await key('Enter');
    expect(docs.calledOnce).to.be.true;
    expect(docs.firstCall.args[0]).to.match(/pull-request-review\/$/);
    expect(panel.open || search.called).to.be.false;
    await open('lunar');
    search.resolves([
      {
        kind: 'object',
        id: 'agent:1',
        label: 'Lunar',
        href: '/console/agents/1',
        detail: 'Agent',
        icon: 'robot',
      },
    ]);
    get('.search-objects')!.click();
    await waitUntil(() => !!get('[data-kind=object]'));
    expect(search.calledOnceWith('lunar')).to.be.true;
    expect(sessionSearch.called).to.be.false;
    await type(question);
    expect(get('[data-kind=object]')).to.equal(null);
    expect(search.calledOnce).to.be.true;
  });

  for (const [label, change] of Object.entries({
    provider: { model_source: 'own' },
    revision: { onboarding_revision: 'b'.repeat(64) },
    model: { model_id: admission.flow_id },
    flow: { flow_id: admission.model_id },
    exhausted: { remaining_usd: 0 },
    balance: { remaining_usd: 1 },
    limit: { daily_usd: 5 },
    unavailable: { available: false },
    legacy: { onboarding_revision: null },
  })) {
    it(`does not substitute any choice after a change of ${label}`, async () => {
      await open();
      await key('ArrowUp');
      Object.assign(access, change);
      await key('Enter');
      await waitUntil(() => !setup());
      expect(get('[aria-selected=true]')).to.equal(null);
      expect((get('footer .primary') as HTMLButtonElement).disabled).to.be.true;
      await key('Enter');
      expect(input().value).to.equal(question);
      expect(panel.open).to.be.false;
      expect(panel.draft).to.equal('');
      expect(regular()!.textContent).to.include('Regular chat');
    });
  }

  it('rechecks after withdrawal without reselecting even the same model', async () => {
    await open();
    await key('ArrowUp');
    window.dispatchEvent(
      new CustomEvent(ONBOARDING_UNAVAILABLE, { detail: 'verified' })
    );
    await find.updateComplete;
    expect(setup()).to.equal(null);
    get('button.retry')!.click();
    await waitUntil(() => !!setup());
    await key('Enter');
    expect(panel.open).to.be.false;
    expect(input().value).to.equal(question);
    setup()!.click();
    await waitUntil(() => !!panel.access);
    expect(panel.draft).to.equal(question);
  });

  it('preserves explicit regular chat on an older controller without a setup claim', async () => {
    delete access.onboarding_revision;
    access.model_source = 'own';
    await find.open();
    await type(outside);
    await waitUntil(() => requests.some((r) => r.endsWith('eligibility')));
    expect(setup()).to.equal(null);
    expect(regular()!.textContent).to.include('Regular chat');
    regular()!.click();
    await waitUntil(() => !!panel.access);
    expect(Reflect.get(panel, 'onboarding')).to.equal(undefined);
    expect(panel.draft).to.equal(outside);
    expect(panel.shadowRoot!.textContent).to.include('own model');
  });

  it('leaves docs usable without any agent reads while off or without the grants', async () => {
    find.ask = false;
    await find.updateComplete;
    await find.open();
    await type(question);
    expect(get('[data-kind=doc]')).to.exist;
    expect(regular()).to.equal(null);
    expect(setup()).to.equal(null);
    find.close();
    permissions.length = 0;
    find.ask = true;
    await find.updateComplete;
    await find.open();
    await type(question);
    expect(get('[data-kind=doc]')).to.exist;
    expect(setup()).to.equal(null);
    expect(requests).to.be.empty;
  });

  for (const change of [
    'close',
    'route',
    'scope',
    'account',
    'permissions',
    'logout',
    'edit',
    'off',
    'panel',
    'panel close',
    'panel remount',
    'panel close and reopen',
    'another draft',
  ]) {
    it(`ignores delayed admission after ${change}`, async () => {
      if (change === 'panel close') {
        await panel.show();
        await waitUntil(() => !!panel.access);
      }
      await open();
      let finish!: () => void;
      read = () =>
        new Promise((resolve) => {
          finish = () => resolve(Response.json(access));
        });
      setup()!.click();
      await waitUntil(() => !!finish);
      if (change === 'close') find.close();
      if (change === 'route')
        window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
      if (change === 'scope') find.scope = 'other';
      if (change === 'account') cache.dispose();
      if (change === 'permissions') permissions.length = 0;
      if (change === 'logout') localStorage.clear();
      if (change === 'edit') await type(outside);
      if (change === 'off') find.ask = false;
      if (change === 'panel') panel.remove();
      if (change === 'panel close') panel.close();
      if (change === 'panel remount') {
        const parent = panel.parentElement!;
        panel.remove();
        parent.append(panel);
      }
      if (change === 'panel close and reopen') {
        panel.close();
        read = async () => Response.json(access);
        await panel.show();
        panel.close();
      }
      if (change === 'another draft') {
        read = async () => Response.json(admission);
        const { askPreloopAgent } = await import('./agent-ask');
        askPreloopAgent({ text: outside, fresh: true, scope: 'verified' });
      }
      finish();
      await new Promise((resolve) => setTimeout(resolve, 10));
      await find.updateComplete;
      expect(panel.draft).to.equal(change === 'another draft' ? outside : '');
      expect(panel.open).to.equal(change === 'another draft');
      if (change === 'edit') expect(input().value).to.equal(outside);
      if (change === 'scope') expect(input().value).to.equal('');
      if (change === 'account' || change === 'close' || change === 'route')
        expect(find.isOpen).to.be.false;
    });
  }

  it('rejects a stale initial reply and retries a failed check without losing text', async () => {
    let finish!: () => void;
    read = () =>
      new Promise((resolve) => {
        finish = () => resolve(Response.json(access));
      });
    await find.open();
    await waitUntil(() => !!finish);
    find.close();
    read = async () => Response.json({}, { status: 503 });
    await find.open();
    await type(question);
    finish();
    await waitUntil(() => !!get('button.retry'));
    expect(setup()).to.be.null;
    read = async () => Response.json(access);
    get('button.retry')!.click();
    await waitUntil(() => !!setup());
    expect(input().value).to.equal(question);
  });

  it('preserves regular and scoped drafts with identical words and refuses overflow in place', async () => {
    await open();
    regular()!.click();
    await waitUntil(() => !!panel.access);
    panel.close();
    for (let i = 0; i < SET_ASIDE_LIMIT; i++) {
      await open(i === 0 ? question : outside + i);
      setup()!.click();
      await waitUntil(() => panel.open && !!panel.access);
      panel.close();
    }
    const before = panel.setAside.slice();
    expect(before).to.have.length(SET_ASIDE_LIMIT);
    expect(before.at(-1)?.onboarding).to.be.undefined;
    expect(before.at(-2)?.onboarding?.revision).to.equal(
      admission.onboarding_revision
    );
    await open(outside);
    setup()!.click();
    await waitUntil(() =>
      find.shadowRoot!.textContent!.includes('already set aside')
    );
    expect(input().value).to.equal(outside);
    expect(panel.open).to.be.false;
    expect(panel.setAside).to.deep.equal(before);
    expect(panel.draft).to.equal(outside + (SET_ASIDE_LIMIT - 1));
    get('[data-testid=find-review-drafts]')!.click();
    await waitUntil(
      () => panel.open && !!panel.shadowRoot!.querySelector('textarea')
    );
    expect(find.isOpen).to.be.false;
    expect(panel.draft).to.equal(outside + (SET_ASIDE_LIMIT - 1));
    panel
      .shadowRoot!.querySelector<HTMLButtonElement>(
        '[data-testid=agent-set-aside] button:last-child'
      )!
      .click();
    panel.close();
    await find.open();
    await waitUntil(() => !!setup());
    expect(input().value).to.equal(outside);
    expect(search.called).to.be.false;
    setup()!.click();
    await waitUntil(() => panel.open);
    expect(panel.draft).to.equal(outside);
    expect(panel.setAside).to.have.length(SET_ASIDE_LIMIT);
  });
});
