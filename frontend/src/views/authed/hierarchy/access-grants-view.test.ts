import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import './access-grants-view';
import { invalidateApiCaches } from '../../../api';
import { ConsoleReadCache } from '../../../console-read-cache';
import { setConsoleSession } from '../../../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../../utils/console-preferences';
import type { AccessGrantsView } from './access-grants-view';
import {
  mockApi,
  signInForTest,
  toastCount,
  type MockApi,
} from '../../../test-helpers/capability-api';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';
import { answerConfirmDialog } from '../../../utils/test-confirm-dialog';

const GRANTS = '/api/v1/accounts/acc-root/access-grants';
const SUBS = '/api/v1/accounts/acc-root/subaccounts';

const baseRoutes = (grants: unknown[]) => [
  { path: GRANTS, body: { items: grants } },
  {
    path: SUBS,
    body: {
      items: [
        { id: 'sub-a', name: 'North', tags: {} },
        { id: 'sub-b', name: 'South', tags: {} },
      ],
    },
  },
  {
    path: '/api/v1/users',
    body: {
      users: [{ id: 'user-2', username: 'grace', email: 'g@example.com' }],
      total: 1,
    },
  },
  {
    path: '/api/v1/teams',
    body: { teams: [{ id: 'team-1', name: 'Ops' }], total: 1 },
  },
];

async function ready(el: AccessGrantsView) {
  await waitUntil(() => !el.shadowRoot!.querySelector('sl-spinner'));
  await el.updateComplete;
}

describe('access-grants-view', () => {
  let api: MockApi;
  beforeEach(() => signInForTest());
  afterEach(() => {
    api?.restore();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    invalidateApiCaches();
    localStorage.clear();
    resetConfirmDialogForTests();
  });

  function newFrame(): void {
    setNewConsoleForTest(true);
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'm',
        account: 'acc-root',
        scope: 'account',
        accessRevision: '1',
      }),
    });
  }
  const ordinary = {
    path: '/api/v1/access-directory',
    body: {
      items: [],
      can_manage: true,
      next_cursor: null,
      matched: 0,
      total: 0,
    },
  };

  it('keeps ordinary assignments available without requesting hierarchy data when off', async () => {
    newFrame();
    api = mockApi({ routes: [ordinary] });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    await waitUntil(
      () =>
        api.callsTo(ordinary.path).length === 2 &&
        api.callsTo('/api/v1/features').length > 0
    );
    expect(el.shadowRoot!.querySelector('access-directory')).to.exist;
    expect(el.shadowRoot!.querySelector('#subaccounts')).not.to.exist;
    expect(api.callsTo(GRANTS)).to.be.empty;
  });

  for (const denied of [GRANTS, SUBS]) {
    it(`withholds grant controls and the empty state when ${denied} is denied`, async () => {
      newFrame();
      api = mockApi({
        capabilities: ['account_hierarchy'],
        routes: [
          ordinary,
          { path: denied, status: 403, body: { detail: 'Permission denied' } },
          ...baseRoutes([]),
        ],
      });
      const el = await fixture<AccessGrantsView>(
        html`<access-grants-view></access-grants-view>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => root.querySelector('#subaccounts [role=alert]'));
      expect(
        root.querySelectorAll('form, .empty-state, console-windowed-list')
      ).to.have.length(0);
      expect(root.querySelector('[role=alert]')?.textContent).to.contain(
        'direct access'
      );
      expect(root.querySelector('access-directory')).to.exist;
      expect(api.callsTo('/api/v1/users')).to.be.empty;
      expect(api.callsTo('/api/v1/teams')).to.be.empty;
      expect(api.callsTo(GRANTS, 'POST')).to.be.empty;
    });
  }

  it('offers a retry instead of an empty list until the grant read succeeds', async () => {
    newFrame();
    const read = { path: GRANTS, status: 503, body: { items: [] } };
    api = mockApi({
      capabilities: ['account_hierarchy'],
      routes: [ordinary, read, ...baseRoutes([])],
    });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelectorAll('form, .empty-state')).to.have.length(0);
    read.status = 200;
    root.querySelector<HTMLElement>('#subaccounts sl-button')!.click();
    await waitUntil(() => root.querySelector('.empty-state'));
    expect(root.querySelector('form')).to.exist;
    expect(root.querySelector('[role=alert]')).not.to.exist;
    expect(api.callsTo(GRANTS)).to.have.length(2);
  });

  it('removes a previously loaded form if the grant review is denied', async () => {
    newFrame();
    const read = { path: GRANTS, status: 200, body: { items: [] } };
    api = mockApi({
      capabilities: ['account_hierarchy'],
      routes: [ordinary, read, ...baseRoutes([])],
    });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('form'));
    Object.assign(el, { target: 'all', subjectKey: 'team:team-1' });
    await el.updateComplete;
    root.querySelector('form')!.requestSubmit();
    read.status = 403;
    await answerConfirmDialog(true);
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelectorAll('form, .empty-state')).to.have.length(0);
    expect(api.callsTo(GRANTS, 'POST')).to.be.empty;
  });

  it('starts on selected accounts and reloads changed grants without writing', async () => {
    newFrame();
    let changed = false;
    api = mockApi({
      capabilities: ['account_hierarchy'],
      routes: [
        ordinary,
        {
          path: GRANTS,
          body: () => ({
            items: changed
              ? [
                  {
                    id: 'new',
                    subject_type: 'team',
                    subject_id: 'team-1',
                    level: 'admin',
                    target: 'all',
                  },
                ]
              : [],
          }),
        },
        ...baseRoutes([]),
      ],
    });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('#target'));
    expect(root.querySelector('sl-radio-group')?.value).to.equal('selected');
    Object.assign(el, {
      target: 'all',
      subjectKey: 'team:team-1',
      level: 'read',
    });
    await el.updateComplete;
    root.querySelector('form')!.requestSubmit();
    changed = true;
    expect(await answerConfirmDialog(true)).to.contain('future ones');
    await waitUntil(() =>
      root.querySelector('.error')?.textContent?.includes('Access changed')
    );
    expect(api.callsTo(GRANTS, 'POST')).to.be.empty;
    expect(root.querySelector('console-windowed-list')).to.exist;
    setConsoleSession(null);
    await el.updateComplete;
    expect(root.querySelector('#subaccounts')).not.to.exist;
  });

  it('previews listed and future accounts, then only the selection without writing', async () => {
    api = mockApi({
      capabilities: ['account_hierarchy'],
      routes: baseRoutes([]),
    });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    await ready(el);
    const preview = () =>
      el
        .shadowRoot!.querySelector('.scope-preview')!
        .textContent!.replace(/\s+/g, ' ');
    expect(preview()).to.contain('All current and future subaccounts');
    expect(preview()).to.contain('2 listed: North, South');
    Object.assign(el, {
      target: 'selected',
      selected: new Set(['sub-b']),
      subjectKey: 'team:team-1',
      level: 'admin',
    });
    await el.updateComplete;
    expect(preview()).to.contain('Team: Ops · Admin');
    expect(preview()).to.contain('1 selected: South');
    expect(preview()).not.to.contain('North');
    expect(preview()).not.to.contain('future');
    Object.assign(el, { target: 'all', subaccounts: [] });
    await el.updateComplete;
    expect(preview()).to.contain('All current and future subaccounts');
    expect(preview()).to.contain('No current subaccounts listed');
    expect(api.callsTo(GRANTS, 'POST')).to.have.length(0);
  });

  it('lists grants with names for subjects and subaccounts', async () => {
    api = mockApi({
      capabilities: ['account_hierarchy'],
      routes: baseRoutes([
        {
          id: 'g1',
          subject_type: 'user',
          subject_id: 'user-2',
          level: 'operate',
          target: 'selected',
          subaccount_ids: ['sub-b'],
        },
        {
          id: 'g2',
          subject_type: 'team',
          subject_id: 'team-1',
          level: 'read',
          target: 'all',
        },
      ]),
    });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    await ready(el);
    const text = el.shadowRoot!.querySelector('tbody')!.textContent!;
    expect(text).to.contain('grace');
    expect(text).to.contain('South');
    expect(text).to.contain('Team: Ops');
    expect(text).to.contain('All subaccounts');
  });

  it('explains, without a toast, when the endpoint is missing', async () => {
    api = mockApi();
    const before = toastCount();
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    await waitUntil(() => api.callsTo(GRANTS).length === 1);
    await waitUntil(() => el.shadowRoot!.querySelector('.off-state'));
    expect(
      (el.shadowRoot!.querySelector('view-header') as any).headerText
    ).to.equal('Access grants');
    expect(el.shadowRoot!.querySelector('form')).to.not.exist;
    expect(toastCount()).to.equal(before);
    expect(api.callsTo('/api/v1/users')).to.have.length(0);
  });

  it('refuses a grant without a subject', async () => {
    api = mockApi({
      capabilities: ['account_hierarchy'],
      routes: baseRoutes([]),
    });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    await ready(el);
    el.shadowRoot!.querySelector('form')!.requestSubmit();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('.error')!.textContent).to.equal(
      'Choose a user or team.'
    );
    expect(api.callsTo(GRANTS, 'POST')).to.have.length(0);
  });

  it('says not found when revoking a grant of another account', async () => {
    api = mockApi({
      capabilities: ['account_hierarchy'],
      routes: [
        ...baseRoutes([
          {
            id: 'g-foreign',
            subject_type: 'user',
            subject_id: 'user-2',
            level: 'read',
            target: 'all',
          },
        ]),
        { method: 'DELETE', path: `${GRANTS}/g-foreign`, status: 404 },
      ],
    });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    await ready(el);
    const before = toastCount();
    const revoke = [...el.shadowRoot!.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Revoke'
    ) as HTMLElement;
    revoke.click();
    await answerConfirmDialog(true);
    await waitUntil(() => el.shadowRoot!.querySelector('.error'));
    expect(el.shadowRoot!.querySelector('.error')!.textContent).to.equal(
      'That grant is not in this account.'
    );
    expect(el.shadowRoot!.querySelector('view-header')).to.exist;
    expect(toastCount()).to.equal(before);
  });

  it('asks before revoking and keeps the grant on cancel', async () => {
    api = mockApi({
      capabilities: ['account_hierarchy'],
      routes: [
        ...baseRoutes([
          {
            id: 'g1',
            subject_type: 'team',
            subject_id: 'team-1',
            level: 'read',
            target: 'all',
          },
        ]),
        { method: 'DELETE', path: `${GRANTS}/g1`, status: 204 },
      ],
    });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    await ready(el);
    const revoke = [...el.shadowRoot!.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Revoke'
    ) as HTMLElement;
    revoke.click();
    const prompt = await answerConfirmDialog(false);
    expect(prompt).to.contain('Team: Ops');
    expect(prompt).to.contain('All subaccounts');
    await el.updateComplete;
    expect(api.callsTo(`${GRANTS}/g1`, 'DELETE')).to.have.length(0);

    revoke.click();
    await answerConfirmDialog(true);
    await waitUntil(() => api.callsTo(`${GRANTS}/g1`, 'DELETE').length === 1);
  });

  it('points to creating a subaccount when there are none to select', async () => {
    api = mockApi({
      capabilities: ['account_hierarchy'],
      routes: baseRoutes([]),
    });
    const el = await fixture<AccessGrantsView>(
      html`<access-grants-view></access-grants-view>`
    );
    await ready(el);
    (el as unknown as { subaccounts: unknown[] }).subaccounts = [];
    (el as unknown as { target: string }).target = 'selected';
    await el.updateComplete;
    const hint = el.shadowRoot!.querySelector('[data-testid="no-subaccounts"]');
    expect(hint?.textContent).to.contain('Create a subaccount first');
    // Subaccounts are created on the Account page now.
    expect(hint?.querySelector('a')?.getAttribute('href')).to.equal(
      '/console/settings/account'
    );
  });
});
