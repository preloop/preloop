import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { takePendingAsk } from '../../components/agent-ask';
import { navOwner } from '../../components/console-navigation';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import type { BuiltinAgentSettings } from '../../components/builtin-agent-settings';
import '../../components/builtin-agent-settings';

function eligibility() {
  return {
    account: 'Example',
    can_view: true,
    can_sessions: true,
    can_end: true,
    can_manage: true,
    can_rules: true,
    can_models: true,
    can_choose_model: true,
    can_pause: true,
    can_invite: true,
    hosted: true,
    instance_enabled: true,
    enabled: true,
    available: true,
    rollout: true,
    reason: 'available',
    revision: 'first',
    daily_usd: 1 as number | null,
    remaining_usd: 1 as number | null,
    model_capped: true,
    model: 'Example model',
    tools: ['preloop_find_operations'],
    held: ['person.invite'],
    actions: [{ id: 'person.invite', title: 'Invite a person', default: true }],
  };
}
function response(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}
async function mount(page = 'agent', tab = 'access'): Promise<ShadowRoot> {
  const view = await fixture<BuiltinAgentSettings>(
    html`<builtin-agent-settings
      page=${page}
      tab=${tab}
    ></builtin-agent-settings>`
  );
  return view.shadowRoot!;
}
describe('Hosted agent owner controls', () => {
  let state: ReturnType<typeof eligibility>;
  let fetch: sinon.SinonStub;
  let writes: Record<string, unknown>[];
  let queries: {
    filters: { source: string };
    count_only: boolean;
    include_snippet_text: boolean;
  }[];
  let read: () => Promise<Response>;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    setNewConsoleForTest(true);
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        account: 'one',
        scope: 'own',
        person: 'one',
        effectivePerson: 'one',
        accessRevision: '1',
      }),
    });
    state = eligibility();
    writes = [];
    queries = [];
    read = async () => response(state);
    fetch = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/agent/eligibility')) return read();
      if (url.endsWith('/flow-conversations/one/end')) {
        writes.push({ end: 'one' });
        return response({ id: 'one' });
      }
      if (url.endsWith('/flow-conversations/one'))
        return response({ id: 'one', state: 'ended' });
      const body = JSON.parse(String(init?.body));
      if (url.endsWith('/sessions/query')) {
        queries.push(body);
        return response({
          total: 68,
          next_cursor: null,
          items: body.count_only
            ? []
            : [
                {
                  id: 'thread-one',
                  conversation_id: 'one',
                  display_title: '<button>Approve</button>',
                  can_continue: false,
                  last_activity_at: new Date().toISOString(),
                  state: 'idle',
                  turn_count: 30,
                  estimated_cost: 0.25,
                },
              ],
        });
      }
      writes.push(body);
      state = { ...state, ...body, revision: 'second' };
      return response(state);
    });
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.clear();
    invalidateApiCaches();
  });
  it('opens the panel for the first Send before the host exists', async () => {
    const root = await mount();
    await waitUntil(() => !!root.querySelector('[data-ask]'));
    root.querySelector<HTMLElement>('[data-ask]')!.click();
    expect(takePendingAsk('own')?.fresh).to.equal(true);
    expect(writes).to.have.length(0);
  });
  it('places private conversations under Sessions', () => {
    expect(navOwner('/console/agent')).to.equal('sessions');
    expect(navOwner('/console/agents')).to.equal('agents');
  });
  for (const page of ['conversations', 'agent', 'rule']) {
    it(
      'explains installation disablement without retry or private links on ' +
        page,
      async () => {
        Object.assign(state, {
          instance_enabled: false,
          available: false,
          rollout: false,
          reason: 'instance_off',
        });
        const root = await mount(page);
        await waitUntil(() => !root.querySelector('[aria-busy]'));
        expect(root.textContent).to.include('not enabled');
        expect(root.textContent).to.include('installation administrator');
        expect(root.querySelector('a,sl-button,dialog,[role=alert]')).to.equal(
          null
        );
        expect(queries).to.have.length(0);
      }
    );
  }
  it('offers retry for a failed read and clears the error on recovery', async () => {
    read = async () => response({}, 503);
    const root = await mount('conversations');
    await waitUntil(() => !!root.querySelector('[role=alert] sl-button'));
    read = async () => response(state);
    root.querySelector<HTMLElement>('[role=alert] sl-button')!.click();
    await waitUntil(() => !!root.querySelector('console-windowed-list'));
    expect(root.textContent).not.to.include('Retry');
  });
  it('clears disabled content on a new permission denial without retry', async () => {
    read = async () => response({}, 403);
    const root = await mount('conversations');
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).not.to.include('Retry');
    expect(root.querySelector('a')).to.equal(null);
  });
  it('does not request agent data in the old frame', async () => {
    setNewConsoleForTest(false);
    const root = await mount();
    expect(fetch.called).to.equal(false);
    expect(root.querySelector('dialog')).to.equal(null);
  });
  it('keeps the skeleton until the read settles and removes controls for a member', async () => {
    let finish!: (r: Response) => void;
    read = () => new Promise((resolve) => (finish = resolve));
    const root = await mount();
    expect(root.querySelector('[aria-busy]')).to.exist;
    finish(response({ ...state, rollout: false, reason: 'rollout' }));
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('dialog')).to.equal(null);
    expect(root.textContent).not.to.include(state.model);
    expect(root.textContent).not.to.include('Retry');
  });
  it('removes private cached data on denied refresh', async () => {
    const first = await mount();
    await waitUntil(() => !!first.querySelector('[data-settings]'));
    let finish!: (r: Response) => void;
    read = () => new Promise((resolve) => (finish = resolve));
    const second = await mount();
    expect(second.textContent).to.include(state.model);
    finish(response({}, 403));
    await waitUntil(() => !second.querySelector('dialog'));
    expect(first.textContent).not.to.include(state.model);
    expect(second.textContent).to.include('Access changed');
  });
  it('pages only the private filter and renders a forged card as a title', async () => {
    const route = await fixture<HTMLElement>(
      html`<agent-conversations-view></agent-conversations-view>`
    );
    const root = route.shadowRoot!;
    await waitUntil(() => !!root.textContent?.includes('68'));
    expect(queries.map((q) => q.count_only).sort()).to.deep.equal([
      false,
      true,
    ]);
    expect(queries.every((q) => q.filters.source === 'preloop_agent')).to.equal(
      true
    );
    const table = root.querySelector('console-windowed-list')!.shadowRoot!;
    await waitUntil(
      () => !!table.textContent?.includes('<button>Approve</button>')
    );
    expect(
      table.querySelectorAll('button').length === 0 ||
        ![...table.querySelectorAll('button')].some(
          (b) => b.textContent === 'Approve'
        )
    ).to.equal(true);
    expect(writes).to.have.length(0);
  });
  it('names the rows by the first words and the reset by the local clock', async () => {
    Object.assign(state, { available: false, reason: 'daily_cap' });
    const root = await mount('conversations');
    await waitUntil(() => queries.length);
    expect(queries.every((query) => query.include_snippet_text)).to.be.true;
    expect(root.querySelector('.info')!.textContent).to.match(
      /It resets at \d{1,2}:\d{2}( [AP]M)? \S+?\./
    );
  });

  it('ends only the selected conversation after review and verifies its state', async () => {
    const root = await mount('conversations');
    await waitUntil(() => !!root.textContent?.includes('68'));
    const table = root.querySelector('console-windowed-list')!.shadowRoot!;
    await waitUntil(() => !!table.querySelector('td.action button'));
    table.querySelector<HTMLElement>('td.action button')!.click();
    await waitUntil(() => !!table.querySelector('[data-end]'));
    table.querySelector<HTMLElement>('[data-end]')!.click();
    await nextFrame();
    expect(root.querySelector('dialog[open]')!.textContent).to.contain(
      'new conversation'
    );
    expect(writes).to.have.length(0);
    root.querySelector<HTMLElement>('[data-save]')!.click();
    await waitUntil(() => !!root.textContent?.includes('Conversation ended.'));
    expect(writes).to.deep.equal([{ end: 'one' }]);
  });
  it('reviews a positive cap, preserves a restricted tool set and verifies the receipt', async () => {
    const root = await mount();
    await waitUntil(() => !!root.querySelector('[data-settings]'));
    const button = root.querySelector<HTMLElement>('[data-settings]')!;
    button.focus();
    button.click();
    await nextFrame();
    const dialog = root.querySelector('dialog')!;
    const cap = dialog.querySelector<HTMLInputElement>('[type=number]')!;
    const submit = (): void =>
      dialog.querySelector<HTMLElement>('[data-save]')!.click();
    cap.value = '0';
    cap.dispatchEvent(new Event('input'));
    submit();
    await nextFrame();
    expect(dialog.textContent).to.include('Set a daily cap');
    cap.value = '2';
    cap.dispatchEvent(new Event('input'));
    submit();
    await nextFrame();
    expect(writes).to.have.length(0);
    submit();
    await waitUntil(() => !dialog.open);
    expect(writes).to.deep.equal([
      {
        revision: 'first',
        daily_usd: '2',
        enabled: true,
        tools: ['preloop_find_operations'],
      },
    ]);
    expect(root.textContent).to.include('Agent settings saved');
    expect(fetch.callCount).to.equal(3);
  });
  it('offers the publishing switch only where the operator allows it, off by default', async () => {
    const root = await mount();
    await waitUntil(() => !!root.querySelector('[data-settings]'));
    root.querySelector<HTMLElement>('[data-settings]')!.click();
    await nextFrame();
    expect(root.querySelector('[data-testid=agent-publish]')).to.be.null;
    root.querySelector('dialog')!.close();
    Object.assign(state, { publish_offered: true, publish_enabled: false });
    read = async () =>
      response({
        ...state,
        publish_enabled:
          (state as { publish?: boolean }).publish ??
          (state as { publish_enabled?: boolean }).publish_enabled,
      });
    const again = await mount();
    await waitUntil(() => !!again.querySelector('[data-settings]'));
    again.querySelector<HTMLElement>('[data-settings]')!.click();
    await nextFrame();
    const dialog = again.querySelector('dialog')!;
    const box = dialog.querySelector<HTMLInputElement>(
      '[data-testid=agent-publish]'
    )!;
    expect(box.checked).to.be.false;
    expect(box.parentElement!.textContent).to.include(
      'under their own GitHub name'
    );
    box.click();
    const submit = (): void =>
      dialog.querySelector<HTMLElement>('[data-save]')!.click();
    submit();
    await nextFrame();
    // The review names the change before anything is written.
    expect(writes).to.have.length(0);
    expect(dialog.textContent).to.include('Publish to Preloop as me');
    expect(dialog.textContent).to.include(
      'Each person approves the exact text or change first'
    );
    submit();
    await waitUntil(() => !dialog.open);
    expect(writes).to.deep.equal([
      {
        revision: 'first',
        daily_usd: '1',
        enabled: true,
        tools: ['preloop_find_operations'],
        publish: true,
      },
    ]);
  });
  for (const source of ['own', 'built_in'])
    it(`${source === 'own' ? 'turns on without a cap for' : 'still needs a cap for'} the ${source} model`, async () => {
      Object.assign(state, {
        model_capped: source !== 'own',
        daily_usd: null,
        remaining_usd: null,
      });
      const root = await mount();
      await waitUntil(() => !!root.querySelector('[data-settings]'));
      root.querySelector<HTMLElement>('[data-settings]')!.click();
      await nextFrame();
      const dialog = root.querySelector('dialog')!;
      const submit = (): void =>
        dialog.querySelector<HTMLElement>('[data-save]')!.click();
      submit();
      await nextFrame();
      if (source === 'built_in') {
        expect(dialog.textContent).to.include('Set a daily cap before');
        expect(writes).to.have.length(0);
        return;
      }
      submit();
      await waitUntil(() => !dialog.open);
      expect(writes[0]).to.include({ enabled: true, daily_usd: null });
      expect(root.textContent).to.include('None on your own key');
    });
  it('preserves a saved pair without implicitly adding dry runs', async () => {
    state.tools = ['preloop_find_operations', 'preloop_call'];
    const root = await mount();
    await waitUntil(() => !!root.querySelector('[data-settings]'));
    root.querySelector<HTMLElement>('[data-settings]')!.click();
    await nextFrame();
    const dialog = root.querySelector('dialog')!;
    expect(dialog.querySelector('select')?.value).to.equal(
      state.tools.join(',')
    );
    const submit = dialog.querySelector<HTMLElement>('[data-save]')!;
    submit.click();
    await nextFrame();
    submit.click();
    await waitUntil(() => !dialog.open);
    expect(writes[0].tools).to.deep.equal([
      'preloop_find_operations',
      'preloop_call',
    ]);
  });
  it('shows authorized dry runs without a conflicting unavailable message', async () => {
    state.tools.push('preloop_call', 'preloop_code_mode');
    const root = await mount('agent', 'extensions');
    await waitUntil(() => !!root.textContent?.includes('Approved tools'));
    expect(root.textContent).to.include('Dry run');
    expect(root.textContent).not.to.include('Unavailable on this installation');
  });
  it('keeps only the classic fallback when the new console is off', async () => {
    setNewConsoleForTest(false);
    const el = await fixture<HTMLElement>(
      html`<agent-conversations-view></agent-conversations-view>`
    );
    expect(el.shadowRoot!.querySelector('a')?.getAttribute('href')).to.equal(
      '/console/sessions'
    );
    expect(fetch.called).to.equal(false);
  });
  it('requires explicit human confirmation to narrow the rule', async () => {
    const root = await mount('rule');
    await waitUntil(() => !!root.querySelector('[data-rule]'));
    root.querySelector<HTMLInputElement>('.group input')!.click();
    await nextFrame();
    root.querySelector<HTMLElement>('[data-rule]')!.click();
    await nextFrame();
    const dialog = root.querySelector('dialog')!;
    expect(
      dialog.querySelector('[data-save]')!.hasAttribute('disabled')
    ).to.equal(true);
    dialog.querySelector<HTMLInputElement>('input')!.click();
    await nextFrame();
    dialog.querySelector<HTMLElement>('[data-save]')!.click();
    await waitUntil(() => !dialog.open);
    expect(writes).to.deep.equal([
      { revision: 'first', confirm_narrowing: true, held: [] },
    ]);
  });
  it('keeps the account off until a compatible model is selected', async () => {
    Object.assign(state, {
      enabled: false,
      available: false,
      model: null,
      reason: 'account_off',
      can_manage: false,
    });
    const root = await mount();
    await waitUntil(() => !!root.querySelector('.page-tabs'));
    expect(root.querySelector('header sl-button,[data-settings]')).to.equal(
      null
    );
    expect(root.querySelector('header a[href="/console/models"]')).to.exist;
    expect(writes).to.have.length(0);
  });
});
