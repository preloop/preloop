import { setViewport } from '@web/test-runner-commands';
import { html, fixture, expect, nextFrame, waitUntil } from '@open-wc/testing';
import { replayText } from './rule-proposal-summary';
import { policyProposalPage } from '../policy-proposals-api';
import sinon from 'sinon';
import { invalidateUserProfileCache } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { deriveAttentionItems } from '../utils/attention';
import {
  publishAttentionSummary,
  readAttentionSummary,
  withLiveApprovalCount,
} from '../utils/attention-summary';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import { ConfirmDialog, resetConfirmDialogForTests } from './confirm-dialog';
import type { PolicyProposals } from './policy-proposals';
import './policy-proposals';

describe('Rule proposals', () => {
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

  it('distinguishes no calls, no changes and an incomplete replay', () => {
    const empty = { days: 7, sampled: 0, compared: 0, changed: 0 };
    expect(replayText(empty)).to.include('No recent calls');
    expect(replayText({ ...empty, sampled: 3 })).to.include('3 skipped');
    expect(replayText({ ...empty, sampled: 3, compared: 1 })).to.include(
      'No decisions would change in 1 checked'
    );
  });

  it('explains a conditional allowance and reports replay gaps', async () => {
    const row = {
      ...proposal,
      proposer_name: 'Editor',
      submitted_at: '2026-01-01T10:00:00Z',
      effect: {
        caller: 'All callers',
        decision: 'Conditional',
        risk: 'loosens',
        groups: [
          {
            server: 'Analytics',
            tools: ['write'],
            before: 'Ask Review',
            after: 'Depends on arguments',
          },
        ],
        branches: [
          {
            server: 'Analytics',
            tool: 'write',
            action: 'Allow',
            when: 'when count is above 2',
            condition: 'args.count > 2',
            description: 'Batch writes',
            before: 'Ask Review',
            otherwise: 'Ask Review',
          },
        ],
      },
      simulation: {
        days: 7,
        compared: 1,
        changed: 1,
        sampled: 2,
        changes: [
          { tool: 'write', before: 'require_approval', after: 'allow' },
        ],
      },
    };
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals expanded .proposal=${row}></policy-proposals>`
    );
    const root = view.shadowRoot!;
    for (const text of [
      'without approval',
      'Other calls',
      'Batch writes',
      '1 skipped',
      'Ask → Allow',
      'May loosen access',
    ])
      expect(root.textContent?.replace(/\s+/g, ' ')).to.contain(text);
    expect(
      root.querySelector('details:not([open]) code')?.textContent
    ).to.contain('args.count');
  });

  it('shows the signed-in reviewer their own channels', async () => {
    const row = {
      ...proposal,
      delivery: [{ channel: 'slack', state: 'sent', reason: null }],
    };
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals .proposal=${row}></policy-proposals>`
    );
    expect(view.shadowRoot!.textContent).to.contain('Slack · sent');
  });

  it('shows a failed delivery on the closed proposal summary', async () => {
    const row = {
      ...proposal,
      targets: ['lookup'],
      submitted_at: new Date().toISOString(),
      reviewer_notified: false,
    };
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals .proposal=${row}></policy-proposals>`
    );
    const root = view.shadowRoot!;
    expect(root.querySelector('summary')!.textContent).to.contain(
      'No reviewer was notified'
    );
    view.proposal = { ...row, reviewer_notified: true };
    await view.updateComplete;
    expect(root.textContent).not.to.contain('No reviewer was notified');
  });

  it('uses the independent reviewer queue for attention and keeps own proposals findable', async () => {
    const row = { ...proposal, id: 'abcdef01', own_proposal: true };
    const request = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json([row]));
    const page = await policyProposalPage({});
    expect(request.firstCall.args[0].toString()).to.include('decidable=true');
    expect(page.pending).to.be.empty;
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals prefix="abcdef"></policy-proposals>`
    );
    await waitUntil(() =>
      view.shadowRoot!.textContent!.includes('Your proposals')
    );
    expect(view.shadowRoot!.textContent).to.include('Another reviewer');
  });

  it('links changed edits to the proposal editor without one-click resubmission', async () => {
    const row = { ...proposal, status: 'conflict', rule_changed: true };
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals expanded .proposal=${row}></policy-proposals>`
    );
    expect(view.shadowRoot!.textContent).to.include(
      'Ask the proposer to reopen the rule'
    );
    view.proposal = {
      ...row,
      reopen_rule: { rule_id: 'existing' },
    } as typeof view.proposal;
    await view.updateComplete;
    const link = view.shadowRoot!.querySelector('sl-button[href]')!;
    expect(link.textContent).to.contain('Reopen the rule');
    expect(link.getAttribute('href')).to.contain(
      'intent=propose&rule=existing&reopen=sample'
    );
    expect(view.shadowRoot!.textContent).not.to.contain('Resubmit for review');
  });

  it('guides both sides when the original rule is unavailable', async () => {
    const row = { ...proposal, status: 'conflict', rule_unavailable: true };
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals expanded .proposal=${row}></policy-proposals>`
    );
    const root = view.shadowRoot!;
    expect(root.textContent).to.contain('the original rule is unavailable');
    expect(root.textContent).not.to.contain('resubmit');
    view.proposal = {
      ...row,
      targets: ['lookup'],
      submitted_at: new Date().toISOString(),
    };
    await view.updateComplete;
    expect(root.textContent).to.contain('propose a new rule if needed');
    expect(root.textContent).not.to.match(
      /Reopen the rule|Resubmit for review/
    );
  });

  it('separates the default from the sample of past calls', async () => {
    const row = {
      ...proposal,
      summary: { added: 1, removed: 0, changed: 0, loosens: false },
      simulation: { ...proposal.simulation, changed: 0 },
      effect: {
        caller: 'All callers',
        decision: 'Ask',
        recipient: 'Review',
        cadence: '',
        risk: 'tightens',
        groups: [
          {
            server: 'Billing',
            tools: ['refund'],
            before: 'Allowed by default',
            after: 'Ask Review every call',
          },
        ],
      },
    };
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals expanded .proposal=${row}></policy-proposals>`
    );
    const text = view.shadowRoot!.textContent!;
    expect(text).to.include(
      'Currently allowed by default → will ask Review every call'
    );
    expect(text).to.include('No decisions would change');
    expect(text).not.to.include('Impact unknown');
  });

  it('explains an account-wide approval change', async () => {
    const row = {
      ...proposal,
      summary: { ...proposal.summary, loosens: false },
      effect: {
        caller: 'All callers',
        decision: 'Ask',
        recipient: 'Review',
        cadence: '',
        risk: 'reroutes',
        groups: [
          {
            server: 'Billing',
            tools: ['lookup', 'refund'],
            before: 'Ask Review using route defaults',
            after: 'Ask Review every call',
          },
        ],
      },
    };
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals expanded .proposal=${row}></policy-proposals>`
    );
    const headline = view.shadowRoot!.querySelector('.headline')!.textContent!;
    expect(headline).to.include(
      'Change who approves or how often for 2 Billing tools at account level.'
    );
    expect(headline).to.include('Still needs approval');
    expect(headline).not.to.include('their own calls');
  });

  it('allows a proposer who cannot review their batch to withdraw it', async () => {
    const row = {
      ...proposal,
      own_proposal: true,
      can_withdraw: true,
      diff: {
        changes: [
          ...proposal.diff.changes,
          { ...proposal.diff.changes[0], path: 'second tool' },
        ],
      },
    };
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals expanded .proposal=${row}></policy-proposals>`
    );
    expect(view.shadowRoot!.querySelectorAll('.diff')).to.have.length(2);
    expect(view.shadowRoot!.textContent).to.include('Another reviewer');
    const actions = view.shadowRoot!.querySelectorAll('.actions sl-button');
    expect(Array.from(actions, (button) => button.textContent?.trim())).to.eql([
      'Withdraw',
    ]);
  });

  for (const status of ['conflict', 'declined']) {
    it(`resubmits a ${status} request for a separate review`, async () => {
      const row = {
        ...proposal,
        status,
        targets: ['Only member · Payments · lookup'],
        submitted_at: new Date().toISOString(),
        can_resubmit: true,
      };
      const request = sinon
        .stub(window, 'fetch')
        .callsFake(async () =>
          Response.json(
            { id: 'replacement', status: 'pending' },
            { status: 201 }
          )
        );
      const view = await fixture<PolicyProposals>(
        html`<policy-proposals
          mine
          expanded
          .proposal=${row}
        ></policy-proposals>`
      );
      const root = view.shadowRoot!;
      const button = root.querySelector<HTMLElement>('.actions sl-button')!;
      expect(button.textContent).to.include('Resubmit for review');
      button.click();
      const confirmation = await answerConfirmDialog(true);
      expect(confirmation).to.include('until another reviewer approves');
      await waitUntil(() => !!root.querySelector('.receipt'));
      expect(root.querySelector('.receipt a')?.getAttribute('href')).to.include(
        '?proposal=replacement'
      );
      const writes = request
        .getCalls()
        .filter((call) => call.args[1]?.method === 'POST');
      expect(writes).to.have.length(1);
      expect(String(writes[0].args[0])).to.include(
        '/proposals/sample/resubmit'
      );
      expect(writes[0].args[1]?.body).to.equal(undefined);
    });
  }

  it('shows the next step when reopening a conflict', async () => {
    const row = { ...proposal, status: 'conflict' };
    const view = await fixture<PolicyProposals>(
      html`<policy-proposals expanded .proposal=${row}></policy-proposals>`
    );
    expect(
      view.shadowRoot!.querySelector('[role=alert]')!.textContent
    ).to.include('Ask the proposer to check the current rules and resubmit');
  });

  describe('review deadlines', () => {
    const start = Date.UTC(2030, 0, 1);
    const expires = (ms: number): string => new Date(start + ms).toISOString();
    const first = { ...proposal, expires_at: expires(15000) };
    const later = { ...proposal, id: 'later', expires_at: expires(30000) };
    let clock: sinon.SinonFakeTimers;
    let cache: ConsoleReadCache;

    // Let the response body settle without advancing the review clock.
    async function finishRead(el: PolicyProposals): Promise<void> {
      while (el.isConnected && el['loading']) await nextFrame();
      await el.updateComplete;
    }

    beforeEach(() => {
      clock = sinon.useFakeTimers({
        now: start,
        toFake: ['Date', 'setTimeout', 'clearTimeout'],
      });
      cache = new ConsoleReadCache({
        person: 'member',
        effectivePerson: 'member',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      });
    });

    afterEach(() => {
      setConsoleSession(null);
      cache.dispose();
      clock.restore();
    });

    for (const enabled of [false, true]) {
      for (const linked of [true, false]) {
        it(`retires both choices in ${enabled ? 'New' : 'Classic'} ${linked ? 'detail' : 'queue'}`, async () => {
          setConsoleSession({
            enabled,
            cache,
            permissions: ['manage_policies'],
          });
          const read = sinon
            .stub(window, 'fetch')
            .resolves(Response.json([first]));
          const el = await fixture<PolicyProposals>(
            html`<policy-proposals
              .cache=${enabled ? cache : undefined}
              .focusId=${linked ? first.id : null}
            ></policy-proposals>`
          );
          await finishRead(el);
          const details = el.shadowRoot!.querySelector('details')!;
          expect(details.open).to.equal(linked);
          expect(
            details.querySelector('[role=status]')?.getAttribute('title')
          ).to.equal(first.expires_at);
          expect(
            details.querySelectorAll('sl-button:not([disabled])')
          ).to.have.length(2);
          await clock.tickAsync(25000);
          expect(details.querySelector('sl-button')).to.be.null;
          expect(details.querySelector('summary')!.textContent).to.match(
            /expired/i
          );
          expect(details.open).to.equal(linked);
          expect(details.textContent).to.contain('$.defaults');
          expect(read.calledOnce).to.be.true;
          expect(read.firstCall.args[1]?.method ?? 'GET').to.equal('GET');
        });
      }
    }

    it('schedules successive deadlines and moves only displaced focus', async () => {
      sinon.stub(window, 'fetch').resolves(Response.json([later, first]));
      const el = await fixture<PolicyProposals>(
        html`<policy-proposals expanded></policy-proposals>`
      );
      await finishRead(el);
      await clock.tickAsync(14999);
      const [last, next] = el.shadowRoot!.querySelectorAll('sl-card > details');
      const button = next.querySelector<HTMLElement>('sl-button')!;
      button.focus();
      expect(el.shadowRoot!.activeElement).to.equal(button);
      await clock.tickAsync(1);
      expect(next.querySelector('sl-button')).to.be.null;
      expect(el.shadowRoot!.activeElement).to.equal(
        next.querySelector('summary')
      );
      expect(last.querySelectorAll('sl-button:not([disabled])')).to.have.length(
        2
      );
      await clock.tickAsync(15000);
      expect(last.querySelector('sl-button')).to.be.null;
      expect(el.shadowRoot!.activeElement).to.equal(
        next.querySelector('summary')
      );
    });

    it('checks a supplied row on first paint and preserves server history', async () => {
      clock.setSystemTime(start + 15000);
      const el = await fixture<PolicyProposals>(
        html`<policy-proposals .proposal=${first}></policy-proposals>`
      );
      expect(el.shadowRoot!.querySelector('sl-button')).to.be.null;
      expect(el.shadowRoot!.textContent).to.match(/expired/i);
      el.proposal = { ...first, status: 'applied' };
      await el.updateComplete;
      expect(el.shadowRoot!.textContent).to.contain('applied');
      expect(el.shadowRoot!.textContent).not.to.match(/expired/i);
    });

    it('keeps an in-flight result distinct from local expiry', async () => {
      const el = await fixture<PolicyProposals>(
        html`<policy-proposals expanded .proposal=${first}></policy-proposals>`
      );
      // Project the waiting and completed states without sending a decision.
      el['busy'] = first;
      await clock.tickAsync(15000);
      expect(el.shadowRoot!.querySelector('sl-button')).to.be.null;
      expect(el.shadowRoot!.textContent).to.contain('Recording decision');
      expect(el.shadowRoot!.textContent).not.to.match(/expired/i);
      el['conflict'] = { ...first, status: 'conflict' };
      el['busy'] = undefined;
      await el.updateComplete;
      expect(el.shadowRoot!.textContent).to.contain('Conflict');
      expect(el.shadowRoot!.textContent).not.to.match(/expired/i);
    });

    it('clears an aging cached review on refusal and stays empty on return', async () => {
      setConsoleSession({
        enabled: true,
        cache,
        permissions: ['manage_policies'],
      });
      const read = sinon.stub(window, 'fetch');
      read.onFirstCall().resolves(Response.json([first]));
      let release!: (response: Response) => void;
      read
        .onSecondCall()
        .returns(new Promise((resolve) => (release = resolve)));
      const review = (): Promise<PolicyProposals> =>
        fixture<PolicyProposals>(
          html`<policy-proposals
            .cache=${cache}
            .focusId=${first.id}
          ></policy-proposals>`
        );
      const original = await review();
      await finishRead(original);
      original.remove();
      const el = await review();
      const root = el.shadowRoot!;
      expect(root.querySelectorAll('sl-button[disabled]')).to.have.length(2);
      await clock.tickAsync(15000);
      expect(root.querySelector('sl-button')).to.be.null;
      release(Response.json({}, { status: 403 }));
      await finishRead(el);
      window.dispatchEvent(new Event('pageshow'));
      await el.updateComplete;
      expect(root.querySelector('details')).to.be.null;
      expect(root.textContent).to.contain('cannot review');
      expect(read.calledTwice).to.be.true;
    });

    it('catches up on resume without a timer tick and stops on disposal', async () => {
      setConsoleSession({
        enabled: true,
        cache,
        permissions: ['manage_policies'],
      });
      const el = await fixture<PolicyProposals>(
        html`<policy-proposals .proposal=${first}></policy-proposals>`
      );
      clock.setSystemTime(start + 25000);
      document.dispatchEvent(new Event('visibilitychange'));
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('sl-button')).to.be.null;
      el.proposal = later;
      await el.updateComplete;
      expect(el.shadowRoot!.querySelectorAll('sl-button')).to.have.length(2);
      cache.dispose();
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('details')).to.be.null;
      const update = sinon.spy(el, 'requestUpdate');
      window.dispatchEvent(new Event('focus'));
      await clock.tickAsync(30000);
      expect(update.called).to.be.false;
    });

    it('withholds the review on a changed grant before showing expiry', async () => {
      setConsoleSession({
        enabled: true,
        cache,
        permissions: ['manage_policies'],
      });
      const el = await fixture<PolicyProposals>(
        html`<policy-proposals .proposal=${first}></policy-proposals>`
      );
      setConsoleSession({ enabled: true, cache, permissions: [] });
      await clock.tickAsync(15000);
      expect(el.shadowRoot!.querySelector('details')).to.be.null;
    });

    it('refuses a stale trigger before asking and rechecks on dialog return', async () => {
      const ask = sinon
        .stub(ConfirmDialog.prototype, 'ask')
        .callsFake(async () => {
          clock.setSystemTime(start + 30000);
          return false;
        });
      const el = await fixture<PolicyProposals>(
        html`<policy-proposals expanded .proposal=${first}></policy-proposals>`
      );
      clock.setSystemTime(start + 15000);
      el.shadowRoot!.querySelector<HTMLElement>(
        'sl-button[variant=primary]'
      )!.click();
      await el.updateComplete;
      expect(ask.called).to.be.false;
      expect(el.shadowRoot!.querySelector('sl-button')).to.be.null;
      el.proposal = later;
      await el.updateComplete;
      el.shadowRoot!.querySelector<HTMLElement>(
        'sl-button[variant=danger]'
      )!.click();
      await clock.tickAsync(0);
      expect(ask.calledOnce).to.be.true;
      expect(el.shadowRoot!.querySelector('sl-button')).to.be.null;
    });

    it('retires an unanswered question and restores focus to its summary', async () => {
      const ask = sinon
        .stub(ConfirmDialog.prototype, 'ask')
        .callsFake(
          ({ signal }) =>
            new Promise<boolean>((resolve) =>
              signal?.addEventListener('abort', () => resolve(false))
            )
        );
      const el = await fixture<PolicyProposals>(
        html`<policy-proposals expanded .proposal=${first}></policy-proposals>`
      );
      const button = el.shadowRoot!.querySelector<HTMLElement>('sl-button')!;
      button.focus();
      button.click();
      expect(ask.firstCall.args[0].returnFocusOnCancel).to.equal(button);
      await clock.tickAsync(15000);
      expect(ask.firstCall.args[0].signal?.aborted).to.be.true;
      expect(el.shadowRoot!.activeElement).to.equal(
        el.shadowRoot!.querySelector('summary')
      );
    });
  });

  for (const supplied of [false, true]) {
    it(`refuses a changed login during confirmation (supplied: ${supplied})`, async () => {
      const request = sinon
        .stub(window, 'fetch')
        .callsFake(async () => Response.json([proposal]));
      const el = await fixture<PolicyProposals>(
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
      const refresh = request.withArgs(endpoint + '?offset=0&decidable=true');
      refresh
        .onFirstCall()
        .returns(new Promise<Response>((resolve) => (release = resolve)));
      const el = await fixture(html`<policy-proposals></policy-proposals>`);
      const root = el.shadowRoot!;
      await waitUntil(() => root.querySelector('summary'));
      root.querySelector('details')!.open = true;
      root.querySelector<HTMLElement>(`sl-button[variant=${variant}]`)!.click();
      await answerConfirmDialog(
        true,
        action === 'decline' ? 'Please revise' : undefined
      );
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
      await waitUntil(() => refresh.calledOnce);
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

  it('closes the unanswered question when leaving a standalone review', async () => {
    const request = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json([proposal]));
    const el = await fixture<PolicyProposals>(
      html`<policy-proposals></policy-proposals>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('summary'));
    root.querySelector('details')!.open = true;
    root.querySelector<HTMLElement>('sl-button[variant="primary"]')!.click();
    const dialog = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]');
    await waitUntil(dialog);
    el.remove();
    await waitUntil(() => !dialog());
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
        expect(root.textContent!.includes('Ask the proposer')).to.equal(
          !retryable
        );
      }
    );
  }

  for (const enabled of [false, true]) {
    it(`reviews an exact proposal at phone width in ${enabled ? 'New' : 'Classic'}`, async () => {
      await setViewport({ width: 390, height: 844 });
      const cache = new ConsoleReadCache({
        person: 'person',
        effectivePerson: 'person',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      });
      setConsoleSession({ enabled, cache, permissions: ['manage_policies'] });
      try {
        const row = {
          ...proposal,
          id: 'abcdef12-0000-4000-8000-000000000001',
          proposer_name: 'Jane Doe',
          summary: { added: 29, changed: 0, removed: 0, loosens: false },
          effect: {
            caller: 'Billing operator',
            decision: 'Ask',
            recipient: 'Billing operator',
            cadence: 'every call',
            risk: 'reroutes',
            caller_approves: true,
            groups: [
              {
                server: 'Billing',
                tools: Array.from({ length: 29 }, (_, i) => 'tool_' + i),
                before: 'Ask Review using route defaults',
                after: 'Ask Billing operator every call',
              },
            ],
          },
          simulation: { days: 0, sampled: 0, compared: 0, changed: 0 },
        };
        const request = sinon
          .stub(window, 'fetch')
          .callsFake(async (_, opts) =>
            opts?.method === 'POST'
              ? Response.json({ detail: 'Route changed' }, { status: 409 })
              : Response.json([row])
          );
        const el = await fixture<PolicyProposals>(
          html`<policy-proposals
            prefix="abcdef12"
            .cache=${enabled ? cache : undefined}
          ></policy-proposals>`
        );
        const root = el.shadowRoot!;
        await waitUntil(() => root.querySelector('details[open]'));
        expect(String(request.firstCall.args[0])).to.include('prefix=abcdef12');
        expect(root.textContent).to.include('1 proposal');
        const summary = root.querySelector('summary')!.textContent!;
        for (const label of [
          'Ask',
          'Billing',
          '29',
          'Billing operator',
          'Jane Doe',
          '#abcdef12',
          'Expires',
        ])
          expect(summary).to.contain(label);
        expect(root.textContent).to.include('No past calls checked');
        expect(root.textContent).to.include('Still needs approval');
        expect(root.textContent).to.include(
          'The caller approves their own calls'
        );
        expect(root.textContent).to.include('Ask Review using route defaults');
        expect(root.textContent).to.include('Ask Billing operator every call');
        expect(root.textContent).not.to.match(
          /Impact unknown|May loosen access|0 of 0|Member [0-9a-f]{8}/
        );
        const tools = root.querySelector('details details')!;
        tools.open = true;
        const last = tools.querySelector('li:last-child')!;
        last.scrollIntoView({ block: 'center' });
        await nextFrame();
        const actions = root.querySelector('.actions')!;
        expect(getComputedStyle(actions).position).to.equal('sticky');
        expect(actions.getBoundingClientRect().bottom).to.be.at.most(845);
        expect(
          root.querySelector('.headline')!.getBoundingClientRect().top
        ).to.be.at.least(-1);
        expect(el.scrollWidth).to.be.at.most(390);
        actions.querySelector<HTMLElement>('sl-button')!.click();
        const question = await answerConfirmDialog(true);
        expect(question).to.include('Apply 29 rules for Billing operator');
        expect(question).to.include('The caller approves their own calls');
        await waitUntil(
          () => root.activeElement?.getAttribute('role') === 'alert'
        );
        expect(root.querySelector('.actions')!.textContent).to.include(
          'Route changed'
        );
        expect(root.textContent).to.include('Compare');
        expect(root.textContent).to.include('Request an update');
      } finally {
        setConsoleSession(null);
        cache.dispose();
        await setViewport({ width: 1280, height: 800 });
      }
    });
  }

  it('keeps colliding references collapsed until the reviewer chooses one', async () => {
    const rows = ['abcd1234', 'abcd5678'].map((id) => ({ ...proposal, id }));
    sinon.stub(window, 'fetch').resolves(Response.json(rows));
    const el = await fixture<PolicyProposals>(
      html`<policy-proposals prefix="abcd"></policy-proposals>`
    );
    await waitUntil(
      () => el.shadowRoot!.querySelectorAll('sl-card > details').length === 2
    );
    expect(el.shadowRoot!.querySelector('details[open]')).to.be.null;
  });
});
