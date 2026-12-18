import { invalidateApiCaches } from '../../api';
import { expect, fixture, html, oneEvent, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { memberToken } from '../../test-helpers/member-token';
import { pageTitle } from '../../utils/page-title';
import type { LitElement } from 'lit';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  MembersView,
  peopleSource,
  projectPerson,
  roleText,
} from './members-view';
import './members-view';
import './settings/user-management-view';
import './settings/invitation-management-view';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';

const scope = {
  person: 'p',
  effectivePerson: 'm',
  account: 'a',
  scope: 'account',
  accessRevision: '1',
};

const role = (label: 'admin' | 'member' | 'approver', owner = false) => ({
  label,
  owner,
  extra: [],
  enforced: true,
});

const items = [
  {
    key: 'm:1',
    kind: 'member',
    id: '1',
    name: 'Jane Doe',
    email: 'jane@example.com',
    state: 'active',
    role: role('admin', true),
    teams: [{ id: 't', name: 'Support' }],
    tool_set_name: 'Account tools',
    last_activity: null,
    expires_at: null,
    accepted_user_id: null,
  },
  {
    key: 'i:2',
    kind: 'invitation',
    id: '2',
    name: null,
    email: 'new@example.com',
    state: 'pending',
    role: role('approver'),
    teams: [],
    tool_set_name: 'Support tools',
    last_activity: null,
    expires_at: new Date(Date.now() + 5 * 864e5).toISOString(),
    sent_at: '2026-12-16T00:00:00Z',
    accepted_at: null,
    accepted_user_id: null,
  },
  {
    key: 'i:3',
    kind: 'invitation',
    id: '3',
    name: null,
    email: 'joined@example.com',
    state: 'accepted',
    role: role('member'),
    teams: [],
    tool_set_name: null,
    last_activity: null,
    expires_at: '2026-12-20T00:00:00Z',
    sent_at: '2026-12-13T00:00:00Z',
    accepted_at: '2026-12-14T00:00:00Z',
    accepted_user_id: '9',
  },
];

function page(rows = items, counts = { members: 1, invitations: 2 }) {
  return {
    items: rows,
    next_cursor: null,
    counts: { ...counts, all_members: 4, open_invitations: 1 },
  };
}

function session(permissions: string[] = ['view_users', 'invite_users']) {
  setConsoleSession({
    enabled: true,
    permissions,
    cache: new ConsoleReadCache(scope),
  });
}

async function mount(): Promise<MembersView> {
  const el = await fixture<MembersView>(html`<members-view></members-view>`);
  await waitUntil(() =>
    el.shadowRoot!.querySelector('console-windowed-list:not([loading])')
  );
  return el;
}

function listText(el: MembersView): string {
  const list = el.shadowRoot!.querySelector('console-windowed-list')!;
  return (list.shadowRoot!.textContent ?? '').replace(/\s+/g, ' ');
}

/**
 * Fails when any recorded request carries the typed address in its URL,
 * body or headers, raw or in any of the encodings a request could use.
 */
async function expectNotSent(
  fetch: sinon.SinonStub,
  typed: string
): Promise<void> {
  const local = typed.slice(0, typed.indexOf('@'));
  const forms = [
    typed,
    encodeURIComponent(typed),
    encodeURI(typed),
    new URLSearchParams({ q: typed }).toString().slice(2),
    JSON.stringify(typed).slice(1, -1),
    local,
    encodeURIComponent(local),
  ].map((f) => f.toLowerCase());
  for (const c of fetch.getCalls()) {
    const [input, init] = c.args as [RequestInfo | URL, RequestInit?];
    const req = input instanceof Request ? input.clone() : null;
    const text = [
      req ? req.url : String(input),
      req ? await req.text() : '',
      init?.body == null ? '' : String(init.body),
      JSON.stringify([...new Headers(req?.headers ?? init?.headers)]),
    ]
      .join('\n')
      .toLowerCase();
    for (const f of forms)
      expect(text, 'a request carries ' + f).to.not.contain(f);
  }
}

describe('members-view', () => {
  afterEach(async () => {
    sinon.restore();
    setConsoleSession(null);
    window.history.replaceState({}, '', '/');
    await setViewport({ width: 1280, height: 800 });
  });

  it('projects labels, planned scope and never a live grant for invitations', () => {
    expect(roleText(role('admin', true))).to.equal('Admin · Owner');
    expect(
      roleText({ ...role('member'), extra: ['tracker_manager'] })
    ).to.equal('Member + tracker_manager');
    const pending = projectPerson(items[1] as never);
    expect(pending).to.include({
      id: 'i:2',
      name: 'new@example.com',
      role: 'Approver',
      toolSet: 'Support tools',
    });
    // A legacy invitation without a set says so instead of implying access.
    expect(
      projectPerson({ ...items[1], tool_set_name: null } as never).toolSet
    ).to.equal('Not set');
  });

  it('reads pages and counts with the same filters and independent totals', async () => {
    const urls: string[] = [];
    localStorage.setItem('accessToken', 't');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      urls.push(String(input));
      return new Response(
        JSON.stringify(page(items, { members: 1, invitations: 1 }))
      );
    });
    const source = peopleSource({
      q: 'ja',
      state: 'pending',
      role: 'approver',
      descending: 'true',
      team_id: 'team',
      tool_set_id: 'set',
    });
    const signal = new AbortController().signal;
    const first = await source.page('abc', 50, signal);
    const count = await source.count(signal);
    expect(first.items.map((r) => r.id)).to.deep.equal(['m:1', 'i:2', 'i:3']);
    expect(count).to.deep.equal({ matched: 2, total: 5 });
    const [pageUrl, countUrl] = urls.map((u) => new URL(u, location.origin));
    expect(pageUrl!.searchParams.get('cursor')).to.equal('abc');
    expect(pageUrl!.searchParams.get('part')).to.equal('page');
    expect(countUrl!.searchParams.get('part')).to.equal('count');
    for (const url of [pageUrl!, countUrl!]) {
      expect(url.pathname).to.match(/\/people$/);
      expect(url.searchParams.get('q')).to.equal('ja');
      expect(url.searchParams.get('state')).to.equal('pending');
      expect(url.searchParams.get('role')).to.equal('approver');
      expect(url.searchParams.get('descending')).to.equal('true');
      expect(url.searchParams.get('team_id')).to.equal('team');
      expect(url.searchParams.get('tool_set_id')).to.equal('set');
    }
    localStorage.removeItem('accessToken');
  });

  it('shows only supplied member sign-in facts, including unverified and never', async () => {
    localStorage.setItem('accessToken', 'local');
    session(['view_users', 'manage_users']);
    const sign_in = {
      user_source: 'oauth',
      oauth_provider: 'github',
      email_verified: false,
      last_login: '2026-01-15T00:00:00Z',
    };
    const data = {
      ...page(),
      items: [
        { ...items[0], sign_in },
        {
          ...items[0],
          key: 'm:2',
          sign_in: {
            user_source: 'local',
            email_verified: true,
            last_login: null,
          },
        },
        { ...items[0], key: 'm:3', sign_in: null, email: null },
        { ...items[1], sign_in },
      ],
    };
    sinon
      .stub(window, 'fetch')
      .callsFake(async (input) =>
        String(input).includes('/features')
          ? Response.json({ features: { rbac: true, user_management: true } })
          : Response.json(data)
      );
    const el = await mount();
    const rows = el
      .shadowRoot!.querySelector('console-windowed-list')!
      .shadowRoot!.querySelectorAll('tr[data-id]');
    expect(rows[0]!.textContent).to.contain('GitHub');
    expect(rows[0]!.textContent).to.contain('Unverified');
    expect(rows[0]!.querySelector('time')?.dateTime).to.equal(
      sign_in.last_login
    );
    expect(rows[1]!.textContent).to.contain('Password');
    expect(rows[1]!.textContent).to.contain('Never');
    for (const i of [2, 3])
      expect(rows[i]!.textContent).not.to.match(
        /GitHub|Unverified|Never|Password/
      );
    await waitUntil(() =>
      el.shadowRoot!.textContent?.includes('Account artifact grants')
    );
    expect(
      el.shadowRoot!.querySelector('.artifact-policy a')?.getAttribute('href')
    ).to.contain('#optional-scoped-readers');
    setConsoleSession(null);
    await el.updateComplete;
    expect(
      el
        .shadowRoot!.querySelector('console-route-skeleton')!
        .shadowRoot!.querySelector('.more, .primary')
    ).to.equal(null);
    expect(
      el.shadowRoot!.querySelector('console-windowed-list, .artifact-policy')
    ).to.equal(null);
    localStorage.removeItem('accessToken');
  });

  it('does not open a restricted member form or show artifact configuration', async () => {
    history.replaceState({}, '', '/console/people?dialog=create');
    localStorage.setItem('accessToken', 'local');
    session(['view_users']);
    sinon.stub(window, 'fetch').callsFake(async () => Response.json(page()));
    const el = await mount();
    expect(
      el.shadowRoot!.querySelector('member-create-dialog, .artifact-policy')
    ).to.equal(null);
    localStorage.removeItem('accessToken');
  });

  it('keeps console state and sort controls operable on phones', async () => {
    await setViewport({ width: 390, height: 844 });
    localStorage.setItem('accessToken', 'local');
    session();
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json(page()));
    const el = await mount();
    const root = el.shadowRoot!;
    const filters = root.querySelector<HTMLElement>('.filters .toggle')!;
    expect(filters.getAttribute('aria-expanded')).to.equal('false');
    filters.click();
    await el.updateComplete;
    expect(filters.getAttribute('aria-expanded')).to.equal('true');
    const selects = root.querySelectorAll('.filters sl-select');
    expect(selects.length).to.equal(2);
    for (const [index, value] of ['inactive', 'true'].entries()) {
      Object.assign(selects[index], { value });
      selects[index].dispatchEvent(new Event('sl-change'));
      await el.updateComplete;
    }
    await waitUntil(
      () =>
        fetch
          .getCalls()
          .filter(
            (c) =>
              String(c.args[0]).includes('state=inactive') &&
              String(c.args[0]).includes('descending=true')
          ).length === 2
    );
    expect(root.querySelector('.filters select')).to.equal(null);
    localStorage.removeItem('accessToken');
  });
  it('shows members and invitations in one table with one primary', async () => {
    localStorage.setItem('accessToken', 't');
    session();
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    const el = await mount();
    await waitUntil(() => listText(el).includes('Jane Doe'));
    const text = listText(el);
    expect(text).to.contain('Admin · Owner');
    expect(text).to.contain('new@example.com');
    expect(text).to.contain('Pending');
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    const header = skeleton.shadowRoot!.querySelector('header')!;
    expect(header.textContent).to.contain('People');
    expect(document.title).to.equal(pageTitle('People'));
    expect(header.textContent).to.contain(
      'Manage members and invitations together.'
    );
    expect(header.querySelectorAll('.primary').length).to.equal(1);
    expect(header.querySelector('.primary')!.textContent).to.equal(
      'Invite a person'
    );
    const tabs = [...skeleton.shadowRoot!.querySelectorAll('nav a')].map(
      (a) => [a.textContent, a.getAttribute('aria-current')]
    );
    expect(tabs).to.deep.equal([
      ['Members', 'page'],
      ['Teams', 'false'],
      ['Roles', 'false'],
      ['Access', 'false'],
    ]);
    localStorage.removeItem('accessToken');
  });

  it('offers Resend and Cancel only on outstanding invitations', async () => {
    localStorage.setItem('accessToken', 't');
    session();
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    const el = await mount();
    await waitUntil(() => listText(el).includes('Jane Doe'));
    const list = el.shadowRoot!.querySelector(
      'console-windowed-list'
    )!.shadowRoot!;
    const menus: string[][] = [];
    for (const row of list.querySelectorAll<HTMLElement>('tr.data')) {
      row.querySelector<HTMLButtonElement>('td.action button')!.click();
      await el.updateComplete;
      await (
        el.shadowRoot!.querySelector('console-windowed-list') as LitElement
      ).updateComplete;
      const open = list.querySelector('td.details')!;
      menus.push(
        [...open.querySelectorAll('a, button')].map((i) =>
          i.textContent!.trim()
        )
      );
    }
    expect(menus).to.deep.equal([
      ['Open person', 'Change access'],
      ['Resend', 'Cancel invitation'],
      ['Open person'],
    ]);
    localStorage.removeItem('accessToken');
  });

  it('keeps member account and role work on the new page', async () => {
    localStorage.setItem('accessToken', 't');
    session(['view_users', 'invite_users', 'assign_roles', 'manage_users']);
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    const el = await mount();
    await waitUntil(() => listText(el).includes('Jane Doe'));
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    const more = [
      ...skeleton.shadowRoot!.querySelectorAll<HTMLAnchorElement>('.more a'),
    ];
    expect(more.map((a) => a.textContent)).to.deep.equal([
      'Invite several people',
      'Create a member account',
      'Pending invitations',
      'Invitation history',
      'Single sign-on',
    ]);
    // No way into the old members page from here.
    for (const a of more) expect(a.href).to.not.contain('classic');
    const list = el.shadowRoot!.querySelector(
      'console-windowed-list'
    )!.shadowRoot!;
    list.querySelector<HTMLButtonElement>('tr.data td.action button')!.click();
    await (el.shadowRoot!.querySelector('console-windowed-list') as LitElement)
      .updateComplete;
    const details = list.querySelector('td.details')!;
    expect(
      [...details.querySelectorAll('a, button')].map((i) =>
        i.textContent!.trim()
      )
    ).to.deep.equal([
      'Open person',
      'Change access',
      'Assign role',
      'Sign out everywhere',
      'Deactivate membership',
    ]);
    for (const a of details.querySelectorAll('a'))
      expect(a.getAttribute('href')).to.not.contain('classic');
    [...details.querySelectorAll<HTMLButtonElement>('button')]
      .find((b) => b.textContent!.trim() === 'Assign role')!
      .click();
    await el.updateComplete;
    const dialog = el.shadowRoot!.querySelector('role-assign-dialog')!;
    expect(dialog.subject).to.deep.equal({
      kind: 'user',
      id: '1',
      name: 'Jane Doe',
    });
    expect(location.search).to.not.contain('classic');
    localStorage.removeItem('accessToken');
  });

  it('opens Create a member account in place from More', async () => {
    localStorage.setItem('accessToken', 't');
    session(['view_users', 'manage_users']);
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    const el = await mount();
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    skeleton.shadowRoot!.querySelector<HTMLAnchorElement>('.more a')!.click();
    await el.updateComplete;
    const modal = el.shadowRoot!.querySelector('member-create-dialog')!;
    await waitUntil(() => modal.shadowRoot?.activeElement?.matches('.title'));
    expect(location.search).to.contain('dialog=create');
    el.shadowRoot!.querySelector('member-create-dialog')!.dispatchEvent(
      new CustomEvent('member-create-close')
    );
    await el.updateComplete;
    expect(
      skeleton.shadowRoot!.activeElement?.matches('.more summary')
    ).to.equal(true);
    localStorage.removeItem('accessToken');
  });

  it('opens Invite several people from More and clears it on scope loss', async () => {
    localStorage.setItem('accessToken', 't');
    session(['view_users']);
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    let el = await mount();
    let skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    expect(
      [...skeleton.shadowRoot!.querySelectorAll('.more a')].map(
        (a) => a.textContent
      )
    ).to.not.include('Invite several people');
    el.remove();
    fetch.resetHistory();

    const cache = new ConsoleReadCache(scope);
    setConsoleSession({
      enabled: true,
      permissions: ['view_users', 'invite_users'],
      cache,
    });
    el = await mount();
    skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    [...skeleton.shadowRoot!.querySelectorAll<HTMLAnchorElement>('.more a')]
      .find((a) => a.textContent === 'Invite several people')!
      .click();
    await el.updateComplete;
    const several = el.shadowRoot!.querySelector('invite-several')!;
    expect(several.open).to.equal(true);
    const area = several.shadowRoot!.querySelector('textarea')!;
    const before = fetch.callCount;
    const typed = 'one+probe@example.com';
    area.value = typed;
    area.dispatchEvent(new Event('input'));
    await several.updateComplete;
    await el.updateComplete;
    // Typing sends nothing at all.
    expect(fetch.callCount).to.equal(before);
    cache.dispose();
    await el.updateComplete;
    await several.updateComplete;
    // Nothing about the typed address leaves the page, before or after
    // closing, in any part of any request and in any encoding.
    await expectNotSent(fetch, typed);
    // The dialog leaves with the scope and forgets the draft.
    expect(
      el.shadowRoot!.querySelector('invite-several')?.open ?? false
    ).to.equal(false);
    expect((several as unknown as { text: string }).text).to.equal('');
    localStorage.removeItem('accessToken');
  });

  it('sends nothing about a draft typed into Invite several people and cancelled', async () => {
    localStorage.setItem('accessToken', 't');
    session(['view_users', 'invite_users']);
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    const el = await mount();
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    [...skeleton.shadowRoot!.querySelectorAll<HTMLAnchorElement>('.more a')]
      .find((a) => a.textContent === 'Invite several people')!
      .click();
    await el.updateComplete;
    const several = el.shadowRoot!.querySelector('invite-several')!;
    await several.updateComplete;
    const before = fetch.callCount;
    const typed = 'two+probe@example.com';
    const area = several.shadowRoot!.querySelector('textarea')!;
    area.value = typed;
    area.dispatchEvent(new Event('input'));
    await several.updateComplete;
    expect(fetch.callCount).to.equal(before);
    const closed = oneEvent(several, 'invite-several-closed');
    [...several.shadowRoot!.querySelectorAll('sl-button')]
      .find((b) => b.textContent!.trim() === 'Cancel')!
      .click();
    await closed;
    await el.updateComplete;
    await expectNotSent(fetch, typed);
    expect((several as unknown as { text: string }).text).to.equal('');
    localStorage.removeItem('accessToken');
  });

  it('opens the accepted person when a cancel races acceptance', async () => {
    localStorage.setItem('accessToken', 't');
    session();
    const fetch = sinon.stub(window, 'fetch');
    fetch.callsFake(async (input, init) => {
      if (init?.method === 'POST')
        return new Response(
          JSON.stringify({
            detail: { code: 'invitation_not_pending', accepted_user_id: '9' },
          }),
          { status: 409 }
        );
      return new Response(JSON.stringify(page()));
    });
    const el = await mount();
    await waitUntil(() => listText(el).includes('Jane Doe'));
    const list = el.shadowRoot!.querySelector(
      'console-windowed-list'
    )!.shadowRoot!;
    list.querySelectorAll<HTMLButtonElement>('td.action button')[1]!.click();
    await (el.shadowRoot!.querySelector('console-windowed-list') as LitElement)
      .updateComplete;
    const resend = [...list.querySelectorAll('td.details button')].find(
      (i) => i.textContent!.trim() === 'Resend'
    ) as HTMLElement;
    resend.click();
    await waitUntil(() =>
      document
        .querySelector('sl-alert')
        ?.textContent?.includes('has already joined')
    );
    // The new console asks for the structured conflict; old callers do not.
    expect(
      fetch
        .getCalls()
        .some(
          (c) =>
            c.args[1]?.method === 'POST' &&
            String(c.args[0]).endsWith('/resend?conflict_detail=true')
        )
    ).to.equal(true);
    document.querySelectorAll('sl-alert').forEach((a) => a.remove());
    localStorage.removeItem('accessToken');
  });

  it('shows the empty state and Clear filters on a filter miss', async () => {
    localStorage.setItem('accessToken', 't');
    session();
    sinon
      .stub(window, 'fetch')
      .callsFake(
        async () =>
          new Response(JSON.stringify(page([], { members: 0, invitations: 0 })))
      );
    const el = await fixture<MembersView>(html`<members-view></members-view>`);
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes(
        'Invite someone to work under the account’s rules.'
      )
    );
    window.history.replaceState({}, '', '/console/people?q=nobody');
    const filtered = await fixture<MembersView>(
      html`<members-view></members-view>`
    );
    await waitUntil(() =>
      filtered.shadowRoot!.textContent!.includes(
        'No one matches these filters.'
      )
    );
    expect(
      filtered.shadowRoot!.querySelector('.empty a')!.textContent
    ).to.equal('Clear filters');
    localStorage.removeItem('accessToken');
  });

  it('keeps the invitations address as Members filtered to pending', async () => {
    localStorage.setItem('accessToken', 't');
    session();
    const urls: string[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      urls.push(String(input));
      return new Response(JSON.stringify(page([items[1]!])));
    });
    window.history.replaceState({}, '', '/console/people/invitations#row');
    const el = await mount();
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    expect(skeleton.shadowRoot!.querySelector('h1')!.textContent).to.equal(
      'Pending invitations'
    );
    expect(urls.some((u) => u.includes('state=pending'))).to.equal(true);
    expect(el.shadowRoot!.textContent).to.contain('Clear filters');
    localStorage.removeItem('accessToken');
  });

  it('uses the authorized page for inviter names without extra lookups', async () => {
    localStorage.setItem('accessToken', 'local');
    const id = '00000000-0000-4000-8000-000000000001';
    const rows = [
      { ...items[0], id, name: 'Inviter' },
      { ...items[1], invited_by: id },
    ];
    const get = sinon.stub(window, 'fetch');
    get.onFirstCall().resolves(Response.json({ ...page(), items: rows }));
    get
      .onSecondCall()
      .resolves(Response.json({ ...page(), items: rows.slice(1) }));
    const source = peopleSource({ q: '', state: '' });
    const { signal } = new AbortController();
    const first = await source.page(null, 50, signal);
    expect(first.items[1].inviterName).to.equal('Inviter');
    expect(first.items[1].invitedBy).to.equal(id);
    expect((await source.page('more', 50, signal)).items[0].inviterName).to.be
      .undefined;
    expect(projectPerson({ ...items[0], invited_by: id } as never).invitedBy).to
      .be.undefined;
    expect(
      projectPerson({ ...items[1], invited_by: 'None' } as never).invitedBy
    ).to.be.undefined;
    expect(get.callCount).to.equal(2);
    localStorage.removeItem('accessToken');
  });

  for (const mode of [
    'one',
    'several',
    'changed',
    'invite only',
    'revoked',
    'replacement',
    'missing person',
    'renewal',
  ]) {
    it(`validates the marked return without sending (${mode})`, async () => {
      invalidateApiCaches();
      localStorage.setItem(
        'accessToken',
        mode === 'renewal' ? memberToken(1, 'm', 'a') : 'local'
      );
      const several = mode === 'several' || mode === 'renewal';
      let renewal = mode === 'renewal';
      if (renewal) localStorage.setItem('refreshToken', 'inert');
      const permissions =
        mode === 'invite only'
          ? ['invite_users', 'view_teams']
          : mode === 'revoked'
            ? ['view_users']
            : ['invite_users', 'view_users', 'view_teams'];
      session(permissions);
      const get = sinon.stub(window, 'fetch').callsFake(async (input) => {
        const path = String(input);
        if (path.endsWith('/auth/refresh'))
          return Response.json({
            access_token: memberToken(2, 'm', 'a'),
            refresh_token: 'inert',
          });
        if (path.endsWith('/auth/users/me')) {
          if (renewal) {
            renewal = false;
            return new Response(null, { status: 401 });
          }
          return Response.json({
            id: 'm',
            person_id: mode === 'replacement' ? 'other' : 'p',
            account_id: 'a',
            permissions,
          });
        }
        if (path.includes('/features'))
          return Response.json({ features: { rbac: true } });
        if (path.includes('/roles'))
          return Response.json({
            roles: [{ id: 'exec', name: 'executor', is_system_role: true }],
          });
        if (path.includes('/teams'))
          return Response.json({ teams: [{ id: 'one', name: 'Support' }] });
        if (path.includes('/approval-workflows'))
          return Response.json([{ id: 'wf', name: 'Review' }]);
        if (path.includes('/tool-sets')) return Response.json([]);
        return Response.json(page());
      });
      history.replaceState(
        {},
        '',
        (mode === 'invite only'
          ? '/console/people/invitations'
          : '/console/people') + '?invite=resume'
      );
      sessionStorage.setItem(
        'invitationCheckout',
        JSON.stringify({
          id: 'm',
          account_id: 'a',
          person_id: mode === 'missing person' ? undefined : 'p',
          created: Date.now(),
          emails: 'first@example.com',
          roleIds: ['exec'],
          teamIds: ['one'],
          person: {
            role: 'approver',
            workflowId: 'wf',
            toolSet: mode === 'changed' ? 'missing' : 'none',
            remaining: several ? ['second@example.com'] : undefined,
          },
        })
      );
      try {
        const el = await fixture<MembersView>(
          html`<members-view></members-view>`
        );
        await waitUntil(() => !sessionStorage.getItem('invitationCheckout'));
        await el.updateComplete;
        const host = several
          ? el.shadowRoot!.querySelector('invite-several')!
          : el;
        const editor = host.shadowRoot!.querySelector('invite-person')!;
        if (
          mode === 'revoked' ||
          mode === 'replacement' ||
          mode === 'missing person'
        )
          expect(editor?.open ?? false).to.equal(false);
        else {
          await waitUntil(() => editor.open && editor['sets'] !== null);
          expect(editor['email']).to.equal('first@example.com');
          expect(editor['step']).to.equal(0);
          if (mode === 'changed') {
            expect(editor['fieldError']).to.include('choices changed');
            expect(editor['toolSet']).to.equal('');
            expect(editor['roleChosen']).to.equal(false);
          } else {
            expect(editor['teamIds']).to.deep.equal(['one']);
            expect(editor['workflowId']).to.equal('wf');
            expect(editor['toolSet']).to.equal('none');
          }
          if (several)
            expect(editor.remaining).to.deep.equal(['second@example.com']);
        }
        expect(location.search).to.equal('');
        expect(
          get
            .getCalls()
            .filter((c) => c.args[1]?.method === 'POST')
            .map((c) => String(c.args[0]))
        ).to.deep.equal(mode === 'renewal' ? ['/api/v1/auth/refresh'] : []);
        if (mode === 'invite only')
          expect(
            get.getCalls().some((c) => String(c.args[0]).includes('/people?'))
          ).to.equal(false);
      } finally {
        sessionStorage.removeItem('invitationCheckout');
        localStorage.removeItem('refreshToken');
        localStorage.removeItem('accessToken');
        invalidateApiCaches();
      }
    });
  }

  it('withdraws the directory and editor when renewal replaces the grant', async () => {
    localStorage.setItem('accessToken', 'local');
    session();
    const requests = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const path = String(input);
      if (path.endsWith('/auth/users/me'))
        return Response.json({
          id: 'm',
          person_id: 'p',
          account_id: 'a',
          permissions: [],
        });
      if (path.includes('/people?')) return Response.json(page());
      if (path.includes('/features'))
        return Response.json({ features: { rbac: false } });
      return Response.json([]);
    });
    history.replaceState({}, '', '/console/people?dialog=invite');
    const el = await mount();
    expect(el.shadowRoot!.querySelector('invite-person')!.open).to.equal(true);
    invalidateApiCaches('refresh');
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('You cannot invite')
    );
    expect(el.shadowRoot!.querySelector('console-windowed-list')).to.be.null;
    expect(el.shadowRoot!.querySelector('invite-person')).to.be.null;
    expect(requests.getCalls().some((c) => c.args[1]?.method === 'POST')).to.be
      .false;
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
  });

  it('opens Invite a person from ?dialog=invite', async () => {
    localStorage.setItem('accessToken', 't');
    session();
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    window.history.replaceState({}, '', '/console/people?dialog=invite');
    const el = await mount();
    expect(el.shadowRoot!.querySelector('invite-person')!.open).to.equal(true);
    localStorage.removeItem('accessToken');
  });

  it('focuses and clears an editable suggestion on a reused Invite route', async () => {
    session();
    localStorage.setItem('accessToken', 't');
    const requests = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      return new Response(
        JSON.stringify(
          url.includes('/features')
            ? { features: { rbac: true } }
            : url.endsWith('/roles')
              ? { roles: [], total: 0 }
              : url.includes('/tool-sets') || url.includes('approval-workflows')
                ? []
                : page()
        )
      );
    });
    history.replaceState({}, '', '/console/people?dialog=invite');
    const view = await mount();
    const invite = view.shadowRoot!.querySelector('invite-person')!;
    const root = invite.shadowRoot!;
    const field = () =>
      root.querySelector<HTMLInputElement>('input[type=email]')!;
    for (const email of ['First@example.com', 'next@example.com']) {
      const request = new AbortController();
      await view.openConsoleForm({
        id: 'person.invite',
        email,
        signal: request.signal,
      });
      await waitUntil(
        () =>
          root
            .querySelector('sl-dialog')!
            .shadowRoot!.activeElement?.getAttribute('part') === 'title'
      );
      expect(field().value).to.equal(email);
      expect(root.querySelector('input[name=role]:checked')).to.equal(null);
      field().value = 'edited@example.com';
      field().dispatchEvent(new Event('input'));
      root.querySelector<HTMLElement>('sl-button[variant=primary]')!.click();
      await invite.updateComplete;
      expect(root.textContent).to.contain('Choose a role.');
      expect(location.href).not.to.contain('example.com');
      request.abort();
      await view.updateComplete;
      await invite.updateComplete;
      expect(invite.open).to.be.false;
      expect(field().value).to.equal('');
    }
    expect(requests.getCalls().some((call) => call.args[1]?.method === 'POST'))
      .to.be.false;
    localStorage.removeItem('accessToken');
  });

  it('does not open a dialog from the URL or Find without invite access', async () => {
    session(['view_users']);
    localStorage.setItem('accessToken', 't');
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    history.replaceState({}, '', '/console/people?dialog=invite');
    const view = await mount();
    await view.openConsoleForm({
      id: 'person.invite',
      signal: new AbortController().signal,
    });
    expect(view.shadowRoot!.querySelector('invite-person')!.open).to.be.false;
    localStorage.removeItem('accessToken');
  });

  it('lets an invite-only role invite without listing anyone', async () => {
    session(['invite_users']);
    localStorage.setItem('accessToken', 't');
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify({})));
    history.replaceState({}, '', '/console/people/invitations?dialog=invite');
    const el = await fixture<MembersView>(html`<members-view></members-view>`);
    await waitUntil(() => el.shadowRoot!.querySelector('invite-person')?.open);
    expect(el.shadowRoot!.textContent).to.contain('You can invite people here');
    expect(el.shadowRoot!.querySelector('console-windowed-list')).to.equal(
      null
    );
    const urls = fetch.getCalls().map((c) => String(c.args[0]));
    expect(urls.some((u) => /\/people(\?|$)|\/invitations\?/.test(u))).to.be
      .false;
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    expect(skeleton.shape.action?.label).to.equal('Invite a person');
    expect(skeleton.shape.more).to.be.undefined;
    // No tabs to pages this role cannot open.
    expect(skeleton.shape.tabs).to.be.undefined;
    localStorage.removeItem('accessToken');
  });

  it('shows when each invitation was sent, accepted or expires', async () => {
    session();
    localStorage.setItem('accessToken', 't');
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    window.history.replaceState({}, '', '/console/people');
    const el = await mount();
    await waitUntil(() => listText(el).includes('Accepted'));
    const text = listText(el);
    // A future expiry reads forward, never "just now".
    expect(text).to.match(/Sent [^·]+· Expires in \d/);
    expect(text).to.match(/Sent [^·]+· Accepted/);
    const times = el
      .shadowRoot!.querySelector('console-windowed-list')!
      .shadowRoot!.querySelectorAll('time[datetime="2026-12-14T00:00:00Z"]');
    expect(times.length).to.be.greaterThan(0);
    localStorage.removeItem('accessToken');
  });

  it('says what a viewer without access can do', async () => {
    session(['view_flows']);
    const el = await fixture<MembersView>(html`<members-view></members-view>`);
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('You cannot invite a person here.')
    );
    expect(el.shadowRoot!.querySelector('console-windowed-list')).to.equal(
      null
    );
  });

  it('keeps 44 px targets on a phone', async () => {
    await setViewport({ width: 390, height: 844 });
    localStorage.setItem('accessToken', 't');
    session();
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(page())));
    const el = await mount();
    const search = el.shadowRoot!.querySelector<HTMLInputElement>(
      'sl-input[type="search"]'
    )!;
    expect(search.getBoundingClientRect().height).to.be.at.least(44);
    localStorage.removeItem('accessToken');
  });

  it('opens the full controls and restores the combined directory on Back', async () => {
    sinon.stub(window, 'fetch').callsFake(async () => new Response('{}'));
    setNewConsoleForTest(true);
    try {
      for (const tag of [
        'user-management-view',
        'invitation-management-view',
      ]) {
        history.replaceState({}, '', '/console/people');
        const host = await fixture<LitElement & { onAfterEnter(): void }>(
          `<${tag}></${tag}>`
        );
        history.replaceState({}, '', '/console/people?classic=1');
        host.onAfterEnter();
        await host.updateComplete;
        expect(host.shadowRoot!.querySelector('members-view')).to.equal(null);
        history.replaceState({}, '', '/console/people?dialog=invite');
        host.onAfterEnter();
        await host.updateComplete;
        expect(host.shadowRoot!.querySelector('members-view')).to.exist;
        host.remove();
      }
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('replaces the old lists only in the new console', async () => {
    sinon.stub(window, 'fetch').callsFake(async () => new Response('{}'));
    for (const tag of ['user-management-view', 'invitation-management-view']) {
      setNewConsoleForTest(true);
      const on = await fixture<HTMLElement>(`<${tag}></${tag}>`);
      expect(on.shadowRoot!.querySelector('members-view'), tag).to.not.equal(
        null
      );
      on.remove();
      setNewConsoleForTest(false);
      const off = await fixture<HTMLElement>(`<${tag}></${tag}>`);
      expect(off.shadowRoot!.querySelector('members-view'), tag).to.equal(null);
      off.remove();
    }
    resetConsolePreferencesForTest();
  });
});
