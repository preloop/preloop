import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches, invalidateUserProfileCache } from '../api';
import './usage-summary-panel';
import type {
  UsageSummaryPanel,
  UsageSummaryStatus,
} from './usage-summary-panel';

const ON: UsageSummaryStatus = {
  version_check_enabled: true,
  usage_summary_enabled: true,
  not_sent_because: null,
  last: {
    attempted_at: '2026-12-30T08:00:00+00:00',
    delivered: true,
    payload: { licence_id: 'lic_test', used_seats: 4 },
  },
  next: { licence_id: 'lic_test', used_seats: 5 },
};

describe('usage-summary-panel', () => {
  let stub: sinon.SinonStub;
  let asked: string[];

  function serve(options: {
    edition?: string;
    admin?: boolean;
    code?: number;
    status?: UsageSummaryStatus;
  }): void {
    asked = [];
    stub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const { pathname } = new URL(String(input), location.origin);
        asked.push(pathname);
        const body =
          pathname === '/api/v1/features'
            ? { edition: options.edition ?? 'enterprise', features: {} }
            : pathname === '/api/v1/auth/users/me'
              ? { id: 'u', is_superuser: options.admin ?? true }
              : (options.status ?? ON);
        const code = pathname.includes('usage-summary')
          ? (options.code ?? 200)
          : 200;
        return new Response(JSON.stringify(body), {
          status: code,
          headers: { 'Content-Type': 'application/json' },
        });
      });
  }

  const mount = () =>
    fixture<UsageSummaryPanel>(
      html`<usage-summary-panel></usage-summary-panel>`
    );
  const text = (el: UsageSummaryPanel) =>
    el.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  beforeEach(() => {
    invalidateApiCaches();
    invalidateUserProfileCache();
    localStorage.setItem('accessToken', 'test-token');
  });

  afterEach(() => {
    stub.restore();
    localStorage.clear();
    invalidateApiCaches();
    invalidateUserProfileCache();
  });

  it('shows both switches and the exact last and next payload', async () => {
    serve({});
    const el = await mount();
    await waitUntil(() => el.shadowRoot!.querySelector('section'));
    const badges = [...el.shadowRoot!.querySelectorAll('sl-badge')];
    expect(badges.map((badge) => badge.textContent!.trim())).to.eql([
      'On',
      'On',
    ]);
    const bodies = [...el.shadowRoot!.querySelectorAll('pre')].map((pre) =>
      JSON.parse(pre.textContent!)
    );
    expect(bodies).to.eql([ON.last!.payload, ON.next]);
    expect(text(el)).to.contain('Last summary, sent');
    expect(text(el)).to.contain('Next summary');
    expect(el.shadowRoot!.querySelector('button, sl-switch')).to.equal(null);
  });

  it('says why nothing is sent', async () => {
    serve({
      status: {
        ...ON,
        usage_summary_enabled: false,
        not_sent_because: 'The usage summary is off.',
        last: null,
      },
    });
    const el = await mount();
    await waitUntil(() => el.shadowRoot!.querySelector('section'));
    expect(text(el)).to.contain('The usage summary is off.');
    expect(text(el)).to.contain('What a summary would contain now');
    expect(text(el)).not.to.contain('Next summary');
  });

  for (const [name, options] of [
    ['the open-source edition', { edition: 'oss' }],
    ['Preloop Cloud', { edition: 'cloud' }],
    ['a member', { admin: false }],
  ] as const) {
    it(`asks nothing and shows nothing for ${name}`, async () => {
      serve(options);
      const el = await mount();
      await waitUntil(() => asked.length > 0);
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(asked.some((path) => path.includes('usage-summary'))).to.equal(
        false
      );
      expect(el.shadowRoot!.querySelector('section')).to.equal(null);
    });
  }

  it('shows nothing where the server has no summary', async () => {
    serve({ code: 404 });
    const el = await mount();
    await waitUntil(() => asked.some((path) => path.includes('usage-summary')));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(el.shadowRoot!.querySelector('section')).to.equal(null);
  });
});
