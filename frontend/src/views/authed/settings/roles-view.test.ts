import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../../api';
import './roles-view';

describe('Role definitions', () => {
  let fetch: sinon.SinonStub;
  let entitled = true;
  let manager = true;
  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test');
    entitled = manager = true;
    fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async (url: RequestInfo | URL) => {
        const path = String(url);
        const data = path.includes('/features')
          ? { features: { rbac: entitled } }
          : path.includes('/auth/users/me')
            ? { permissions: ['view_policies', 'view_tools', 'manage_tools'] }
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
    const page = await fixture(html`<roles-view></roles-view>`);
    await waitUntil(() => !!page.shadowRoot?.querySelector('main'));
    return page.shadowRoot!;
  }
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
