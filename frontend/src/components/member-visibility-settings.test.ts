import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../api';
import './member-visibility-settings';
import type { MemberVisibilitySettings } from './member-visibility-settings';

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function stubApi(options: { rbac?: boolean; permissions?: string[] }) {
  const state = {
    members_view_others_work: true,
    caller_views_others_work: true,
  };
  const puts: Record<string, unknown>[] = [];
  const stub = sinon
    .stub(window, 'fetch')
    .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const path = new URL(url, window.location.origin).pathname;
      if (path === '/api/v1/features')
        return json({ features: { rbac: options.rbac ?? true } });
      if (path === '/api/v1/auth/users/me')
        return json({
          id: 'u1',
          permissions: options.permissions ?? ['manage_account'],
        });
      if (path === '/api/v1/account/member-visibility') {
        if (init?.method === 'PUT') {
          const body = JSON.parse(String(init.body));
          puts.push(body);
          Object.assign(state, body);
        }
        return json(state);
      }
      return json({}, 404);
    });
  return { stub, puts };
}

const switchOf = (el: MemberVisibilitySettings) =>
  el.shadowRoot!.querySelector('[data-testid="member-visibility-switch"]') as
    (HTMLElement & { checked: boolean; disabled: boolean }) | null;

describe('member-visibility-settings', () => {
  let stub: sinon.SinonStub | undefined;

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-access-token');
  });

  afterEach(() => {
    stub?.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  // protects=the account switch an owner uses to keep members to their own
  // work. fails_when=the switch writes the wrong field, is editable by a
  // member, or shows in an edition without roles. no_claim=server stubbed.
  it('lets an owner turn visibility off', async () => {
    const api = stubApi({});
    stub = api.stub;
    const el = await fixture<MemberVisibilitySettings>(
      html`<member-visibility-settings></member-visibility-settings>`
    );
    await waitUntil(() => switchOf(el), 'switch renders');
    const control = switchOf(el)!;
    expect(control.checked).to.equal(true);
    expect(control.disabled).to.equal(false);
    control.checked = false;
    control.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => api.puts.length === 1, 'PUT sent');
    expect(api.puts[0]).to.deep.equal({ members_view_others_work: false });
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('[data-testid="member-visibility-meta"]')!
        .textContent!.includes('only the sessions of agents they own')
    );
  });

  it('is read-only for members', async () => {
    stub = stubApi({ permissions: ['view_agents'] }).stub;
    const el = await fixture<MemberVisibilitySettings>(
      html`<member-visibility-settings></member-visibility-settings>`
    );
    await waitUntil(() => switchOf(el), 'switch renders');
    expect(switchOf(el)!.disabled).to.equal(true);
  });

  it('stays hidden without roles', async () => {
    stub = stubApi({ rbac: false }).stub;
    const el = await fixture<MemberVisibilitySettings>(
      html`<member-visibility-settings></member-visibility-settings>`
    );
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(switchOf(el)).to.not.exist;
  });
});
