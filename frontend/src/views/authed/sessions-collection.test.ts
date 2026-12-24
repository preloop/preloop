import {
  trackInputModality,
  resetInputModalityForTests,
} from '../../utils/input-modality';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { router } from '../../router';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { openSessionWindow, sessionHref } from '../../utils/session-window';
import {
  type SessionQuery,
  type SessionRow,
  type SavedSessionView,
  type SessionViewProposal,
} from '../../session-reader-api';
import { duration, type SessionTable } from '../../components/session-table';
import { sessionFacts } from '../../components/session-facts';
import type { AccountRuntimeSessionListResponse } from '../../types';
import { caseDuration } from './session-case-view';
import { type SessionViews } from '../../components/session-views';
import { criteriaLink, readCriteria } from './session-criteria';
import { type SessionsCollection, warmSessions } from './sessions-collection';
import './sessions-collection';
import './agent-sessions-view';
import './runtime-sessions-view';

const path = '/api/v1/sessions/query';
const saved = '/api/v1/runtime-sessions/search/saved';
const view: SavedSessionView = {
  id: 'view-one',
  name: 'Current',
  query: '',
  mode: 'keyword',
  visibility: 'private',
  filters: { version: 2, state: 'live', can_continue: true },
  owned_by_caller: true,
};
function session(index = 0): SessionRow {
  return {
    id: 's-' + index,
    runtime_session_id: 's-' + index,
    conversation_id: null,
    flow_id: null,
    execution_id: null,
    title: 'Review ' + index,
    display_title: 'Review ' + index,
    terminal_location:
      index === 0 ? { multiplexer: 'herdr', tab_label: ' notes\u0001 ' } : null,
    source: 'cli',
    state: index < 4 ? 'live' : 'ended',
    agent_id: null,
    agent_kind: null,
    agent_name: 'Example agent',
    model: 'Example model',
    started_at: '2026-01-01T10:00:00Z',
    last_activity_at: '2026-01-01T10:04:12Z',
    last_exchange_at: null,
    duration_seconds: 252,
    turn_count: 8,
    request_count: 99,
    estimated_cost: 0.04,
    cost_withheld: false,
    currency: 'USD',
    unpriced_requests: 0,
    can_continue: index === 0,
    control: {
      version: 'v',
      delivery: 'queue',
      mode: null,
      turn_state: null,
      controller: 'unknown',
      can_release: false,
      queued_prompts: 2,
      owner: false,
      offline_reason: 'offline',
      remaining_turns: null,
      idle_deadline: null,
    },
    match_id: null,
    excerpt: null,
  };
}
const page = (rows: SessionRow[] = [session()]) => ({
  items: rows,
  cost_withheld: false,
  total: 123,
  next_cursor: null,
});
function json(body: unknown, status = 200): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}
const find = <T extends HTMLElement = HTMLElement>(
  el: HTMLElement,
  selector: string
): T => el.shadowRoot!.querySelector<T>(selector)!;
function button(el: HTMLElement, text: string): HTMLButtonElement {
  return Array.from(el.shadowRoot!.querySelectorAll('button')).find(
    (b) => b.textContent?.trim().replace(/\s+/g, ' ') === text
  )!;
}

describe('Sessions collection', () => {
  let cache: ConsoleReadCache;
  let read: (
    query: SessionQuery,
    signal: AbortSignal
  ) => Response | Promise<Response>;
  let requests: SessionQuery[];
  let views: (
    url: string,
    method: string,
    body: unknown
  ) => Response | Promise<Response>;
  let other: (
    url: string,
    method: string,
    body: unknown
  ) => Response | Promise<Response> | undefined;
  const mount = (
    search = '',
    permissions: string[] | null = null
  ): Promise<SessionsCollection> =>
    fixture(
      html`<sessions-collection
        .session=${{ cache, permissions, enabled: true }}
        .search=${search}
      ></sessions-collection>`
    );
  const table = (el: HTMLElement): SessionTable =>
    find<SessionTable>(el, 'session-table');
  const dialogs = (el: HTMLElement): SessionViews =>
    find<SessionViews>(el, 'session-views');
  beforeEach(async () => {
    await loadShoelaceTokens();
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'reader',
      scope: 'own',
      account: 'example',
      accessRevision: 'one',
    });
    localStorage.setItem('accessToken', 'test-only');
    requests = [];
    read = (q) =>
      json(q.count_only ? { total: q.filters?.state ? 4 : 20418 } : page());
    views = () => json({ items: [view], total: 1 });
    other = () => undefined;
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin).pathname;
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : {};
      const answer = other(url, init?.method ?? 'GET', body);
      if (answer) return answer;
      if (url === path) {
        requests.push(body);
        return read(body, init!.signal!);
      }
      if (url === '/api/v1/runtime-sessions')
        return json({
          items: [
            {
              id: 's-0',
              terminal_location: {
                workspace_id: 'zone',
                workspace_label: 'Build tools',
              },
              note_count: 2,
            },
          ],
          related_sessions: [
            { id: 'related', title: 'Release notes', activity_status: 'ended' },
          ],
        });
      if (url.startsWith(saved)) return views(url, init?.method ?? 'GET', body);
      if (url === '/api/v1/runners')
        return json([
          { id: 'runner-1', name: 'Example runner', status: 'online' },
        ]);
      if (url.endsWith('/session-options'))
        return json({
          online: true,
          sessions_available: true,
          harnesses: [
            { harness: 'example', display_name: 'Example agent', models: [] },
          ],
          authorized_directories: [{ id: 'one', label: 'Example workspace' }],
          checkout_sources: [],
          limits: { active: 0, max_concurrent: 2 },
        });
      return json({ items: [], total: 0 });
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    cache.dispose();
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('scopes the page and matched count from an agent All sessions link', async () => {
    const el = await mount('?agentId=agent-7&range=last-7&status=ended');
    await waitUntil(
      () => table(el)?.rows.length && requests.some((q) => q.count_only)
    );
    for (const count of [false, true]) {
      const q = requests.find(
        (q) => Boolean(q.count_only) === count && q.filters?.state === 'ended'
      );
      expect(q?.filters).to.include({
        agent_id: 'agent-7',
        relative_minutes: 10080,
        state: 'ended',
      });
    }
  });

  it('keeps the cost cell quiet, not empty, while access is checked again', async () => {
    const first = await mount();
    await waitUntil(() => table(first)?.rows.length);
    await waitUntil(() =>
      find(table(first), 'td.cost').textContent?.includes('$')
    );
    first.remove();
    read = () => new Promise(() => {});
    const again = await mount();
    const cost = find(table(again), 'td.cost');
    expect(cost.querySelector('[data-pending-cell]')).to.exist;
    expect(cost.textContent, 'no saved amount before the check').not.to.include(
      '$'
    );
  });

  for (const width of [360, 390, 767, 768, 820, 1199, 1200, 1280, 1440]) {
    it(`uses measured two-line slots, real links and compact actions at ${width}px`, async () => {
      await setViewport({ width, height: 844 });
      let finish!: (response: Response) => void;
      read = (q) =>
        q.count_only
          ? json({ total: 20418 })
          : new Promise((resolve) => (finish = resolve));
      const el = await mount();
      const t = table(el);
      const placeholder = find(t, 'tr[data-skeleton-row]');
      const top = placeholder.getBoundingClientRect().top;
      expect(find(el, '.count').textContent?.trim()).to.equal('');
      expect(el.shadowRoot!.querySelector('.primary')).to.equal(null);
      expect(button(el, 'Save view')).to.exist;
      finish(
        json({
          ...page(Array.from({ length: 50 }, (_, i) => session(i))),
          next_cursor: 'next',
        })
      );
      await waitUntil(() => !!find(t, '.subject'));
      await nextFrame();
      const first = find(t, 'tr.data[data-id]');
      expect(first.getBoundingClientRect().top).to.be.closeTo(top, 1);
      expect(t.shadowRoot!.querySelectorAll('tr.data').length).to.be.lessThan(
        30
      );
      expect(find(el, '.count').textContent).to.contain(
        '50 of 20,418 sessions'
      );
      expect(find(t, 'table').getAttribute('aria-rowcount')).to.equal('20419');
      expect(find(t, '.subject').getAttribute('href')).to.equal(
        '/console/sessions/s-0?mode=live'
      );
      const link = find(t, '.subject');
      link.dispatchEvent(
        new PointerEvent('pointerdown', { pointerType: 'touch' })
      );
      expect(link.classList.contains('pending')).to.equal(true);
      link.dispatchEvent(new PointerEvent('pointercancel'));
      expect(link.classList.contains('pending')).to.equal(false);
      expect(find(t, '.title').textContent).to.equal('notes · Review 0');
      const action = find(t, '.window');
      expect(action.getAttribute('aria-label')).to.include('notes · Review 0');
      expect(action.getAttribute('href')).to.equal(
        '/console/sessions/s-0?window=1&mode=live'
      );
      expect(action.offsetWidth).to.equal(width < 768 ? 44 : 32);
      expect(action.offsetHeight).to.equal(width < 768 ? 44 : 32);
      expect(action.getBoundingClientRect().right).to.be.at.most(
        find(t, '.action').getBoundingClientRect().right
      );
      expect(t.scrollWidth).to.be.at.most(t.clientWidth + 1);
      expect(find(t, '.small').innerText.replace(/\s+/g, ' ')).to.contain(
        'Example agent · Example model · 8 turns · 4m 12s'
      );
      expect(find(t, '.small').offsetWidth > 0).to.equal(width < 768);
      expect(find(t, 'td.cost').offsetWidth > 0).to.equal(width >= 1200);
      expect(find(t, 'td.cost').textContent).to.include('$0.0400 est.');
      expect(find(t, 'td.num').textContent).to.equal('8');
      expect(first.getAttribute('aria-rowindex')).to.equal('2');
      expect(requests.map((q) => q.limit)).to.deep.equal([50, 50]);
      expect(requests.filter((q) => q.count_only)).to.have.length(1);
    });
  }

  for (const keyboard of [false, true]) {
    it(`announces the list heading with a ring only after keyboard navigation (${keyboard})`, async () => {
      await loadShoelaceTokens();
      trackInputModality();
      try {
        document.dispatchEvent(
          keyboard
            ? new KeyboardEvent('keydown', { key: 'Enter' })
            : new PointerEvent('pointerdown')
        );
        const view = await mount();
        const root = view.shadowRoot!;
        await waitUntil(() => root.activeElement?.localName === 'h1');
        expect(getComputedStyle(root.activeElement!).outlineStyle).to.equal(
          keyboard ? 'solid' : 'none'
        );
      } finally {
        resetInputModalityForTests();
      }
    });
  }

  it('words a long duration the way the session case does', () => {
    const seconds = 1423 * 3600 + 4 * 60;
    expect(duration(seconds)).to.equal('59 days');
    expect(duration(seconds)).to.equal(caseDuration(seconds));
    expect(duration(seconds)).not.to.contain('h');
  });

  it('names the browser tab after the page, not the marketing default', async () => {
    document.title = 'Marketing default';
    await mount();
    expect(document.title).to.match(/^Sessions( · .+)?$/);
  });

  it('does not request runners on a deep link without permission to start', async () => {
    const el = await mount('?dialog=new-session', [
      'view_runtime_sessions',
      'control_managed_agent',
      'view_flows',
    ]);
    expect(!!button(el, 'New session')).to.equal(false);
    expect(
      (window.fetch as sinon.SinonStub).withArgs(sinon.match(/runners\?/))
        .called
    ).to.be.false;
  });

  it('opens the authorized runner picker on a phone without sending a message', async () => {
    await setViewport({ width: 360, height: 844 });
    const el = await mount('', [
      'view_runtime_sessions',
      'control_managed_agent',
      'view_flows',
      'execute_flows',
    ]);
    button(el, 'New session').click();
    await waitUntil(() => !!find(el, 'new-runner-session-dialog'));
    const dialog = find(el, 'new-runner-session-dialog');
    await waitUntil(() => !!find(dialog, '.directory'));
    await nextFrame();
    await waitUntil(
      () => dialog.shadowRoot!.activeElement === find(dialog, '.runner')
    );
    expect(dialog.hasAttribute('collection')).to.equal(true);
    expect(find(dialog, '.directory').textContent).to.contain(
      'Example workspace'
    );
    const workspace = find(dialog, '.workspace-kind');
    expect(workspace.scrollWidth).to.be.at.most(workspace.clientWidth + 1);
    await sendKeys({ press: 'Escape' });
    await waitUntil(
      () => el.shadowRoot!.activeElement === button(el, 'New session')
    );

    expect(
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .some((call) => String(call.args[0]).endsWith('/sessions'))
    ).to.be.false;
  });

  it('warms a single page, reuses it immediately and retries a stale page', async () => {
    let attempts = 0;
    read = (q) =>
      q.count_only
        ? json({ total: 1 })
        : ++attempts === 2
          ? json({}, 503)
          : json(page([session(attempts)]));
    warmSessions({ cache, enabled: true, permissions: null });
    await waitUntil(() => attempts === 1);
    const el = await mount();
    await waitUntil(() => !!find(el, '[role=alert]'));
    expect(find(table(el), '.title').textContent).to.equal('Review 1');
    expect(find(el, '[role=alert]').textContent).to.include(
      'Showing results saved'
    );
    button(el, 'Retry').click();
    await waitUntil(
      () => find(table(el), '.title')?.textContent === 'Review 3'
    );
  });

  it('applies the same server filters to results and matched count and folds a hosted alias across pages', async () => {
    const hosted = {
      ...session(),
      id: 'thread-a',
      conversation_id: 'a',
      runtime_session_id: null,
    };
    read = (q) =>
      json(
        q.count_only
          ? { total: 2 }
          : q.cursor
            ? page([{ ...session(), conversation_id: 'a' }, session(9)])
            : { ...page([hosted]), next_cursor: 'signed' }
      );
    const el = await mount('?view=continue&state=live&agent_id=a');
    await waitUntil(() => !!find(table(el), '.more'));
    const first = requests.find((q) => !q.count_only)!;
    expect(first.filters).to.include({
      state: 'live',
      agent_id: 'a',
      can_continue: true,
    });
    expect(
      requests.some(
        (q) =>
          q.count_only && q.filters?.can_continue && q.filters?.state === 'live'
      )
    ).to.equal(true);
    find(table(el), '.more').click();
    await waitUntil(() => table(el).rows.length === 2);
    expect(requests.some((q) => q.cursor === 'signed')).to.equal(true);
    expect(table(el).rows.map((r) => r.id)).to.deep.equal(['s-0', 's-9']);
    expect(find(el, '.count').textContent).to.contain('2 of 2');
    find(el, '[aria-label="Remove Live"]').click();
    await waitUntil(() =>
      requests.some(
        (q) =>
          !q.count_only && !q.filters?.state && q.filters?.can_continue === true
      )
    );
  });

  it('keeps current names while waiting, aborts old text and links each excerpt to its own turn', async () => {
    let late!: (r: Response) => void;
    let previous!: AbortSignal;
    read = (q, signal) => {
      if (q.count_only) return json({ total: 2 });
      if (q.query === 'Review 1') {
        previous = signal;
        return new Promise((resolve) => (late = resolve));
      }
      return json(
        q.query
          ? {
              ...page([
                {
                  ...session(3),
                  excerpt: '<mark>match</mark>',
                  match_id: 't3',
                },
              ]),
              coverage: 'names_only',
            }
          : page([session(), session(1)])
      );
    };
    const el = await mount();
    await waitUntil(() => table(el).rows.length === 2);
    const input = find<HTMLInputElement>(el, 'input');
    const type = (value: string): void => {
      input.value = value;
      input.dispatchEvent(new Event('input'));
    };
    type('Review 1');
    await nextFrame();
    expect(table(el).rows.map((r) => r.id)).to.deep.equal(['s-1']);
    expect(requests.length).to.equal(2);
    await waitUntil(() => !!previous);
    type('different');
    expect(previous.aborted).to.equal(true);
    await waitUntil(() => !!find(table(el), '.excerpt a'));
    late(json(page()));
    await nextFrame();
    expect(find(table(el), '.excerpt a').getAttribute('href')).to.equal(
      '/console/sessions/s-3?mode=live&turn=t3'
    );
    expect(el.shadowRoot!.textContent).to.include('Only names matched.');
    expect(location.search).not.to.include('different');
  });

  it('clears rows and open dialogs if access is revoked during paging', async () => {
    read = (q) =>
      q.cursor ? json({}, 403) : json({ ...page(), next_cursor: 'next' });
    const el = await mount();
    await waitUntil(() => !!find(table(el), '.more'));
    await dialogs(el).show('save');
    find(table(el), '.more').click();
    await waitUntil(() => cache.disposed);
    expect(el.shadowRoot!.textContent).to.include(
      'This account has not given you session visibility.'
    );
    expect(table(el)).to.equal(null);
    expect(dialogs(el)).to.equal(null);
  });

  it('distinguishes empty from no matches and offers only authorized controls', async () => {
    read = () => json({ ...page([]), total: 0 });
    const el = await mount('?state=ended', [
      'view_runtime_sessions',
      'view_agents',
    ]);
    await waitUntil(() => !!find(el, '.empty'));
    expect(find(el, '.empty').textContent).to.include('No sessions match');
    button(el, 'Clear filters').click();
    await waitUntil(() => !!find(el, 'a[href="/console/agents"]'));
    expect(table(el)).to.equal(null);
    expect(!!button(el, 'New session')).to.equal(false);
    await dialogs(el).show('save');
    expect(find(dialogs(el), '[name=account]')).to.equal(null);
  });

  it('moves focus into New session opened by address and back to the button', async () => {
    const previous = location.href;
    try {
      history.replaceState(null, '', '/console/sessions?dialog=new-session');
      const el = await mount(location.search, [
        'view_runtime_sessions',
        'control_managed_agent',
        'view_flows',
        'execute_flows',
      ]);
      await waitUntil(() => !!find(el, 'new-runner-session-dialog'));
      const dialog = find(el, 'new-runner-session-dialog');
      await waitUntil(
        () => dialog.shadowRoot!.activeElement === find(dialog, '.runner')
      );
      expect(document.activeElement).not.to.equal(document.body);
      await sendKeys({ press: 'Escape' });
      await waitUntil(
        () => el.shadowRoot!.activeElement === button(el, 'New session')
      );
    } finally {
      history.replaceState(null, '', previous);
    }
  });

  it('keeps focus on New session while runners load', async () => {
    let finish!: (reply: Response) => void;
    (window.fetch as sinon.SinonStub)
      .withArgs(sinon.match(/runners\?/))
      .callsFake(() => new Promise<Response>((done) => (finish = done)));
    const el = await mount('', [
      'view_runtime_sessions',
      'control_managed_agent',
      'view_flows',
      'execute_flows',
    ]);
    const trigger = button(el, 'New session');
    trigger.focus();
    await sendKeys({ press: 'Enter' });
    await el.updateComplete;
    const loading = button(el, 'Loading runners…');
    expect(loading).to.equal(trigger);
    expect(loading.getAttribute('aria-disabled')).to.equal('true');
    expect(el.shadowRoot!.activeElement).to.equal(trigger);
    loading.click();
    finish(
      json([{ id: 'runner-1', name: 'Example runner', status: 'online' }])
    );
    await waitUntil(() => !!find(el, 'new-runner-session-dialog'));
    expect(trigger.getAttribute('aria-disabled')).to.equal('false');
  });

  for (const [label, reply, words] of [
    ['no runner', () => json([]), 'No runner is registered'],
    [
      'a failed read',
      () => json({ detail: 'x' }, 503),
      'Could not load runners',
    ],
  ] as const) {
    it(`puts focus on the reason when ${label} stops New session`, async () => {
      (window.fetch as sinon.SinonStub)
        .withArgs(sinon.match(/runners\?/))
        .callsFake(async () => reply());
      const el = await mount('', [
        'view_runtime_sessions',
        'control_managed_agent',
        'view_flows',
        'execute_flows',
      ]);
      button(el, 'New session').click();
      await waitUntil(() => !!find(el, '.runner-error'));
      const reason = find(el, '.runner-error');
      expect(reason.textContent).to.contain(words);
      expect(reason.getAttribute('role')).to.equal('alert');
      await waitUntil(() => el.shadowRoot!.activeElement === reason);
    });
  }

  it('titles and canonicalizes the collection, consuming a Find launch once', async () => {
    const previous = location.href;
    try {
      history.replaceState(
        null,
        '',
        '/console/runtime-sessions?dialog=new-session&view=continue#section'
      );
      const el = await mount(location.search);
      await waitUntil(() => !!find(el, 'new-runner-session-dialog'));
      expect(document.title).to.match(/^Sessions( · .+)?$/);
      expect(location.pathname + location.search + location.hash).to.equal(
        '/console/sessions?view=continue#section'
      );
      expect(requests.some((q) => q.filters?.can_continue)).to.be.true;
      expect(requests.every((q) => !q.query)).to.be.true;
    } finally {
      history.replaceState(null, '', previous);
    }
  });

  it('discards delayed runner choices and facts after access loss', async () => {
    const fetch = window.fetch as sinon.SinonStub;
    const pending: Array<{
      signal: AbortSignal;
      finish: (reply: Response) => void;
    }> = [];
    fetch
      .withArgs(sinon.match(/(runners|runtime-sessions)\?/))
      .callsFake(
        (_url: string, init: RequestInit) =>
          new Promise<Response>((finish) =>
            pending.push({ signal: init.signal!, finish })
          )
      );
    const el = await mount();
    await waitUntil(() => !!find(table(el), '.details'));
    button(el, 'New session').click();
    await dialogs(el).show('filters');
    await waitUntil(() => pending.length === 2);
    cache.dispose();
    await el.updateComplete;
    expect(pending.every((p) => p.signal.aborted)).to.be.true;
    for (const read of pending)
      read.finish(
        json([{ id: 'stale', name: 'Late runner', status: 'online' }])
      );
    await nextFrame();
    expect(find(el, 'new-runner-session-dialog')).to.equal(null);
    expect(dialogs(el)).to.equal(null);
    expect(el.shadowRoot!.textContent).not.to.contain('Late runner');
  });

  it('shows zero savings only with fresh permission on every facts reader', async () => {
    const row = session();
    const render = async (withheld?: boolean, page = false, permit = true) => {
      const extra = {
        cost_withheld: page,
        items: [
          {
            id: row.id,
            cost_withheld: withheld,
            optimization_potential_savings_usd: 0,
            optimization_waste_score: 42,
          },
        ],
      } as AccountRuntimeSessionListResponse;
      const el = await fixture(
        html`<section>${sessionFacts(row, extra, permit)}</section>`
      );
      expect(el.textContent).to.include('Waste score').and.to.include('42');
      return el.textContent!;
    };
    expect(await render(false))
      .to.include('$0.00')
      .and.to.include('$0.04');
    for (const text of [
      await render(true),
      await render(),
      await render(false, true),
      await render(false, false, false),
    ]) {
      expect(text).not.to.include('$');
      expect(text).not.to.include('Potential savings');
    }
  });

  it('reads workspace choices and row facts without a session search', async () => {
    const el = await mount();
    await waitUntil(() => !!find(table(el), '.details'));
    const d = dialogs(el);
    await d.show('filters');
    await waitUntil(() => !!find(d, '#workspaces option'));
    expect(find(d, '#workspaces option').textContent).to.equal('Build tools');
    await d.show('details', session());
    await waitUntil(() => d.shadowRoot!.textContent!.includes('Release notes'));
    expect(find(d, 'dl').textContent).to.contain('Build tools');
    expect(find(d, 'a[href="/console/sessions/related?mode=replay"]')).to.exist;
    const urls = (window.fetch as sinon.SinonStub)
      .getCalls()
      .map((c) => new URL(String(c.args[0]), location.origin));
    expect(urls.some((u) => u.pathname.endsWith('/find'))).to.be.false;
    expect(requests.every((q) => !q.query)).to.be.true;
    const lookups = urls.filter((u) =>
      u.pathname.endsWith('/runtime-sessions')
    );
    expect(lookups.map((u) => u.searchParams.getAll('session_ids'))).to.eql([
      ['s-0'],
      ['s-0'],
    ]);
    expect(lookups[1].searchParams.get('include_related')).to.equal('true');
  });

  it('opens ended rows and their own windows in Replay, keeping live turn links', async () => {
    read = () =>
      json(
        page([{ ...session(8), excerpt: 'Selected text', match_id: 'turn-2' }])
      );
    const el = await mount();
    await waitUntil(() => !!find(table(el), '.subject'));
    expect(find(table(el), '.subject').getAttribute('href')).to.equal(
      '/console/sessions/s-8?mode=replay'
    );
    expect(find(table(el), '.window').getAttribute('href')).to.equal(
      '/console/sessions/s-8?window=1&mode=replay'
    );
    expect(find(table(el), '.excerpt a').getAttribute('href')).to.equal(
      '/console/sessions/s-8?mode=live&turn=turn-2'
    );
  });

  it('masks cached prices while refreshing and retains a count veto', async () => {
    const first = await mount();
    await waitUntil(() =>
      find(table(first), 'td.cost')?.textContent?.includes('$0.04')
    );
    first.remove();
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    read = (query) =>
      query.count_only ? json({ total: 1, cost_withheld: true }) : pending;
    const el = await mount();
    await waitUntil(() => !!find(table(el), 'td.cost'));
    expect(find(table(el), 'td.cost').textContent).not.to.include('$');
    finish(json(page()));
    await waitUntil(() => el['pager']?.loading === false);
    expect(find(table(el), 'td.cost').textContent).not.to.include('$');
  });

  it('keeps the facts of a two-line name below it on a phone', async () => {
    await setViewport({ width: 390, height: 844 });
    const name = 'Compare the nightly export with the sample catalogue again';
    read = () =>
      json(page([session(0), { ...session(1), title: name, subject: name }]));
    const el = await mount();
    await waitUntil(
      () => table(el).shadowRoot!.querySelectorAll('.subject').length === 2
    );
    await nextFrame();
    const rows = table(el).shadowRoot!.querySelectorAll('tr.data[data-id]');
    const heights = Array.from(rows, (row) => {
      const box = (selector: string): DOMRect =>
        row.querySelector(selector)!.getBoundingClientRect();
      expect(box('.small').top).to.be.at.least(box('.title').bottom - 1);
      expect(box('.small').bottom).to.be.at.most(
        row.getBoundingClientRect().bottom
      );
      return box('.title').height;
    });
    expect(heights[0]).to.be.closeTo(21, 1);
    expect(heights[1]).to.be.closeTo(42, 1);
    await setViewport({ width: 1280, height: 800 });
  });

  it('labels zero, incomplete, missing and mixed prices independently', async () => {
    const items = [
      { estimated_cost: 0 },
      { currency: 'EUR', unpriced_requests: 1 },
      { cost_withheld: undefined },
      { currency: 'MIXED' },
      { cost_withheld: true },
    ].map((values, i) => ({ ...session(i), ...values }));
    read = () => json(page(items));
    const el = await mount();
    await waitUntil(
      () => table(el).shadowRoot!.querySelectorAll('td.cost').length === 5
    );
    const labels = Array.from(
      table(el).shadowRoot!.querySelectorAll('td.cost'),
      (td) => td.textContent?.trim()
    );
    expect(labels[0]).to.equal('$0.00 est.');
    expect(labels[1]).to.include('≥ €');
    expect(labels.slice(2)).to.deep.equal([
      'Unknown',
      'Multiple currencies',
      'Withheld',
    ]);
  });

  it('opens the state details by keyboard and keeps restricted costs and search words out of the link', async () => {
    const el = await mount('?q=words', ['view_runtime_sessions']);
    await waitUntil(() => !!find(table(el), '.details'));
    const trigger = find(table(el), '.details');
    trigger.focus();
    trigger.click();
    const d = dialogs(el);
    await waitUntil(() => !!find(d, 'dialog[open]'));
    const text = find(d, 'dl').textContent!;
    expect(text).to.include('Can queue');
    expect(text).to.include('Queued prompts');
    expect(text).not.to.include('Cost');
    expect(find(table(el), '.cost')).to.equal(null);
    expect(
      find<HTMLElement & { value: string }>(d, 'sl-copy-button').value
    ).to.equal(location.origin + sessionHref('s-0'));
    button(d, 'Close').click();
    expect(table(el).shadowRoot!.activeElement === trigger).to.equal(true);
  });

  it('applies one state and continuation, independent source and kind, dates and sort from the dialog', async () => {
    const el = await mount('?start_date=invalid&relative_minutes=Infinity');
    const d = dialogs(el);
    await d.show('filters');
    for (const name of ['live', 'idle', 'can_continue']) {
      find(d, 'input[name=' + name + ']').click();
      await d.updateComplete;
    }
    expect(find<HTMLInputElement>(d, '[name=live]').checked).to.equal(false);
    for (const [name, value] of [
      ['sort', 'requests'],
      ['source', 'desktop_agent'],
      ['agent_kind', 'cursor'],
      ['range', '10080'],
    ]) {
      const select = find<HTMLSelectElement>(d, '[name=' + name + ']');
      select.value = value;
      select.dispatchEvent(new Event('change'));
      await d.updateComplete;
    }
    button(d, 'Apply filters').click();
    await waitUntil(() => requests.some((q) => q.filters?.state === 'idle'));
    const filters = requests.find((q) => q.filters?.state === 'idle')!.filters;
    expect(filters).to.deep.equal({
      version: 2,
      state: 'idle',
      can_continue: true,
      sort: 'requests',
      source: 'desktop_agent',
      agent_kind: 'cursor',
      relative_minutes: 10080,
    });
    expect(el.shadowRoot!.querySelectorAll('button.remove')).to.have.length(6);
  });

  it('previews the precise draft for a peer and saves only the definition', async () => {
    const drafts: Array<SessionViewProposal & { member_id: string }> = [];
    let saveBody: unknown;
    views = (url, method, body) => {
      if (url.endsWith('/members'))
        return json({
          items: [
            { id: 'one', name: 'Review member' },
            { id: 'two', name: 'Project member' },
          ],
          next_offset: null,
        });
      if (url.endsWith('/preview')) {
        drafts.push(body as SessionViewProposal & { member_id: string });
        return json({
          definition: 'allowed',
          turn: drafts.length === 1 ? 'blocked' : 'indeterminate',
        });
      }
      if (url.endsWith('/run'))
        return json({ saved_search: view, search: page() });
      saveBody = body;
      return json({ ...view, visibility: 'account' }, 201);
    };
    const el = await mount('?q=subject&state=live');
    const d = dialogs(el);
    await d.show('save');
    const name = find<HTMLInputElement>(d, '[name=name]');
    name.value = 'Live work';
    name.dispatchEvent(new Event('input'));
    await d.updateComplete;
    expect(drafts).to.be.empty;
    expect(find(d, '[name=member]')).to.equal(null);
    find(d, '[name=account]').click();
    await waitUntil(
      () =>
        !!find(d, '[name=member]') &&
        !!d.shadowRoot!.textContent?.includes('Refused')
    );
    expect(drafts[0]).to.deep.equal({
      member_id: 'one',
      draft: {
        name: 'Live work',
        visibility: 'account',
        query: 'subject',
        filters: { version: 2, state: 'live' },
      },
    });
    expect(d.shadowRoot!.textContent).to.include('Allowed');
    expect(d.shadowRoot!.textContent).to.include('No approver');
    const selector = find<HTMLSelectElement>(d, '[name=member]');
    selector.value = 'two';
    selector.dispatchEvent(new Event('change'));
    await waitUntil(
      () =>
        drafts.length === 2 &&
        !!d.shadowRoot!.textContent?.includes('Cannot tell yet')
    );
    expect(drafts[1].member_id).to.equal('two');
    expect(saveBody).to.be.undefined;
    button(d, 'Save view').click();
    await waitUntil(() => !!saveBody);
    expect(saveBody).to.deep.equal(drafts[1].draft);
  });

  it('drops stale draft and member replies on change, private and lost scope', async () => {
    const pending: ((res: Response) => void)[] = [];
    views = (url) =>
      url.endsWith('/members')
        ? json({
            items: [
              { id: 'one', name: 'First peer' },
              { id: 'two', name: 'Second peer' },
            ],
            next_offset: null,
          })
        : new Promise((resolve) => pending.push(resolve));
    const el = await mount('?state=live');
    const d = dialogs(el);
    await d.show('edit', undefined, view);
    find(d, '[name=account]').click();
    await waitUntil(() => pending.length === 1);
    expect(button(d, 'Save changes').disabled).to.equal(true);
    const selector = find<HTMLSelectElement>(d, '[name=member]');
    selector.value = 'two';
    selector.dispatchEvent(new Event('change'));
    await waitUntil(() => pending.length === 2);
    pending[1](json({ definition: 'blocked', turn: 'blocked' }));
    await waitUntil(() => !!d.shadowRoot!.textContent?.includes('Refused'));
    pending[0](json({ definition: 'allowed', turn: 'allowed' }));
    await nextFrame();
    expect(d.shadowRoot!.textContent).not.to.include('Allowed');
    const name = find<HTMLInputElement>(d, '[name=name]');
    name.value = 'Updated';
    name.dispatchEvent(new Event('input'));
    await d.updateComplete;
    expect(d.shadowRoot!.textContent).not.to.include('Refused');
    await waitUntil(() => pending.length === 3);
    find(d, '[name=account]').click();
    pending[2](json({ definition: 'allowed', turn: 'allowed' }));
    await nextFrame();
    expect(d.shadowRoot!.textContent).not.to.include('First peer');
    expect(d.shadowRoot!.textContent).not.to.include('Allowed');
    find(d, '[name=account]').click();
    await waitUntil(() => pending.length === 4);
    cache.dispose();
    pending[3](json({ definition: 'allowed', turn: 'allowed' }));
    await nextFrame();
    expect(find(el, 'session-views')).to.equal(null);
    expect(d.shadowRoot!.textContent).not.to.include('Second peer');
  });

  it('keeps the directory private without permission and still explains sharing', async () => {
    let calls = 0;
    views = () => {
      calls++;
      return json({}, 403);
    };
    const el = await mount('?state=live', [
      'view_runtime_sessions',
      'share_session_searches',
    ]);
    const d = dialogs(el);
    await d.show('save');
    find(d, '[name=account]').click();
    await d.updateComplete;
    expect(d.shadowRoot!.textContent).to.include('Cannot tell yet');
    expect(d.shadowRoot!.textContent).to.include('Each person sees only');
    expect(find(d, '[name=member]')).to.equal(null);
    expect(calls).to.equal(0);
    expect(button(d, 'Save view').disabled).to.equal(false);
  });

  it('checks changed criteria for the owned view and clears access on refusal', async () => {
    const payloads: unknown[] = [];
    views = (url, method, body) => {
      if (url.endsWith('/members'))
        return json({
          items: [{ id: 'one', name: 'Review member' }],
          next_offset: null,
        });
      if (url.endsWith('/preview')) {
        payloads.push(body);
        return payloads.length === 1
          ? json({ definition: 'allowed', turn: 'allowed' })
          : json({}, 403);
      }
      throw new Error('Unexpected save');
    };
    const el = await mount('?state=idle');
    const d = dialogs(el);
    await d.show('update', undefined, { ...view, visibility: 'account' });
    await waitUntil(() => !!find(d, '.access-row sl-badge'));
    expect(payloads[0]).to.deep.equal({
      member_id: 'one',
      saved_search_id: view.id,
      draft: {
        name: view.name,
        query: '',
        filters: { version: 2, state: 'idle' },
        visibility: 'account',
      },
    });
    d.criteria = {
      query: 'different',
      filters: { version: 2, state: 'ended' },
    };
    await d.updateComplete;
    expect(d.shadowRoot!.textContent).not.to.include('Allowed');
    await waitUntil(() => cache.disposed);
    await nextFrame();
    expect(find(el, 'session-views')).to.equal(null);
    expect(d.shadowRoot!.textContent).not.to.include('Review member');
  });

  it('clears unavailable members, handles retry and pages without disclosing past results', async () => {
    let reads = 0;
    let previews = 0;
    views = (url) => {
      if (url.endsWith('/members')) {
        const first = ++reads <= 2;
        return json({
          items: [
            {
              id: first ? 'one' : 'two',
              name: first ? 'First peer' : 'Second peer',
            },
          ],
          next_offset: first ? 50 : null,
        });
      }
      if (++previews === 1) return json({ detail: 'private details' }, 404);
      return json({
        definition: 'allowed',
        turn: previews === 2 ? 'blocked' : 'allowed',
      });
    };
    const el = await mount('?state=live');
    const d = dialogs(el);
    await d.show('edit', undefined, { ...view, visibility: 'account' });
    await waitUntil(() => !!button(d, 'Retry preview'));
    expect(d.shadowRoot!.textContent).to.include('Cannot tell yet');
    expect(d.shadowRoot!.textContent).not.to.include('First peer');
    expect(d.shadowRoot!.textContent).not.to.include('private details');
    button(d, 'Retry preview').click();
    await waitUntil(() => !!d.shadowRoot!.textContent?.includes('Refused'));
    button(d, 'Next members').click();
    await waitUntil(
      () =>
        !!d.shadowRoot!.textContent?.includes('Second peer') &&
        !!find(d, '.access-row sl-badge')
    );
    expect(d.shadowRoot!.textContent).not.to.include('Refused');
    expect(d.shadowRoot!.textContent).not.to.include('First peer');
    expect(button(d, 'Next members').disabled).to.equal(true);
  });

  for (const change of [
    { person: 'next', effectivePerson: 'next' },
    { account: 'other' },
  ]) {
    it(
      'never sends an existing draft to a changed ' + Object.keys(change)[0],
      async () => {
        let resolve!: (response: Response) => void;
        let calls = 0;
        views = () => {
          calls++;
          return new Promise((done) => (resolve = done));
        };
        const el = await mount('?q=unshared');
        const d = dialogs(el);
        await d.show('save');
        find(d, '[name=account]').click();
        await waitUntil(() => !!resolve);
        const replacement = new ConsoleReadCache({ ...cache.scope, ...change });
        try {
          d.session = { ...d.session, cache: replacement };
          await d.updateComplete;
          resolve(
            json({
              items: [{ id: 'old', name: 'Old member' }],
              next_offset: null,
            })
          );
          await nextFrame();
          expect(find(d, 'dialog[open]')).to.equal(null);
          expect(d.shadowRoot!.textContent).not.to.include('Old member');
          expect(d.shadowRoot!.textContent).not.to.include('unshared');
          expect(calls).to.equal(1);
        } finally {
          replacement.dispose();
        }
      }
    );
  }

  it('waits for confirmation before sharing or deleting a view', async () => {
    let confirm!: (result: Response) => void;
    let removed = false;
    views = (url, method, body) => {
      if (url.endsWith('/members'))
        return json({
          items: [{ id: 'one', name: 'Review member' }],
          next_offset: null,
        });
      if (url.endsWith('/preview'))
        return json({ definition: 'allowed', turn: 'blocked' });
      if (method === 'DELETE') {
        removed = true;
        return json({}, 204);
      }
      expect(body).to.deep.equal({ name: view.name, visibility: 'account' });
      return new Promise((resolve) => (confirm = resolve));
    };
    const el = await mount();
    const d = dialogs(el);
    await d.show('edit', undefined, view);
    find(d, '[name=account]').click();
    await waitUntil(() => !!d.shadowRoot!.textContent?.includes('Refused'));
    button(d, 'Save changes').click();
    await waitUntil(() => !!confirm);
    expect(!!find(d, 'dialog[open]')).to.equal(true);
    confirm(json({ ...view, visibility: 'account' }));
    await waitUntil(() => !find(d, 'dialog[open]'));
    await d.show('edit', undefined, view);
    button(d, 'Delete view').click();
    await d.updateComplete;
    expect(removed).to.equal(false);
    expect(d.shadowRoot!.textContent?.replace(/\s+/g, ' ')).to.include(
      'Removes this view for its readers.'
    );
    button(d, 'Delete view').click();
    await waitUntil(() => removed);
  });

  describe('semantic search setting', () => {
    const settingUrl = '/api/v1/runtime-sessions/settings/embedding';
    const setting = (enabled = false) => ({
      enabled,
      scope: 'summaries_only',
      scope_help: '',
      provider: 'openai_compatible',
      model_identifier: enabled ? 'example-embedding' : null,
      base_url: enabled ? 'https://embeddings.example.com/v1' : null,
      dimensions: 1536,
      daily_cap_usd: null,
      deployment_daily_cap_usd: 2,
      deployment_embedding_enabled: true,
      degraded_reason: null,
      degraded_at: null,
      corpus: {
        vectors: 0,
        model_vectors: 0,
        pending: 0,
        embedded_through: null,
      },
    });
    let puts: unknown[];
    let reading: () => Response | Promise<Response>;
    let permissions: string[];
    beforeEach(() => {
      puts = [];
      permissions = ['view_runtime_sessions', 'manage_budgets'];
      reading = () => json(setting());
      other = (url, method, body) => {
        if (url === '/api/v1/auth/users/me')
          return json({ username: 'operator', permissions });
        if (url === settingUrl && method === 'PUT') {
          puts.push(body);
          return json(setting(true));
        }
        if (url === settingUrl) return reading();
        return undefined;
      };
    });
    const card = (d: SessionViews) =>
      d.shadowRoot!.querySelector('session-embedding-settings');
    const inner = <T extends HTMLElement = HTMLElement>(
      d: SessionViews,
      testid: string
    ): T | null =>
      card(d)?.shadowRoot?.querySelector<T>(`[data-testid="${testid}"]`) ??
      null;

    it('opens its own panel from Filters and returns with the draft and focus kept', async () => {
      const el = await mount();
      const d = dialogs(el);
      await d.show('filters');
      find(d, 'input[name=live]').click();
      await d.updateComplete;
      expect(card(d)).to.equal(null);
      button(d, 'Semantic search settings').click();
      await waitUntil(() => !!inner(d, 'embedding-card'));
      expect(find(d, 'h2').textContent?.trim()).to.equal('Semantic search');
      expect(d.shadowRoot!.activeElement).to.equal(find(d, 'h2'));
      expect(button(d, 'Apply filters')).to.equal(undefined);
      expect(puts).to.have.length(0);
      button(d, 'Back to filters').click();
      await waitUntil(() => !!button(d, 'Apply filters'));
      expect(find<HTMLInputElement>(d, 'input[name=live]').checked).to.equal(
        true
      );
      expect(d.shadowRoot!.activeElement).to.equal(
        button(d, 'Semantic search settings')
      );
      expect(puts).to.have.length(0);
    });

    it('changes nothing until Save and then reruns the search words', async () => {
      const el = await mount('?q=release');
      await waitUntil(() => requests.some((q) => q.query === 'release'));
      const d = dialogs(el);
      await d.show('search');
      await waitUntil(() => !!inner(d, 'embedding-save'));
      const toggle = inner<HTMLInputElement>(d, 'embedding-enabled')!;
      toggle.checked = true;
      toggle.dispatchEvent(new Event('sl-change'));
      await (card(d) as unknown as { updateComplete: Promise<unknown> })
        .updateComplete;
      const model = card(d)!.shadowRoot!.querySelector<HTMLInputElement>(
        '[data-testid="embedding-model"]'
      );
      if (model) {
        model.value = 'example-embedding';
        model.dispatchEvent(new Event('sl-input'));
      }
      const endpoint = card(d)!.shadowRoot!.querySelector<HTMLInputElement>(
        '[data-testid="embedding-base-url"]'
      );
      if (endpoint) {
        endpoint.value = 'https://embeddings.example.com/v1';
        endpoint.dispatchEvent(new Event('sl-input'));
      }
      await nextFrame();
      expect(puts).to.have.length(0);
      const before = requests.filter((q) => q.query === 'release').length;
      inner(d, 'embedding-save')!.click();
      await waitUntil(() => puts.length === 1);
      await waitUntil(
        () => requests.filter((q) => q.query === 'release').length > before
      );
      expect(puts[0]).to.include({ enabled: true, scope: 'summaries_only' });
    });

    it('closes without saving anything', async () => {
      const el = await mount();
      const d = dialogs(el);
      await d.show('search');
      await waitUntil(() => !!inner(d, 'embedding-card'));
      find<HTMLButtonElement>(d, 'button.close').click();
      await waitUntil(() => !card(d));
      expect(puts).to.have.length(0);
    });

    it('shows a reader the state without a way to change it', async () => {
      permissions = ['view_runtime_sessions'];
      const el = await mount();
      const d = dialogs(el);
      await d.show('search');
      await waitUntil(() => !!inner(d, 'embedding-read-only'));
      expect(inner(d, 'embedding-save')).to.equal(null);
    });

    it('says when the setting is unavailable instead of an empty panel', async () => {
      reading = () => json({ detail: 'Not Found' }, 404);
      const el = await mount();
      const d = dialogs(el);
      await d.show('search');
      await waitUntil(() => !!inner(d, 'embedding-unavailable'));
      expect(inner(d, 'embedding-card')).to.equal(null);
    });

    it('offers the setting from ranked matches only when semantic ranking did not run', async () => {
      const ranked = (reasons: string[]) => ({
        items: [],
        content_search: {
          query: 'release',
          mode: 'hybrid',
          effective_mode: 'keyword',
          degraded: {
            keyword: false,
            semantic: reasons.length > 0,
            reasons,
            detail: null,
          },
          results: [],
          total: 0,
        },
      });
      let reasons = ['semantic_not_enabled'];
      const base = other;
      other = (url, method, body) =>
        url === '/api/v1/runtime-sessions/find'
          ? json(ranked(reasons))
          : base(url, method, body);
      const el = await mount('?q=release');
      const d = dialogs(el);
      await d.show('matches');
      await waitUntil(() => !!button(d, 'Semantic search settings'));
      button(d, 'Semantic search settings').click();
      await waitUntil(() => !!inner(d, 'embedding-card'));
      button(d, 'Back to ranked matches').click();
      await waitUntil(
        () => find(d, 'h2').textContent?.trim() === 'Ranked matches'
      );
      reasons = [];
      await d.show('matches');
      await nextFrame();
      await waitUntil(
        () => !find(d, '.body').getAttribute('aria-busy')?.includes('true')
      );
      expect(button(d, 'Semantic search settings')).to.equal(undefined);
    });
  });

  it('keeps new results behind Refresh until requested', async () => {
    const el = await mount();
    await waitUntil(() => !!find(table(el), '.subject'));
    const notify = (unifiedWebSocketManager.subscribe as sinon.SinonStub)
      .firstCall.args[1];
    read = (q) => json(q.count_only ? { total: 1 } : page([session(7)]));
    notify({});
    await el.updateComplete;
    expect(table(el).rows[0].id).to.equal('s-0');
    button(el, 'Refresh').click();
    await waitUntil(() => table(el).rows[0]?.id === 's-7');
  });

  it('saves private criteria only and reruns the server definition, even when the session was removed', async () => {
    let written: unknown;
    views = (url, method, body) => {
      if (url === saved && method === 'POST') {
        written = body;
        return json(view, 201);
      }
      if (url.endsWith('/run'))
        return json({ saved_search: view, search: page([]) });
      return json({ items: [view], total: 1 });
    };
    const el = await mount('?view=continue&state=live');
    const d = dialogs(el);
    const trigger = button(el, 'Save view');
    trigger.focus();
    trigger.click();
    await waitUntil(() => !!find(d, 'dialog[open]'));
    const field = find<HTMLInputElement>(d, 'input[name=name]');
    expect(field.value).to.equal('');
    expect(find<HTMLInputElement>(d, '[name=account]').checked).to.equal(false);
    field.value = 'Current';
    field.dispatchEvent(new Event('input'));
    button(d, 'Save view').click();
    await waitUntil(() => !!written && !!find(el, '.empty'));
    expect(written).to.deep.equal({
      name: 'Current',
      query: '',
      visibility: 'private',
      filters: { version: 2, state: 'live', can_continue: true },
    });
    expect(el.shadowRoot!.activeElement === trigger).to.equal(true);
    expect(el.shadowRoot!.textContent).to.include('Private view');
    button(el, 'Clear filters').click();
    await waitUntil(() => el.shadowRoot!.textContent!.includes('Changed'));
    expect(button(el, 'Update view')).to.exist;
  });

  it('previews sharing and rolls a refused rename back without losing focus', async () => {
    let refuse!: (value: Response) => void;
    views = (url, method) =>
      method === 'PATCH'
        ? new Promise((resolve) => (refuse = resolve))
        : url.endsWith('/run')
          ? json({ saved_search: view, search: page() })
          : json({ items: [view], total: 1 });
    const el = await mount();
    const d = dialogs(el);
    await d.show('views');
    await waitUntil(() => !!button(d, 'Current · Private'));
    button(d, 'Current · Private').click();
    await waitUntil(() => !!button(el, 'Current'));
    await nextFrame();
    await d.show('edit', undefined, view);
    const account = find<HTMLInputElement>(d, '[name=account]');
    account.click();
    await d.updateComplete;
    expect(d.shadowRoot!.textContent).to.include(
      'The account can read this search text.'
    );
    account.click();
    await d.updateComplete;
    const field = find<HTMLInputElement>(d, '[name=name]');
    field.value = 'Other';
    field.dispatchEvent(new Event('input'));
    button(d, 'Save changes').click();
    await waitUntil(() => !!button(el, 'Other'));
    refuse(json({}, 409));
    await waitUntil(() => !!button(el, 'Current'));
    expect(d.shadowRoot!.textContent).to.include('Use a different view name.');
    expect(d.shadowRoot!.activeElement === field).to.equal(true);
  });

  it('allows another viewer to rerun a shared definition without offering edits', async () => {
    const shared = { ...view, visibility: 'account', owned_by_caller: false };
    let ran = false;
    views = (url) => {
      if (url.endsWith('/run')) {
        ran = true;
        return json({ saved_search: shared, search: page([session(5)]) });
      }
      return json({ items: [shared], total: 1 });
    };
    const el = await mount('', ['view_runtime_sessions']);
    const d = dialogs(el);
    await d.show('views');
    await waitUntil(() => !!button(d, 'Current · Shared'));
    expect(!!button(d, 'Edit')).to.equal(false);
    button(d, 'Current · Shared').click();
    await waitUntil(() => ran && table(el)?.rows[0]?.id === 's-5');
    find(el, '[aria-label="Remove Can continue"]').click();
    await el.updateComplete;
    expect(!!button(el, 'Update view')).to.equal(false);
  });

  it('uses the same collection in both opted-in route hosts and makes no legacy list calls', async () => {
    setConsoleSession({ enabled: true, permissions: null, cache });
    for (const tag of ['runtime-sessions-view', 'agent-sessions-view']) {
      const host = document.createElement(tag);
      document.body.appendChild(host);
      try {
        await waitUntil(() => !!find(host, 'sessions-collection'));
      } finally {
        host.remove();
      }
    }
    const requested = (window.fetch as sinon.SinonStub)
      .getCalls()
      .map((c) => new URL(String(c.args[0]), location.origin).pathname);
    expect(requested).to.include(path);
    expect(
      requested.filter(
        (url) =>
          url.startsWith('/api/') &&
          ![path, '/api/v1/auth/users/me'].includes(url)
      )
    ).to.deep.equal([]);
  });

  it('opens a typed thread in the session case without a history loop', async () => {
    const before = location.href;
    const id = '00000000-0000-4000-8000-000000000001';
    const render = sinon.stub(router, 'render').resolves();
    const host = document.createElement('runtime-sessions-view');
    try {
      history.replaceState(
        null,
        '',
        '?sessionId=thread-' +
          id +
          '&window=1&mode=live&q=words&searchRef=old#position'
      );
      setConsoleSession({ enabled: true, permissions: null, cache });
      document.body.appendChild(host);
      await waitUntil(() => render.called);
      const target =
        '/console/sessions/thread-' + id + '?window=1&mode=live#position';
      // The entry is replaced first, so Back skips the forwarding address.
      expect(render.firstCall.args).to.deep.equal([target]);
      expect(location.pathname + location.search + location.hash).to.equal(
        target
      );
      expect(requests).to.be.empty;
    } finally {
      host.remove();
      history.replaceState(null, '', before);
    }
  });

  it('maps active to Live without losing the workspace or search filters', () => {
    const criteria = readCriteria(
      '?q=release&status=active&workspace_id=w&can_continue=true'
    );
    expect(criteria.filters).to.include({
      state: 'live',
      can_continue: true,
      workspace_id: 'w',
    });
    expect(
      readCriteria(new URL(criteriaLink(criteria, true)).search)
    ).to.deep.equal(criteria);
  });

  it('preserves legacy filters and shares words only on explicit request', () => {
    const c = readCriteria(
      '?q=words&view=continue&source_type=cursor&range=last-7&workspace_id=w&status=ended&has_artifacts=any&sort=requests'
    );
    expect(c.filters).to.include({
      agent_kind: 'cursor',
      can_continue: true,
      relative_minutes: 10080,
      sort: 'requests',
      state: 'ended',
      workspace_id: 'w',
      has_artifacts: 'any',
    });
    expect(criteriaLink(c)).not.to.include('words');
    expect(readCriteria(new URL(criteriaLink(c, true)).search)).to.deep.equal(
      c
    );
  });

  it('focuses one popup per account and session, falls back to a tab and respects link gestures', async () => {
    await setViewport({ width: 1280, height: 900 });
    const focus = sinon.spy();
    const open = sinon.stub(window, 'open').returns({
      focus,
      closed: false,
      location: { href: location.origin + sessionHref('a', null, true) },
    } as unknown as Window);
    const gesture = (init: MouseEventInit = {}): MouseEvent =>
      new MouseEvent('click', { cancelable: true, ...init });
    openSessionWindow(gesture({ metaKey: true }), 'one', 'a');
    expect(open.called).to.equal(false);
    openSessionWindow(gesture(), 'one', 'a');
    openSessionWindow(gesture(), 'one', 'a');
    expect(focus.callCount).to.equal(2);
    expect(open.callCount).to.equal(1);
    expect(open.firstCall.args.slice(0, 2)).to.deep.equal([
      sessionHref('a', null, true),
      'preloop-session-one-a',
    ]);
    open.returns(null);
    const blocked = gesture();
    openSessionWindow(blocked, 'two', 'a');
    expect(open.lastCall.args[1]).to.equal('_blank');
    expect(blocked.defaultPrevented).to.equal(false);
    await setViewport({ width: 390, height: 844 });
    openSessionWindow(gesture(), 'two', 'a');
    expect(open.callCount).to.equal(3);
  });
});
