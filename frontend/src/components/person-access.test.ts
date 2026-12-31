import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { pageTitle } from '../utils/page-title';
import { invalidateApiCaches } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import './person-access';
import './team-access-dialog';
import '../views/authed/access-directory';

const json = (value: unknown, status = 200): Response =>
  new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

function member(active = true) {
  return {
    id: 'm',
    name: 'Jane Doe',
    active,
    self: false,
    can_manage: true,
    teams: [],
    roles: ['executor'],
    inherited: [],
    limits: [],
    servers: [],
  };
}

function stub(person: Record<string, unknown> = member()) {
  const calls: string[] = [];
  sinon.stub(window, 'fetch').callsFake(async (input, init) => {
    const url = String(input);
    calls.push(`${init?.method || 'GET'} ${url.replace(/^.*\/api\/v1/, '')}`);
    if (url.includes('count=true')) return json({ total: 0, matched: 0 });
    if (url.includes('/activity'))
      return json({ first: null, items: [], next_cursor: null });
    if (url.includes('/features')) return json({ features: { rbac: true } });
    if (url.includes('/person-access/')) return json(person);
    if (url.endsWith('/roles') && url.includes('/users/')) return json([]);
    if (url.endsWith('/roles')) return json({ roles: [], total: 0 });
    return json({});
  });
  return calls;
}

/** The page after its two activity reads settled. */
async function withCalls(items: unknown[]): Promise<Element> {
  const calls = stub();
  (window.fetch as sinon.SinonStub).callsFake(async (input) => {
    const url = String(input);
    calls.push(url);
    if (url.includes('count=true'))
      return json({ total: items.length, matched: items.length });
    if (url.includes('/activity'))
      return json({ first: items[0] ?? null, items, next_cursor: null });
    return json(member());
  });
  const page = await fixture(
    html`<person-access memberId="m"></person-access>`
  );
  await waitUntil(() =>
    page.shadowRoot!.querySelector('.facts, console-windowed-list')
  );
  return page;
}

async function roleCard(summary: Record<string, unknown>): Promise<Element> {
  stub({ ...member(), can_manage: false, ...summary });
  const page = await fixture(
    html`<person-access memberId="m"></person-access>`
  );
  await waitUntil(() => page.shadowRoot!.querySelector('.facts'));
  return page.shadowRoot!.querySelector('.facts > div')!;
}

function more(page: Element): HTMLAnchorElement[] {
  return [
    ...page
      .shadowRoot!.querySelector('console-route-skeleton')!
      .shadowRoot!.querySelectorAll<HTMLAnchorElement>('.more a'),
  ];
}

describe('person-access role and membership work', () => {
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    setConsoleSession({
      enabled: true,
      permissions: [
        'view_users',
        'assign_roles',
        'manage_users',
        'manage_account',
      ],
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        scope: 'account',
        accessRevision: '1',
      }),
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
    history.replaceState({}, '', '/');
  });

  function reader(permissions: string[]): void {
    setConsoleSession({
      enabled: true,
      permissions,
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'self',
        account: 'a',
        scope: 'account',
        accessRevision: '2',
      }),
    });
  }

  it('keeps the existing self view for a directory reader', async () => {
    reader(['view_users']);
    const calls = stub({
      ...member(),
      id: 'self',
      self: true,
      can_manage: false,
    });
    const page = await fixture(
      html`<person-access memberId="self"></person-access>`
    );
    await waitUntil(() => page.shadowRoot!.querySelector('.facts'));
    expect(calls).to.include('GET /person-access/self');
    expect(calls).not.to.include('GET /users/self');
  });

  for (const allowed of [false, true]) {
    it(
      allowed
        ? 'rejects a coworker reply for a different account'
        : 'skips coworker reads without view_users',
      async () => {
        reader(allowed ? ['view_users'] : ['view_teams']);
        const fetch = sinon
          .stub(window, 'fetch')
          .callsFake(async () =>
            json({ id: 'm', account_id: 'other', email: 'other@example.com' })
          );
        const page = await fixture(
          html`<person-access memberId="m"></person-access>`
        );
        await waitUntil(() => page.shadowRoot!.querySelector('[role=alert]'));
        expect(fetch.callCount).to.equal(allowed ? 1 : 0);
        expect(page.shadowRoot!.textContent).not.to.include(
          'other@example.com'
        );
      }
    );
  }

  it('opens a coworker without reading access, activity or devices', async () => {
    reader(['view_users', 'view_teams']);
    history.replaceState({}, '', '/console/people/m?tab=devices&preview=1');
    const fetch = sinon.stub(window, 'fetch').callsFake(async () =>
      json({
        id: 'm',
        account_id: 'a',
        display_name: 'Member 01',
        is_active: true,
        email: 'member@example.com',
        last_login: 'private',
      })
    );
    const related = sinon.spy();
    const page = await fixture(
      html`<person-access
        memberId="m"
        @related-request=${related}
      ></person-access>`
    );
    await waitUntil(() => fetch.called);
    expect(
      fetch.getCalls().map((call) => String(call.args[0]).split('/v1').pop())
    ).to.eql(['/users/m']);
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes('member@example.com')
    );
    expect(related.called).to.be.false;
    expect(page.shadowRoot!.textContent).not.to.contain('private');
    expect(
      page.shadowRoot!.querySelector('console-route-skeleton')!.shadowRoot!
        .textContent
    ).to.contain('Member 01');
    expect(more(page)).to.be.empty;
  });

  it('keeps direct and inherited roles separate, including duplicate names', async () => {
    const card = await roleCard({
      roles: ['viewer'],
      inherited: ['viewer', 'viewer', 'analyst'],
      teams: [
        { id: 'ops', name: 'Operations' },
        { id: 'support', name: 'Support' },
        { id: 'triage', name: 'Triage' },
      ],
      inherited_role_sources: [
        { name: 'analyst', team_ids: [] },
        { name: 'viewer', team_ids: ['support', 'triage'] },
        { name: 'viewer', team_ids: ['ops'] },
      ],
    });
    const rows = [...card.querySelectorAll('p')].map((row) =>
      row.innerText.replace(/\s+/g, ' ').trim()
    );
    expect(rows).to.have.members([
      'Viewer Direct',
      'Analyst Inherited',
      'Viewer From team Support From team Triage',
      'Viewer From team Operations',
    ]);
    expect(card.querySelectorAll('a')).to.have.length(3);
  });

  it('withholds unavailable sources even with another visible team', async () => {
    const card = await roleCard({
      roles: [],
      inherited: ['viewer', 'editor'],
      teams: [{ id: 'ops', name: 'Operations' }],
      inherited_role_sources: [
        { name: 'viewer', team_ids: ['missing'] },
        { name: 'editor' },
      ],
    });
    expect(card.textContent).to.include('No direct role');
    expect(card.textContent).to.include('Editor');
    expect(card.textContent).to.include('Inherited');
    expect(card.textContent).not.to.include('From team');
  });

  it('keeps older payloads generic without guessing from a single team', async () => {
    const card = await roleCard({
      inherited: ['viewer'],
      teams: [{ id: 'ops', name: 'Operations' }],
    });
    expect(card.textContent).to.include('Approval duty');
    expect(card.textContent).to.include('Executor');
    expect(card.textContent).to.include('Viewer');
    expect(card.textContent).to.include('Inherited');
    expect(card.textContent).not.to.include('From team');
  });

  it('does not present the account default as an assignment', async () => {
    const card = await roleCard({ roles: ['Account default'] });
    expect(card.textContent).to.include('Account default');
    expect(card.textContent).not.to.include('Direct');
  });

  it('labels direct-only assignments independently of their names', async () => {
    const card = await roleCard({
      roles: ['account_default'],
      inherited_role_sources: [],
    });
    expect(card.textContent).to.include('Account default');
    expect(card.textContent).to.include('Direct');
  });

  it('changes the role in place and never opens the old page', async () => {
    stub();
    history.replaceState({}, '', '/console/people/m');
    const page = await fixture(
      html`<person-access memberId="m"></person-access>`
    );
    await waitUntil(() => page.shadowRoot!.querySelector('.facts'));
    const links = more(page);
    for (const a of links) expect(a.href).to.not.contain('classic');
    expect(links.map((a) => a.textContent)).to.not.include('Member details');
    expect(document.title).to.equal(pageTitle('Jane Doe'));
    links.find((a) => a.textContent === 'Change role')!.click();
    await waitUntil(() => page.shadowRoot!.querySelector('role-assign-dialog'));
    expect(location.pathname).to.equal('/console/people/m');
  });

  it('has its actions line before the person arrives', async () => {
    stub();
    const reply = window.fetch as sinon.SinonStub;
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    reply
      .withArgs(sinon.match(/\/person-access\//))
      .callsFake(() => held.then(() => json(member())));
    const page = await fixture(
      html`<person-access memberId="m"></person-access>`
    );
    const height = () =>
      page
        .shadowRoot!.querySelector('console-route-skeleton')!
        .shadowRoot!.querySelector<HTMLElement>('.page-top')!.offsetHeight;
    await waitUntil(() => more(page).length);
    expect(more(page).map((link) => link.textContent)).to.deep.equal([
      'Teams',
      'Roles',
      'Agent connections',
      'All rules',
    ]);
    const before = height();
    release();
    await waitUntil(() => page.shadowRoot!.querySelector('.facts'));
    expect(height()).to.equal(before);
  });

  it('names the member by email, username and member since', async () => {
    stub({
      ...member(),
      email: 'jane@example.com',
      username: 'jane',
      member_since: '2026-03-01T00:00:00Z',
    });
    history.replaceState({}, '', '/console/people/m');
    const page = await fixture(
      html`<person-access memberId="m"></person-access>`
    );
    await waitUntil(() => page.shadowRoot!.querySelector('.identity'));
    const line = page.shadowRoot!.querySelector('.identity')!;
    expect(line.textContent).to.contain('jane@example.com');
    expect(line.textContent).to.contain('@jane');
    expect(line.textContent).to.contain('Member since');
    expect(line.querySelector('time')!.getAttribute('datetime')).to.equal(
      '2026-03-01T00:00:00Z'
    );
  });

  it('omits identity facts the server withholds', async () => {
    stub();
    history.replaceState({}, '', '/console/people/m');
    const page = await fixture(
      html`<person-access memberId="m"></person-access>`
    );
    await waitUntil(() => page.shadowRoot!.querySelector('.facts'));
    expect(page.shadowRoot!.querySelector('.identity')).to.equal(null);
  });

  it('opens the role dialog from a link that names the action', async () => {
    stub();
    history.replaceState({}, '', '/console/people/m?action=role');
    const page = await fixture(
      html`<person-access memberId="m"></person-access>`
    );
    await waitUntil(() => page.shadowRoot!.querySelector('role-assign-dialog'));
    page
      .shadowRoot!.querySelector('role-assign-dialog')!
      .dispatchEvent(new CustomEvent('role-assign-close'));
    await waitUntil(
      () => !page.shadowRoot!.querySelector('role-assign-dialog')
    );
    expect(location.search).to.equal('');
  });

  it('offers Reactivate for an inactive member and confirms first', async () => {
    const calls = stub(member(false));
    history.replaceState({}, '', '/console/people/m');
    const page = await fixture(
      html`<person-access memberId="m"></person-access>`
    );
    await waitUntil(() => page.shadowRoot!.querySelector('.facts'));
    const labels = more(page).map((a) => a.textContent);
    expect(labels).to.include('Reactivate membership');
    expect(labels).to.not.include('Deactivate');
    more(page)
      .find((a) => a.textContent === 'Reactivate membership')!
      .click();
    await waitUntil(() =>
      document.querySelector('confirm-dialog, sl-dialog[open]')
    );
    // Nothing is written before the confirmation.
    expect(calls.some((c) => c.startsWith('PATCH'))).to.equal(false);
  });

  it('lists a call of a signed-in app, which has no session', async () => {
    const page = await withCalls([
      {
        id: 'audit-1',
        runtime_session_id: null,
        tool_name: 'refund',
        server_name: 'Shop',
        status: 'declined',
        timestamp: new Date().toISOString(),
      },
      {
        id: 'audit-2',
        runtime_session_id: null,
        tool_name: 'lookup',
        server_name: 'Shop',
        status: 'failure',
        timestamp: new Date().toISOString(),
      },
    ]);
    const words = (root: ParentNode): string =>
      root.textContent +
      [...root.querySelectorAll('*')]
        .map((node) => (node.shadowRoot ? words(node.shadowRoot) : ''))
        .join('');
    await waitUntil(() => words(page.shadowRoot!).includes('Failed'));
    expect(words(page.shadowRoot!)).to.contain('Refused');
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes('Signed-in app')
    );
    const first =
      page.shadowRoot!.querySelector<HTMLAnchorElement>('.first a')!;
    expect(first.textContent).to.equal('refund · Shop');
    expect(first.getAttribute('href')).not.to.contain('sessionId');
  });

  it('never says that a member still has to sign in', async () => {
    const page = await withCalls([]);
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes('No calls recorded with')
    );
    expect(page.shadowRoot!.textContent).not.to.contain('after they sign in');
  });
});

describe('team-access-dialog roles', () => {
  afterEach(() => {
    history.replaceState({}, '', '/');
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
  });

  it('lets a teams-only reader inspect the team without member or management links', async () => {
    localStorage.setItem('accessToken', 'local');
    history.replaceState({}, '', '/console/people/teams?team=t');
    setConsoleSession({
      enabled: true,
      permissions: ['view_teams'],
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'm',
        account: 'a',
        scope: 'account',
        accessRevision: '1',
      }),
    });
    const fetch = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.includes('/teams/t/review'))
        return json({
          name: 'Engineering',
          controls: false,
          roles: [],
          members: [{ id: 'one', name: 'Member 01', remaining: [], roles: [] }],
        });
      return json({
        can_manage: false,
        items: [],
        next_cursor: null,
        total: 0,
        matched: 0,
      });
    });
    const page = await fixture(
      html`<access-directory teams></access-directory>`
    );
    const root = page.shadowRoot!;
    await waitUntil(() =>
      root
        .querySelector('team-access-dialog')
        ?.shadowRoot?.textContent?.includes('Member 01')
    );
    const shell = root.querySelector('console-route-skeleton')!.shadowRoot!;
    expect(
      [...shell.querySelectorAll('nav a')].map((a) => a.textContent)
    ).to.eql(['Teams']);
    expect(shell.querySelector('.primary, .more a')).to.be.null;
    expect(
      root.querySelector('team-access-dialog')!.shadowRoot!.querySelector('a')
    ).to.be.null;
    const paths = fetch
      .getCalls()
      .map((call) => new URL(String(call.args[0]), location.origin).pathname)
      .filter((path) => path.includes('/api/'));
    expect([...new Set(paths)].sort()).to.eql([
      '/api/v1/team-directory',
      '/api/v1/teams/t/review',
    ]);
  });

  it('asks the page to open the role dialog instead of the old page', async () => {
    localStorage.setItem('accessToken', 'test-only');
    setConsoleSession({
      enabled: true,
      permissions: ['manage_teams'],
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        scope: 'account',
        accessRevision: '1',
      }),
    });
    sinon.stub(window, 'fetch').callsFake(async () =>
      json({
        name: 'Support',
        roles: ['viewer'],
        controls: true,
        revision: 'r',
        members: [],
      })
    );
    const el = await fixture(
      html`<team-access-dialog teamId="t"></team-access-dialog>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() =>
      [...root.querySelectorAll('sl-button')].find(
        (b) => b.textContent!.trim() === 'Manage roles'
      )
    );
    expect(root.querySelector('a[href*="classic"]')).to.equal(null);
    const opened = new Promise<CustomEvent>((resolve) =>
      el.addEventListener('team-roles', (e) => resolve(e as CustomEvent), {
        once: true,
      })
    );
    [...root.querySelectorAll<HTMLElement>('sl-button')]
      .find((b) => b.textContent!.trim() === 'Manage roles')!
      .click();
    expect((await opened).detail).to.deep.equal({
      kind: 'team',
      id: 't',
      name: 'Support',
    });
  });
});
