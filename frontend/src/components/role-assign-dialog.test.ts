import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { invalidateApiCaches } from '../api';
import {
  RoleAssignDialog,
  changeSentence,
  roleChange,
} from './role-assign-dialog';
import './role-assign-dialog';
import type { Role } from '../types';

const roles: Role[] = [
  {
    id: 'r1',
    name: 'admin',
    description: null,
    is_system_role: true,
    permissions: ['manage_users'],
  },
  {
    id: 'r2',
    name: 'executor',
    description: null,
    is_system_role: true,
    permissions: ['execute_tools'],
  },
  {
    id: 'r3',
    name: 'viewer',
    description: null,
    is_system_role: true,
    permissions: ['view_tools'],
  },
  {
    id: 'r4',
    name: 'tracker_manager',
    description: null,
    is_system_role: true,
    permissions: [],
  },
  {
    id: 'r5',
    name: 'auditor',
    description: null,
    is_system_role: false,
    permissions: [],
  },
];

function session(permissions: string[]): void {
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

function server(rbac = true) {
  const calls: string[] = [];
  sinon.stub(window, 'fetch').callsFake(async (input, init) => {
    const url = String(input instanceof Request ? input.url : input);
    const method = init?.method ?? 'GET';
    calls.push(`${method} ${url.replace(/^.*\/api\/v1/, '')}`);
    if (url.includes('/features'))
      return new Response(JSON.stringify({ features: { rbac } }));
    if (
      url.endsWith('/roles') &&
      method === 'GET' &&
      /(users|teams)\//.test(url)
    )
      return new Response(JSON.stringify([roles[1]]));
    if (url.endsWith('/roles'))
      return new Response(JSON.stringify({ roles, total: roles.length }));
    return new Response('{}');
  });
  return calls;
}

function text(el: RoleAssignDialog): string {
  return (el.shadowRoot!.textContent ?? '').replace(/\s+/g, ' ');
}

function box(el: RoleAssignDialog, title: string): HTMLInputElement {
  return [
    ...el.shadowRoot!.querySelectorAll<HTMLInputElement>('sl-checkbox'),
  ].find((b) => b.textContent!.includes(title))!;
}

function button(el: RoleAssignDialog, label: string): HTMLElement {
  return [...el.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')].find(
    (b) => b.textContent!.trim() === label
  )!;
}

describe('role-assign-dialog', () => {
  beforeEach(() => {
    localStorage.setItem('accessToken', 't');
    invalidateApiCaches();
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
  });

  it('distinguishes same-name roles in the choices and save preview', async () => {
    session(['assign_roles']);
    const custom = {
      ...roles[0],
      id: 'custom',
      is_system_role: false,
      permissions: [],
    };
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.endsWith('/features'))
        return Response.json({ features: { rbac: true } });
      if (url.includes('/users/')) return Response.json([roles[0]]);
      return Response.json({ roles: [roles[0], custom], total: 2 });
    });
    const el = await fixture<RoleAssignDialog>(
      html`<role-assign-dialog
        .subject=${{ kind: 'user', id: 'u1', name: 'Member' }}
      ></role-assign-dialog>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('sl-checkbox'));
    expect(box(el, 'Admin (Built in)').checked).to.be.true;
    const choice = box(el, 'Admin (Custom)');
    choice.checked = true;
    choice.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(text(el)).to.contain('Adds Admin (Custom).');
  });

  it('states the change before it applies', () => {
    const change = roleChange(roles, ['r2'], ['r1']);
    expect(change.add.map((r) => r.id)).to.deep.equal(['r1']);
    expect(change.remove.map((r) => r.id)).to.deep.equal(['r2']);
    expect(changeSentence(change)).to.equal(
      'Adds Admin. Removes Member (Executor).'
    );
    expect(changeSentence(roleChange(roles, ['r1'], ['r1']))).to.equal(
      'No change yet.'
    );
  });

  it('lists every role of the account and saves an added role', async () => {
    session(['assign_roles']);
    const calls = server();
    const el = await fixture<RoleAssignDialog>(
      html`<role-assign-dialog
        .subject=${{ kind: 'user', id: 'u1', name: 'Jane Doe' }}
      ></role-assign-dialog>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('sl-checkbox'));
    // The recommended three and the rest under More roles: all five.
    expect(el.shadowRoot!.querySelectorAll('sl-checkbox').length).to.equal(5);
    expect(text(el)).to.contain('Roles for Jane Doe');
    expect(box(el, 'Member (Executor)').checked).to.equal(true);
    expect(button(el, 'Save roles').hasAttribute('disabled')).to.equal(true);
    const admin = box(el, 'Admin');
    admin.checked = true;
    admin.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(text(el)).to.contain('Adds Admin.');
    const saved = sinon.spy();
    el.addEventListener('role-assign-saved', saved);
    button(el, 'Save roles').click();
    await waitUntil(() => saved.called);
    expect(calls).to.include('POST /users/u1/roles');
    expect(calls.some((c) => c.startsWith('DELETE'))).to.equal(false);
    await waitUntil(() => text(el).includes('Roles saved for Jane Doe.'));
  });

  for (const failedRead of ['/features', '/roles', '/users/u1/roles']) {
    it(`requires a successful read of ${failedRead} before editing roles`, async () => {
      session(['assign_roles']);
      const calls = server();
      const fetch = window.fetch as sinon.SinonStub;
      const attempt = ['/features', '/roles', '/users/u1/roles'].indexOf(
        failedRead
      );
      fetch.onCall(attempt).resolves(new Response(null, { status: 503 }));
      const el = await fixture<RoleAssignDialog>(
        html`<role-assign-dialog
          .subject=${{ kind: 'user', id: 'u1', name: 'Member' }}
        ></role-assign-dialog>`
      );
      await waitUntil(
        () =>
          el.shadowRoot!.querySelector('[role=alert]') ||
          text(el).includes('Preloop Enterprise')
      );
      expect(text(el)).not.to.contain('Preloop Enterprise');
      expect(el.shadowRoot!.querySelectorAll('sl-checkbox').length).to.equal(0);
      expect(Boolean(button(el, 'Save roles'))).to.be.false;
      button(el, 'Try again').click();
      await waitUntil(() => el.shadowRoot!.querySelector('sl-checkbox'));
      expect(box(el, 'Member (Executor)').checked).to.equal(true);
      expect(calls.every((c) => c.startsWith('GET'))).to.be.true;
    });
  }

  it('asks again before removing a role', async () => {
    session(['assign_roles']);
    const calls = server();
    const el = await fixture<RoleAssignDialog>(
      html`<role-assign-dialog
        .subject=${{ kind: 'user', id: 'u1', name: 'Jane Doe' }}
      ></role-assign-dialog>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('sl-checkbox'));
    const member = box(el, 'Member (Executor)');
    member.checked = false;
    member.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    button(el, 'Save roles').click();
    await el.updateComplete;
    expect(calls.some((c) => c.startsWith('DELETE'))).to.equal(false);
    const confirm = button(el, 'Remove and save');
    expect(confirm.getAttribute('variant')).to.equal('danger');
    confirm.click();
    await waitUntil(() => calls.includes('DELETE /users/u1/roles/r2'));
  });

  it('stops before the next change when the membership changes during save', async () => {
    session(['assign_roles']);
    const calls = server();
    const el = await fixture<RoleAssignDialog>(
      html`<role-assign-dialog
        .subject=${{ kind: 'user', id: 'u1', name: 'Member' }}
      ></role-assign-dialog>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('sl-checkbox'));
    for (const title of ['Admin', 'Member (Executor)']) {
      const field = box(el, title);
      field.checked = !field.checked;
      field.dispatchEvent(new Event('sl-change'));
    }
    await el.updateComplete;
    button(el, 'Save roles').click();
    await el.updateComplete;
    expect(button(el, 'Remove and save')).to.exist;
    const writes: string[] = [];
    (window.fetch as sinon.SinonStub).callsFake(async (_url, init) => {
      if (init?.method === 'POST' || init?.method === 'DELETE')
        writes.push(init.method);
      if (init?.method === 'POST') setConsoleSession(null);
      return Response.json([]);
    });
    await el['save']();
    await el.updateComplete;
    expect(writes).to.deep.equal(['POST']);
    expect(calls.filter((c) => c.startsWith('DELETE'))).to.be.empty;
  });

  it('uses the team endpoints and the team permission', async () => {
    session(['manage_teams']);
    const calls = server();
    const el = await fixture<RoleAssignDialog>(
      html`<role-assign-dialog
        .subject=${{ kind: 'team', id: 't1', name: 'Support' }}
      ></role-assign-dialog>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('sl-checkbox'));
    expect(calls).to.include('GET /teams/t1/roles');
    expect(text(el)).to.contain('Every member of this team holds these roles');
  });

  it('refuses without the permission and sends nothing', async () => {
    session(['view_users']);
    const calls = server();
    const el = await fixture<RoleAssignDialog>(
      html`<role-assign-dialog
        .subject=${{ kind: 'user', id: 'u1', name: 'Jane Doe' }}
      ></role-assign-dialog>`
    );
    await el.updateComplete;
    expect(text(el)).to.contain('You cannot assign roles here.');
    expect(calls).to.deep.equal([]);
    expect(button(el, 'Save roles')).to.equal(undefined);
  });

  it('explains the edition without role controls', async () => {
    session(['assign_roles']);
    const calls = server(false);
    const el = await fixture<RoleAssignDialog>(
      html`<role-assign-dialog
        .subject=${{ kind: 'user', id: 'u1', name: 'Jane Doe' }}
      ></role-assign-dialog>`
    );
    await waitUntil(() => text(el).includes('Preloop Enterprise'));
    expect(calls.filter((c) => c.includes('/roles'))).to.deep.equal([]);
    expect(button(el, 'Save roles')).to.equal(undefined);
  });

  it('does not open a member search without directory visibility', async () => {
    session(['assign_roles']);
    const calls = server();
    const el = await fixture<RoleAssignDialog>(
      html`<role-assign-dialog></role-assign-dialog>`
    );
    expect(text(el)).to.contain('You cannot assign roles here.');
    expect(el.shadowRoot!.querySelector('input[type=search]')).to.equal(null);
    expect(calls).to.deep.equal([]);
  });

  it('finds a member first when opened from Roles', async () => {
    session(['assign_roles', 'view_users']);
    const calls = server();
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      const url = String(input);
      calls.push('GET ' + url.replace(/^.*\/api\/v1/, ''));
      if (url.includes('/features'))
        return new Response(JSON.stringify({ features: { rbac: true } }));
      if (url.includes('/people'))
        return new Response(
          JSON.stringify({
            items: [
              {
                kind: 'member',
                id: 'u2',
                name: 'Sam Roe',
                email: 'sam@example.com',
              },
              {
                kind: 'invitation',
                id: 'i9',
                name: 'x',
                email: 'x@example.com',
              },
            ],
          })
        );
      if (url.includes('/users/u2/roles')) return new Response('[]');
      return new Response(JSON.stringify({ roles, total: roles.length }));
    });
    const el = await fixture<RoleAssignDialog>(
      html`<role-assign-dialog></role-assign-dialog>`
    );
    const input =
      el.shadowRoot!.querySelector<HTMLInputElement>('input[type=search]')!;
    input.value = 'sam';
    input.dispatchEvent(new Event('input'));
    await waitUntil(() => el.shadowRoot!.querySelector('.candidates button'));
    // Invitations cannot hold roles yet.
    expect(
      el.shadowRoot!.querySelectorAll('.candidates button').length
    ).to.equal(1);
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '.candidates button'
    )!.click();
    await waitUntil(() => text(el).includes('Roles for Sam Roe'));
  });
});
