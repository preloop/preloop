import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import './member-asks';

describe('member-asks', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'synthetic'));
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  async function mount(canEdit: boolean, fail = false): Promise<ShadowRoot> {
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      expect(String(url).endsWith('/users/member/own-asks')).to.equal(true);
      const saving = init?.method === 'PUT';
      if (saving && fail) return new Response('{}', { status: 403 });
      return Response.json({
        enabled: saving ? JSON.parse(String(init?.body)).enabled : !canEdit,
        can_edit: canEdit,
        eligible: canEdit,
      });
    });
    const panel = await fixture(
      html`<member-asks .memberId=${'member'}></member-asks>`
    );
    await waitUntil(() => panel.shadowRoot?.querySelector('sl-switch'));
    return panel.shadowRoot!;
  }

  it('explains exceptions before the owner can enable it', async () => {
    const root = await mount(true);
    expect(root.textContent)
      .to.include('Now, the reviewers')
      .and.include('If enabled');
    expect(root.textContent).to.include('without a second reviewer');
    expect(root.textContent).to.include('multiple approvals');
    const control = root.querySelector('sl-switch')!;
    expect(control.checked).to.equal(false);
    control.click();
    await waitUntil(() => root.querySelector('[role=status]'));
    expect(control.checked).to.equal(true);
    expect(root.textContent).to.include('Now, this member');
  });

  it('restores the saved state on refusal', async () => {
    const root = await mount(true, true);
    const control = root.querySelector('sl-switch')!;
    control.click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(control.checked).to.equal(false);
  });

  it('shows members the saved state and permission fallback', async () => {
    const root = await mount(false);
    const control = root.querySelector('sl-switch')!;
    expect(control.disabled).to.equal(true);
    expect(control.checked).to.equal(true);
    expect(root.textContent).to.include('usual route');
  });
});
