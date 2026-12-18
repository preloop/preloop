import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { mockApi } from '../test-helpers/capability-api';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import { ConsoleNavigation } from './console-navigation';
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
