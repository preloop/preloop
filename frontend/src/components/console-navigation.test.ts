import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { mockApi } from '../test-helpers/capability-api';
import {
  CONSOLE_NAVIGATION_HINT_KEY,
  prepareConsoleFrame,
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import {
  ConsoleNavigation,
  navigationFoot,
  navigationTree,
} from './console-navigation';
import './console-launchers';
import './briefing-sections';
import '../views/authed/console-shell';

describe('More registration', () => {
  afterEach(() => {
    sinon.restore();
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    Reflect.deleteProperty(window, 'BRAND_CONFIG');
  });

  it('keeps the menu out of shared navigation and route warming', () => {
    expect(customElements.get('console-navigation')).to.exist;
    expect(!!customElements.get('navigation-more')).to.be.false;
  });

  it('keeps a slow or missing menu local to More and returns focus', async () => {
    setNewConsoleForTest(true);
    Object.assign(window, { BRAND_CONFIG: { name: 'Example', branding: {} } });
    localStorage.setItem('accessToken', 'fixture');
    const path = '/api/v1/console/navigation';
    const api = mockApi({
      routes: [
        {
          path,
          body: { scope: 'test', children: { home: ['briefing'] }, exists: {} },
        },
      ],
    });
    const load = Promise.withResolvers<void>();
    sinon.stub(ConsoleNavigation, 'loadMore').returns(load.promise);
    const nav = await fixture<ConsoleNavigation>(
      html`<console-navigation></console-navigation>`
    );
    const root = nav.shadowRoot!;
    await waitUntil(() => root.querySelector('button.more'));
    const trigger = root.querySelector<HTMLButtonElement>('button.more')!;
    expect(root.querySelector('dialog')).to.equal(null);
    trigger.focus();
    await sendKeys({ press: 'Enter' });
    const status = root.querySelector('dialog')!;
    expect(status.open).to.be.true;
    expect(status.querySelector('[role=status]')?.textContent).to.contain(
      'Loading More'
    );
    load.reject(new Error('Missing module'));
    await waitUntil(() => status.querySelector('[role=alert]'));
    expect(status.textContent).to.contain('More could not load.');
    expect(status.textContent).to.contain('Reload the page');
    expect(root.activeElement).to.equal(status.querySelector('button'));
    await sendKeys({ press: 'Escape' });
    expect(root.activeElement).to.equal(trigger);
    expect(trigger.getAttribute('aria-expanded')).to.equal('false');
    expect(api.callsTo(/^\/api\//).map((call) => call.path)).to.eql([path]);
  });
});

describe('the sidebar on a return', () => {
  const frame = {
    scope: 'test',
    revision: '1',
    impersonating: false,
    new_console: true,
    revealed: [],
    show_everything: false,
    home_tab: null,
    sections: {},
  };
  const keep = (hint: object = {}) =>
    localStorage.setItem(
      CONSOLE_NAVIGATION_HINT_KEY,
      JSON.stringify({
        owner: 'member',
        account: 'account',
        access: JSON.stringify(['view_agents', 'view_flows']),
        scope: 'test',
        children: { home: ['briefing'], agents: ['agents'], flows: ['flows'] },
        exists: { agents: true, flows: true },
        ...hint,
      })
    );
  const entries = (nav: ConsoleNavigation) =>
    [...nav.shadowRoot!.querySelectorAll('.nav-item[data-entry]')].map((el) =>
      el.getAttribute('data-entry')
    );
  const allowed = {
    can: (permissions: readonly string[]) =>
      permissions.some((p) => ['view_agents', 'view_flows'].includes(p)),
    feature: () => true,
    capability: () => true,
    fleetAllowed: false,
    superuser: false,
    ciSetup: false,
  };
  const draw = () =>
    fixture<ConsoleNavigation>(
      html`<console-navigation
        .tree=${navigationTree(allowed)}
        .foot=${navigationFoot(allowed)}
      ></console-navigation>`
    );
  let live: PromiseWithResolvers<Response>;
  let patches: number;

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'fixture');
    Object.assign(window, { BRAND_CONFIG: { name: 'Example', branding: {} } });
    live = Promise.withResolvers<Response>();
    patches = 0;
    const reply = (body: unknown) =>
      new Response(JSON.stringify(body), { status: 200 });
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (init?.method === 'PATCH') patches++;
      if (url.endsWith('/console/navigation')) return live.promise;
      if (url.endsWith('/console/me')) return reply(frame);
      if (url.endsWith('/auth/users/me'))
        return reply({
          id: 'member',
          account_id: 'account',
          permissions: ['view_flows', 'view_agents'],
        });
      return reply({});
    });
  });
  afterEach(() => {
    sinon.restore();
    resetConsolePreferencesForTest();
    localStorage.clear();
    invalidateApiCaches();
    Reflect.deleteProperty(window, 'BRAND_CONFIG');
  });

  it('draws the last known entries, then the live ones', async () => {
    keep();
    await prepareConsoleFrame();
    const nav = await draw();
    await waitUntil(() => entries(nav).includes('agents'));
    expect(entries(nav)).to.include('flows');
    // What the person sees was not decided now, so nothing is saved from it.
    expect(patches).to.equal(0);
    live.resolve(
      new Response(
        JSON.stringify({
          scope: 'test',
          permission_revision: 'p',
          children: { home: ['briefing'], agents: ['agents'] },
          exists: { agents: true },
          sections: [],
        })
      )
    );
    await waitUntil(() => !entries(nav).includes('flows'));
    expect(entries(nav)).to.include('agents');
  });

  for (const [who, hint] of [
    ['another person', { owner: 'someone-else' }],
    ['another account', { account: 'elsewhere' }],
    ['other permissions', { access: JSON.stringify(['view_flows']) }],
    ['another scope', { scope: 'other' }],
  ] as const) {
    it(
      'waits for the live entries when the copy belongs to ' + who,
      async () => {
        keep(hint);
        await prepareConsoleFrame();
        const nav = await draw();
        await nav.updateComplete;
        await new Promise((resolve) => setTimeout(resolve, 30));
        expect(entries(nav)).not.to.include('agents');
        expect(entries(nav)).not.to.include('flows');
      }
    );
  }
});
