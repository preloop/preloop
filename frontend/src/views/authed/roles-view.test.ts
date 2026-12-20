import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { pageTitle } from '../../utils/page-title';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { RolesView, permissionSentence, rolesInOrder } from './roles-view';
import './roles-view';

function session(permissions: string[]) {
  setConsoleSession({
    enabled: true,
    permissions,
    cache: new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'm',
      account: 'a',
      scope: 'account',
      accessRevision: '1',
    }),
  });
}

function stub(rbac: boolean) {
  sinon.stub(window, 'fetch').callsFake(async (input) => {
    const url = String(input);
    if (url.includes('/features'))
      return new Response(JSON.stringify({ features: { rbac } }));
    return new Response(
      JSON.stringify({
        roles: [
          {
            id: '1',
            name: 'owner',
            description: null,
            is_system_role: true,
            permissions: [],
          },
          {
            id: '2',
            name: 'admin',
            description: null,
            is_system_role: true,
            permissions: [],
          },
          {
            id: '3',
            name: 'executor',
            description: null,
            is_system_role: true,
            permissions: [],
          },
          {
            id: '4',
            name: 'tracker_manager',
            description: null,
            is_system_role: true,
            permissions: ['view_trackers', 'edit_trackers'],
          },
        ],
        total: 4,
      })
    );
  });
}

function text(el: RolesView): string {
  const list = el.shadowRoot!.querySelector('console-windowed-list');
  return (
    (el.shadowRoot!.textContent ?? '') + (list?.shadowRoot?.textContent ?? '')
  ).replace(/\s+/g, ' ');
}

describe('roles-view', () => {
  afterEach(() => {
    history.replaceState({}, '', '/');
    sinon.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
  });

  for (const origin of ['missing', 'false']) {
    it(`checks exact catalogue IDs for same-name roles with a ${origin} origin flag`, async () => {
      localStorage.setItem('accessToken', 'local');
      session(['view_users']);
      const system = '00000000-0000-4000-8000-000000000001';
      const custom = '00000000-0000-4000-8000-000000000002';
      const roles = [custom, system].map((id) => ({
        id,
        name: 'owner',
        description:
          'Read the project list and check the status of each scheduled review.',
        ...(origin === 'missing' ? {} : { is_system_role: false }),
        permissions: ['view_projects'],
      }));
      sinon.stub(window, 'fetch').callsFake(async (input) => {
        const url = new URL(String(input), location.origin);
        if (url.pathname.endsWith('/features'))
          return Response.json({ features: { rbac: true } });
        if (url.pathname.endsWith('/roles'))
          return Response.json({ roles, total: 2 });
        expect(url.searchParams.getAll('role_origin')).to.have.members([
          system,
          custom,
        ]);
        return Response.json({
          role_origins: { [system]: true, [custom]: false },
        });
      });
      const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
      await waitUntil(() => text(el).includes('Built in'));
      const list = el.shadowRoot!.querySelector(
        'console-windowed-list'
      )!.shadowRoot!;
      const rows = [...list.querySelectorAll('tr[data-id]')];
      expect(rows[0]!.getAttribute('data-id')).to.equal(system);
      expect(rows[0]!.textContent).to.contain('Admin');
      expect(rows[1]!.textContent).to.contain('Custom');
      expect(rows[1]!.textContent).not.to.contain('Admin');
      rows[1]!.querySelector('a')!.click();
      await waitUntil(() => rows[1]!.querySelector('.details'));
      expect(rows[1]!.querySelector('.details')!.textContent).to.contain(
        'View projects'
      );
      const fact = rows[0]!.querySelector<HTMLElement>('.fact:nth-child(3)')!;
      expect(fact.scrollWidth).to.be.at.most(fact.clientWidth + 1);
      expect(
        el.shadowRoot!.querySelector('#labels')?.parentElement?.textContent
      ).not.to.contain('Approver');
      expect(
        el
          .shadowRoot!.querySelector('console-route-skeleton')!
          .shadowRoot!.querySelector('.primary')
      ).to.equal(null);
    });
  }
  it('explains only visible custom roles and distinguishes unavailable permissions', async () => {
    history.replaceState({}, '', '/console/people/roles?dialog=assign');
    localStorage.setItem('accessToken', 'local');
    session(['view_users']);
    sinon.stub(window, 'fetch').callsFake(async (input) =>
      String(input).includes('/features')
        ? Response.json({ features: { rbac: true } })
        : Response.json({
            roles: [
              {
                id: 'custom',
                name: 'admin',
                is_system_role: false,
                permissions: ['view_tools'],
              },
              { id: 'unknown', name: 'executor' },
            ],
            total: 2,
          })
    );
    const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
    await waitUntil(() => text(el).includes('Custom'));
    expect(text(el)).to.contain('Can view tools.');
    expect(text(el)).to.contain('Permissions unavailable');
    expect(text(el)).to.contain('Unknown');
    expect(text(el)).not.to.contain('Grants no permissions');
    expect(text(el)).not.to.contain('Member (Executor)');
    expect(text(el)).not.to.contain('What the labels mean');
    expect(el.shadowRoot!.querySelector('role-assign-dialog')).to.equal(null);
  });

  it('keeps an unknown total blank and checks a stale custom description against grants', async () => {
    localStorage.setItem('accessToken', 'local');
    session(['view_users']);
    sinon.stub(window, 'fetch').callsFake(async (input) =>
      String(input).includes('/features')
        ? Response.json({ features: { rbac: true } })
        : Response.json({
            roles: [
              {
                id: 'custom',
                name: 'owner',
                description: 'Read the project directory.',
                is_system_role: false,
                permissions: [],
              },
            ],
          })
    );
    const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
    await waitUntil(() => text(el).includes('Grants no permissions.'));
    expect(el.shadowRoot!.querySelector('console-route-skeleton')!.count).to.be
      .undefined;
    expect(text(el)).not.to.contain('Read the project directory.');
    const list = el.shadowRoot!.querySelector(
      'console-windowed-list'
    )!.shadowRoot!;
    list.querySelector('button')!.click();
    await waitUntil(() => text(el).includes('Read the project directory.'));
  });

  it('discards a delayed role catalogue on access loss', async () => {
    localStorage.setItem('accessToken', 'local');
    session(['view_users', 'assign_roles']);
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async (input) =>
        String(input).includes('/features')
          ? Response.json({ features: { rbac: true } })
          : pending
      );
    const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
    await waitUntil(() => fetch.calledWithMatch(sinon.match(/roles$/)));
    setConsoleSession(null);
    finish(
      Response.json({
        roles: [{ id: 'one', name: 'private_role', permissions: [] }],
        total: 1,
      })
    );
    await waitUntil(() => text(el).includes('You cannot assign roles here.'));
    expect(el.shadowRoot!.querySelector('console-windowed-list')).to.equal(
      null
    );
    expect(el.shadowRoot!.querySelector('role-assign-dialog')).to.equal(null);
  });
  it('lists every role of the account and explains the labels', async () => {
    localStorage.setItem('accessToken', 't');
    session(['view_users', 'assign_roles']);
    stub(true);
    const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
    await waitUntil(() => text(el).includes('Tracker manager'));
    const all = text(el);
    // Every stored role is a row, with the label it stands for.
    for (const name of [
      'Owner',
      'Admin',
      'Member (Executor)',
      'Tracker manager',
    ])
      expect(all).to.contain(name);
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    expect(skeleton.count).to.deep.equal({ matched: 4, total: 4 });
    expect(all).to.contain(
      'Manages people and rules. Billing depends on owner rights.'
    );
    expect(all).to.contain('Cannot change rules.');
    expect(all).to.contain('Member and Approver share the Executor role.');
    expect(all).to.contain(
      'A Member who also decides on held calls routed to them.'
    );
    expect(all).to.contain('named workflow');
    expect(document.title).to.equal(pageTitle('Roles'));
    const primary =
      skeleton.shadowRoot!.querySelector<HTMLAnchorElement>('.primary')!;
    expect(primary.textContent).to.equal('Assign role');
    expect(primary.getAttribute('href')).to.not.contain('classic');
  });

  it('assigns a role in a dialog on the page', async () => {
    localStorage.setItem('accessToken', 't');
    session(['view_users', 'assign_roles']);
    stub(true);
    const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
    await waitUntil(() => text(el).includes('Tracker manager'));
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    skeleton.shadowRoot!.querySelector<HTMLAnchorElement>('.primary')!.click();
    await el.updateComplete;
    const modal = el.shadowRoot!.querySelector('role-assign-dialog')!;
    await waitUntil(() => modal.shadowRoot?.activeElement?.matches('.title'));
    expect(location.pathname).to.not.equal('/console/people');
    expect(location.search).to.contain('dialog=assign');
    el.shadowRoot!.querySelector('role-assign-dialog')!.dispatchEvent(
      new CustomEvent('role-assign-close')
    );
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('role-assign-dialog')).to.equal(null);
    expect(location.search).to.not.contain('dialog');
  });

  it('never promises limited roles without role controls', async () => {
    localStorage.setItem('accessToken', 't');
    session(['view_users']);
    stub(false);
    const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
    await waitUntil(() =>
      text(el).includes('This account has no role controls')
    );
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    // No assign_roles, no primary.
    expect(skeleton.shadowRoot!.querySelector('.primary')).to.equal(null);
  });

  it('does not read role controls outside the personal opt-in', async () => {
    const fetch = sinon.stub(window, 'fetch');
    setConsoleSession({
      enabled: false,
      permissions: ['view_users', 'assign_roles'],
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'm',
        account: 'a',
        scope: 'account',
        accessRevision: '1',
      }),
    });
    const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
    await waitUntil(() =>
      el.shadowRoot!.querySelector('a[href="/console/settings/users"]')
    );
    expect(fetch.called).to.be.false;
  });

  it('explains when the viewer cannot see roles', async () => {
    session(['view_flows']);
    const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
    await waitUntil(() => text(el).includes('You cannot assign roles here.'));
  });

  it('puts the owner first, then the recommended roles', () => {
    const role = (name: string, system = true) => ({
      id: name,
      name,
      description: null,
      is_system_role: system,
      permissions: [],
    });
    expect(
      rolesInOrder([
        role('tracker_manager'),
        role('auditor', false),
        role('executor'),
        role('owner'),
        role('admin'),
      ]).map((r) => r.name)
    ).to.deep.equal([
      'owner',
      'admin',
      'executor',
      'auditor',
      'tracker_manager',
    ]);
  });

  it('describes a custom role from its permissions', () => {
    expect(
      permissionSentence({
        id: 'x',
        name: 'x',
        description: null,
        is_system_role: false,
        permissions: ['view_tools', 'edit_tools', 'run_flows'],
      })
    ).to.equal('Can change 1 kind of item, can view 1, 1 other permission.');
  });
});
