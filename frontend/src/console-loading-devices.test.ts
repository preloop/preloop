import { expect, fixture, html, nextFrame } from '@open-wc/testing';
import sinon from 'sinon';
import { consoleRouteLoadingRenderer } from './console-loading';
import { ConsoleReadCache } from './console-read-cache';
import { setConsoleSession } from './console-session';

describe('Devices sections before their module loads', () => {
  let parent: HTMLElement;

  beforeEach(async () => {
    parent = await fixture<HTMLElement>(html`<div></div>`);
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        person: 'member',
        effectivePerson: 'member',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    });
    sinon
      .stub(window, 'matchMedia')
      .returns({ matches: true } as MediaQueryList);
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
  });

  for (const [address, heading] of [
    ['/console/devices?tab=roster', 'Roster'],
    ['/console/devices?tab=settings', 'Coverage settings'],
    ['/console/devices?view=canvas', 'Map'],
    ['/console/devices?sort=last_seen&desc=1', 'Last seen'],
    ['/console/devices?device=runner%3Aexample', 'Device'],
    ['/console/settings/device-fleet?tab=roster', 'Roster'],
    ['/console/devices?sort=-report', 'Devices'],
  ]) {
    it('paints its own heading at ' + address, async () => {
      const { pathname, search, hash } = new URL(address, location.origin);
      const stop = consoleRouteLoadingRenderer.pending({
        parent,
        atOutlet: false,
        pathname,
        search,
        hash,
      });
      await nextFrame();
      const root = parent.firstElementChild!.shadowRoot!;
      expect(root.querySelector('h1')!.textContent!.trim()).to.equal(heading);
      expect(root.activeElement).to.equal(root.querySelector('h1'));
      stop();
    });
  }

  it('paints nothing of Devices for Classic', async () => {
    const stop = consoleRouteLoadingRenderer.pending({
      parent,
      atOutlet: false,
      pathname: '/console/devices',
      search: '?classic=1',
      hash: '',
    });
    await nextFrame();
    expect(parent.querySelector('console-route-skeleton')).to.equal(null);
    stop();
  });
});
