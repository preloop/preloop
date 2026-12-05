import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './flow-proposals-view';

describe('flow proposal review', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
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
