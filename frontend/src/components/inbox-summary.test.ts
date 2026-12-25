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

  it('states account decision counts on Decided', async () => {
    const element = await fixture<InboxSummary>(
      html`<inbox-summary mode="decided"></inbox-summary>`
    );
    await waitUntil(() =>
      element.shadowRoot!.querySelector('[data-stat-strip]')
    );
    const words = text(element);
    expect(words).to.contain('requests across the account');
    expect(words).to.contain('800 approved');
    expect(words).to.contain('200 denied');
    expect(words).to.contain('97 not answered');
    expect(words).to.contain('100 auto-approved');
    expect(words).to.contain('avg response 4m');
  });

  it('clears the strip and cached statistics on a membership switch', async () => {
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
    try {
      select('a');
      const first = await fixture<InboxSummary>(
        html`<inbox-summary mode="decided"></inbox-summary>`
      );
      await waitUntil(() => text(first).includes('800 approved'));
      stats = { ...STATS, approved: 130, human_approved: 30 };
      select('b');
      const next = await fixture<InboxSummary>(
        html`<inbox-summary mode="decided"></inbox-summary>`
      );
      await waitUntil(() => text(next).includes('30 approved'));
      expect(text(first)).not.to.include('800 approved');
    } finally {
      setConsoleSession(null);
    }
  });

  it('shows nothing without approval access', async () => {
    stats = null;
    const element = await fixture<InboxSummary>(
      html`<inbox-summary mode="decided"></inbox-summary>`
    );
    await waitUntil(() => fetchStub.called);
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('[data-stat-strip]')).not.to.exist;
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
