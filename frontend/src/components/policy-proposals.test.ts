import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateUserProfileCache } from '../api';
import { deriveAttentionItems } from '../utils/attention';
import {
  publishAttentionSummary,
  readAttentionSummary,
  withLiveApprovalCount,
} from '../utils/attention-summary';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import './policy-proposals';

describe('Policy proposals', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'synthetic'));
  afterEach(() => {
    invalidateUserProfileCache();
    publishAttentionSummary(null);
    resetConfirmDialogForTests();
    localStorage.removeItem('accessToken');
    sinon.restore();
  });
  const proposal = {
    id: 'sample',
    kind: 'policy_change' as const,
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

  for (const supplied of [false, true]) {
    it(`refuses a changed login during confirmation (supplied: ${supplied})`, async () => {
      const request = sinon
        .stub(window, 'fetch')
        .callsFake(async () => Response.json([proposal]));
      const el = await fixture(
        html`<policy-proposals
          .proposal=${supplied ? proposal : undefined}
        ></policy-proposals>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => root.querySelector('summary'));
      root.querySelector('details')!.open = true;
      root.querySelector<HTMLElement>('sl-button[variant=primary]')!.click();
      localStorage.setItem('accessToken', 'other-session');
      await answerConfirmDialog(true);
      await el.updateComplete;
      expect(
        request
          .getCalls()
          .filter((call) =>
            String(call.args[0]).includes('/policies/proposals')
          )
      ).to.have.length(supplied ? 0 : 1);
      expect(root.querySelector('details')).to.be.null;
    });
  }

  for (const action of ['apply', 'decline']) {
    it('updates the Classic bell after a standalone ' + action, async () => {
      publishAttentionSummary(
        deriveAttentionItems({ policyProposals: [proposal] }).items
      );
      const variant = action === 'apply' ? 'primary' : 'danger';
      const endpoint = '/api/v1/policies/proposals';
      const request = sinon
        .stub(window, 'fetch')
        .callsFake(async () => Response.json({}));
      request
        .withArgs('/api/v1/auth/users/me')
        .resolves(Response.json({ permissions: ['manage_policies'] }));
      const reads = request.withArgs(endpoint + '?offset=0');
      reads.onFirstCall().resolves(Response.json([proposal]));
      let release!: (response: Response) => void;
      reads
        .onSecondCall()
        .returns(new Promise<Response>((resolve) => (release = resolve)));
      const el = await fixture(html`<policy-proposals></policy-proposals>`);
      const root = el.shadowRoot!;
      await waitUntil(() => root.querySelector('summary'));
      root.querySelector('details')!.open = true;
      root.querySelector<HTMLElement>(`sl-button[variant=${variant}]`)!.click();
      await answerConfirmDialog(true);
      await waitUntil(() => !root.querySelector('summary'));
      expect(withLiveApprovalCount(readAttentionSummary(), 2)?.total).to.equal(
        2
      );
      expect(
        request
          .getCalls()
          .filter((call) => call.args[1]?.method === 'POST')
          .map((call) => call.args[0])
      ).to.eql([endpoint + '/sample/' + action]);
      await waitUntil(() => reads.calledTwice);
      const next = { ...proposal, id: 'next' };
      release(
        Response.json([
          next,
          next,
          { ...proposal, expires_at: '2000-01-01T00:00:00Z' },
        ])
      );
      await waitUntil(() => readAttentionSummary()?.policyReviews === 1);
      expect(withLiveApprovalCount(readAttentionSummary(), 2)?.total).to.equal(
        3
      );
    });
  }

  it('does not send a decision after leaving the review during confirmation', async () => {
    const request = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json([proposal]));
    const el = await fixture(html`<policy-proposals></policy-proposals>`);
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('summary'));
    root.querySelector('details')!.open = true;
    root.querySelector<HTMLElement>('sl-button[variant="primary"]')!.click();
    await waitUntil(() =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]')
    );
    el.remove();
    await answerConfirmDialog(true);
    await el.updateComplete;
    expect(request.getCalls().filter((call) => call.args[1]?.method === 'POST'))
      .to.be.empty;
  });

  for (const retryable of [true, false]) {
    it(
      retryable
        ? 'keeps Apply available when the policy is busy'
        : 'shows the reviewed evidence and a stale conflict without retrying',
      async () => {
        const detail = retryable ? 'Policy busy' : 'Policy changed';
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
        const request = sinon
          .stub(window, 'fetch')
          .callsFake(async (_, init) =>
            init?.method === 'POST'
              ? new Response(JSON.stringify({ detail }), {
                  status: 409,
                  headers: retryable ? { 'Retry-After': '1' } : {},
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
        root
          .querySelector<HTMLElement>('sl-button[variant="primary"]')!
          .click();
        await answerConfirmDialog(true);
        await waitUntil(() => root.textContent!.includes(detail));
        expect(!!root.querySelector('sl-button[variant="primary"]')).to.equal(
          retryable
        );
        const decisions = request
          .getCalls()
          .filter(
            (call) =>
              String(call.args[0]).endsWith('/proposals/sample/apply') &&
              call.args[1]?.method === 'POST'
          );
        expect(decisions).to.have.length(1);
      }
    );
  }
});
