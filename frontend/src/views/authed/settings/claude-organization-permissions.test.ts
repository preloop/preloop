import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './claude-organization-view';
import type { ClaudeOrganizationView } from './claude-organization-view';

describe('Claude organization permissions', () => {
  // protects=members without manage_account see no device or key actions
  // fails_when=even a disabled action is rendered after access is denied
  // no_claim=the API's permission check is represented by a 403 response
  it('omits device and key actions without manage_account', async () => {
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () =>
        Response.json({ detail: 'Account admin required' }, { status: 403 })
      );
    localStorage.setItem('accessToken', 'example');
    try {
      const view = await fixture<ClaudeOrganizationView>(
        html`<claude-organization-view></claude-organization-view>`
      );
      const root = view.shadowRoot!;
      await waitUntil(() => !!root.querySelector('[data-state="denied"]'));
      expect(fetch.called).to.be.true;
      for (const action of [
        'verify',
        'reject',
        'offboard',
        'offboard-all',
        'rotate',
        'revoke',
      ]) {
        expect(
          root.querySelector(`[data-action="${action}"]`),
          action
        ).to.equal(null);
      }
    } finally {
      fetch.restore();
      localStorage.removeItem('accessToken');
    }
  });
});
