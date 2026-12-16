import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  INBOX_COUNT_EVENT,
  pendingDecision,
  resetInboxCountForTest,
  type InboxRow,
} from '../console-inbox-item';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import './inbox-needs-you';
import type { InboxNeedsYou } from './inbox-needs-you';

function row(i: number): InboxRow {
  return {
    id: `failure:flow-${i}:tool_error`,
    kind: 'failures',
    priority: 4,
    deadline: null,
    requested_at: new Date().toISOString(),
    decided_at: null,
    revision: '1',
    eligible: true,
    title: `Example flow ${i} failed`,
    detail: 'Tool error',
    evidence: {},
    case_id: null,
    fingerprint: null,
    state: 'waiting',
  } as InboxRow;
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('Needs you and the Inbox badge', () => {
  let badge: number | undefined;
  const onBadge = (event: Event) => {
    badge = (event as CustomEvent<number>).detail;
  };

  beforeEach(() => {
    badge = undefined;
    localStorage.setItem('accessToken', 'test-only');
    resetInboxCountForTest();
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    window.addEventListener(INBOX_COUNT_EVENT, onBadge);
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/inbox/count'))
        return json({ waiting: 5, decided: 0, mine: 0, by_kind: {} });
      return json({
        items: [1, 2, 3, 4, 5].map(row),
        next_cursor: null,
      });
    });
  });

  afterEach(() => {
    window.removeEventListener(INBOX_COUNT_EVENT, onBadge);
    setConsoleSession(null);
    resetInboxCountForTest();
    sinon.restore();
    localStorage.clear();
  });

  const label = (el: InboxNeedsYou) =>
    el.shadowRoot!.querySelector('.count')?.textContent ?? '';

  it('shows the same scoped count as the badge, through a pending decision', async () => {
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '3 of 5 waiting');
    expect(badge).to.equal(5);
    expect(el.shadowRoot!.querySelectorAll('article')).to.have.length(3);

    const settle = pendingDecision();
    await el.updateComplete;
    expect(badge).to.equal(4);
    expect(label(el)).to.equal('3 of 4 waiting');

    settle(true);
    await el.updateComplete;
    expect(badge).to.equal(5);
    expect(label(el)).to.equal('3 of 5 waiting');
  });

  it('heads View all at the unfiltered Waiting tab', async () => {
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el));
    expect(
      el.shadowRoot!.querySelector('header a')!.getAttribute('href')
    ).to.equal('/console/inbox');
  });
  it('routes unfinished setup to the compact agent notice alongside other work', async () => {
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      if (String(input).includes('/inbox/count'))
        return json({
          waiting: 1,
          decided: 0,
          mine: 0,
          by_kind: { failures: 1 },
        });
      return json({
        items: [
          {
            ...row(1),
            title: 'Resume setup',
            evidence: { source: 'agent', agent_id: 'a1' },
          },
        ],
        next_cursor: null,
      });
    });
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '1 waiting');
    expect(
      el.shadowRoot!.querySelectorAll('inbox-notice[compact]')
    ).to.have.length(1);
    expect(el.shadowRoot!.querySelectorAll('article')).to.have.length(1);
  });
});
