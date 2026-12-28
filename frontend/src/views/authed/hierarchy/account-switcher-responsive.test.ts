import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import './account-switcher';
import type { AccountSwitcher } from './account-switcher';
import type { Membership } from '../../../hierarchy-api';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';
import { answerConfirmDialog } from '../../../utils/test-confirm-dialog';
import { mockApi, type MockApi } from '../../../test-helpers/capability-api';
import { portableSwitchUrl } from '../../../components/console-launchers';
import {
  isOrphanMembership,
  membershipPath,
  membershipTree,
} from './membership-order';

/** Account and scope in the new console frame (issue #3235). */

const m = (
  id: string,
  name: string,
  parent: string | null = null
): Membership => ({
  account_id: id,
  account_name: name,
  slug: id,
  parent_account_id: parent,
});

const SWITCH_OK = {
  method: 'POST',
  path: '/api/v1/auth/switch-account',
  body: { access_token: 'new-access', refresh_token: 'new-refresh' },
};

const COLLECTIONS = ['/console/agents', '/console/runs', '/console/flows'].join(
  '\n'
);

describe('account and scope (new frame)', () => {
  let api: MockApi | undefined;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'old-access');
    localStorage.setItem('refreshToken', 'old-refresh');
  });

  afterEach(async () => {
    api?.restore();
    api = undefined;
    localStorage.clear();
    resetConfirmDialogForTests();
    await setViewport({ width: 1280, height: 800 });
  });

  async function render(
    memberships: Membership[],
    routes: any[] = [SWITCH_OK]
  ) {
    api = mockApi({
      capabilities: ['multi_account'],
      routes: [
        { path: '/api/v1/me/memberships', body: memberships },
        ...routes,
      ],
    });
    const navigated: string[] = [];
    const el = await fixture<AccountSwitcher>(
      html`<account-switcher
        .context=${{ frame: 'new', collections: COLLECTIONS }}
        .navigate=${(url: string) => navigated.push(url)}
      ></account-switcher>`
    );
    await waitUntil(() => (el as any).loaded, 'switcher did not load');
    await el.updateComplete;
    return { el, navigated };
  }

  const menuOf = (el: AccountSwitcher) =>
    el.shadowRoot!.querySelector('sl-menu')!;
  const items = (el: AccountSwitcher) => [
    ...menuOf(el).querySelectorAll<HTMLElement>('sl-menu-item[data-account]'),
  ];

  const names = (el: AccountSwitcher) =>
    items(el).map((i) => i.querySelector('.name')!.textContent!.trim());
  const levels = (el: AccountSwitcher) =>
    items(el).map((i) => i.querySelectorAll('.rail').length);

  it('shows an account name of ordinary length whole on a phone', async () => {
    await setViewport({ width: 390, height: 844 });
    const { el } = await render([
      m('acc-root', 'Example Engineering'),
      m('b', 'Other account'),
    ]);
    const name = el.shadowRoot!.querySelector<HTMLElement>('.trigger-name')!;
    expect(name.textContent).to.equal('Example Engineering');
    expect(name.scrollWidth).to.be.at.most(name.clientWidth);
    expect(name.getBoundingClientRect().width).to.be.below(390 - 200);
  });

  it('shows a single account and New account', async () => {
    const { el } = await render([m('acc-root', 'Root')]);
    expect(el.hasAttribute('new-frame')).to.equal(true);
    expect(menuOf(el).getAttribute('aria-label')).to.equal('Account and scope');
    expect(menuOf(el).textContent).to.contain('Account and scope');
    expect(names(el)).to.eql(['Root']);
    expect(items(el)[0].querySelector('.kind')).to.equal(null);
    const last = menuOf(el).lastElementChild as HTMLElement;
    expect(last.dataset.testid).to.equal('new-account');
    expect(last.textContent!.trim()).to.equal('New account');
  });

  it('draws sub-accounts under their parent, by name, without repeating it', async () => {
    const { el } = await render([
      m('labs', 'Labs', 'acc-root'),
      m('eu-ops', 'Operations', 'eu'),
      m('eu', 'EU', 'acc-root'),
      m('acc-root', 'Root'),
      m('stray', 'Stray', 'not-visible'),
    ]);
    const trigger = el.shadowRoot!.querySelector(
      '[data-testid="account-trigger"]'
    )!;
    expect(trigger.getAttribute('aria-label')).to.equal(
      'Account and scope: Root'
    );
    expect(names(el)).to.eql(['Root', 'EU', 'Operations', 'Labs', 'Stray']);
    expect(levels(el)).to.eql([0, 1, 2, 1, 0]);
    expect(menuOf(el).textContent).not.to.contain('Sub-account of');
    // Only an account whose parent is hidden says what it is.
    expect(
      items(el).map((i) => i.querySelector('.kind')?.textContent ?? '')
    ).to.eql(['', '', '', '', 'Sub-account']);
    expect(items(el).map((i) => i.getAttribute('aria-label'))).to.eql([
      'Root',
      'Root › EU',
      'Root › EU › Operations',
      'Root › Labs',
      'Stray, sub-account',
    ]);
    expect(items(el)[2].title).to.equal('Root › EU › Operations');
    // The profile fixture says acc-root is current.
    expect(items(el).filter((i) => (i as any).checked)).to.eql([items(el)[0]]);
  });

  it('keeps one plain menu: every direct child is an item or presentational', async () => {
    const { el } = await render([
      m('acc-root', 'Root'),
      m('eu', 'EU', 'acc-root'),
    ]);
    await (menuOf(el) as any).updateComplete;
    expect(menuOf(el).getAttribute('role')).to.equal('menu');
    for (const child of menuOf(el).children)
      expect(child.getAttribute('role')).to.be.oneOf([
        'menuitemcheckbox',
        'menuitem',
        'separator',
        'presentation',
      ]);
  });

  it('moves through the tree with the arrow keys', async () => {
    const { el } = await render([
      m('eu', 'EU', 'acc-root'),
      m('acc-root', 'Root'),
    ]);
    const trigger = el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid="account-trigger"]'
    )!;
    trigger.focus();
    await sendKeys({ press: 'ArrowDown' });
    const at = () =>
      (el.shadowRoot!.activeElement as HTMLElement | null)?.dataset.account;
    await waitUntil(() => at() === 'acc-root', 'first item not focused');
    await sendKeys({ press: 'ArrowDown' });
    expect(at()).to.equal('eu');
  });

  it('tells identical names apart by place and full path', async () => {
    const { el } = await render([
      m('acc-root', 'Root'),
      m('other', 'Other'),
      m('eu-1', 'EU', 'acc-root'),
      m('eu-2', 'EU', 'other'),
    ]);
    const labels = items(el).map((i) => i.getAttribute('aria-label'));
    expect(labels).to.include('Root › EU');
    expect(labels).to.include('Other › EU');
  });

  it('offers Find an account above eight names and matches by path', async () => {
    const many = [m('acc-root', 'Root')];
    for (let i = 1; i <= 9; i++)
      many.push(m(`sub-${i}`, `Team ${i}`, 'acc-root'));
    const { el } = await render(many);
    await (el.shadowRoot!.querySelector('sl-dropdown') as any).show();
    const search = el.shadowRoot!.querySelector(
      '[data-testid="account-search"]'
    ) as any;
    expect(search, 'search box').to.exist;
    const headings = el.shadowRoot!.querySelectorAll('.menu-heading');
    expect(headings).to.have.length(1);
    expect(
      headings[0].compareDocumentPosition(search) &
        Node.DOCUMENT_POSITION_FOLLOWING,
      'heading above the search'
    ).to.be.above(0);
    search.value = 'root › team 3';
    search.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    // The parent stays above the match, so its place is still readable.
    expect(items(el).map((i) => i.dataset.account)).to.eql([
      'acc-root',
      'sub-3',
    ]);
    expect(items(el)[0].querySelector('.context')).to.exist;
    search.focus();
    await sendKeys({ press: 'ArrowDown' });
    expect(el.shadowRoot!.activeElement).to.equal(items(el)[0]);
    search.value = 'nothing like it';
    search.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    expect(items(el)).to.have.length(0);
    expect(menuOf(el).textContent).to.contain('No account matches');
  });

  it('has no search at eight names or fewer', async () => {
    const eight = [m('acc-root', 'Root')];
    for (let i = 1; i <= 7; i++)
      eight.push(m(`sub-${i}`, `Team ${i}`, 'acc-root'));
    const { el } = await render(eight);
    expect(
      el.shadowRoot!.querySelector('[data-testid="account-search"]')
    ).to.equal(null);
  });

  it('switches, replaces tokens first, and never carries an object id over', async () => {
    const original = window.location.pathname + window.location.search;
    history.replaceState(null, '', '/console/agents/agent-123?q=secret');
    try {
      const { el, navigated } = await render([
        m('acc-root', 'Root'),
        m('two', 'Two'),
      ]);
      items(el)
        .find((i) => i.dataset.account === 'two')!
        .click();
      await waitUntil(() => navigated.length === 1, 'did not navigate');
      expect(navigated[0]).to.equal('/console');
      expect(localStorage.getItem('accessToken')).to.equal('new-access');
    } finally {
      history.replaceState(null, '', original);
    }
  });

  it('keeps a shared collection with portable options only', async () => {
    const original = window.location.pathname + window.location.search;
    history.replaceState(null, '', '/console/runs?tab=failed&q=refund#row-9');
    try {
      const { el, navigated } = await render([
        m('acc-root', 'Root'),
        m('two', 'Two'),
      ]);
      items(el)
        .find((i) => i.dataset.account === 'two')!
        .click();
      await waitUntil(() => navigated.length === 1, 'did not navigate');
      expect(navigated[0]).to.equal('/console/runs?tab=failed');
    } finally {
      history.replaceState(null, '', original);
    }
  });

  it('sends a sign-in challenge to sign in, keeping the current tokens', async () => {
    const { el, navigated } = await render(
      [m('acc-root', 'Root'), m('two', 'Two')],
      [
        {
          method: 'POST',
          path: '/api/v1/auth/switch-account',
          status: 403,
          body: {
            detail: { code: 'sso_required', message: 'Sign in with SSO' },
          },
        },
      ]
    );
    items(el)
      .find((i) => i.dataset.account === 'two')!
      .click();
    const text = await answerConfirmDialog(true);
    await waitUntil(() => navigated.length === 1, 'did not navigate');
    expect(text).to.contain('Sign in to the selected account');
    expect(navigated[0]).to.equal('/login?account_id=two');
    expect(localStorage.getItem('accessToken')).to.equal('old-access');
  });

  it('creates once and retries only the switch after a failed switch', async () => {
    let switches = 0;
    const { el, navigated } = await render(
      [m('acc-root', 'Root')],
      [
        {
          method: 'POST',
          path: '/api/v1/me/accounts',
          status: 201,
          body: {
            account: { id: 'acc-new', name: 'Side project' },
            membership: m('acc-new', 'Side project'),
          },
        },
        {
          method: 'POST',
          path: '/api/v1/auth/switch-account',
          status: 200,
          body: () =>
            ++switches === 1
              ? {}
              : { access_token: 'new-access', refresh_token: 'new-refresh' },
        },
      ]
    );
    (
      el.shadowRoot!.querySelector('[data-testid="new-account"]') as HTMLElement
    ).click();
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="new-account-allows"]')
        ?.textContent
    ).to.contain('You will be the Admin and owner');
    const input = el.shadowRoot!.querySelector(
      '[data-testid="new-account-name"]'
    ) as HTMLInputElement;
    input.value = 'Side project';
    input.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    const create = el.shadowRoot!.querySelector(
      '[data-testid="create-account"]'
    ) as HTMLElement;
    create.click();
    await waitUntil(() => (el as any).createError, 'switch did not fail');
    await el.updateComplete;
    expect(create.textContent!.trim()).to.equal('Switch to it');
    create.click();
    await waitUntil(() => navigated.length === 1, 'retry did not switch');
    expect(api!.callsTo('/api/v1/me/accounts', 'POST')).to.have.length(1);
    expect(api!.callsTo('/api/v1/auth/switch-account', 'POST')).to.have.length(
      2
    );
  });

  for (const width of [390, 820, 1280, 1440]) {
    it(`keeps the trigger on one line without overflow at ${width} px`, async () => {
      await setViewport({ width, height: 800 });
      const { el } = await render([
        m(
          'acc-root',
          'A very long account name that would not fit anywhere at all'
        ),
      ]);
      const name = el.shadowRoot!.querySelector('.trigger-name') as HTMLElement;
      if (width < 768) {
        const trigger = el.shadowRoot!.querySelector<
          HTMLElementTagNameMap['sl-button']
        >('sl-button[data-testid="account-trigger"]')!;
        await trigger.updateComplete;
        const button = trigger.shadowRoot!.querySelector('button')!;
        expect(button.getBoundingClientRect().height).to.be.at.least(44);
      }
      const box = name.getBoundingClientRect();
      // On a phone the icon, Add and the picture need about 200 px.
      expect(box.width).to.be.at.most(width < 768 ? width - 200 : width * 0.3);
      expect(name.scrollWidth).to.be.greaterThan(name.clientWidth);
      expect(getComputedStyle(name).whiteSpace).to.equal('nowrap');
    });
  }

  it('leaves today’s frame unchanged without the new-frame context', async () => {
    api = mockApi({
      capabilities: ['multi_account'],
      routes: [
        { path: '/api/v1/me/memberships', body: [m('acc-root', 'Root')] },
      ],
    });
    const el = await fixture<AccountSwitcher>(
      html`<account-switcher></account-switcher>`
    );
    await waitUntil(() => (el as any).loaded);
    await el.updateComplete;
    expect(el.hasAttribute('new-frame')).to.equal(false);
    expect(
      el.shadowRoot!.querySelector('[data-testid="new-account"]')!.textContent
    ).to.contain('New account…');
  });
});

describe('account and scope helpers', () => {
  const list = [
    m('r', 'Root'),
    m('c', 'Child', 'r'),
    m('g', 'Grand', 'c'),
    m('o', 'Orphan', 'gone'),
  ];

  it('builds the breadcrumb over known memberships', () => {
    expect(membershipPath(list[2], list)).to.equal('Root › Child › Grand');
    expect(membershipPath(list[3], list)).to.equal('Orphan');
  });

  it('marks only an account whose parent is hidden as an orphan', () => {
    expect(list.map((entry) => isOrphanMembership(entry, list))).to.eql([
      false,
      false,
      false,
      true,
    ]);
  });

  it('continues a connector only while siblings follow', () => {
    const rows = membershipTree([...list, m('z', 'Zed', 'r')]);
    expect(rows.map((row) => [row.membership.account_id, row.rails])).to.eql([
      ['o', []],
      ['r', []],
      ['c', [true]],
      ['g', [true, false]],
      ['z', [false]],
    ]);
  });

  it('lands Home for object links, free text and unknown pages', () => {
    const known = new Set(['/console/agents', '/console/runs']);
    expect(portableSwitchUrl('/console/agents/a-1', known)).to.equal(
      '/console'
    );
    expect(portableSwitchUrl('/console/agents?query=x', known)).to.equal(
      '/console/agents'
    );
    expect(portableSwitchUrl('/console/somewhere', known)).to.equal('/console');
    expect(portableSwitchUrl('/console/runs/?range=7d#x', known)).to.equal(
      '/console/runs?range=7d'
    );
    expect(portableSwitchUrl('/console', known)).to.equal('/console');
  });

  it('accepts a legacy path for a known collection', () => {
    const known = new Set(['/console/flows/executions']);
    expect(portableSwitchUrl('/console/runs', known)).to.equal('/console/runs');
  });
});
