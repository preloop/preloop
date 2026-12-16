import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { RolesView, permissionSentence } from './roles-view';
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
    sinon.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
  });

  it('states each label’s meaning and lists other roles separately', async () => {
    localStorage.setItem('accessToken', 't');
    session(['view_users', 'assign_roles']);
    stub(true);
    const el = await fixture<RolesView>(html`<roles-view></roles-view>`);
    await waitUntil(() => text(el).includes('tracker_manager'));
    const all = text(el);
    expect(all).to.contain(
      'Manages people and rules. Billing depends on owner rights.'
    );
    expect(all).to.contain('Cannot change rules.');
    expect(all).to.contain(
      'A Member who also decides on held calls routed to them.'
    );
    expect(all).to.contain('Named workflow');
    // The labelled roles are not repeated as custom ones.
    const custom = el.shadowRoot!.querySelector('.card')!.textContent!;
    expect(custom).to.contain('tracker_manager');
    expect(custom).to.not.contain('executor');
    const skeleton = el.shadowRoot!.querySelector('console-route-skeleton')!;
    expect(
      skeleton.shadowRoot!.querySelector('.primary')!.textContent
    ).to.equal('Assign role');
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
