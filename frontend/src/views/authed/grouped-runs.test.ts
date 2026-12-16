import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import type { FlowExecutionsView } from './flow-executions-view';
import './flow-executions-view';

const AS_OF = '2026-01-30T12:00:00Z';

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const group = (key: string, label: string, runs: number, failed: number) => ({
  key,
  label,
  runs,
  failed,
  affected_flows: 1,
  latest: {
    id: 'run-' + key,
    flow_id: key,
    flow_name: label,
    subject: 'Synthetic subject',
    subject_url: 'https://example.com/pull/1',
    start_time: '2026-01-30T11:58:00Z',
  },
  estimated_cost_usd: 1.5,
  priced_runs: runs,
});

const run = (i: number) => ({
  id: 'run-' + i,
  flow_id: 'flow-a',
  flow_name: 'Review every pull request',
  status: 'SUCCEEDED',
  outcome: 'succeeded',
  failure_category: null,
  cause_label: 'No failure',
  start_time: '2026-01-30T11:00:00Z',
  end_time: '2026-01-30T11:01:00Z',
  subject: 'Subject ' + i,
  subject_url: 'https://example.com/pull/' + i,
  estimated_cost_usd: 0.04,
  runner_name: null,
  can_stop: false,
  can_retry: true,
});

describe('Runs grouped behind the personal switch', () => {
  let cache: ConsoleReadCache;
  let calls: URL[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'operator',
      scope: 'account',
      account: 'one',
      accessRevision: '1',
    });
    calls = [];
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      calls.push(url);
      const path = url.pathname;
      if (path.endsWith('/runs/count'))
        return json({
          matched: 412,
          total: 412,
          groups: { flow: 2, outcome: 3, cause: 2 },
        });
      if (/\/runs\/groups\/[^/]+\/[^/]+\/count$/.test(path))
        return json({ matched: 254 });
      if (/\/runs\/groups\/[^/]+\/[^/]+\/runs$/.test(path)) {
        const start = Number(url.searchParams.get('cursor') ?? 0);
        const items = Array.from({ length: 50 }, (_, i) => run(start + i));
        return json({
          items,
          next_cursor: start + 50 < 254 ? String(start + 50) : null,
        });
      }
      if (path.endsWith('/runs/groups'))
        return json({
          as_of: AS_OF,
          items: [
            group('flow-a', 'Review every pull request', 254, 12),
            group('flow-b', 'CI triage', 158, 8),
          ],
          next_cursor: null,
        });
      return json([]);
    });
  });

  afterEach(() => {
    sinon.restore();
    cache.dispose();
    localStorage.clear();
    invalidateApiCaches();
    // The page mirrors its tab and filters into the address; start clean.
    history.replaceState(history.state, '', location.pathname);
  });

  const mount = (enabled: boolean, permissions: string[] | null = null) =>
    fixture<FlowExecutionsView>(
      html`<flow-executions-view
        .consoleSession=${{ enabled, cache, permissions, transitioned: true }}
      ></flow-executions-view>`
    );

  const page = (view: FlowExecutionsView): HTMLElement | null =>
    view.shadowRoot!.querySelector('console-runs-page');

  it('keeps the legacy list when the switch is off', async () => {
    const view = await mount(false);
    await view.updateComplete;
    expect(page(view)).to.equal(null);
    expect(calls.some((url) => url.pathname.endsWith('/runs/groups'))).to.equal(
      false
    );
  });

  for (const key of ['flow', 'flow_id']) {
    it(`keeps ${key} links scoped through failure counts and clearing`, async () => {
      history.replaceState(
        history.state,
        '',
        '?' + key + '=flow-a&status=FAILED'
      );
      const view = await mount(true);
      await waitUntil(() =>
        calls.some((url) => url.pathname.endsWith('/runs/count'))
      );
      for (const url of calls.filter((url) =>
        url.pathname.includes('/runs/')
      )) {
        expect(url.searchParams.get('flow_id')).to.equal('flow-a');
        expect(url.searchParams.has('started_after')).to.equal(false);
        expect(url.searchParams.get('status')).to.equal('failed');
      }
      const root = page(view)!.shadowRoot!;
      root
        .querySelector<HTMLButtonElement>(
          '[aria-label="Remove filter One flow"]'
        )!
        .click();
      expect(new URLSearchParams(location.search).has(key)).to.equal(false);
    });
  }

  it('shows the run skeleton before rows and totals arrive', async () => {
    sinon.restore();
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').returns(new Promise<Response>(() => {}));
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('[data-skeleton-row]')
    );
    const root = page(view)!.shadowRoot!;
    expect(root.querySelector('[data-skeleton-count]')).to.exist;
    expect(root.querySelector('button.toggle')).to.equal(null);
  });

  it('shows closed groups by flow with counts from the count call', async () => {
    const view = await mount(true);
    await waitUntil(
      () => page(view)?.shadowRoot?.querySelector('.group .name'),
      'groups render',
      { timeout: 4000 }
    );
    const root = page(view)!.shadowRoot!;
    const names = [...root.querySelectorAll('.group .name')].map(
      (node) => node.textContent
    );
    expect(names).to.deep.equal(['Review every pull request', 'CI triage']);
    for (const toggle of root.querySelectorAll('.toggle'))
      expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    const heading = root.querySelector('h1')!;
    expect(heading.textContent).to.equal('Runs');
    heading.focus();
    expect(getComputedStyle(heading).outlineStyle).to.equal('none');
    view.style.setProperty('--console-hairline', 'currentColor');
    const groupsList = root.querySelectorAll('.card > [role=listitem]');
    expect(getComputedStyle(groupsList[1]).borderTopStyle).to.equal('solid');
    const groups = calls.find((url) => url.pathname.endsWith('/runs/groups'))!;
    expect(groups.searchParams.get('by')).to.equal('flow');
    expect(calls.some((url) => url.pathname.endsWith('/runs/count'))).to.equal(
      true
    );
  });

  it('Review failures switches to Cause and failed, then offers all runs', async () => {
    const view = await mount(true);
    await waitUntil(
      () => page(view)?.shadowRoot?.querySelector('.group .name'),
      'groups render',
      { timeout: 4000 }
    );
    const root = page(view)!.shadowRoot!;
    const primary = root.querySelector<HTMLButtonElement>('.btn.primary')!;
    expect(primary.textContent!.trim()).to.equal('Review failures');
    calls.length = 0;
    primary.click();
    await waitUntil(() =>
      calls.some((url) => url.searchParams.get('by') === 'cause')
    );
    const read = calls.find((url) => url.searchParams.get('by') === 'cause')!;
    expect(read.searchParams.getAll('status')).to.include('failed');
    await waitUntil(
      () =>
        root.querySelector('.btn.primary')!.textContent!.trim() ===
        'Show all runs'
    );
    const selected = root.querySelector('[role="tab"][aria-selected="true"]')!;
    expect(selected.textContent!.trim()).to.equal('Cause');
  });

  it('keeps only the open row out of paint containment and restores focus', async () => {
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('.group .name')
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('.toggle')!.click();
    await waitUntil(() => root.querySelector('.member .menu button'));
    const [row, neighbour] = root.querySelectorAll<HTMLElement>('.member');
    const trigger = row.querySelector<HTMLButtonElement>('.menu button')!;
    trigger.click();
    await waitUntil(
      () => root.activeElement?.getAttribute('role') === 'menuitem'
    );
    expect(getComputedStyle(row).contentVisibility).to.equal('visible');
    expect(getComputedStyle(neighbour).contentVisibility).to.equal('auto');
    expect(getComputedStyle(root.querySelector('.card')!).overflow).to.equal(
      'visible'
    );
    root.activeElement!.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
    );
    await waitUntil(() => root.activeElement === trigger);
    expect(root.querySelector('.menu-list')).to.equal(null);
    expect(getComputedStyle(row).contentVisibility).to.equal('auto');
  });

  it('expands one group in place with its first 50 runs and Show more', async () => {
    const view = await mount(true);
    await waitUntil(
      () => page(view)?.shadowRoot?.querySelector('.group .name'),
      'groups render',
      { timeout: 4000 }
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('.toggle')!.click();
    await waitUntil(
      () =>
        [...root.querySelectorAll('button')].some(
          (button) => button.textContent!.trim() === 'Show more'
        ),
      'members render',
      { timeout: 4000 }
    );
    const link = root.querySelector<HTMLAnchorElement>('.member a.case')!;
    link.dispatchEvent(new PointerEvent('pointerdown'));
    expect(link.classList.contains('pending')).to.equal(true);
    link.dispatchEvent(new PointerEvent('pointercancel'));
    expect(link.classList.contains('pending')).to.equal(false);
    const member = calls.find((url) => url.pathname.endsWith('/runs'))!;
    expect(member.pathname).to.contain('/runs/groups/flow/flow-a/runs');
    expect(member.searchParams.get('limit')).to.equal('50');
    const more = [...root.querySelectorAll('button')].find(
      (button) => button.textContent!.trim() === 'Show more'
    )!;
    expect(more).to.exist;
    more.click();
    await waitUntil(() =>
      calls.some((url) => url.searchParams.get('cursor') === '50')
    );
    const second = calls.find(
      (url) => url.searchParams.get('cursor') === '50'
    )!;
    // Every later read of the view repeats the first read's snapshot.
    expect(second.searchParams.get('as_of')).to.equal(AS_OF);
  });
});
