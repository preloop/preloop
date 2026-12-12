import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './flow-proposals-view';

describe('flow proposal review', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
    localStorage.removeItem('refreshToken');
  });

  it('explains console access without offering a retry on 403', async () => {
    localStorage.setItem('accessToken', 'example-session');
    sinon.stub(window, 'fetch').resolves(new Response(null, { status: 403 }));
    const view = await fixture(
      html`<flow-proposals-view></flow-proposals-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => root.querySelector('[role=alert]'));
    const alert = root.querySelector('[role=alert]')!;
    expect(alert.textContent).to.contain('view_flows');
    expect(alert.textContent).to.contain('edit_flows');
    expect(alert.querySelector('a')?.getAttribute('href')).to.equal(
      '/console/flows'
    );
    expect(root.querySelector('button, select')).to.equal(null);
  });

  it('offers no retry or empty result for a missing endpoint', async () => {
    localStorage.setItem('accessToken', 'example-session');
    sinon.stub(window, 'fetch').resolves(new Response(null, { status: 404 }));
    const view = await fixture(
      html`<flow-proposals-view></flow-proposals-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelector('button')).to.equal(null);
    expect(root.textContent).not.to.contain('No pending proposals.');
  });

  it('allows retry after a transient refresh failure', async () => {
    localStorage.setItem('accessToken', 'example-session');
    localStorage.setItem('refreshToken', 'example-refresh');
    sinon.stub(console, 'error');
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(new Response(null, { status: 401 }));
    fetch.onSecondCall().resolves(new Response(null, { status: 429 }));
    const view = await fixture(
      html`<flow-proposals-view></flow-proposals-view>`
    );
    await waitUntil(() =>
      view.shadowRoot!.querySelector('[role=alert] button')
    );
    expect(fetch.calledTwice).to.equal(true);
    expect(localStorage.getItem('accessToken')).to.equal('example-session');
  });

  it('does not retry a refused challenge', async () => {
    localStorage.setItem('accessToken', 'example-session');
    sinon
      .stub(window, 'fetch')
      .resolves(
        Response.json({ detail: { code: 'challenge_locked' } }, { status: 401 })
      );
    const view = await fixture(
      html`<flow-proposals-view></flow-proposals-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelector('button')).to.equal(null);
  });

  it('keeps the form usable after a decision is forbidden', async () => {
    localStorage.setItem('accessToken', 'example-session');
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(
      Response.json({
        proposals: [
          {
            digest: 'example',
            status: 'pending',
            flow_name: 'Build report',
            document: { diff: [], evidence: {} },
          },
        ],
        next_after: null,
      })
    );
    fetch.onSecondCall().resolves(new Response(null, { status: 403 }));
    const view = await fixture(
      html`<flow-proposals-view></flow-proposals-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => root.querySelector('textarea'));
    root.querySelector('textarea')!.value = 'Check build results.';
    root.querySelector<HTMLButtonElement>('button[value="accept"]')!.click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelector('[role=alert]')!.textContent).to.contain(
      'edit_flows'
    );
    expect(root.querySelector('[role=alert] button')).to.equal(null);
    expect(root.querySelectorAll('form button:enabled')).to.have.length(2);
    expect(root.querySelector('textarea')!.value).to.equal(
      'Check build results.'
    );
  });

  it('retries temporary failures and clears the alert on success', async () => {
    localStorage.setItem('accessToken', 'example-session');
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(new Response(null, { status: 503 }));
    fetch
      .onSecondCall()
      .resolves(Response.json({ proposals: [], next_after: null }));
    const view = await fixture(
      html`<flow-proposals-view></flow-proposals-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => root.querySelector('[role=alert] button'));
    root.querySelector<HTMLButtonElement>('[role=alert] button')!.click();
    await waitUntil(() => root.textContent?.includes('No pending proposals.'));
    expect(root.querySelector('[role=alert]')).to.equal(null);
  });

  it('renders target content as text and binds acceptance to its digest', async () => {
    localStorage.setItem('accessToken', 'example-session');
    const proposed = '<strong>Untrusted target text</strong>';
    let applied = false;
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if (init?.method === 'POST') {
        expect(
          String(url).endsWith('/flow-change-proposals/example-digest/decision')
        ).to.equal(true);
        expect(JSON.parse(String(init.body))).to.deep.equal({
          decision: 'accept',
          note: 'Include build failures.',
        });
        applied = true;
        return Response.json({ status: 'applied', applied_revision: 4 });
      }
      return Response.json({
        proposals: applied
          ? []
          : [
              {
                digest: 'example-digest',
                flow_name: 'Build report',
                status: 'pending',
                document: {
                  base_revision: 3,
                  reason: 'Clarify the report.',
                  expected_outcome: 'More complete reports.',
                  evaluation_window_days: 7,
                  diff: [
                    {
                      field: 'prompt_template',
                      before: 'Report',
                      after: proposed,
                    },
                  ],
                  evidence: {
                    metric: 'runs',
                    value: 2,
                    runs: 2,
                    start: '2026-01-01',
                    end: '2026-01-08',
                  },
                },
              },
            ],
        next_after: null,
      });
    });
    const view = await fixture(
      html`<flow-proposals-view></flow-proposals-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => Boolean(root.querySelector('textarea')));
    expect(root.querySelectorAll('pre')[1].textContent).to.equal(proposed);
    expect(root.querySelector('pre strong')).to.equal(null);
    root.querySelector('textarea')!.value = 'Include build failures.';
    root.querySelector<HTMLButtonElement>('button[value="accept"]')!.click();
    await waitUntil(() =>
      root.querySelector('[role=status]')?.textContent?.includes('revision 4')
    );
    expect(fetch.calledThrice).to.equal(true);
  });
});
