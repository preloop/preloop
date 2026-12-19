import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import './execution-refinalize';

describe('stored review recovery', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test-access-token'));
  afterEach(() => {
    fixtureCleanup();
    sinon.restore();
    localStorage.clear();
  });

  it('shows no action before a qualifying preview', async () => {
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify({ eligible: false })));
    const view = await fixture<any>(
      html`<execution-refinalize .executionId=${'e1'}></execution-refinalize>`
    );
    expect((window.fetch as sinon.SinonStub).called).to.equal(false);
    view.shadowRoot.querySelector('[data-preview]').click();
    await waitUntil(() => view.preview !== null);
    expect(view.shadowRoot.querySelector('sl-button')).to.equal(null);
  });

  it('discards late recovery evidence after identity changes', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: ['view_flows'], cache });
    try {
      let release!: () => void;
      const held = new Promise<void>((resolve) => (release = resolve));
      sinon.stub(window, 'fetch').callsFake(async () => {
        await held;
        return new Response(
          JSON.stringify({
            eligible: true,
            digest: 'a'.repeat(64),
            gates: {},
            selected_result: { verdict: 'private' },
          })
        );
      });
      const view = await fixture<any>(
        html`<execution-refinalize executionId="e1"></execution-refinalize>`
      );
      const check = view.load();
      cache.dispose();
      release();
      await check;
      await view.updateComplete;
      expect(view.preview).to.equal(null);
      expect(view.shadowRoot.textContent).not.to.include('private');
    } finally {
      setConsoleSession(null);
    }
  });

  it('previews on request and applies the displayed digest', async () => {
    const requests: any[] = [];
    sinon.stub(window, 'fetch').callsFake(async (url, options) => {
      if (!String(url).endsWith('/refinalize')) return new Response('');
      requests.push(JSON.parse(options?.body as string));
      return new Response(
        JSON.stringify(
          requests.length === 1
            ? {
                eligible: true,
                digest: 'a'.repeat(64),
                selected_result: { verdict: 'pass' },
                gates: { schema: { passed: true } },
                publication: { would_publish: false, reason: 'head_moved' },
              }
            : {
                outcome: 'refinalized',
                refinalization: {
                  at: '2026-01-01T00:00:00Z',
                  user_name: 'Account owner',
                },
                publication: { reason: 'head_moved' },
              }
        )
      );
    });
    const view = await fixture<any>(
      html`<execution-refinalize .executionId=${'e1'}></execution-refinalize>`
    );
    expect(requests).to.have.length(0);
    view.shadowRoot.querySelector('[data-preview]').click();
    await waitUntil(() => view.preview?.eligible);
    expect(view.shadowRoot.textContent).to.contain('newer commit');
    expect(requests[0]).to.deep.equal({ dry_run: true });
    await view.apply();
    await view.updateComplete;
    expect(requests[1]).to.deep.equal({
      dry_run: false,
      expected_digest: 'a'.repeat(64),
    });
    expect(view.shadowRoot.textContent).to.contain('Account owner');
    expect(view.shadowRoot.querySelector('sl-button')).to.equal(null);
  });
});
