import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { LitElement } from 'lit';
import { setViewport } from '@web/test-runner-commands';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { invalidateApiCaches } from '../api';
import {
  readInboxCounts,
  resetInboxCountForTest,
  type InboxRow,
} from '../console-inbox-item';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import type { InboxNeedsYou } from './inbox-needs-you';
import { needsYouLabel } from './inbox-needs-you';
import type { InboxAccess } from './inbox-access';
import './inbox-access';
import './inbox-needs-you';

const access: InboxRow = {
  id: 'access:req-7',
  kind: 'access',
  priority: 2,
  deadline: null,
  requested_at: new Date().toISOString(),
  decided_at: null,
  revision: 'r1',
  eligible: true,
  title: 'Member asks to use Lookup',
  detail: 'Support tools · Member',
  evidence: {
    request_id: 'req-7',
    person: 'Member',
    role: 'Member',
    tool_set: 'Support tools',
    requested: 'Lookup',
    reason: 'Customer asked for a cache purge',
    refused_case_id: 'case-3',
  },
  case_id: null,
  fingerprint: null,
  state: 'waiting',
};

function json(data: unknown): Response {
  return new Response(JSON.stringify(data), {
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('inbox-access', () => {
  it('opens the exact decided request without exposing its contents or offering a decision', async () => {
    const row = { ...access, eligible: false, state: 'decided' as const };
    const el = await fixture<InboxAccess>(
      html`<inbox-access .row=${row}></inbox-access>`
    );
    expect(el.shadowRoot!.querySelector('a')?.getAttribute('href')).to.equal(
      '/console/people/access?status=req-7'
    );
    expect(el.shadowRoot!.querySelector('sl-button')).not.to.exist;
    expect(el.shadowRoot!.textContent).not.to.include('Lookup');
  });

  it('reviews an agent request without linking to a tool approval', async () => {
    const row = {
      ...access,
      evidence: {
        ...access.evidence,
        agent_access: true,
        requested: 'Preloop agent',
        refused_case_id: null,
      },
    };
    const el = await fixture<InboxAccess>(
      html`<inbox-access .row=${row}></inbox-access>`
    );
    expect(el.shadowRoot!.textContent).to.contain('Review access');
    expect(el.shadowRoot!.textContent).not.to.contain('Give access');
    expect(el.shadowRoot!.querySelector('a')).not.to.exist;
  });

  it('names the person, the change and its consequence, then hands off', async () => {
    const el = await fixture<InboxAccess>(
      html`<inbox-access .row=${access}></inbox-access>`
    );
    const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Member · Member · Support tools');
    expect(text).to.contain(
      'Review whether Member can use Lookup under the shared rules.'
    );
    expect(el.shadowRoot!.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/approvals/case-3'
    );
    const handed = sinon.spy();
    el.addEventListener('inbox-access-decide', handed);
    el.shadowRoot!.querySelector<HTMLElement>('sl-button')!.click();
    expect(handed.firstCall.args[0].detail).to.include({
      requestId: 'req-7',
      approved: true,
    });
  });
});

describe('inbox-needs-you on Home', () => {
  let waiting: number;
  let delay: Promise<void> | undefined;
  let items: InboxRow[];

  const approval = (i: number): InboxRow => ({
    ...access,
    id: `approval:req-${i}`,
    kind: 'approvals',
    title: `Example agent asks ${i}`,
    evidence: {
      request_id: `req-${i}`,
      agent: 'Example agent',
      tool: 'example_write',
      can_approve: true,
      arguments_complete: true,
      arguments: { path: '/tmp/example' },
      status: 'pending',
    },
  });

  beforeEach(() => {
    delay = undefined;
    localStorage.setItem('accessToken', 'test-only');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      await delay;
      const url = String(input);
      if (!url.includes('/console/inbox/count')) await delay;
      if (url.includes('/console/inbox/count'))
        return json({ waiting, decided: 0, mine: 0, by_kind: {} });
      return json({ items, next_cursor: null });
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    resetInboxCountForTest();
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  /**
   * The shell already holds the routed count: the only time a count shapes
   * the placeholder, because it does so before the first paint. A count that
   * lands later leaves the placeholder alone until the rows arrive.
   */
  const knownCount = async () => {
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
    await readInboxCounts({});
  };

  const mount = async () => {
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await el.load();
    await el.updateComplete;
    return el;
  };

  for (const [viewport, width, tallest] of [
    [1440, 1080, 100],
    [820, 760, 130],
  ] as const)
    it(`keeps the height of three compact decisions as they replace rows shaped by a held count at ${viewport}`, async () => {
      await setViewport({ width: viewport, height: 900 });
      await loadShoelaceTokens();
      waiting = 3;
      items = [approval(1), approval(2), approval(3)];
      await knownCount();
      let finish!: () => void;
      delay = new Promise<void>((resolve) => {
        finish = resolve;
      });
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you style=${`width: ${width}px`}></inbox-needs-you>`
      );
      await waitUntil(
        () =>
          el.shadowRoot!.querySelectorAll('article.decision[data-skeleton-row]')
            .length === 3
      );
      const before = el.offsetHeight;
      finish();
      await el.load();
      await el.updateComplete;
      expect(el.shadowRoot!.querySelectorAll('inbox-decision')).to.have.length(
        3
      );
      for (const decision of el.shadowRoot!.querySelectorAll(
        'inbox-decision'
      )) {
        await decision.updateComplete;
        for (const button of decision.shadowRoot!.querySelectorAll('sl-button'))
          await (button as LitElement).updateComplete;
      }
      expect(el.offsetHeight).to.equal(before);
      // Compact rows: no reserved 10rem block per decision.
      for (const article of el.shadowRoot!.querySelectorAll('article'))
        expect((article as HTMLElement).offsetHeight).to.be.below(tallest);
    });

  it('renders nothing at zero', async () => {
    waiting = 0;
    items = [];
    const el = await mount();
    expect(el.shadowRoot!.querySelector('section')).to.equal(null);
    expect(el.hidden).to.equal(true);
    expect(el.offsetHeight).to.equal(0);
  });

  it('keeps amber to the slim header and the rows neutral', async () => {
    await loadShoelaceTokens();
    waiting = 3;
    items = [approval(1), approval(2), approval(3)];
    const el = await mount();
    const root = el.shadowRoot!;
    const header = root.querySelector<HTMLElement>('header')!;
    expect(header.offsetHeight).to.be.at.most(40);
    expect(header.querySelector('.dot')).to.exist;
    expect(
      getComputedStyle(root.querySelector('section')!).backgroundColor
    ).to.equal('rgba(0, 0, 0, 0)');
    // The rows carry no amber edge of their own: only the header does.
    expect(getComputedStyle(header).borderTopWidth).to.equal('1px');
    expect(
      getComputedStyle(root.querySelector('.rows')!).borderTopWidth
    ).to.equal('0px');
    expect(
      getComputedStyle(root.querySelector('.title strong')!).fontSize
    ).to.equal('14px');
  });

  it('shows the first three of many and says how many wait', async () => {
    waiting = 41;
    items = Array.from({ length: 10 }, (_, i) => approval(i));
    const el = await mount();
    expect(el.shadowRoot!.querySelectorAll('article')).to.have.length(3);
    expect(el.shadowRoot!.querySelector('.count')!.textContent).to.equal(
      '3 of 41 waiting'
    );
  });

  for (const count of [1, 3]) {
    it(`opens all ${count} items with inline Approve and Deny`, async () => {
      waiting = count;
      items = Array.from({ length: count }, (_, i) => approval(i));
      const el = await mount();
      const decisions = el.shadowRoot!.querySelectorAll('inbox-decision');
      expect(decisions).to.have.length(count);
      await decisions[0].updateComplete;
      expect(
        Array.from(decisions[0].shadowRoot!.querySelectorAll('sl-button')).map(
          (b) => b.textContent!.trim()
        )
      ).to.deep.equal(['Deny', 'Approve']);
      // The decision reads after its facts and the case link, as on the mock.
      expect(
        Array.from(
          decisions[0].shadowRoot!.querySelectorAll(
            '.actions a, .actions sl-button'
          )
        )
          .map((c) => c.textContent!.trim())
          .slice(0, 1)
      ).to.deep.equal(['Open case']);
      expect(el.shadowRoot!.querySelector('.count')!.textContent).to.equal(
        `${count} waiting`
      );
      expect(el.shadowRoot!.querySelectorAll('section')).to.have.length(1);
    });
  }

  it('keeps decisions and unsent reasons with the same request after refresh', async () => {
    waiting = 2;
    items = [approval(1), approval(2)];
    const el = await mount();
    const decisions = el.shadowRoot!.querySelectorAll('inbox-decision');
    items = [approval(2), approval(3)];
    await el.load();
    await el.updateComplete;
    const updated = el.shadowRoot!.querySelectorAll('inbox-decision');
    expect(updated[0] === decisions[1]).to.equal(true);
    expect(decisions[0].isConnected).to.equal(false);
    expect(updated[1] === decisions[0]).to.equal(false);
  });

  it('shows the first three of more, with View all opening the Inbox', async () => {
    waiting = 7;
    items = Array.from({ length: 7 }, (_, i) => approval(i));
    const el = await mount();
    expect(el.shadowRoot!.querySelectorAll('article')).to.have.length(3);
    expect(el.shadowRoot!.querySelector('.count')!.textContent).to.equal(
      '3 of 7 waiting'
    );
    const link = Array.from(el.shadowRoot!.querySelectorAll('a')).find(
      (a) => a.textContent === 'View all'
    )!;
    expect(link.getAttribute('href')).to.equal('/console/inbox');
    expect(needsYouLabel(3, 3)).to.equal('3 waiting');
  });

  it('keeps actionable price facts on one compact line on wide screens', async () => {
    await setViewport({ width: 1440, height: 900 });
    await loadShoelaceTokens();
    waiting = 3;
    items = [1, 2, 3].map((i) => ({
      ...approval(i),
      kind: 'limits',
      title: 'Example model needs a price',
      detail: 'Review unpriced requests',
      evidence: { price_gap: true, requests: 17 },
    }));
    const el = await mount();
    expect(el.shadowRoot!.textContent).to.contain('17 unpriced requests');
    expect(el.offsetHeight).to.be.at.most(180);
  });

  for (const [viewport, width, maxHeight] of [
    [820, 760, 180],
    [390, 358, 325],
  ] as const)
    it(`reserves the compact notice height from a count the shell holds at ${viewport}`, async () => {
      await setViewport({ width: viewport, height: 900 });
      await loadShoelaceTokens();
      let finish!: () => void;
      const pending = new Promise<void>((resolve) => {
        finish = resolve;
      });
      (window.fetch as sinon.SinonStub).callsFake(async (input) => {
        if (String(input).includes('/inbox/count'))
          return json({
            waiting: 41,
            by_kind: { limits: 41 },
            decided: 0,
            mine: 0,
          });
        await pending;
        return json({
          items: [1, 2, 3].map((i) => ({
            ...approval(i),
            kind: 'limits',
            title: 'Example model needs a price',
            detail: 'Review unpriced requests',
            evidence: { price_gap: true, requests: 34 },
          })),
          next_cursor: null,
        });
      });
      await knownCount();
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you style=${`width: ${width}px`}></inbox-needs-you>`
      );
      const root = el.shadowRoot!;
      await waitUntil(
        () => root.querySelectorAll('.reserved article.notice').length === 3
      );
      const reserved = el.offsetHeight;
      finish();
      await waitUntil(() => root.querySelector('.count'));
      expect(reserved).to.be.at.most(maxHeight);
      expect(el.offsetHeight).to.equal(reserved);
      expect(root.querySelector('.count')!.textContent).to.contain('3 of 41');
    });
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      if (String(input).includes('/inbox/count'))
        return json({
          waiting: 41,
          by_kind: { limits: 41 },
          decided: 0,
          mine: 0,
        });
      await pending;
      return json({
        items: [1, 2, 3].map((i) => ({
          ...approval(i),
          kind: 'limits',
          title: 'Example model needs a price',
          detail: 'Review unpriced requests',
          evidence: { price_gap: true, requests: 34 },
        })),
        next_cursor: null,
      });
    });
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you style="width: 760px"></inbox-needs-you>`
    );
    const root = el.shadowRoot!;
    await waitUntil(
      () => root.querySelectorAll('.reserved article.notice').length === 3
    );
    const reserved = el.offsetHeight;
    finish();
    await waitUntil(() => root.querySelector('.count'));
    expect(reserved).to.be.at.most(180);
    expect(el.offsetHeight).to.equal(reserved);
    expect(root.querySelector('.count')!.textContent).to.contain('3 of 41');
  });
});
