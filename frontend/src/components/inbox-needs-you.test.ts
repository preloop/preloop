import {
  expect,
  fixture,
  fixtureSync,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import {
  INBOX_COUNT_EVENT,
  pendingDecision,
  readInboxCounts,
  resetInboxCountForTest,
  type InboxRow,
} from '../console-inbox-item';
import { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession, setConsoleSession } from '../console-session';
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

  it('links to the setup command in Inbox instead of copying it unseen from Home', async () => {
    const agent = {
      ...row(1),
      title: 'Monitor',
      detail: 'Setup incomplete',
      id: 'agent:one',
      fingerprint: 'incomplete',
      evidence: {
        source: 'agent',
        agent_id: 'one',
        agent_kind: 'codex',
        onboarding_state: 'incomplete',
        can_manage: true,
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).endsWith('/inbox/count')
          ? {
              scope: 'one',
              waiting: 1,
              count: 0,
              decided: 0,
              mine: 0,
              by_kind: { failures: 1 },
            }
          : { scope: 'one', items: [agent], next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('inbox-notice'));
    const body = el.shadowRoot!.querySelector('inbox-notice')!.shadowRoot!;
    expect(body.textContent).not.to.contain('preloop agents onboard');
    expect(body.querySelector('sl-copy-button')).to.equal(null);
    expect(body.textContent).not.to.contain('Snooze');
    const links = [...body.querySelectorAll('a')];
    expect(links[0].getAttribute('href')).to.equal('/console/agents/one');
    const setup = links.find((a) => a.textContent === 'Setup command')!;
    expect(setup.getAttribute('href')).to.equal(
      '/console/inbox?item=agent%3Aone'
    );
    expect(setup.getAttribute('aria-label')).to.contain('shown in Inbox');
    // The title shares the line with the links: it is slotted into the head.
    const slot = body.querySelector(
      '.head slot[name="title"]'
    ) as HTMLSlotElement;
    expect(slot.assignedElements()[0].textContent).to.contain('Monitor');
    expect(badge).to.equal(1);
  });

  it('retains the partial count and pending adjustment on refresh', async () => {
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '3 of 5 waiting');
    const settle = pendingDecision();
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 7, partial: true, decided: 0, mine: 0, by_kind: {} }
          : { items: [row(1)], next_cursor: null }
      )
    );
    await el.load();
    await el.updateComplete;
    expect(badge).to.equal(6);
    expect(label(el)).to.equal('At least 6 waiting');
    settle(true);
    await el.updateComplete;
    expect(label(el)).to.equal('At least 7 waiting');
    setConsoleSession(null);
    await el.updateComplete;
    expect(label(el)).to.equal('');
    expect(badge).to.equal(0);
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

  it('dates the last failure from the failed request, independently of later activity', async () => {
    const old = new Date(Date.now() - 200 * 24 * 3600 * 1000).toISOString();
    const agent = {
      ...row(1),
      id: 'agent:two',
      title: 'Builder',
      requested_at: new Date().toISOString(),
      evidence: {
        source: 'agent',
        agent_id: 'two',
        agent_kind: 'codex',
        failed: 2,
        total: 9,
        started_at: new Date(Date.parse(old) - 3600000).toISOString(),
        last_failed_at: old,
        session_id: 's1',
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 1, decided: 0, mine: 0, by_kind: { failures: 1 } }
          : { items: [agent], next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('inbox-notice'));
    const time = el.shadowRoot!.querySelector('.title time')!;
    expect(time.textContent).to.match(/^last failed /);
    expect(time.getAttribute('datetime')).to.equal(old);
    const notice = el.shadowRoot!.querySelector('inbox-notice')!;
    await notice.updateComplete;
    expect(
      notice
        .shadowRoot!.querySelector('p.short')!
        .textContent!.replace(/\s+/g, ' ')
    ).to.contain('2 of 9 requests failed. Last session started');
    expect(
      notice.shadowRoot!.querySelector('p.short time')?.getAttribute('datetime')
    ).to.equal(agent.evidence.started_at);
  });

  it('never dates a failure from the session or the queue timestamp', async () => {
    const old = '2020-01-01T00:00:00Z';
    const item = {
      ...row(1),
      requested_at: old,
      evidence: {
        source: 'agent',
        agent_id: 'monitor',
        failed: 1,
        total: 2,
        started_at: old,
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 1, by_kind: { failures: 1 } }
          : { items: [item], next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '1 waiting');
    expect(el.shadowRoot!.querySelectorAll('.title time')).to.have.length(0);
  });

  it('reserves compact failure rows on first arrival before the page resolves', async () => {
    const counts = { waiting: 11, by_kind: { failures: 11 } };
    (window.fetch as sinon.SinonStub).callsFake(async () => json(counts));
    await readInboxCounts({});
    const page = Promise.withResolvers<Response>();
    (window.fetch as sinon.SinonStub).callsFake((input) =>
      String(input).includes('/inbox/count')
        ? Promise.resolve(json(counts))
        : page.promise
    );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await el.updateComplete;
    const reserved = el.shadowRoot!.querySelectorAll('article.agent').length;
    page.resolve(json({ items: [row(1)], next_cursor: null }));
    await waitUntil(() => label(el) === '1 of 11 waiting');
    expect(reserved).to.equal(3);
    expect(el.shadowRoot!.querySelectorAll('article.notice')).to.have.length(1);
  });

  for (const width of [358, 680, 1100])
    it(`reserves three discovery rows at their arrived height at ${width} px`, async () => {
      const discovery = (i: number): InboxRow =>
        ({
          ...row(i),
          id: `discovery:claude_code:skill:example-${i}`,
          kind: 'discoveries',
          title: `Example skill ${i} loaded on 3 devices`,
          evidence: {
            agent_kind: 'claude_code',
            extension_kind: 'skill',
            extension_id: `example-${i}`,
            name: `Example skill ${i}`,
            versions: ['1.0.3'],
            sources: ['Project settings'],
            devices: 3,
            people: 2,
            device_refs: ['Laptop A', 'Laptop B', 'Builder'],
            approval_state: 'unknown',
            effective_state: 'unknown',
            review_id: `r${i}`,
            last_seen_at: new Date().toISOString(),
          },
        }) as InboxRow;
      const counts = { waiting: 3, by_kind: { discoveries: 3 } };
      (window.fetch as sinon.SinonStub).callsFake(async () => json(counts));
      await readInboxCounts({});
      const page = Promise.withResolvers<Response>();
      (window.fetch as sinon.SinonStub).callsFake((input) =>
        String(input).includes('/inbox/count')
          ? Promise.resolve(json(counts))
          : page.promise
      );
      const el = fixtureSync<InboxNeedsYou>(
        html`<inbox-needs-you
          style=${`display:block;width:${width}px`}
        ></inbox-needs-you>`
      );
      await el.updateComplete;
      const rows = () => [...el.shadowRoot!.querySelectorAll('article')];
      const reserved = rows().map((a) => a.getBoundingClientRect().height);
      expect(rows().every((a) => a.classList.contains('discovery'))).to.equal(
        true
      );
      page.resolve(
        json({ items: [1, 2, 3].map(discovery), next_cursor: null })
      );
      await waitUntil(() => label(el) === '3 waiting');
      await new Promise(requestAnimationFrame);
      const arrived = rows().map((a) => a.getBoundingClientRect().height);
      expect(arrived).to.have.length(3);
      arrived.forEach((h, i) => {
        // The placeholder follows the row's own shape: no fixed tall block.
        expect(Math.abs(h - reserved[i]), `row ${i}`).to.be.below(24);
        expect(h).to.be.below(width < 640 ? 150 : 110);
      });
    });

  for (const width of [358, 680, 1100])
    it(`stacks a discovery placeholder's fact lines like one paragraph at ${width} px`, async () => {
      const counts = { waiting: 1, by_kind: { discoveries: 1 } };
      (window.fetch as sinon.SinonStub).callsFake(async () => json(counts));
      await readInboxCounts({});
      const page = Promise.withResolvers<Response>();
      (window.fetch as sinon.SinonStub).callsFake((input) =>
        String(input).includes('/inbox/count')
          ? Promise.resolve(json(counts))
          : page.promise
      );
      const el = fixtureSync<InboxNeedsYou>(
        html`<inbox-needs-you
          style=${`display:block;width:${width}px`}
        ></inbox-needs-you>`
      );
      await el.updateComplete;
      // The facts arrive as one wrapping line of text, with no space
      // between its lines: the bars that stand for them leave none either.
      const lines = [
        ...el.shadowRoot!.querySelectorAll('article.discovery span.line'),
      ]
        .map((line) => line.getBoundingClientRect())
        .filter((box) => box.height > 0);
      expect(lines.length).to.be.at.least(2);
      for (let i = 1; i < lines.length; i++)
        expect(lines[i].top - lines[i - 1].bottom).to.be.closeTo(0, 0.01);
      page.resolve(json({ items: [], next_cursor: null }));
    });

  it('reserves three compact rows before the count, which only grow', async () => {
    const count = Promise.withResolvers<Response>();
    const page = Promise.withResolvers<Response>();
    (window.fetch as sinon.SinonStub).callsFake((input) =>
      String(input).includes('/inbox/count') ? count.promise : page.promise
    );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you
        style="display:block;width:780px"
      ></inbox-needs-you>`
    );
    await el.updateComplete;
    // No count yet: a compact three-row shape, not one row that the
    // count then triples.
    const rows = el.shadowRoot!.querySelectorAll('[data-skeleton-row]');
    expect(rows.length).to.equal(3);
    const unknown = el.getBoundingClientRect().height;
    count.resolve(json({ waiting: 3, by_kind: { discoveries: 3 } }));
    await waitUntil(
      () => el.shadowRoot!.querySelectorAll('article.discovery').length === 3
    );
    const counted = el.getBoundingClientRect().height;
    page.resolve(json({ items: [], next_cursor: null }));
    // The guess is the smallest three-row shape: the count never shrinks it,
    // and it is less than half the count-based height away.
    expect(counted).to.be.at.least(unknown);
    expect(counted - unknown).to.be.below(counted * 0.5);
  });

  it('leaves no gap when the first count is zero and the page is pending', async () => {
    const count = Promise.withResolvers<Response>();
    const page = Promise.withResolvers<Response>();
    (window.fetch as sinon.SinonStub).callsFake((input) =>
      String(input).includes('/inbox/count') ? count.promise : page.promise
    );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await el.updateComplete;
    const estimating = el.hasAttribute('data-estimating');
    count.resolve(json({ waiting: 0, by_kind: {} }));
    await waitUntil(() => el.hidden);
    page.resolve(json({ items: [], next_cursor: null }));
    expect(estimating).to.equal(true);
    expect(el.hasAttribute('data-estimating')).to.equal(false);
    expect(el.getBoundingClientRect().height).to.equal(0);
  });

  it('remembers the extra rule line only on decisions that showed one', async () => {
    const items = [1, 2].map((i) => ({
      ...row(i),
      id: 'approval:' + i,
      kind: 'approvals',
      evidence: {
        request_id: 'req-' + i,
        tool: 'example_write',
        status: 'pending',
        rule: i === 1 ? 'Review changes' : undefined,
      },
    }));
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 2, by_kind: { approvals: 2 } }
          : { items, next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '2 waiting');
    const stored = localStorage.getItem(
      'preloop.console.home.needs-you:p:a:one'
    );
    expect(JSON.parse(stored!)).to.deep.equal(['ruled', 'decision']);
  });

  it('sizes the placeholder from the shapes of the last visit, without content', async () => {
    const first = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(first) === '3 of 5 waiting');
    const stored = Object.keys(localStorage).find((k) =>
      k.startsWith('preloop.console.home.needs-you:')
    )!;
    expect(JSON.parse(localStorage.getItem(stored)!)).to.deep.equal([
      'notice',
      'notice',
      'notice',
    ]);
    expect(localStorage.getItem(stored)).not.to.contain('Example');
    first.remove();
    // A cold arrival: a new read cache for the same person, account, scope.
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
    // Reads stay in flight until the test ends and aborts them.
    (window.fetch as sinon.SinonStub).callsFake(
      (_input, init) =>
        new Promise((_, reject) =>
          (init as RequestInit | undefined)?.signal?.addEventListener(
            'abort',
            () => reject(new DOMException('Aborted', 'AbortError'))
          )
        )
    );
    const second = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    const rows = second.shadowRoot!.querySelectorAll('[data-skeleton-row]');
    expect([...rows].map((r) => r.className)).to.deep.equal([
      'notice',
      'notice',
      'notice',
    ]);
  });

  it('reserves the measured rows of the last visit at the same width only', async () => {
    const long = (i: number): InboxRow => ({
      ...row(i),
      title: `Example flow ${i} failed `.repeat(12),
    });
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      String(input).includes('/inbox/count')
        ? json({ waiting: 3, decided: 0, mine: 0, by_kind: {} })
        : json({ items: [1, 2, 3].map(long), next_cursor: null })
    );
    const first = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you
        style="display:block;width:680px"
      ></inbox-needs-you>`
    );
    await waitUntil(() => label(first) === '3 waiting');
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
    const rows = (el: InboxNeedsYou) =>
      [...el.shadowRoot!.querySelectorAll('.rows > article')].map((a) =>
        Math.round(a.getBoundingClientRect().height)
      );
    const arrived = rows(first);
    const stored = Object.keys(localStorage)
      .filter((k) => k.startsWith('preloop.console.home.needs-you'))
      .map((k) => localStorage.getItem(k))
      .join();
    expect(stored).not.to.contain('Example');
    first.remove();
    const pending = () =>
      (window.fetch as sinon.SinonStub).callsFake(
        (_input, init) =>
          new Promise((_, reject) =>
            (init as RequestInit | undefined)?.signal?.addEventListener(
              'abort',
              () => reject(new DOMException('Aborted', 'AbortError'))
            )
          )
      );
    const cold = () =>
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
    cold();
    pending();
    const same = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you
        style="display:block;width:680px"
      ></inbox-needs-you>`
    );
    await same.updateComplete;
    expect(rows(same)).to.deep.equal(arrived);
    same.remove();
    cold();
    const other = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you
        style="display:block;width:1100px"
      ></inbox-needs-you>`
    );
    await other.updateComplete;
    // Another width wraps differently: fall back to the shapes.
    expect(rows(other)).not.to.deep.equal(arrived);
  });
});

describe('Needs you arrival', () => {
  beforeEach(() => {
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
  });

  afterEach(() => {
    setConsoleSession(null);
    resetInboxCountForTest();
    sinon.restore();
    localStorage.clear();
  });

  it('shows the rows with the shell count while its own count read is slow', async () => {
    const counts = {
      scope: 'one',
      waiting: 4,
      decided: 0,
      mine: 0,
      by_kind: {},
    };
    // The shell's count read has published the badge.
    sinon.stub(window, 'fetch').callsFake(async () => json(counts));
    await readInboxCounts({});
    currentConsoleSession()!.cache.invalidate('console.inbox.count');
    (window.fetch as sinon.SinonStub).callsFake((input, init) =>
      String(input).includes('/inbox/count')
        ? new Promise((_, reject) =>
            (init as RequestInit | undefined)?.signal?.addEventListener(
              'abort',
              () => reject(new DOMException('Aborted', 'AbortError'))
            )
          )
        : Promise.resolve(
            json({
              scope: 'one',
              items: [1, 2, 3, 4].map(row),
              next_cursor: null,
            })
          )
    );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(
      () =>
        el.shadowRoot!.querySelector('.count')?.textContent === '3 of 4 waiting'
    );
    expect(el.shadowRoot!.querySelectorAll('article[data-id]')).to.have.length(
      3
    );
  });
});

describe('Needs you after refused access', () => {
  beforeEach(() => {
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
  });

  afterEach(() => {
    setConsoleSession(null);
    resetInboxCountForTest();
    sinon.restore();
    localStorage.clear();
  });

  it('forgets the saved shapes so no placeholder follows', async () => {
    localStorage.setItem(
      'preloop.console.home.needs-you:p:a:one',
      JSON.stringify(['agent'])
    );
    localStorage.setItem(
      'preloop.console.home.needs-you:p:a:one:size',
      JSON.stringify({ w: 800, rows: [['agent', 72]] })
    );
    // The account changed under the read: the reader refuses it as a 403.
    sinon
      .stub(window, 'fetch')
      .callsFake(async () =>
        json({ scope: 'other', waiting: 1, items: [], next_cursor: null })
      );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(
      () =>
        localStorage.getItem('preloop.console.home.needs-you:p:a:one') === '[]'
    );
    await el.updateComplete;
    expect(!!el.shadowRoot!.querySelector('[data-skeleton-row]')).to.equal(
      false
    );
    expect(el.hidden).to.equal(true);
    expect(
      localStorage.getItem('preloop.console.home.needs-you:p:a:one:size')
    ).to.equal(null);
  });
});
