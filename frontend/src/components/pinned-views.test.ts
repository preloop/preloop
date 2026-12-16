import { expect, fixture, html } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache, type ConsoleScope } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { isPinned, pinSummary, pinView, readPins } from '../console-pins';
import './pinned-views';
import type { PinnedViews } from './pinned-views';

const SCOPE: ConsoleScope = {
  scope: 'one',
  person: 'p1',
  effectivePerson: 'p1',
  account: 'a1',
  accessRevision: '1',
};

function enter(scope: Partial<ConsoleScope> = {}): ConsoleReadCache {
  const cache = new ConsoleReadCache({ ...SCOPE, ...scope });
  setConsoleSession({ enabled: true, permissions: [], cache });
  return cache;
}

describe('Personal pinned views', () => {
  beforeEach(() => {
    localStorage.clear();
    enter();
  });
  afterEach(() => {
    setConsoleSession(null);
    localStorage.clear();
    sinon.restore();
  });

  it('saves filters and range but never search text', () => {
    const pin = pinView({
      list: 'inbox',
      name: 'Inbox: Waiting, failures, 7d',
      filters: { state: 'waiting', kind: 'failures', q: 'secret', range: '7d' },
    })!;
    expect(pin.filters).to.deep.equal({
      state: 'waiting',
      kind: 'failures',
      range: '7d',
    });
    expect(pin.href).to.equal('/console/inbox?kind=failures&range=7d');
    expect(JSON.stringify(localStorage)).not.to.contain('secret');
    expect(pinSummary(pin)).to.equal('Waiting · Failures · 7d');
  });

  it('restores independent Decided tools and statuses in this scope only', () => {
    const filters = {
      state: 'decided',
      status: 'declined',
      tool: 'deploy:check',
      q: 'transient',
    } as const;
    const pin = pinView({ list: 'inbox', name: 'Checks', filters })!;
    pinView({
      list: 'inbox',
      name: 'Other checks',
      filters: { ...filters, status: 'approved' },
    });
    pinView({
      list: 'inbox',
      name: 'Other tool',
      filters: { ...filters, tool: 'export' },
    });
    expect(readPins()).to.have.length(3);
    expect(pin.href).to.equal(
      '/console/inbox?state=decided&status=declined&tool=deploy%3Acheck'
    );
    expect(JSON.stringify(localStorage)).not.to.contain('transient');
    expect(pinSummary(pin)).to.equal(
      'Decided · All kinds · Denied · deploy:check · 30d'
    );
    enter({ scope: 'two' });
    expect(readPins()).to.be.empty;
  });

  it('deduplicates equivalent filters, whatever the search text', () => {
    const filters = { state: 'waiting', kind: 'access', range: '30d' } as const;
    pinView({ list: 'inbox', name: 'A', filters: { ...filters, q: 'x' } });
    pinView({ list: 'inbox', name: 'A', filters: { ...filters, q: 'y' } });
    expect(readPins()).to.have.length(1);
    expect(isPinned('inbox', { ...filters, q: 'z' })).to.equal(true);
  });

  it('keeps pins per person, account and scope', () => {
    pinView({ list: 'inbox', name: 'A', filters: { state: 'decided' } });
    enter({ scope: 'two' });
    expect(readPins()).to.deep.equal([]);
    enter({ account: 'a2' });
    expect(readPins()).to.deep.equal([]);
    enter({ effectivePerson: 'p2' });
    expect(readPins()).to.deep.equal([]);
    enter();
    expect(readPins()).to.have.length(1);
  });

  it('drops invalid stored pins instead of broadening them', () => {
    localStorage.setItem(
      'preloop.console.pins:p1:a1:one',
      JSON.stringify([
        { list: 'inbox', name: 'Bad kind', filters: { kind: 'nope' } },
        { list: 'other', name: 'Bad list', filters: {} },
        { list: 'inbox', name: 'Good', filters: { state: 'decided' } },
      ])
    );
    expect(readPins().map((pin) => pin.name)).to.deep.equal(['Good']);
  });

  it('lists saved views with a summary and unpins only that shortcut', async () => {
    pinView({
      list: 'inbox',
      name: 'Inbox: Decided',
      filters: { state: 'decided' },
    });
    pinView({
      list: 'inbox',
      name: 'Inbox: Waiting, access',
      filters: { kind: 'access' },
    });
    const el = await fixture<PinnedViews>(
      html`<pinned-views beside></pinned-views>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('h2')!.textContent).to.equal('Pinned views');
    expect(root.querySelector('h2 button')).to.equal(null);
    expect(root.querySelector('.count')!.textContent).to.equal('2 saved');
    const links = Array.from(root.querySelectorAll('li a'));
    expect(links.map((a) => a.getAttribute('href'))).to.deep.equal([
      '/console/inbox?state=decided',
      '/console/inbox?kind=access',
    ]);
    (root.querySelector('li button') as HTMLButtonElement).click();
    await el.updateComplete;
    expect(root.querySelectorAll('li')).to.have.length(1);
    expect(readPins().map((pin) => pin.name)).to.deep.equal([
      'Inbox: Waiting, access',
    ]);
  });

  it('renders nothing and takes no space when nothing is saved', async () => {
    const el = await fixture<PinnedViews>(html`<pinned-views></pinned-views>`);
    expect(el.hidden).to.equal(true);
    expect(el.offsetHeight).to.equal(0);
    expect(el.shadowRoot!.querySelector('section')).to.equal(null);
    expect(el.shadowRoot!.textContent!.trim()).to.equal('');
  });

  it('hides itself again after the last Unpin', async () => {
    pinView({
      list: 'inbox',
      name: 'Inbox: Decided',
      filters: { state: 'decided' },
    });
    const el = await fixture<PinnedViews>(
      html`<pinned-views beside></pinned-views>`
    );
    expect(el.hidden).to.equal(false);
    expect(el.offsetHeight).to.be.greaterThan(0);
    (el.shadowRoot!.querySelector('li button') as HTMLButtonElement).click();
    await el.updateComplete;
    expect(el.hidden).to.equal(true);
    expect(el.offsetHeight).to.equal(0);
  });

  it('is one closed disclosure row below the sections', async () => {
    pinView({
      list: 'inbox',
      name: 'Inbox: Decided',
      filters: { state: 'decided' },
    });
    pinView({
      list: 'inbox',
      name: 'Inbox: Waiting, access',
      filters: { kind: 'access' },
    });
    const el = await fixture<PinnedViews>(html`<pinned-views></pinned-views>`);
    const root = el.shadowRoot!;
    const toggle = root.querySelector<HTMLButtonElement>('h2 button')!;
    expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    expect(toggle.textContent).to.contain('2 saved');
    expect(root.querySelector<HTMLElement>('ul')!.offsetHeight).to.equal(0);
    toggle.focus();
    toggle.click();
    await el.updateComplete;
    expect(toggle.getAttribute('aria-expanded')).to.equal('true');
    expect(
      root.querySelector<HTMLElement>('ul')!.offsetHeight
    ).to.be.greaterThan(0);
    expect(root.querySelectorAll('li a')).to.have.length(2);
  });
});
