import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { memberToken } from '../../../test-helpers/member-token';
import { invalidateApiCaches } from '../../../api';
import { answerConfirmDialog } from '../../../utils/test-confirm-dialog';
import { StepUpDialog } from '../../../components/step-up-dialog';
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
                ].map((name) => ({ name, category: 'test' })),
              };
        return new Response(JSON.stringify(data));
      });
  });
  afterEach(() => {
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
        .textContent!.includes('Change policies to edit tool configurations')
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
