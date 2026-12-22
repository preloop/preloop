import { quiet } from '../utils/when-quiet';
import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './update-banner';
import { invalidateUserProfileCache } from '../api';

describe('update-banner', () => {
  let fetchStub: sinon.SinonStub;
  let urls: string[];

  function stub(isSuperuser: boolean) {
    urls = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      urls.push(url);
      if (url.endsWith('/auth/users/me')) {
        return new Response(
          JSON.stringify({ id: 'u1', is_superuser: isSuperuser }),
          { status: 200 }
        );
      }
      if (url.endsWith('/version/status')) {
        return new Response(
          JSON.stringify({
            version: '1.0.0',
            latest_version: '1.1.0',
            update_available: true,
          }),
          { status: 200 }
        );
      }
      return new Response('{}', { status: 200 });
    });
  }

  beforeEach(() => {
    quiet.ms = 0;
    localStorage.setItem('accessToken', 'test-access-token');
    invalidateUserProfileCache();
  });

  afterEach(() => {
    quiet.ms = 2_500;
    fetchStub.restore();
    localStorage.clear();
    invalidateUserProfileCache();
  });

  it('does not ask for the update status as a regular user', async () => {
    stub(false);
    const el = await fixture(html`<update-banner></update-banner>`);
    await waitUntil(() => urls.some((u) => u.endsWith('/auth/users/me')));
    await new Promise((r) => setTimeout(r, 20));
    expect(urls.some((u) => u.endsWith('/version/status'))).to.be.false;
    expect(el.shadowRoot!.querySelector('.banner')).to.not.exist;
  });

  it('shows the update to an instance admin, without an em dash', async () => {
    stub(true);
    const el = await fixture(html`<update-banner></update-banner>`);
    await waitUntil(() => el.shadowRoot!.querySelector('.banner'));
    const text = el.shadowRoot!.querySelector('.banner')!.textContent!;
    expect(text).to.contain('1.1.0 is available');
    expect(text).to.not.contain('—');
  });
});
