import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { CONSOLE_MOVES, consoleMoves } from '../utils/console-moves';
import {
  loadNavigation,
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import { openPersonHelp, personHelpLinks } from './console-header';

/** Pages that load on demand can need longer than the default second. */
const SLOW = 5000;

describe('What moved', () => {
  let fetchStub: sinon.SinonStub;
  const children = (over: Record<string, string[]> = {}) => {
    const all: Record<string, string[]> = {};
    for (const move of CONSOLE_MOVES) (all[move.entry] ??= []).push(move.child);
    return { ...all, ...over };
  };
  let shown: Record<string, string[]>;
  const page = window as unknown as { BRAND_CONFIG?: unknown };
  const brand = page.BRAND_CONFIG;

  beforeEach(async () => {
    shown = children();
    page.BRAND_CONFIG = { name: 'Preloop' };
    localStorage.setItem('accessToken', 'test-access-token');
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (url) =>
      Response.json(
        String(url).endsWith('/navigation')
          ? {
              scope: 'one',
              permission_revision: '1',
              children: shown,
              exists: {},
              sections: [],
            }
          : {
              scope: 'one',
              revision: '1',
              new_console: true,
              impersonating: false,
              revealed: [],
              sections: {},
              show_everything: false,
              home_tab: null,
            }
      )
    );
    await setConsoleFramesAvailable(true);
  });
  afterEach(async () => {
    document.querySelector('what-moved')?.remove();
    page.BRAND_CONFIG = brand;
    await setConsoleFramesAvailable(false);
    fetchStub.restore();
    localStorage.clear();
    resetConsolePreferencesForTest();
  });

  it('names every Classic page that has another place', async () => {
    await loadNavigation();
    const was = consoleMoves().map((move) => move.was);
    for (const name of [
      'Overview',
      'Cost, Gateway traffic',
      'Audit, Artifacts',
      'Settings, API keys',
      'Settings, Webhooks',
      'Overview, Fleet map',
      'Tools, MCP clients',
      'Audit, Session explorer',
      'Audit, Weekly review',
      'Audit, Delivery reports',
      'Settings, Device fleet',
      'Settings, Access grants',
      'Settings, Compliance',
    ])
      expect(was).to.include(name);
    const set = new Set(['ci', 'chat_connections']);
    expect(was).not.to.include('Settings, CI identities');
    expect(consoleMoves(set).map((move) => move.was)).to.include.members([
      'Settings, CI identities',
      'Settings, Chat connections',
    ]);
  });

  it('leaves out the pages this person cannot open', async () => {
    shown = children({ spend: [], settings: ['personal'] });
    await loadNavigation();
    const was = consoleMoves().map((move) => move.was);
    expect(was).to.include('Settings, API keys');
    expect(was).not.to.include('Settings, Webhooks');
    expect(was.some((name) => name.startsWith('Cost'))).to.equal(false);
  });

  it('opens from Help at any time, and only in the new console', async () => {
    await loadNavigation();
    expect(personHelpLinks('1.0.0', false)[0]).to.eql([
      'What moved',
      'what-moved',
    ]);
    openPersonHelp('what-moved');
    await waitUntil(
      () =>
        document
          .querySelector('what-moved')
          ?.shadowRoot?.querySelector('sl-dialog')?.open,
      'page loaded',
      { timeout: SLOW }
    );
    const root = document.querySelector('what-moved')!.shadowRoot!;
    expect(root.querySelectorAll('li')).to.have.length(
      CONSOLE_MOVES.filter((move) => !move.needs).length
    );
    root.querySelector('sl-dialog')!.hide();
    await waitUntil(() => !document.querySelector('what-moved'));

    setNewConsoleForTest(false);
    expect(
      personHelpLinks('1.0.0', false).some(
        ([, value]) => value === 'what-moved'
      )
    ).to.equal(false);
  });
});
