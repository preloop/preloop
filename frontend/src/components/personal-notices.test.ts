import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { Router } from '../router';
import sinon from 'sinon';
import { navigationTree } from './console-navigation';
import './personal-notices';
import { mockApi } from '../test-helpers/capability-api';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import type { ConsoleBottomBar, ConsoleNavigation } from './console-navigation';
import type { PersonalNoticesList } from './personal-notices';
import {
  personalNotices,
  setPersonalNotices,
  type PersonalNotice,
} from '../utils/personal-notices';

const notice = (
  id: string,
  extra: Partial<PersonalNotice> = {}
): PersonalNotice => ({
  id,
  type: 'role_changed',
  title: `Your ${id} changed`,
  message: 'Example detail',
  created_at: new Date().toISOString(),
  read: false,
  ...extra,
});

const tree = navigationTree({
  can: () => true,
  feature: () => true,
  capability: () => true,
  fleetAllowed: true,
  superuser: false,
  ciSetup: true,
});

describe('personal notices', () => {
  beforeEach(() => {
    Object.assign(window, { BRAND_CONFIG: { name: 'Example', branding: {} } });
    setPersonalNotices([]);
  });
  afterEach(() => {
    sinon.restore();
    Reflect.deleteProperty(window, 'BRAND_CONFIG');
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    setPersonalNotices([]);
  });

  const list = () =>
    fixture<PersonalNoticesList>(html`<personal-notices></personal-notices>`);
  const rows = (el: PersonalNoticesList) =>
    [...el.shadowRoot!.querySelectorAll('li')].map((row) =>
      row.querySelector('.title')!.textContent!.trim()
    );

  it('shows nothing without notices', async () => {
    const el = await list();
    expect(el.shadowRoot!.querySelector('section')).to.equal(null);
  });

  it('counts notices on Inbox apart from the decisions waiting', async () => {
    localStorage.setItem('accessToken', 'fixture');
    mockApi({
      routes: [
        {
          path: '/api/v1/console/navigation',
          body: {
            scope: 'test',
            children: { inbox: ['attention'] },
            exists: {},
          },
        },
      ],
    });
    setNewConsoleForTest(true);
    const nav = await fixture<ConsoleNavigation>(
      html`<console-navigation
        .tree=${tree}
        .waiting=${3}
      ></console-navigation>`
    );
    const phone = await fixture<ConsoleBottomBar>(
      html`<console-bottom-bar .waiting=${0}></console-bottom-bar>`
    );
    const link = (el: Element) =>
      el.shadowRoot!.querySelector('a[href="/console/inbox"]')!;
    await waitUntil(() => link(nav));
    expect(link(nav).getAttribute('aria-label')).to.equal('Inbox, 3 waiting');
    expect(link(phone).getAttribute('aria-label')).to.equal(null);

    setPersonalNotices([notice('role'), notice('team', { read: true })]);
    await Promise.all([nav.updateComplete, phone.updateComplete]);
    expect(link(nav).getAttribute('aria-label')).to.equal(
      'Inbox, 3 waiting, 1 new notice'
    );
    // The solid badge still means "needs my decision".
    expect(link(nav).querySelector('.badge')!.textContent!.trim()).to.equal(
      '3'
    );
    expect(link(nav).querySelector('.notices')!.textContent!.trim()).to.equal(
      '1 new'
    );
    expect(link(phone).getAttribute('aria-label')).to.equal(
      'Inbox, 1 new notice'
    );
    expect(link(phone).querySelector('.count')).to.equal(null);

    setPersonalNotices(personalNotices().map((n) => ({ ...n, read: true })));
    await Promise.all([nav.updateComplete, phone.updateComplete]);
    expect(link(nav).querySelector('.notices')).to.equal(null);
    expect(link(phone).getAttribute('aria-label')).to.equal(null);
  });

  it('marks one as read at once, in place, and keeps the focus', async () => {
    setPersonalNotices([notice('role'), notice('team')]);
    const el = await list();
    const root = el.shadowRoot!;
    expect(root.querySelector('[role=status]')!.textContent).to.equal(
      '2 new notices'
    );
    root.querySelector<HTMLButtonElement>('li button')!.click();
    await el.updateComplete;
    await Promise.resolve();
    expect(rows(el)).to.deep.equal(['Your role changed', 'Your team changed']);
    expect(root.querySelector('[role=status]')!.textContent).to.equal(
      '1 new notice'
    );
    expect(root.activeElement!.getAttribute('aria-label')).to.equal(
      'Mark as read: Your team changed'
    );
    root.querySelector<HTMLButtonElement>('.head button')!.click();
    await el.updateComplete;
    await Promise.resolve();
    expect(root.querySelector('[role=status]')!.textContent).to.equal(
      'All read'
    );
    expect(root.activeElement!.localName).to.equal('h2');
  });

  it('opens what a notice is about and marks it read', async () => {
    const go = sinon.stub(Router, 'go');
    setPersonalNotices([notice('runner', { href: '/console/flows/runners' })]);
    const el = await list();
    el.shadowRoot!.querySelector<HTMLAnchorElement>('li a')!.click();
    expect(go.calledOnceWithExactly('/console/flows/runners')).to.equal(true);
    expect(personalNotices()[0].read).to.equal(true);
  });

  it('keeps older and already read notices behind one button', async () => {
    setPersonalNotices([
      ...[1, 2, 3, 4, 5, 6].map((n) => notice(`role ${n}`)),
      notice('old', { read: true }),
    ]);
    const el = await list();
    expect(rows(el)).to.have.length(5);
    const more =
      el.shadowRoot!.querySelector<HTMLButtonElement>('section > button')!;
    expect(more.textContent!.trim()).to.equal('Show 2 more');
    more.click();
    await el.updateComplete;
    expect(rows(el)).to.have.length(7);
  });
});
