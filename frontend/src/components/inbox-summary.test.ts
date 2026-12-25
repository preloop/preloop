import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import './inbox-summary';
import {
  averageResponse,
  resetInboxStats,
  type InboxSummary,
} from './inbox-summary';

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const STATS = {
  total: 1200,
  pending: 3,
  approved: 900,
  declined: 200,
  expired: 97,
  cancelled: 0,
  human_approved: 800,
  human_declined: 200,
  auto_approved_by_bypass: 100,
  avg_response_minutes: 4,
  tools: [],
};

describe('inbox-summary', () => {
  let stats: unknown;
  let grants: unknown;
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    resetInboxStats();
    localStorage.setItem('accessToken', 'test-only');
    stats = STATS;
    grants = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (url.includes('/approval-requests/stats'))
        return stats === null
          ? json({ detail: 'Forbidden' }, 403)
          : json(stats);
      if (url.includes('/runner-flow-grants/') && init?.method === 'DELETE')
        return json({ id: 'grant-1' });
      if (url.includes('/runner-flow-grants')) return json(grants);
      return json({});
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });

  const text = (element: InboxSummary) =>
    element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  const decided = (counts: Record<string, unknown>) =>
    fixture<InboxSummary>(
      html`<inbox-summary
        mode="decided"
        .counts=${{ by_kind: {}, ...counts }}
      ></inbox-summary>`
    );

  it('names answers to workers apart from access decisions', async () => {
    const words = text(
      await decided({
        decided: 4,
        outcomes: { approved: 1, worker_answers: 2 },
      })
    );
    expect(words).to.contain('2 worker answers');
    expect(words).to.contain('1 access and extension decisions');
  });

  it('states how the listed decisions ended, in the scope of the list', async () => {
    const element = await decided({
      decided: 46,
      outcomes: {
        approved: 30,
        declined: 8,
        expired: 5,
        pending: 1,
        did_not_run: 2,
        auto: 4,
        by_person: 34,
        avg_response_minutes: 4,
      },
    });
    const words = text(element);
    expect(words).to.contain('30 approved');
    expect(words).to.contain('8 denied');
    expect(words).to.contain('5 not answered');
    expect(words).to.contain('1 waiting on others');
    // 46 rows: the two that are no approval are named, so the parts add up.
    expect(words).to.contain('2 access and extension decisions');
    expect(words).to.contain('2 of the approved did not run');
    expect(words).to.contain('4 approved without a person');
    expect(words).to.contain('34 decided by a person');
    expect(words).to.contain('answered in 4m on average');
    // The account totals have another scope and stay out.
    expect(words).not.to.contain('1,200');
    expect(words).not.to.contain('across the account');
  });

  it('shows no totals for an empty list or a server that sends none', async () => {
    for (const counts of [
      { decided: 0, outcomes: { approved: 3 } },
      { decided: 3 },
    ]) {
      const element = await decided(counts);
      expect(element.shadowRoot!.querySelector('[data-stat-strip]')).not.to
        .exist;
    }
  });

  it('warns on Waiting about chat and native delivery', async () => {
    stats = {
      ...STATS,
      has_native_delivery_warning: true,
      chat_delivery_failures: [
        {
          provider: 'slack',
          count: 2,
          since: '2026-12-01T10:00:00Z',
          reason: 'token_revoked',
        },
      ],
    };
    const element = await fixture<InboxSummary>(
      html`<inbox-summary mode="waiting"></inbox-summary>`
    );
    await waitUntil(() =>
      element.shadowRoot!.querySelector('[data-chat-delivery]')
    );
    expect(text(element)).to.contain(
      '2 approvals could not be delivered to Slack'
    );
    expect(element.shadowRoot!.querySelector('[data-native-delivery]')).to
      .exist;
    expect(element.shadowRoot!.querySelector('[data-stat-strip]')).not.to.exist;
    const grantCalls = () =>
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).includes('/runner-flow-grants'));
    expect(grantCalls()).to.have.length(0);
    element.mode = 'decided';
    await waitUntil(() => grantCalls().length === 1);
  });

  it('shows the native delivery warning only to people who decide', async () => {
    stats = { ...STATS, has_native_delivery_warning: true };
    const shown = async (permissions: string[]) => {
      setConsoleSession({
        enabled: true,
        permissions,
        cache: new ConsoleReadCache({
          scope: permissions.join(),
          account: 'a',
          person: 'member',
          effectivePerson: 'member',
          accessRevision: '1',
        }),
      });
      const element = await fixture<InboxSummary>(
        html`<inbox-summary mode="waiting" native-warning></inbox-summary>`
      );
      await element.updateComplete;
      return !!element.shadowRoot!.querySelector('[data-native-delivery]');
    };
    try {
      expect(await shown(['view_approvals'])).to.equal(false);
      expect(await shown(['view_approvals', 'decide_approvals'])).to.equal(
        true
      );
    } finally {
      setConsoleSession(null);
    }
  });

  it('forgets the delivery warning on a membership switch', async () => {
    const select = (scope: string) =>
      setConsoleSession({
        enabled: true,
        permissions: null,
        cache: new ConsoleReadCache({
          scope,
          account: scope,
          person: 'member',
          effectivePerson: 'member',
          accessRevision: '1',
        }),
      });
    const mount = () =>
      fixture<InboxSummary>(
        html`<inbox-summary mode="waiting"></inbox-summary>`
      );
    try {
      select('a');
      stats = { ...STATS, has_native_delivery_warning: true };
      const first = await mount();
      await waitUntil(() =>
        first.shadowRoot!.querySelector('[data-native-delivery]')
      );
      stats = STATS;
      select('b');
      const next = await mount();
      await first.updateComplete;
      await next.updateComplete;
      for (const element of [first, next])
        expect(element.shadowRoot!.querySelector('[data-native-delivery]')).not
          .to.exist;
    } finally {
      setConsoleSession(null);
    }
  });

  it('does not ask for runner grants the person may not read', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 'a',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: ['view_flows'], cache });
    try {
      await fixture<InboxSummary>(
        html`<inbox-summary mode="decided"></inbox-summary>`
      );
      await new Promise((resolve) => setTimeout(resolve, 30));
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/runner-flow-grants'))
      ).to.equal(false);
    } finally {
      setConsoleSession(null);
    }
  });

  it('lists and revokes runner flow grants on Decided', async () => {
    grants = [
      {
        id: 'grant-1',
        runner_id: 'r',
        runner_name: 'Build box',
        flow_id: 'f',
        flow_name: 'Nightly review',
        created_at: '2026-12-01T10:00:00Z',
      },
    ];
    const element = await fixture<InboxSummary>(
      html`<inbox-summary mode="decided"></inbox-summary>`
    );
    await waitUntil(() =>
      element.shadowRoot!.querySelector('[data-flow-grants]')
    );
    expect(text(element)).to.contain('Nightly review on Build box');
    element
      .shadowRoot!.querySelector<HTMLElement>('[data-flow-grants] sl-button')!
      .click();
    await waitUntil(
      () => !element.shadowRoot!.querySelector('[data-flow-grants]')
    );
    expect(
      fetchStub
        .getCalls()
        .some(
          (call) =>
            String(call.args[0]).includes('/runner-flow-grants/grant-1') &&
            call.args[1]?.method === 'DELETE'
        )
    ).to.equal(true);
  });

  it('formats the average response', () => {
    expect(averageResponse(null)).to.equal(null);
    expect(averageResponse(12)).to.equal('12m');
    expect(averageResponse(150)).to.equal('3h');
  });
});
