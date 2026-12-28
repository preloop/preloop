import { ConsoleReadCache } from '../../../console-read-cache';
import { setConsoleSession } from '../../../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../../utils/console-preferences';
import { memberToken, renewMember } from '../../../test-helpers/member-token';
import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../../api';
import { answerConfirmDialog } from '../../../utils/test-confirm-dialog';
import { StepUpDialog } from '../../../components/step-up-dialog';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';
import './roles-view';

describe('Role definitions', () => {
  let fetch: sinon.SinonStub;
  let entitled = true;
  let manager = true;
  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', memberToken(1));
    entitled = manager = true;
    fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async (url: RequestInfo | URL) => {
        const path = String(url);
        const data = path.includes('/features')
          ? { features: { rbac: entitled } }
          : path.includes('/auth/users/me')
            ? {
                id: 'member',
                account_id: 'account',
                person_id: 'person',
                permissions: [
                  'view_users',
                  'view_policies',
                  'view_tools',
                  'manage_tools',
                  'manage_policies',
                  'propose_rule_changes',
                ],
              }
            : {
                can_manage: manager,
                roles: [
                  {
                    id: 'one',
                    name: 'viewer',
                    is_system_role: true,
                    permissions: ['view_tools'],
                  },
                  {
                    id: 'two',
                    name: 'Reader',
                    is_system_role: false,
                    permissions: ['view_policies'],
                  },
                ],
                permissions: [
                  'view_policies',
                  'view_tools',
                  'manage_billing',
                  'manage_tools',
                  'manage_policies',
                  'propose_rule_changes',
                ].map((name) => ({ name, category: 'test' })),
              };
        return new Response(JSON.stringify(data));
      });
  });
  afterEach(() => {
    resetConfirmDialogForTests();
    fetch.restore();
    invalidateApiCaches();
    localStorage.clear();
  });
  async function mount(): Promise<ShadowRoot> {
    const page = await fixture(html`<classic-roles-view></classic-roles-view>`);
    await waitUntil(() => !!page.shadowRoot?.querySelector('main'));
    return page.shadowRoot!;
  }
  it('shows older role lists without guessing which roles can be edited', async () => {
    fetch
      .withArgs('/api/v1/roles?include_permissions=true')
      .callsFake(async () =>
        Response.json({
          roles: [
            {
              id: 'old',
              name: 'reader',
              permissions: [{ name: 'view_tools' }],
            },
          ],
          total: 1,
        })
      );
    const root = await mount();
    expect(root.querySelector('.role-name')?.textContent).to.contain('Reader');
    expect(root.querySelector('sl-button, form')).to.be.null;
    expect(root.textContent).to.include('View tools');
  });

  it('does not fetch roles if the current membership cannot read users', async () => {
    fetch
      .withArgs('/api/v1/auth/users/me')
      .callsFake(async () => Response.json({ permissions: [] }));
    const root = await mount();
    expect(root.textContent).to.include('unavailable');
    expect(fetch.getCalls().some((c) => String(c.args[0]).includes('/roles')))
      .to.be.false;
  });

  it('explains the tool write grant in a rule manager preview', async () => {
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    for (const grant of ['view_tools', 'manage_policies'])
      root.querySelector<HTMLInputElement>('[value=' + grant + ']')!.click();
    await waitUntil(() =>
      root.textContent!.includes('Manage tools (manage_tools)')
    );
    expect(root.textContent).to.contain('Tool proposals');
  });

  it('requires both proposal reads to be grantable', async () => {
    fetch.withArgs('/api/v1/auth/users/me').callsFake(async () =>
      Response.json({
        id: 'member',
        account_id: 'account',
        permissions: ['view_users', 'propose_rule_changes', 'view_policies'],
      })
    );
    const root = await mount();
    root.querySelector<HTMLElement>('view-header sl-button')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    expect(
      root.querySelector<HTMLInputElement>('[value=propose_rule_changes]')!
        .disabled
    ).to.be.true;
  });

  it('offers proposal authority separately from rule changes', async () => {
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    const field = root.querySelector<HTMLInputElement>(
      '[value=propose_rule_changes]'
    )!;
    expect(field.disabled).to.be.false;
    expect(field.closest('fieldset')!.textContent).to.contain(
      'Propose rule changes'
    );
    expect(field.closest('fieldset')!.textContent).to.contain(
      'rule manager must approve'
    );
    field.click();
    await waitUntil(() => field.checked);
    const tools = root.querySelector<HTMLInputElement>('[value=view_tools]')!;
    await waitUntil(() => tools.checked);
    tools.click();
    await waitUntil(() => !field.checked);
    field.click();
    await waitUntil(() => tools.checked);
    root.querySelector('form')!.requestSubmit();
    const update = fetch.withArgs('/api/v1/roles/two');
    await waitUntil(() => update.called);
    expect(
      JSON.parse(update.firstCall.args[1].body).permissions
    ).to.have.members(['view_policies', 'view_tools', 'propose_rule_changes']);
  });

  it('retains the focused custom role and grants across membership renewal', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    const field = root.querySelector<HTMLInputElement>('#name')!;
    field.value = 'Custom observer';
    const grant = root.querySelector<HTMLInputElement>('[value=view_tools]')!;
    grant.click();
    field.focus();
    field.setSelectionRange(2, 6);
    renewMember(memberToken(2));
    await waitUntil(
      () =>
        fetch.withArgs('/api/v1/roles?include_permissions=true').callCount >= 2
    );
    expect(root.querySelector('#name') === field).to.be.true;
    expect(root.activeElement === field).to.be.true;
    expect([field.selectionStart, field.selectionEnd]).to.deep.equal([2, 6]);
    expect(grant.checked).to.be.true;
    root.querySelector('form')!.requestSubmit();
    const update = fetch.withArgs('/api/v1/roles/two');
    await waitUntil(() => update.called);
    expect(update.calledOnce).to.be.true;
    expect(JSON.parse(update.firstCall.args[1].body)).to.deep.include({
      name: 'Custom observer',
      permissions: ['view_policies', 'view_tools'],
    });
  });

  for (const phase of ['load', 'verify', 'submit', 'readback']) {
    it(
      'preserves one custom role creation across renewal during ' + phase,
      async () => {
        localStorage.setItem('accessToken', memberToken(1));
        const roles: unknown[] = [];
        const list = fetch.withArgs('/api/v1/roles?include_permissions=true');
        const create = fetch.withArgs('/api/v1/roles');
        let renewed = false;
        const renew = (at: string): void => {
          if (!renewed && phase === at) {
            renewed = true;
            renewMember(memberToken(2));
          }
        };
        list.callsFake(async () => {
          renew(
            create.called
              ? 'readback'
              : list.callCount === 1
                ? 'load'
                : 'verify'
          );
          return Response.json({
            roles,
            can_manage: true,
            permissions: [{ name: 'view_tools', category: 'tools' }],
          });
        });
        create.callsFake(async (_, init) => {
          renew('submit');
          const row = {
            ...JSON.parse(init.body),
            id: 'created',
            is_system_role: false,
          };
          roles.push(row);
          return Response.json(row);
        });
        const root = await mount();
        root.querySelector<HTMLElement>('view-header sl-button')!.click();
        await waitUntil(() => !!root.querySelector('form'));
        root.querySelector<HTMLInputElement>('#name')!.value = 'Observer';
        root.querySelector<HTMLInputElement>('[value=view_tools]')!.click();
        root.querySelector('form')!.requestSubmit();
        root.querySelector('form')!.requestSubmit();
        await waitUntil(() => !!root.querySelector('[data-edit]'));
        expect(renewed).to.be.true;
        expect(create.callCount).to.equal(1);
        expect(JSON.parse(create.firstCall.args[1].body)).to.deep.include({
          name: 'Observer',
          permissions: ['view_tools'],
        });
        expect(list.lastCall.calledAfter(create.firstCall)).to.be.true;
        expect(root.textContent).to.contain('Observer');
        expect(root.querySelector('[role=alert]')).to.be.null;
      }
    );
  }

  for (const change of [
    'manager',
    'person',
    'member',
    'permissions',
    'missing account',
    'definition',
  ]) {
    it('retires the role on renewal with changed ' + change, async () => {
      localStorage.setItem('accessToken', memberToken(1));
      const root = await mount();
      root.querySelector<HTMLElement>('[data-edit]')!.click();
      await waitUntil(() => !!root.querySelector('form'));
      const form = root.querySelector('form')!;
      if (change === 'manager') manager = false;
      else if (change === 'definition') {
        fetch
          .withArgs('/api/v1/roles?include_permissions=true')
          .callsFake(async () =>
            Response.json({ can_manage: true, roles: [], permissions: [] })
          );
      } else {
        fetch.withArgs('/api/v1/auth/users/me').callsFake(async () =>
          Response.json({
            id: change === 'member' ? 'different' : 'member',
            account_id: change === 'missing account' ? undefined : 'account',
            person_id: change === 'person' ? 'different' : 'person',
            permissions:
              change === 'permissions'
                ? ['view_users']
                : ['view_users', 'view_policies', 'view_tools', 'manage_tools'],
          })
        );
      }
      renewMember(memberToken(2));
      await waitUntil(() => !root.querySelector('form'));
      form.dispatchEvent(new SubmitEvent('submit'));
      expect(fetch.withArgs('/api/v1/roles/two').called).to.be.false;
    });
  }

  for (const enabled of [false, true]) {
    it(`renews the mounted custom editor once and withdraws it on cache disposal (new frame ${enabled})`, async () => {
      setNewConsoleForTest(enabled);
      const cache = new ConsoleReadCache({
        account: 'account',
        effectivePerson: 'member',
        person: 'person',
        scope: 'test',
        accessRevision: 'one',
      });
      setConsoleSession({
        enabled,
        cache,
        permissions: [
          'view_users',
          'view_policies',
          'view_tools',
          'manage_tools',
        ],
      });
      localStorage.setItem('refreshToken', 'initial');
      try {
        const root = await mount();
        root.querySelector<HTMLElement>('[data-edit]')!.click();
        await waitUntil(() => !!root.querySelector('form'));
        const form = root.querySelector('form')!;
        const me = fetch.withArgs('/api/v1/auth/users/me');
        me.onCall(me.callCount).resolves(Response.json({}, { status: 401 }));
        const renew = fetch
          .withArgs('/api/v1/auth/refresh')
          .callsFake(async () =>
            Response.json({
              access_token: memberToken(2),
              refresh_token: 'next',
            })
          );
        const put = fetch
          .withArgs('/api/v1/roles/two')
          .callsFake(async () => Response.json({}, { status: 401 }));
        form.requestSubmit();
        await waitUntil(() => !!root.querySelector('[role=alert]'));
        expect(renew.calledOnce).to.equal(true);
        expect(put.calledOnce).to.equal(true);
        cache.dispose();
        await waitUntil(() => !root.querySelector('form'));
        form.dispatchEvent(new SubmitEvent('submit'));
        expect(put.calledOnce).to.equal(true);
      } finally {
        setConsoleSession(null);
        resetConsolePreferencesForTest();
      }
    });
  }

  it('does not retry a refused role save under a renewed membership', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    const put = fetch.withArgs('/api/v1/roles/two');
    put.callsFake(async () => {
      renewMember(memberToken(2));
      return new Response('{}', { status: 401 });
    });
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(put.callCount).to.equal(1);
    expect(fetch.withArgs('/api/v1/auth/refresh').called).to.be.false;
  });

  it('retires a foreign draft and loads a new membership while mounted', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    const form = root.querySelector('form')!;
    root.querySelector<HTMLInputElement>('#name')!.value = 'Unsaved change';
    localStorage.removeItem('accessToken');
    window.dispatchEvent(new Event('auth-change'));
    await waitUntil(() => root.textContent!.includes('unavailable'));
    fetch.withArgs('/api/v1/auth/users/me').callsFake(async () =>
      Response.json({
        id: 'other',
        account_id: 'second',
        permissions: ['view_users'],
      })
    );
    fetch
      .withArgs('/api/v1/roles?include_permissions=true')
      .callsFake(async () =>
        Response.json({
          can_manage: false,
          roles: [
            {
              id: 'three',
              name: 'New reader',
              is_system_role: false,
              permissions: [],
            },
          ],
          permissions: [{ name: 'view_tools', category: 'tools' }],
        })
      );
    renewMember(memberToken(2, 'other', 'second'));
    await waitUntil(() => root.textContent!.includes('New reader'));
    form.dispatchEvent(new SubmitEvent('submit'));
    expect(root.querySelector('form, [data-edit], [role=status]')).to.be.null;
    expect(fetch.withArgs('/api/v1/roles/two').called).to.be.false;
  });

  it('drops a late verification after a direct membership switch', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    const list = fetch.withArgs('/api/v1/roles?include_permissions=true');
    let finish!: (response: Response) => void;
    list
      .onCall(list.callCount)
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => list.callCount === 2);
    fetch.withArgs('/api/v1/auth/users/me').callsFake(async () =>
      Response.json({
        id: 'other',
        account_id: 'second',
        permissions: ['view_users'],
      })
    );
    manager = false;
    renewMember(memberToken(2, 'other', 'second'));
    await waitUntil(
      () => list.callCount === 3 && root.textContent!.includes('Custom roles')
    );
    finish(Response.json({ roles: [], permissions: [], can_manage: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(root.querySelector('form, [data-edit], [role=status]')).to.be.null;
    expect(fetch.withArgs('/api/v1/roles/two').called).to.be.false;
  });

  it('allows mounted re-entry after view permission is restored', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    const me = fetch.withArgs('/api/v1/auth/users/me');
    me.onCall(me.callCount).resolves(
      Response.json({
        id: 'member',
        account_id: 'account',
        person_id: 'person',
        permissions: [],
      })
    );
    renewMember(memberToken(2));
    await waitUntil(() => root.textContent!.includes('unavailable'));
    renewMember(memberToken(3));
    await waitUntil(() => !!root.querySelector('[data-edit]'));
    expect(root.querySelector('form, [role=status]')).to.be.null;
  });

  it('lets a newer renewal supersede a pending verification before submit', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    let finish!: (response: Response) => void;
    const me = fetch.withArgs('/api/v1/auth/users/me');
    const before = me.callCount;
    me.onCall(before).returns(
      new Promise<Response>((resolve) => (finish = resolve))
    );
    renewMember(memberToken(2));
    await waitUntil(() => me.callCount > before);
    root.querySelector('form')!.requestSubmit();
    renewMember(memberToken(3));
    const update = fetch.withArgs('/api/v1/roles/two');
    await waitUntil(() => update.called);
    finish(Response.json({ permissions: [] }));
    await waitUntil(() => !!root.querySelector('[data-edit]'));
    expect(update.callCount).to.equal(1);
    expect(root.querySelector('[role=status]')).to.be.null;
  });

  it('supersedes a pending initial catalogue before its old response arrives', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const list = fetch.withArgs('/api/v1/roles?include_permissions=true');
    let finish!: (response: Response) => void;
    list
      .onFirstCall()
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const page = await fixture(html`<classic-roles-view></classic-roles-view>`);
    await waitUntil(() => list.called);
    renewMember(memberToken(2));
    await waitUntil(() => !!page.shadowRoot!.querySelector('[data-edit]'));
    finish(Response.json({ roles: [], can_manage: false }));
    await page.updateComplete;
    expect(page.shadowRoot!.querySelector('[data-edit]')).to.exist;
    expect(page.shadowRoot!.querySelector('[role=status]')).to.be.null;
  });

  it('checks a renewal inside the renewal read without waiting on itself', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    const list = fetch.withArgs('/api/v1/roles?include_permissions=true');
    list.onCall(list.callCount).callsFake(async () => {
      renewMember(memberToken(3));
      return Response.json({ roles: [], can_manage: false });
    });
    renewMember(memberToken(2));
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!root.querySelector('[data-edit]'));
    expect(fetch.withArgs('/api/v1/roles/two').callCount).to.equal(1);
  });

  it('keeps a pending delete confirmation bound to the reviewed role on renewal', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit] + sl-button')!.click();
    renewMember(memberToken(2));
    await waitUntil(
      () =>
        fetch.withArgs('/api/v1/roles?include_permissions=true').callCount === 2
    );
    expect(fetch.withArgs('/api/v1/roles/two').called).to.be.false;
    await answerConfirmDialog(true);
    await waitUntil(() => fetch.withArgs('/api/v1/roles/two').called);
    expect(fetch.withArgs('/api/v1/roles/two').callCount).to.equal(1);
  });

  it('retires the editor on lost access during renewal', async () => {
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    const form = root.querySelector('form')!;
    entitled = false;
    invalidateApiCaches('refresh');
    await waitUntil(() => root.textContent!.includes('unavailable'));
    form.dispatchEvent(new SubmitEvent('submit'));
    expect(fetch.getCalls().some((c) => c.args[1]?.method === 'PUT')).to.be
      .false;
  });

  for (const outcome of ['same', 'switched', 'refused', 'changed'] as const) {
    it(
      'checks the exact membership and grants after step-up: ' + outcome,
      async () => {
        const root = await mount();
        root.querySelector<HTMLElement>('[data-edit]')!.click();
        await waitUntil(() => !!root.querySelector('form'));
        const writes: string[] = [];
        fetch.withArgs('/api/v1/roles/two').callsFake(async (_, options) => {
          writes.push(options.body);
          return writes.length === 1
            ? Response.json(
                { detail: { code: 'step_up_required', methods: ['totp'] } },
                { status: 401 }
              )
            : Response.json({});
        });
        const prompt = sinon
          .stub(StepUpDialog.prototype, 'ask')
          .callsFake(async () => {
            localStorage.setItem('accessToken', memberToken(2));
            if (outcome !== 'same') {
              fetch.withArgs('/api/v1/auth/users/me').callsFake(async () =>
                outcome === 'refused'
                  ? Response.json({}, { status: 403 })
                  : Response.json({
                      id: 'member',
                      account_id: 'account',
                      person_id: outcome === 'switched' ? 'other' : 'person',
                      permissions:
                        outcome === 'changed'
                          ? ['view_users', 'view_policies']
                          : [
                              'view_users',
                              'view_policies',
                              'view_tools',
                              'manage_tools',
                            ],
                    })
              );
            }
            return true;
          });
        try {
          root.querySelector('form')!.requestSubmit();
          await waitUntil(
            () => prompt.calledOnce && !root.querySelector('form')
          );
          expect(writes).to.have.length(outcome === 'same' ? 2 : 1);
          if (outcome === 'same') expect(writes[1]).to.equal(writes[0]);
          else expect(root.querySelector('[data-edit]')).to.be.null;
        } finally {
          prompt.restore();
          document.querySelector('step-up-dialog')?.remove();
        }
      }
    );
  }

  it('withdraws the editor when the fresh profile is refused before a save', async () => {
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    fetch
      .withArgs('/api/v1/auth/users/me')
      .callsFake(async () => Response.json({}, { status: 403 }));
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => root.textContent!.includes('Access changed'));
    expect(root.querySelector('form, [data-edit]')).to.be.null;
    expect(fetch.getCalls().some((c) => c.args[1]?.method === 'PUT')).to.be
      .false;
  });

  it('refuses a role that changed under the same ID before saving', async () => {
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    fetch
      .withArgs('/api/v1/roles?include_permissions=true')
      .callsFake(async () =>
        Response.json({
          can_manage: true,
          roles: [
            {
              id: 'two',
              name: 'Reader',
              is_system_role: false,
              permissions: ['view_tools'],
            },
          ],
          permissions: [{ name: 'view_tools', category: 'tools' }],
        })
      );
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(fetch.getCalls().some((c) => c.args[1]?.method === 'PUT')).to.be
      .false;
  });

  it('does not imply an inactive or unheld grant', async () => {
    fetch.withArgs('/api/v1/auth/users/me').callsFake(async () =>
      Response.json({
        id: 'member',
        account_id: 'account',
        permissions: ['view_users', 'manage_agents'],
      })
    );
    fetch
      .withArgs('/api/v1/roles?include_permissions=true')
      .callsFake(async () =>
        Response.json({
          can_manage: true,
          roles: [],
          permissions: [{ name: 'manage_agents', category: 'agents' }],
        })
      );
    const root = await mount();
    root.querySelector<HTMLElement>('view-header sl-button')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    expect(
      root.querySelector<HTMLInputElement>('[value=manage_agents]')!.disabled
    ).to.be.true;
  });

  it('verifies a newly created role and confirms its removal separately', async () => {
    const roles: unknown[] = [];
    const queue = '/api/v1/roles';
    fetch.withArgs(queue + '?include_permissions=true').callsFake(async () =>
      Response.json({
        can_manage: true,
        roles,
        permissions: [{ name: 'view_tools', category: 'tools' }],
      })
    );
    fetch.withArgs(queue).callsFake(async (_, init) => {
      const row = {
        ...JSON.parse(init.body),
        id: 'created',
        is_system_role: false,
      };
      roles.push(row);
      return Response.json(row);
    });
    fetch.withArgs(queue + '/created').callsFake(async () => {
      roles.pop();
      return new Response(null, { status: 204 });
    });
    const root = await mount();
    root.querySelector<HTMLElement>('view-header sl-button')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    root.querySelector<HTMLInputElement>('#name')!.value = 'Observer';
    root.querySelector<HTMLInputElement>('[value=view_tools]')!.click();
    root.querySelector('form')!.requestSubmit();
    const remove = () =>
      root.querySelector<HTMLElement>('[data-edit] + sl-button');
    await waitUntil(() => !!remove());
    expect(root.textContent).to.include('Observer');
    remove()!.click();
    await answerConfirmDialog(false);
    expect(roles).to.have.length(1);
    remove()!.click();
    await answerConfirmDialog(true);
    await waitUntil(() => root.textContent!.includes('No custom roles'));
    expect(roles).to.be.empty;
  });

  it('only edits custom roles and submits the previewed grants', async () => {
    const root = await mount();
    const edits = root.querySelectorAll<HTMLElement>('[data-edit]');
    expect(edits.length).to.equal(1);
    edits[0].click();
    await waitUntil(() => !!root.querySelector('form'));
    expect(
      root.querySelector<HTMLInputElement>('[value=manage_billing]')!.disabled
    ).to.be.true;
    root.querySelector<HTMLInputElement>('[value=view_tools]')!.click();
    await waitUntil(() =>
      root.querySelector('aside')!.textContent!.includes('Propose')
    );
    root.querySelector<HTMLButtonElement>('[type=submit]')!.click();
    await waitUntil(() =>
      fetch.getCalls().some((c) => c.args[1]?.method === 'PUT')
    );
    const req = fetch.getCalls().find((c) => c.args[1]?.method === 'PUT')!;
    expect(String(req.args[0])).to.include('/roles/two');
    expect(JSON.parse(req.args[1].body).permissions).to.have.members([
      'view_tools',
      'view_policies',
    ]);
    // The stub returned the old grants after the PUT.
    await waitUntil(() => root.textContent!.includes('Could not verify'));
  });
  it('explains why tool management alone does not grant direct writes', async () => {
    const root = await mount();
    root.querySelector<HTMLElement>('[data-edit]')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    root.querySelector<HTMLInputElement>('[value=view_policies]')!.click();
    root.querySelector<HTMLInputElement>('[value=manage_tools]')!.click();
    await waitUntil(() =>
      root
        .querySelector('aside')!
        .textContent!.includes('Change rules to edit tool configurations')
    );
  });

  it('keeps the catalog read-only for a non-admin', async () => {
    manager = false;
    const root = await mount();
    expect(root.textContent).to.contain('Reader');
    expect(root.querySelector('[data-edit]')).to.be.null;
    expect(root.textContent).not.to.contain('Create role');
  });
  it('does not request the catalogue without the entitlement', async () => {
    entitled = false;
    await mount();
    expect(fetch.getCalls().some((c) => String(c.args[0]).includes('/roles')))
      .to.be.false;
  });
});
