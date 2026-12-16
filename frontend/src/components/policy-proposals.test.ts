import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import './policy-proposals';

describe('Policy proposals', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'synthetic'));
  afterEach(() => {
    localStorage.removeItem('accessToken');
    sinon.restore();
  });
  it('shows the reviewed evidence and a stale conflict without retrying', async () => {
    const proposal = {
      id: 'sample',
      kind: 'policy_change',
      status: 'pending',
      summary: { added: 0, changed: 1, removed: 0, loosens: true },
      proposer: { api_key_id: 'example' },
      expires_at: new Date(Date.now() + 3600000).toISOString(),
      checks: { schema: 'passed', examples: [], warnings: [] },
      simulation: { days: 7, compared: 10, changed: 2, sampled: 10 },
      diff: {
        changes: [
          {
            path: '$.defaults',
            old_value: { unknown_tools: 'deny' },
            new_value: { unknown_tools: 'allow' },
          },
        ],
      },
    };
    const request = sinon.stub(window, 'fetch').callsFake(async (_, init) =>
      init?.method === 'POST'
        ? new Response(JSON.stringify({ detail: 'Policy changed' }), {
            status: 409,
          })
        : new Response(JSON.stringify([proposal]))
    );
    const el = await fixture(html`<policy-proposals></policy-proposals>`);
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('summary'));
    expect(root.textContent).to.contain('May loosen access');
    expect(root.textContent).to.contain('deny');
    expect(root.textContent).to.contain('allow');
    expect(root.textContent!.replace(/\s+/g, ' ')).to.contain('2 of 10');
    root.querySelector('details')!.open = true;
    root.querySelector<HTMLElement>('sl-button[variant="primary"]')!.click();
    await answerConfirmDialog(true);
    await waitUntil(() => root.textContent!.includes('Policy changed'));
    const decisions = request
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]).endsWith('/proposals/sample/apply') &&
          call.args[1]?.method === 'POST'
      );
    expect(decisions).to.have.length(1);
  });
});
