import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  endTestSession,
  startTestSession,
} from '../../../test-helpers/console-session';
import './my-access-view';
import type { MyAccessView } from './my-access-view';

describe('My access', () => {
  afterEach(() => {
    sinon.restore();
    endTestSession();
    localStorage.removeItem('accessToken');
  });

  for (const modern of [false, true]) {
    it(`reads only self, groups grants and clears on account change (new frame ${modern})`, async () => {
      localStorage.setItem('accessToken', 'synthetic');
      const cache = startTestSession(modern);
      const fetch = sinon.stub(window, 'fetch').resolves(
        Response.json({
          unrestricted: false,
          teams: [{ name: 'Operations', sources: ['SCIM'] }],
          roles: [
            {
              name: 'reader',
              system: false,
              sources: ['Direct', 'Team · Operations'],
            },
          ],
          permissions: [
            {
              name: 'view_approvals',
              description: 'Raw description',
              category: 'other',
              roles: ['reader'],
            },
          ],
          grants: [
            { level: 'read', targets: null, source: 'Team · Operations' },
          ],
          rules: [
            {
              tool: 'search',
              caller: 'You',
              condition: 'true',
              source: 'builtin',
              action: 'deny',
            },
          ],
        })
      );
      const page = await fixture<MyAccessView>(
        html`<my-access-view></my-access-view>`
      );
      const text = () => page.shadowRoot!.textContent!;
      await waitUntil(() => text().includes('Operations'));
      expect(
        fetch
          .getCalls()
          .map((call) => String(call.args[0]))
          .filter((url) => !url.endsWith('/users/me/servers'))
      ).to.deep.equal(['/api/v1/auth/users/me/access']);
      expect(text())
        .to.include('Direct, Team · Operations')
        .and.include('Approvals')
        .and.include('View requests')
        .and.include('All subaccounts')
        .and.include('search');
      cache.dispose();
      await page.updateComplete;
      expect(text()).not.to.include('Operations');
    });
  }
});
